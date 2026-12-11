"""P0 安全回归：LFI / 路径穿越（Path Traversal）防线。

审计对象
--------
* 用户可控值拼磁盘路径的全部入口（ai_agents / archive_handler / knowledge_service）；
* 上传钩子是否拒绝恶意 filename、是否强制重命名；
* Agent D 的 ``ParseProtocolInput.book_id`` 正则是否防住 ``../`` 与 ``..\\``。

攻击载荷统一使用 ``../../etc/passwd`` / ``../.env`` / ``..\\..\\Windows\\win.ini``，
HTTP 层断言 400/403，底层断言抛出 ``PathTraversalError``（403 语义）。

红线：任何用户可控路径都必须经 ``path_safety.resolve_within`` 做
``Path.resolve()`` + Base Directory 边界判定，越界一律拒绝。
"""
import importlib.util
import sys
import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent          # ai-backend
WORKSPACE = ROOT.parent                                # Ai Chat
sys.path.insert(0, str(ROOT))

TRAVERSAL_PAYLOADS = [
    "../.env",
    "../../etc/passwd",
    "../../../../Windows/win.ini",
    r"..\..\Windows\win.ini",
    "..",
    "sub/../../.env",
    "normal\x00.txt",
]


def _ps():
    """运行时导入；模块缺失表现为用例 failed 而不是 collection error。"""
    return importlib.import_module("path_safety")


def _tool_inputs():
    """按绝对文件路径加载，避开 ai-backend/schemas.py 与根目录 schemas/ 包同名冲突。"""
    path = WORKSPACE / "schemas" / "tool_inputs.py"
    if "_audit_tool_inputs" in sys.modules:
        return sys.modules["_audit_tool_inputs"]
    spec = importlib.util.spec_from_file_location("_audit_tool_inputs", path)
    mod = importlib.util.module_from_spec(spec)
    # 必须注册进 sys.modules：模块用了 `from __future__ import annotations`，
    # pydantic 解析延迟注解时要回查模块命名空间，否则报 not fully defined。
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _app_for(router_module, monkeypatch, tmp_path):
    import database
    from dependencies import get_current_user

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "audit.sqlite")
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    app = FastAPI()
    app.include_router(router_module.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": "tester"}
    return TestClient(app)


# ---------------------------------------------------------------------------
# 1. 统一路径基线：resolve() + Base Directory 包含判定
# ---------------------------------------------------------------------------
def test_resolve_within_accepts_child_inside_base(tmp_path):
    p = _ps().resolve_within(tmp_path, "states", "alice.txt")
    assert p == (tmp_path / "states" / "alice.txt").resolve()


@pytest.mark.parametrize("payload", TRAVERSAL_PAYLOADS)
def test_resolve_within_rejects_traversal(tmp_path, payload):
    with pytest.raises(_ps().PathTraversalError):
        _ps().resolve_within(tmp_path, payload)


def test_resolve_within_rejects_absolute_path(tmp_path):
    with pytest.raises(_ps().PathTraversalError):
        _ps().resolve_within(tmp_path, "/etc/passwd")


def test_resolve_within_rejects_windows_drive(tmp_path):
    with pytest.raises(_ps().PathTraversalError):
        _ps().resolve_within(tmp_path, r"C:\Windows\win.ini")


def test_path_traversal_error_is_403():
    err = _ps().PathTraversalError("越界")
    assert getattr(err, "status_code", None) == 403


@pytest.mark.parametrize("payload", TRAVERSAL_PAYLOADS + ["/etc/passwd", r"C:\boot.ini"])
def test_safe_filename_rejects_every_payload(payload):
    with pytest.raises(_ps().PathTraversalError):
        _ps().safe_filename(payload)


@pytest.mark.parametrize("name", ["alice", "note.txt", "报告 2026.md", "user_01"])
def test_safe_filename_accepts_normal_names(name):
    assert _ps().safe_filename(name) == name


def test_uuid_storage_name_never_trusts_original():
    out = _ps().uuid_storage_name("../../.env")
    assert ".." not in out and "/" not in out and "\\" not in out
    assert "../../.env" not in out
    uuid.UUID(out.split(".")[0])  # 前缀必须是合法 UUID


def test_uuid_storage_name_is_unique():
    a = _ps().uuid_storage_name("avatar.png")
    b = _ps().uuid_storage_name("avatar.png")
    assert a != b
    assert a.endswith(".png") and b.endswith(".png")


# ---------------------------------------------------------------------------
# 2. 真实漏洞点：ai_agents 把 user_id 直接拼进 STATE_DIR / HISTORY_DIR
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("payload", ["../.env", "../../etc/passwd", r"..\..\.env", "a/b"])
def test_ai_agents_state_file_rejects_traversal(monkeypatch, tmp_path, payload):
    import ai_agents
    from config import Config

    monkeypatch.setattr(Config, "STATE_DIR", tmp_path)
    monkeypatch.setattr(Config, "HISTORY_DIR", tmp_path)
    with pytest.raises(_ps().PathTraversalError):
        ai_agents._state_file(payload)


@pytest.mark.parametrize("payload", ["../.env", "../../etc/passwd", "a/b"])
def test_ai_agents_history_file_rejects_traversal(monkeypatch, tmp_path, payload):
    import ai_agents
    from config import Config

    monkeypatch.setattr(Config, "STATE_DIR", tmp_path)
    monkeypatch.setattr(Config, "HISTORY_DIR", tmp_path)
    with pytest.raises(_ps().PathTraversalError):
        ai_agents._history_file(payload)


def test_ai_agents_normal_user_id_stays_in_base(monkeypatch, tmp_path):
    import ai_agents
    from config import Config

    monkeypatch.setattr(Config, "STATE_DIR", tmp_path)
    monkeypatch.setattr(Config, "HISTORY_DIR", tmp_path)
    assert ai_agents._state_file("alice").parent == tmp_path.resolve()
    assert ai_agents._history_file("alice").parent == tmp_path.resolve()


# ---------------------------------------------------------------------------
# 3. archive：白名单 + resolve 边界必须继续生效（回归锁定）
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("bad_id", ["../escape_probe", r"..\escape_probe", "a/b", "../../etc/passwd"])
def test_archive_init_rejects_traversal_ids(monkeypatch, tmp_path, bad_id):
    import archive_handler

    monkeypatch.setattr(archive_handler, "ARCHIVE_TMP", tmp_path / "archive_tmp")
    (tmp_path / "archive_tmp").mkdir()
    with pytest.raises(archive_handler.ArchiveError):
        archive_handler.init_session(
            archive_id=bad_id, total_chunks=1, chunk_hmacs=["00" * 32],
            file_hash="a" * 64, header_b64="", tail_b64="",
            user_id="alice", device_id="d",
        )


# ---------------------------------------------------------------------------
# 4. HTTP 层：上传 filename 越界必须 403，绝不被当作路径
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("payload", ["../.env", "../../etc/passwd", r"..\..\Windows\win.ini"])
def test_knowledge_upload_rejects_traversal_filename(monkeypatch, tmp_path, payload):
    from routers import knowledge

    client = _app_for(knowledge, monkeypatch, tmp_path)
    r = client.post(
        "/v1/knowledge/upload",
        files={"file": (payload, b"hello", "text/plain")},
        data={"collection": "default"},
    )
    assert r.status_code in (400, 403), r.text
    assert r.status_code == 403, "路径穿越必须明确 403，不能被后缀校验降格成普通 400"


@pytest.mark.parametrize("payload", ["../.env", "../../etc/passwd"])
def test_ai_tools_summary_rejects_traversal_filename(monkeypatch, tmp_path, payload):
    from routers import ai_tools

    client = _app_for(ai_tools, monkeypatch, tmp_path)
    r = client.post("/v1/tools/summary", files={"file": (payload, b"%PDF-1.7", "application/pdf")})
    assert r.status_code == 403, r.text


def test_knowledge_index_document_sanitizes_filename(monkeypatch, tmp_path):
    """metadata 里的 filename 不允许残留 '..'（即便当前不落盘）。"""
    import knowledge_service as ks

    captured = {}

    class Col:
        metadata = {}

        def delete(self, **kwargs):
            pass

        def add(self, **kwargs):
            captured.update(kwargs)

        def modify(self, **kwargs):
            pass

        def count(self):
            return 1

    monkeypatch.setattr(ks, "_get_collection", lambda *a, **k: Col())
    monkeypatch.setattr(ks, "embed", lambda chunks, backend: [[0.1] * 8 for _ in chunks])
    out = ks.index_document("alice", "../../.env", "正文内容")
    assert ".." not in out["filename"]
    assert ".." not in captured["metadatas"][0]["filename"]


def test_guardrails_rejects_backslash_traversal():
    from services.guardrails import validate_upload

    assert validate_upload(r"..\..\Windows\win.ini", b"hello").ok is False


# ---------------------------------------------------------------------------
# 5. Agent D：ParseProtocolInput.book_id 必须防住 ../ 与 ..\ 及换行绕过
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("payload", [
    "../etc/passwd",
    "../../etc/passwd",
    r"..\..\Windows\win.ini",
    "%2e%2e/.env",
    "BOOK_001\n../../etc/passwd",
    "BOOK_001\n",
    "BOOK_001\r",
])
def test_book_id_rejects_traversal_payloads(payload):
    from pydantic import ValidationError

    model = _tool_inputs().ParseProtocolInput
    with pytest.raises(ValidationError):
        model(book_id=payload, page=1)


@pytest.mark.parametrize("value", ["BOOK_001", "bk-1", "a" * 32, "Zh_2026-11"])
def test_book_id_accepts_valid_ids(value):
    assert _tool_inputs().ParseProtocolInput(book_id=value, page=1).book_id == value


# ---------------------------------------------------------------------------
# 6. 静态锁定：用户可控路径构造点必须走统一工具
# ---------------------------------------------------------------------------
def test_user_controlled_path_builders_use_path_safety():
    for rel in ("ai_agents.py", "archive_handler.py", "knowledge_service.py",
                "routers/knowledge.py", "routers/ai_tools.py"):
        source = (ROOT / rel).read_text(encoding="utf-8")
        assert "path_safety" in source, f"{rel} 未接入统一路径安全基线"
