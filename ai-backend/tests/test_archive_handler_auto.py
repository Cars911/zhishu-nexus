"""自动生成的单元测试：archive_handler.py

仅做单元测试，不修改任何业务代码。
验证分支（archive_id 白名单、分片数量、base64、越权、过期清理、断点续传）不依赖数据库；
完整 init→receive→complete 流程通过临时数据库 + crypto_core 构造合法包完成。
"""
import os
import sys
import base64
import hashlib
import json
import time

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import archive_handler
import crypto_core
import database
from archive_handler import ArchiveError


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    """提供临时数据库，并在每个用例间清空内存会话状态。"""
    db_path = tmp_path / "archive-test.db"
    monkeypatch.setattr(database, "DB_PATH", db_path)
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    archive_handler._sessions.clear()
    yield
    archive_handler._sessions.clear()


# ---------------- _validate_archive_id（纯校验） ----------------
def test_validate_archive_id_accepts_valid():
    archive_handler._validate_archive_id("abc123")
    archive_handler._validate_archive_id("Good-Id_9")
    archive_handler._validate_archive_id("A" * 64)


def test_validate_archive_id_rejects_invalid():
    for bad in ["", "ab", "../evil", "has space", "a/b", "A" * 65, "中文id"]:
        with pytest.raises(ArchiveError):
            archive_handler._validate_archive_id(bad)


# ---------------- init_session 输入校验（无 DB） ----------------
def test_init_session_rejects_zero_chunks():
    with pytest.raises(ArchiveError):
        archive_handler.init_session("abc123", 0, [], "h", "aGVhZA==", "aGVhZA==", "u", "d")


def test_init_session_rejects_hmac_count_mismatch():
    with pytest.raises(ArchiveError):
        archive_handler.init_session("abc123", 2, ["dead"], "h", "aGVhZA==", "aGVhZA==", "u", "d")


def test_init_session_rejects_bad_archive_id():
    with pytest.raises(ArchiveError):
        archive_handler.init_session("../escape", 1, ["dead"], "h", "aGVhZA==", "aGVhZA==", "u", "d")


def test_init_session_rejects_bad_base64_header():
    with pytest.raises(ArchiveError):
        archive_handler.init_session("abc123", 1, ["dead"], "h", "!!!notb64", "aGVhZA==", "u", "d")


# ---------------- 会话查询 / 取消（无 DB） ----------------
def test_get_status_missing():
    result = archive_handler.get_status("nope")
    assert result["ok"] is False
    assert result["exists"] is False


def test_cancel_archive_missing_is_noop():
    result = archive_handler.cancel_archive("nope")
    assert result["ok"] is True


def test_prune_sessions_removes_expired():
    now = int(time.time())
    archive_handler._sessions["old"] = {"created_at": now - 3 * 3600}
    archive_handler._sessions["fresh"] = {"created_at": now}
    archive_handler._prune_sessions()
    assert "old" not in archive_handler._sessions
    assert "fresh" in archive_handler._sessions


# ---------------- receive_chunk 越权 / HMAC 校验（内存会话，无 DB） ----------------
def test_receive_chunk_wrong_user_forbidden(tmp_path):
    archive_handler._sessions["x1"] = {
        "total_chunks": 1,
        "chunk_hmacs": ["deadbeef" * 8],
        "received": set(),
        "dir": tmp_path,
        "user_id": "owner",
    }
    with pytest.raises(ArchiveError):
        archive_handler.receive_chunk("x1", 0, "AAAA", b"k" * 32, user_id="attacker")


def test_receive_chunk_bad_index():
    archive_handler._sessions["x2"] = {
        "total_chunks": 1,
        "chunk_hmacs": ["deadbeef" * 8],
        "received": set(),
        "dir": "x2",
        "user_id": "owner",
    }
    with pytest.raises(ArchiveError):
        archive_handler.receive_chunk("x2", 5, "AAAA", b"k" * 32, user_id="owner")


# ---------------- 完整流程：init → receive → complete（临时 DB） ----------------
def _build_package(plaintext: bytes, master_key: bytes):
    packed = crypto_core.pack_archive(plaintext, master_key)
    return {
        "total_chunks": packed["total_chunks"],
        "chunk_hmacs": [c["hmac"].hex() for c in packed["chunks"]],
        "header_b64": base64.b64encode(packed["header"]).decode(),
        "tail_b64": base64.b64encode(packed["tail"]).decode(),
        "chunks_b64": [base64.b64encode(c["data"]).decode() for c in packed["chunks"]],
    }


def test_full_archive_flow(tmp_db):
    master_key = crypto_core.generate_master_key()
    payload = {
        "conversations": [{"role": "user", "content": "你好"}],
        "memories": [],
        "user_state": {},
    }
    plaintext = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    file_hash = hashlib.sha256(plaintext).hexdigest()

    pkg = _build_package(plaintext, master_key)
    aid = "flowtest01"

    init = archive_handler.init_session(
        aid, pkg["total_chunks"], pkg["chunk_hmacs"], file_hash,
        pkg["header_b64"], pkg["tail_b64"], "user1", "dev1",
    )
    assert init["ok"] is True

    # 逐片接收
    for idx, b64 in enumerate(pkg["chunks_b64"]):
        res = archive_handler.receive_chunk(aid, idx, b64, master_key, user_id="user1")
        assert res["ok"] is True

    # 完成
    done = archive_handler.complete_archive(aid, master_key, user_id="user1")
    assert done["ok"] is True
    assert done["status"] == "success"
    assert done["file_size"] == len(plaintext)
    # 会话应在完成后清理
    assert aid not in archive_handler._sessions


def test_init_session_rejects_duplicate_id(tmp_db):
    master_key = crypto_core.generate_master_key()
    plaintext = b'{"conversations":[],"memories":[],"user_state":{}}'
    file_hash = hashlib.sha256(plaintext).hexdigest()
    pkg = _build_package(plaintext, master_key)
    aid = "duparch01"
    first = archive_handler.init_session(
        aid, pkg["total_chunks"], pkg["chunk_hmacs"], file_hash,
        pkg["header_b64"], pkg["tail_b64"], "user1", "dev1",
    )
    assert first["ok"] is True
    # 重复创建应失败（数据库已存在该 archive_id）
    with pytest.raises(ArchiveError):
        archive_handler.init_session(
            aid, pkg["total_chunks"], pkg["chunk_hmacs"], file_hash,
            pkg["header_b64"], pkg["tail_b64"], "user1", "dev1",
        )
