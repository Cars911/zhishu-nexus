"""历史对话一键导入：解析、zip 安全边界与入库回归。"""
from __future__ import annotations

import io
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import database
from dependencies import get_current_user
from routers import conversation_import as import_router
from services import history_import

MARKDOWN_CHAT = """# 和助手的对话

**User:** 你好，帮我解释一下光合作用。

**AI:** 光合作用是植物利用光能，把二氧化碳和水合成有机物并释放氧气的过程。

**User:** 那叶绿体起什么作用？

**AI:** 叶绿体是光合作用的主要场所，里面的叶绿素负责吸收光能。
"""

OPENAI_JSON = """[
  {"role": "user", "content": "你好，请介绍牛顿第一定律。"},
  {"role": "assistant", "content": "牛顿第一定律说明：物体在不受外力时保持静止或匀速直线运动。"},
  {"role": "user", "content": [{"type": "text", "text": "那惯性是什么？"}]},
  {"role": "assistant", "content": "惯性是物体保持原有运动状态的性质。"}
]"""


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "history_import.sqlite")
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    app = FastAPI()
    app.include_router(import_router.router)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": "alice", "uid": "u-alice", "role": "user",
    }
    with TestClient(app) as test_client:
        yield test_client


def _make_zip(entries: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries:
            archive.writestr(name, data)
    return buffer.getvalue()


def test_parse_markdown_returns_unified_text(tmp_path):
    path = tmp_path / "chat.md"
    path.write_text(MARKDOWN_CHAT, encoding="utf-8")

    text = history_import.parse_imported_data(path)

    assert "用户：你好，帮我解释一下光合作用。" in text
    assert "助手：光合作用是植物利用光能" in text
    assert "用户：那叶绿体起什么作用？" in text
    assert "**User:**" not in text
    assert history_import.count_messages(text) == 4


def test_parse_openai_json_array(tmp_path):
    path = tmp_path / "chat.json"
    path.write_text(OPENAI_JSON, encoding="utf-8")

    text = history_import.parse_imported_data(path)

    assert "用户：你好，请介绍牛顿第一定律。" in text
    assert "助手：牛顿第一定律说明" in text
    assert "用户：那惯性是什么？" in text
    assert history_import.count_messages(text) == 4


def test_parse_zip_with_markdown_and_json(tmp_path):
    path = tmp_path / "history.zip"
    path.write_bytes(_make_zip([
        ("nested/chat.md", MARKDOWN_CHAT.encode("utf-8")),
        ("openai.json", OPENAI_JSON.encode("utf-8")),
    ]))

    text = history_import.parse_imported_data(path)

    assert "用户：你好，帮我解释一下光合作用。" in text
    assert "助手：牛顿第一定律说明" in text


def test_zip_path_traversal_is_rejected(tmp_path):
    path = tmp_path / "evil.zip"
    path.write_bytes(_make_zip([("../escape.md", MARKDOWN_CHAT.encode("utf-8"))]))

    with pytest.raises(history_import.UnsafeArchivePath):
        history_import.parse_imported_data(path)


def test_zip_traversal_directory_is_rejected(tmp_path):
    path = tmp_path / "evil-dir.zip"
    path.write_bytes(_make_zip([
        ("../escape/", b""),
        ("safe.md", MARKDOWN_CHAT.encode("utf-8")),
    ]))

    with pytest.raises(history_import.UnsafeArchivePath):
        history_import.parse_imported_data(path)


def test_zip_more_than_ten_files_is_rejected(tmp_path):
    path = tmp_path / "too-many.zip"
    path.write_bytes(_make_zip([
        (f"chat-{i}.txt", "**User:** 你好\n**AI:** 你好。".encode("utf-8"))
        for i in range(11)
    ]))

    with pytest.raises(history_import.HistoryArchiveTooLarge):
        history_import.parse_imported_data(path)


def test_file_over_five_mb_is_rejected(tmp_path):
    path = tmp_path / "huge.txt"
    path.write_bytes(b"x" * (history_import.MAX_UPLOAD_BYTES + 1))

    with pytest.raises(history_import.HistoryFileTooLarge):
        history_import.parse_imported_data(path)


def test_upload_markdown_creates_named_conversation(client):
    response = client.post(
        "/v1/context/import/history",
        files={"file": ("chat.md", MARKDOWN_CHAT.encode("utf-8"), "text/markdown")},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["title"] == database.HISTORY_IMPORT_TITLE
    assert body["data"]["message_count"] == 4

    row = database.get_latest_imported_conversation("alice")
    assert row is not None
    assert row["conversation_title"] == database.HISTORY_IMPORT_TITLE
    assert row["role"] == "system"
    assert row["imported"] == 1
    assert "用户：你好，帮我解释一下光合作用。" in row["content"]
    assert database.get_latest_imported_conversation("bob") is None

    # 聊天链路按 username 读取，导入的整段文本必须能作为上下文注入。
    from routers import chat as chat_router
    assert chat_router._context_enabled("u-alice", "alice") is True
    blocks = chat_router._collect_context("继续", "u-alice", "alice")
    assert any("【历史导入对话" in block for block in blocks)
    prompt = database.build_context_prompt("alice", "继续")
    assert "【历史导入对话" in prompt
    assert prompt.count("用户：你好，帮我解释一下光合作用。") == 1


def test_history_import_feeds_fts_rag_context(client):
    response = client.post(
        "/v1/context/import/history",
        files={"file": ("chat.md", MARKDOWN_CHAT.encode("utf-8"), "text/markdown")},
    )
    assert response.status_code == 200

    from routers import chat as chat_router
    blocks = chat_router._collect_context("光合作用 叶绿体", "u-alice", "alice")
    assert any("【相关历史导入记忆】" in block for block in blocks)


def test_upload_openai_json_creates_named_conversation(client):
    response = client.post(
        "/v1/context/import/history",
        files={"file": ("chat.json", OPENAI_JSON.encode("utf-8"), "application/json")},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["data"]["message_count"] == 4
    row = database.get_latest_imported_conversation("alice")
    assert "助手：牛顿第一定律说明" in row["content"]
    assert "用户：那惯性是什么？" in row["content"]


def test_upload_traversal_zip_is_rejected(client):
    response = client.post(
        "/v1/context/import/history",
        files={"file": ("evil.zip", _make_zip([
            ("../escape.md", MARKDOWN_CHAT.encode("utf-8"))
        ]), "application/zip")},
    )

    assert response.status_code == 400
    assert "路径穿越" in response.json()["msg"]
    assert database.get_latest_imported_conversation("alice") is None


def test_upload_over_five_mb_is_rejected(client):
    response = client.post(
        "/v1/context/import/history",
        files={"file": ("big.txt", b"x" * (history_import.MAX_UPLOAD_BYTES + 1), "text/plain")},
    )

    assert response.status_code == 413
    assert "5 MB" in response.json()["msg"]


def test_unsupported_extension_is_rejected(client):
    response = client.post(
        "/v1/context/import/history",
        files={"file": ("chat.pdf", b"%PDF-1.4", "application/pdf")},
    )

    assert response.status_code == 400
    assert ".zip" in response.json()["msg"]
