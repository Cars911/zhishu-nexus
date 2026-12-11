"""archive_handler 上下文链路 + crypto_core 异常分支的补充测试。

补齐：
* complete_context_save 的会话缺失 / 越权 / 分片缺失 / 哈希不符 / 成功入库；
* load_context 的「无存档」与完整「解密→重打包」链路（含空分片兜底）；
* init_session 的第二层路径包含校验（archive_id 绕过白名单时仍被拦）；
* crypto_core 的密文过短、头部长度/版本不符、空分片、分片数不匹配、解密失败、gzip 损坏；
* routers/context 与 routers/archive 的 401/400 映射。

只加测试，不改生产逻辑。
"""
import base64
import gzip
import hashlib
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import archive_handler as ah
import crypto_core
import database
from dependencies import get_current_user
from routers import archive as archive_router
from routers import context as context_router

KEY = b"k" * 32
STORAGE = b"s" * 32
AID = "ARCHIVE_CTX_01"


@pytest.fixture(autouse=True)
def clean_sessions():
    ah._sessions.clear()
    context_router._ecdh_sessions.clear()
    yield
    ah._sessions.clear()
    context_router._ecdh_sessions.clear()


def make_session(tmp_path, aid=AID, total=1, received=(0,), user="u1", file_hash="0" * 64):
    ah._sessions[aid] = {
        "total_chunks": total,
        "chunk_hmacs": ["00" * 32 for _ in range(total)],
        "file_hash": file_hash,
        "header": b"",
        "tail": b"",
        "received": set(received),
        "retry_count": 0,
        "dir": tmp_path / aid,
        "user_id": user,
        "device_id": "d1",
        "created_at": int(time.time()),
    }
    (tmp_path / aid).mkdir(parents=True, exist_ok=True)
    return ah._sessions[aid]


# ---------------------------------------------------------------------------
# init_session：路径包含校验（第二层防御）
# ---------------------------------------------------------------------------
def test_init_session_blocks_path_escape(tmp_path, monkeypatch):
    monkeypatch.setattr(ah, "ARCHIVE_TMP", tmp_path / "archives")
    (tmp_path / "archives").mkdir()
    # 白名单被绕过时，仍有 resolve() 包含校验兜底
    monkeypatch.setattr(ah, "_validate_archive_id", lambda aid: None)
    monkeypatch.setattr(ah.database, "create_archive", lambda *a, **k: True, raising=False)
    with pytest.raises(ah.ArchiveError, match="不合法"):
        ah.init_session("../escape", 1, ["x"], "hash", "", "", "u1", "d1")


# ---------------------------------------------------------------------------
# complete_context_save
# ---------------------------------------------------------------------------
def test_complete_context_save_missing_session():
    with pytest.raises(ah.ArchiveError, match="会话不存在"):
        ah.complete_context_save(AID, KEY, STORAGE, "u1")


def test_complete_context_save_wrong_owner(tmp_path):
    make_session(tmp_path)
    with pytest.raises(ah.ArchiveError, match="无权"):
        ah.complete_context_save(AID, KEY, STORAGE, "other")


def test_complete_context_save_missing_chunks(tmp_path):
    make_session(tmp_path, total=3, received=[0])
    r = ah.complete_context_save(AID, KEY, STORAGE, "u1")
    assert r["ok"] is False and r["retry"] is True
    assert r["missing_chunks"] == [1, 2]


def test_complete_context_save_hash_mismatch(tmp_path, monkeypatch):
    make_session(tmp_path, file_hash="f" * 64)
    monkeypatch.setattr(ah, "_merge_and_verify", lambda s, k: b"plaintext")
    with pytest.raises(ah.ArchiveError, match="哈希不匹配"):
        ah.complete_context_save(AID, KEY, STORAGE, "u1")


def test_complete_context_save_success(tmp_path, monkeypatch):
    plaintext = b'{"conversations":[]}'
    digest = hashlib.sha256(plaintext).hexdigest()
    make_session(tmp_path, file_hash=digest)
    monkeypatch.setattr(ah, "_merge_and_verify", lambda s, k: plaintext)
    saved = {}

    monkeypatch.setattr(
        database, "save_encrypted_context",
        lambda **kw: saved.update(kw) or 42,
        raising=False,
    )
    r = ah.complete_context_save(AID, KEY, STORAGE, "u1", context_name="work")
    assert r["ok"] is True and r["context_id"] == 42
    assert saved["context_name"] == "work" and saved["chunk_count"] == 1
    assert saved["iv"] == saved["encrypted_blob"][:12]
    # 成功后会话应被清理
    assert AID not in ah._sessions
    # 入库 blob 应能用存储密钥还原
    storage_enc_key, _ = crypto_core.derive_keys(STORAGE)
    assert crypto_core.decrypt_chunk(storage_enc_key, saved["encrypted_blob"]) == plaintext


# ---------------------------------------------------------------------------
# load_context
# ---------------------------------------------------------------------------
def test_load_context_missing(monkeypatch):
    monkeypatch.setattr(database, "get_encrypted_context", lambda u, n: None, raising=False)
    with pytest.raises(ah.ArchiveError, match="未找到上下文存档"):
        ah.load_context("u1", KEY, STORAGE)


def _encrypted_for_storage(plaintext: bytes) -> bytes:
    storage_enc_key, _ = crypto_core.derive_keys(STORAGE)
    return crypto_core.encrypt_chunk(storage_enc_key, plaintext)


def test_load_context_success(monkeypatch):
    plaintext = b'{"conversations":[{"role":"user","content":"hi"}]}'
    monkeypatch.setattr(
        database, "get_encrypted_context",
        lambda u, n: {"encrypted_blob": _encrypted_for_storage(plaintext), "file_hash": "0" * 64},
        raising=False,
    )
    r = ah.load_context("u1", KEY, STORAGE, context_name="default")
    assert r["ok"] is True and r["total_chunks"] == 1
    # 下发的分片应能用 master_key 还原成原明文
    blob = base64.b64decode(r["chunks"][0])
    enc_key, _ = crypto_core.derive_keys(KEY)
    assert gzip.decompress(crypto_core.decrypt_chunk(enc_key, blob)) == plaintext


def test_load_context_handles_empty_compressed(monkeypatch):
    monkeypatch.setattr(
        database, "get_encrypted_context",
        lambda u, n: {"encrypted_blob": _encrypted_for_storage(b"{}"), "file_hash": "0" * 64},
        raising=False,
    )
    monkeypatch.setattr(gzip, "compress", lambda data: b"")
    r = ah.load_context("u1", KEY, STORAGE)
    assert r["ok"] is True and r["total_chunks"] == 1


def test_load_context_storage_decrypt_failure(monkeypatch):
    monkeypatch.setattr(
        database, "get_encrypted_context",
        lambda u, n: {"encrypted_blob": b"not-a-valid-blob"},
        raising=False,
    )
    with pytest.raises(Exception):
        ah.load_context("u1", KEY, STORAGE)


# ---------------------------------------------------------------------------
# crypto_core 异常分支
# ---------------------------------------------------------------------------
def test_decrypt_chunk_rejects_short_blob():
    enc_key, _ = crypto_core.derive_keys(KEY)
    with pytest.raises(ValueError, match="密文过短"):
        crypto_core.decrypt_chunk(enc_key, b"short")


def test_verify_header_rejects_wrong_length():
    _, mac_key = crypto_core.derive_keys(KEY)
    assert crypto_core.verify_header(b"too-short", mac_key) == (False, 0, 0)


def test_verify_header_rejects_wrong_version():
    _, mac_key = crypto_core.derive_keys(KEY)
    header = bytearray(crypto_core.build_header(1, mac_key))
    header[4] = crypto_core.VERSION + 1
    assert crypto_core.verify_header(bytes(header), mac_key) == (False, 0, 0)


def test_pack_archive_handles_empty_compressed(monkeypatch):
    monkeypatch.setattr(gzip, "compress", lambda data: b"")
    packed = crypto_core.pack_archive(b"{}", KEY)
    assert packed["total_chunks"] == 1
    assert len(packed["chunks"]) == 1


def test_unpack_archive_rejects_chunk_count_mismatch():
    packed = crypto_core.pack_archive(b"hello", KEY)
    with pytest.raises(ValueError, match="分片数量不匹配"):
        crypto_core.unpack_archive(packed["header"], [], packed["tail"], KEY)


def test_unpack_archive_reports_decrypt_failure():
    enc_key, mac_key = crypto_core.derive_keys(KEY)
    tampered = crypto_core.encrypt_chunk(enc_key, b"payload")
    tampered = tampered[:-1] + bytes([tampered[-1] ^ 0xFF])   # 破坏认证标签
    chunk_hmac = crypto_core.hmac_sha256(mac_key, tampered)
    header = crypto_core.build_header(1, mac_key)
    tail = crypto_core.build_tail([chunk_hmac], mac_key)
    with pytest.raises(ValueError, match="解密失败"):
        crypto_core.unpack_archive(header, [tampered], tail, KEY)


def test_unpack_archive_reports_gzip_corruption():
    enc_key, mac_key = crypto_core.derive_keys(KEY)
    blob = crypto_core.encrypt_chunk(enc_key, b"not gzip at all")
    chunk_hmac = crypto_core.hmac_sha256(mac_key, blob)
    header = crypto_core.build_header(1, mac_key)
    tail = crypto_core.build_tail([chunk_hmac], mac_key)
    with pytest.raises(ValueError, match="gzip 解压失败"):
        crypto_core.unpack_archive(header, [blob], tail, KEY)


# ---------------------------------------------------------------------------
# routers/context：会话缺失 401 与 ArchiveError 400
# ---------------------------------------------------------------------------
@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "ctx.sqlite")
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    app = FastAPI()
    app.include_router(context_router.router)
    app.include_router(archive_router.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": "u1"}
    return TestClient(app)


def test_context_save_chunk_requires_session(client):
    r = client.post("/v1/context/save/chunk", json={
        "archive_id": AID, "session_id": "nope", "chunk_index": 0, "data": "",
    })
    assert r.status_code == 401


def test_context_save_chunk_maps_archive_error(client, monkeypatch):
    monkeypatch.setattr(context_router, "_get_ecdh_session", lambda sid, user: KEY)
    monkeypatch.setattr(
        ah, "receive_chunk",
        lambda **kw: (_ for _ in ()).throw(ah.ArchiveError("分片序号越界")),
    )
    r = client.post("/v1/context/save/chunk", json={
        "archive_id": AID, "session_id": "s1", "chunk_index": 0, "data": "",
    })
    assert r.status_code == 400 and "越界" in r.json()["detail"]


def test_context_save_complete_requires_session(client):
    r = client.post("/v1/context/save/complete", json={"archive_id": AID, "session_id": "nope"})
    assert r.status_code == 401


def test_context_save_complete_maps_archive_error(client, monkeypatch):
    monkeypatch.setattr(context_router, "_get_ecdh_session", lambda sid, user: KEY)
    monkeypatch.setattr(
        ah, "complete_context_save",
        lambda **kw: (_ for _ in ()).throw(ah.ArchiveError("会话不存在")),
    )
    r = client.post("/v1/context/save/complete", json={"archive_id": AID, "session_id": "s1"})
    assert r.status_code == 400 and "会话不存在" in r.json()["detail"]


def test_context_load_requires_session(client):
    r = client.post("/v1/context/load", json={"session_id": "nope"})
    assert r.status_code == 401


def test_context_load_maps_archive_error(client, monkeypatch):
    monkeypatch.setattr(context_router, "_get_ecdh_session", lambda sid, user: KEY)
    monkeypatch.setattr(
        ah, "load_context",
        lambda **kw: (_ for _ in ()).throw(ah.ArchiveError("未找到上下文存档")),
    )
    r = client.post("/v1/context/load", json={"session_id": "s1"})
    assert r.status_code == 400 and "未找到" in r.json()["detail"]


def test_store_ecdh_session_evicts_oldest(monkeypatch):
    monkeypatch.setattr(context_router, "_MAX_ECDH_SESSIONS", 3)
    base = int(time.time())
    context_router._ecdh_sessions.update({
        "old": {"shared_secret": b"a", "user_id": "u1", "created_at": base - 100},
        "mid": {"shared_secret": b"b", "user_id": "u1", "created_at": base - 50},
        "new": {"shared_secret": b"c", "user_id": "u1", "created_at": base - 10},
    })
    sid = context_router._store_ecdh_session(b"d", "u1")
    assert "old" not in context_router._ecdh_sessions
    assert sid in context_router._ecdh_sessions


# ---------------------------------------------------------------------------
# routers/archive：ArchiveError → 400
# ---------------------------------------------------------------------------
def test_archive_complete_maps_archive_error(client, monkeypatch):
    monkeypatch.setattr(
        ah, "complete_archive",
        lambda **kw: (_ for _ in ()).throw(ah.ArchiveError("会话不存在")),
    )
    r = client.post("/v1/archive/complete", json={"archive_id": AID})
    assert r.status_code == 400 and "会话不存在" in r.json()["detail"]
