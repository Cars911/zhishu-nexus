"""离线 RAG 建库脚本（scripts/build_rag_index.py）回归测试。"""
from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "ai-backend"
MODULE_PATH = ROOT / "scripts" / "build_rag_index.py"
if "rag_builder_under_test" in sys.modules:
    mod = sys.modules["rag_builder_under_test"]
else:
    spec = importlib.util.spec_from_file_location("rag_builder_under_test", MODULE_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["rag_builder_under_test"] = mod
    spec.loader.exec_module(mod)

UID = "NX_ABCDEFGHIJKLMNOP"


def _session(user="问题内容是什么", reply="这是足够长的一段回答，用于通过清洗脚本的质量门槛。"):
    return {
        "id": "s-1",
        "messages": [
            {"id": 1, "parent_id": None, "role": "USER", "status": "FINISHED",
             "fragments": [{"type": "REQUEST", "content": user}]},
            {"id": 2, "parent_id": 1, "role": "ASSISTANT", "status": "FINISHED",
             "fragments": [{"type": "RESPONSE", "content": reply}]},
        ],
    }


def _source(tmp_path, count=2):
    source = tmp_path / "sessions"
    source.mkdir()
    for i in range(count):
        session = _session(user=f"第{i}个问题是什么")
        session["id"] = f"session-{i}"
        (source / f"{i:04d}.json").write_text(
            json.dumps(session, ensure_ascii=False), encoding="utf-8"
        )
    return source


def _users_db(tmp_path):
    path = tmp_path / "users.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE users (username TEXT, uid TEXT)")
    conn.execute("INSERT INTO users VALUES (?, ?)", ("owner", UID))
    conn.commit()
    conn.close()
    return path


# ---------------------------------------------------------------------------
# 1. 归属 uid 解析（隔离红线）
# ---------------------------------------------------------------------------
def test_resolve_uid_from_explicit_arg():
    assert mod.resolve_uid(UID) == UID


def test_resolve_uid_rejects_malformed_value():
    with pytest.raises(ValueError, match="格式非法"):
        mod.resolve_uid("../etc/passwd")


def test_resolve_uid_from_username(tmp_path):
    assert mod.resolve_uid("", "owner", _users_db(tmp_path)) == UID


def test_resolve_uid_from_env(monkeypatch):
    monkeypatch.setenv("PAST_MEMORY_OWNER_UID", UID)
    assert mod.resolve_uid() == UID


def test_resolve_uid_refuses_unowned_corpus(monkeypatch):
    monkeypatch.delenv("PAST_MEMORY_OWNER_UID", raising=False)
    with pytest.raises(ValueError, match="绝不建成全员可读"):
        mod.resolve_uid()


def test_resolve_uid_unknown_username(tmp_path):
    with pytest.raises(ValueError, match="不存在或尚未分配"):
        mod.resolve_uid("", "stranger", _users_db(tmp_path))


# ---------------------------------------------------------------------------
# 2. 与微调导出共用清洗规则
# ---------------------------------------------------------------------------
def test_iter_session_texts_groups_by_session(tmp_path):
    source = _source(tmp_path, count=2)
    texts = list(mod.iter_session_texts(source))
    assert len(texts) == 2
    for _sid, text in texts:
        assert "【用户提问】" in text and "【助手回答】" in text
        assert "THINK" not in text


def test_iter_session_texts_excludes_bad_status(tmp_path):
    source = tmp_path / "sessions"
    source.mkdir()
    bad = _session()
    bad["messages"][1]["status"] = "TIMEOUT"
    (source / "bad.json").write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    assert list(mod.iter_session_texts(source)) == []


def test_iter_session_texts_honours_limit(tmp_path):
    assert len(list(mod.iter_session_texts(_source(tmp_path, 5), limit=2))) == 2


# ---------------------------------------------------------------------------
# 3. 建库：dry-run 与写入路径
# ---------------------------------------------------------------------------
def test_build_index_dry_run_only_counts(tmp_path, monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_EMBED_BACKEND", "hash")
    monkeypatch.syspath_prepend(str(BACKEND))
    from services import past_memory

    def forbid(*_a, **_k):
        raise AssertionError("dry-run 不应该写向量库")

    monkeypatch.setattr(past_memory, "index_session", forbid)
    stats = mod.build_index(_source(tmp_path, 3), uid=UID, dry_run=True)
    assert stats["sessions"] == 3
    assert stats["records"] == 3
    assert stats["chars"] > 0
    assert stats["chunks"] == 0 and stats["errors"] == 0
    assert stats["uid"] == UID


def test_build_index_passes_uid_as_owner(tmp_path, monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_EMBED_BACKEND", "hash")
    monkeypatch.syspath_prepend(str(BACKEND))
    from services import past_memory

    seen = {}

    def fake_index_session(uid, session_id, text, **kwargs):
        seen["uid"] = uid
        seen["session_id"] = session_id
        seen["collection"] = kwargs.get("collection")
        return {"chunks": 2}

    monkeypatch.setattr(past_memory, "index_session", fake_index_session)
    stats = mod.build_index(_source(tmp_path, 1), uid=UID, persist_dir=tmp_path / "chroma",
                            chunk_size=400, chunk_overlap=20)
    assert seen["uid"] == UID
    assert seen["collection"] == "past_memory"
    assert stats["chunks"] == 2
    assert stats["sessions"] == 1


def test_build_index_continues_after_single_session_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_EMBED_BACKEND", "hash")
    monkeypatch.syspath_prepend(str(BACKEND))
    from services import past_memory

    calls = []

    def flaky(_uid, session_id, _text, **_kwargs):
        calls.append(session_id)
        if len(calls) == 1:
            raise RuntimeError("chroma write failed")
        return {"chunks": 1}

    monkeypatch.setattr(past_memory, "index_session", flaky)
    stats = mod.build_index(_source(tmp_path, 3), uid=UID)
    assert stats["sessions"] == 3
    assert stats["errors"] == 1
    assert stats["chunks"] == 2


def test_backend_path_is_restored(tmp_path):
    before = list(sys.path)
    with mod._backend_path():
        assert str(BACKEND) in sys.path
    assert list(sys.path) == before


def test_backend_path_does_not_shadow_root_schemas():
    import importlib

    with mod._backend_path():
        pass
    schema_mod = importlib.import_module("schemas")
    assert hasattr(schema_mod, "__path__"), "根 schemas 包被 ai-backend/schemas.py 遮蔽了"
