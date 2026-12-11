# ============================================================
#  tests/test_archive_handler_extra.py
#  补充覆盖 archive_handler.py 的校验、重试熔断、HMAC、状态与入库分支。
#  只 mock database / 临时目录，不修改任何生产代码。
# ============================================================
import base64
import hashlib
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

import archive_handler as ah
import crypto_core

KEY = b"k" * 32
AID = "ARCHIVE_001"


@pytest.fixture(autouse=True)
def clean_sessions(monkeypatch):
    ah._sessions.clear()
    yield
    ah._sessions.clear()


@pytest.fixture
def db(monkeypatch):
    """把所有 database 写操作替换为记录器，避免落真实库。"""
    calls = []
    monkeypatch.setattr(ah.database, "create_archive",
                        lambda *a, **k: calls.append(("create", a)) or True, raising=False)
    monkeypatch.setattr(ah.database, "update_archive_status",
                        lambda *a, **k: calls.append(("status", a)) or True, raising=False)
    monkeypatch.setattr(ah.database, "add_conversation",
                        lambda *a, **k: calls.append(("conv", k)) or True, raising=False)
    monkeypatch.setattr(ah.database, "add_memory",
                        lambda *a, **k: calls.append(("memory", k)) or True, raising=False)
    monkeypatch.setattr(ah.database, "save_user_state",
                        lambda *a, **k: calls.append(("state", k)) or True, raising=False)
    return calls


def make_session(tmp_path, aid=AID, total=2, received=None, user="u1", retry=0,
                 hmacs=None, file_hash="0" * 64):
    ah._sessions[aid] = {
        "total_chunks": total,
        "chunk_hmacs": hmacs or ["00" * 32 for _ in range(total)],
        "file_hash": file_hash,
        "header": b"",
        "tail": b"",
        "received": set(received or []),
        "retry_count": retry,
        "dir": tmp_path / aid,
        "user_id": user,
        "device_id": "d1",
        "created_at": int(time.time()),
    }
    (tmp_path / aid).mkdir(parents=True, exist_ok=True)
    return ah._sessions[aid]


# ----------------------------- archive_id 校验 -----------------------------

@pytest.mark.parametrize("bad", [None, 123, "short", "x" * 65, "a/b", "a b", "abc.txt"])
def test_validate_archive_id_rejects(bad):
    with pytest.raises(ah.ArchiveError, match="不合法"):
        ah._validate_archive_id(bad)


def test_validate_archive_id_accepts():
    assert ah._validate_archive_id(AID) is None
    assert ah._validate_archive_id("a_b-123456") is None


def test_prune_sessions_removes_expired(tmp_path, monkeypatch):
    monkeypatch.setattr(ah, "_cleanup_session", lambda aid: ah._sessions.pop(aid, None))
    make_session(tmp_path, "OLD_ARCH")
    ah._sessions["OLD_ARCH"]["created_at"] = int(time.time()) - ah._SESSION_TTL_SECONDS - 10
    make_session(tmp_path, "NEW_ARCH")
    ah._prune_sessions()
    assert "OLD_ARCH" not in ah._sessions and "NEW_ARCH" in ah._sessions


# ----------------------------- init_session -----------------------------

@pytest.mark.parametrize("total,hmacs,err", [
    (0, [], "分片数量不合法"),
    (-1, [], "分片数量不合法"),
    (10001, ["x"] * 10001, "分片数量不合法"),
    (2, ["x"], "HMAC 列表"),
])
def test_init_session_validation(tmp_path, monkeypatch, db, total, hmacs, err):
    monkeypatch.setattr(ah, "ARCHIVE_TMP", tmp_path)
    with pytest.raises(ah.ArchiveError, match=err):
        ah.init_session(AID, total, hmacs, "hash", "", "", "u1", "d1")


def test_init_session_rejects_empty_id(tmp_path, monkeypatch, db):
    monkeypatch.setattr(ah, "ARCHIVE_TMP", tmp_path)
    with pytest.raises(ah.ArchiveError, match="不合法"):
        ah.init_session("", 1, ["x"], "hash", "", "", "u1", "d1")


def test_init_session_rejects_bad_base64(tmp_path, monkeypatch, db):
    monkeypatch.setattr(ah, "ARCHIVE_TMP", tmp_path)
    with pytest.raises(ah.ArchiveError, match="base64"):
        ah.init_session(AID, 1, ["x"], "hash", "!!!notb64!!!", "", "u1", "d1")


def test_init_session_duplicate_archive(tmp_path, monkeypatch, db):
    monkeypatch.setattr(ah, "ARCHIVE_TMP", tmp_path)
    monkeypatch.setattr(ah.database, "create_archive", lambda *a, **k: False, raising=False)
    with pytest.raises(ah.ArchiveError, match="已存在"):
        ah.init_session(AID, 1, ["x"], "hash", "", "", "u1", "d1")


def test_init_session_success(tmp_path, monkeypatch, db):
    monkeypatch.setattr(ah, "ARCHIVE_TMP", tmp_path)
    r = ah.init_session(AID, 2, ["h1", "h2"], "hash", "", "", "u1", "d1")
    assert r["ok"] is True and r["total_chunks"] == 2
    assert AID in ah._sessions
    assert ah._sessions[AID]["received"] == set()
    assert any(c[0] == "create" for c in db)


# ----------------------------- receive_chunk -----------------------------

def test_receive_chunk_missing_session(tmp_path, db):
    with pytest.raises(ah.ArchiveError, match="会话不存在"):
        ah.receive_chunk(AID, 0, "", KEY)


def test_receive_chunk_wrong_owner(tmp_path, db):
    make_session(tmp_path)
    with pytest.raises(ah.ArchiveError, match="无权"):
        ah.receive_chunk(AID, 0, "", KEY, user_id="someone_else")


@pytest.mark.parametrize("idx", [-1, 2, 99])
def test_receive_chunk_index_out_of_range(tmp_path, db, idx):
    make_session(tmp_path)
    with pytest.raises(ah.ArchiveError, match="越界"):
        ah.receive_chunk(AID, idx, "", KEY)


def test_receive_chunk_duplicated(tmp_path, db):
    make_session(tmp_path, received=[0])
    r = ah.receive_chunk(AID, 0, "", KEY)
    assert r["ok"] is True and r["duplicated"] is True


def test_receive_chunk_bad_base64(tmp_path, db):
    make_session(tmp_path)
    with pytest.raises(ah.ArchiveError, match="base64 解码失败"):
        ah.receive_chunk(AID, 0, "!!!not base64!!!", KEY)


def test_receive_chunk_hmac_mismatch(tmp_path, db):
    make_session(tmp_path, hmacs=["de" * 32, "ad" * 32])
    raw = b"payload"
    with pytest.raises(ah.ArchiveError, match="HMAC 校验失败"):
        ah.receive_chunk(AID, 0, base64.b64encode(raw).decode(), KEY)


def test_receive_chunk_success(tmp_path, db):
    raw = b"payload"
    _, mac_key = crypto_core.derive_keys(KEY)
    expected = crypto_core.hmac_sha256(mac_key, raw).hex()
    sess = make_session(tmp_path, hmacs=[expected, "00" * 32])
    r = ah.receive_chunk(AID, 0, base64.b64encode(raw).decode(), KEY)
    assert r["ok"] is True and r["received"] == 1
    assert 0 in sess["received"]
    assert (sess["dir"] / "chunk_0000.bin").read_bytes() == raw


# ----------------------------- complete_archive -----------------------------

def test_complete_archive_missing_session(db):
    with pytest.raises(ah.ArchiveError, match="会话不存在"):
        ah.complete_archive(AID, KEY)


def test_complete_archive_wrong_owner(tmp_path, db):
    make_session(tmp_path)
    with pytest.raises(ah.ArchiveError, match="无权"):
        ah.complete_archive(AID, KEY, user_id="other")


def test_complete_archive_need_retry(tmp_path, db):
    make_session(tmp_path, total=3, received=[0])
    r = ah.complete_archive(AID, KEY)
    assert r["ok"] is False and r["status"] == "need_retry"
    assert r["missing"] == [1, 2] and r["retry_count"] == 1


def test_complete_archive_circuit_breaker(tmp_path, db):
    make_session(tmp_path, total=2, retry=ah.MAX_RETRY)
    r = ah.complete_archive(AID, KEY)
    assert r["ok"] is False and r["status"] == "failed"
    assert "超过最大重试次数" in r["reason"]
    assert AID not in ah._sessions
    assert any(c[0] == "status" and c[1][1] == "failed" for c in db)


def test_complete_archive_merge_failure(tmp_path, monkeypatch, db):
    make_session(tmp_path, total=1, received=[0])
    monkeypatch.setattr(ah, "_merge_and_verify",
                        lambda s, k: (_ for _ in ()).throw(ah.ArchiveError("校验炸了")))
    r = ah.complete_archive(AID, KEY)
    assert r["ok"] is False and r["status"] == "failed" and "校验炸了" in r["reason"]
    assert AID not in ah._sessions


def test_complete_archive_hash_mismatch(tmp_path, monkeypatch, db):
    make_session(tmp_path, total=1, received=[0], file_hash="f" * 64)
    monkeypatch.setattr(ah, "_merge_and_verify", lambda s, k: b"plaintext")
    r = ah.complete_archive(AID, KEY)
    assert r["ok"] is False and "哈希不匹配" in r["reason"]


def test_complete_archive_success(tmp_path, monkeypatch, db):
    plaintext = b'{"conversations":[],"memories":[]}'
    digest = hashlib.sha256(plaintext).hexdigest()
    make_session(tmp_path, total=1, received=[0], file_hash=digest)
    monkeypatch.setattr(ah, "_merge_and_verify", lambda s, k: plaintext)
    r = ah.complete_archive(AID, KEY)
    assert r["ok"] is True and r["status"] == "success" and r["file_size"] == len(plaintext)
    assert AID not in ah._sessions


# ----------------------------- _merge_and_verify -----------------------------

def test_merge_verify_missing_chunk_file(tmp_path):
    sess = make_session(tmp_path, total=2, received=[0, 1])
    (sess["dir"] / "chunk_0000.bin").write_bytes(b"x")
    with pytest.raises(ah.ArchiveError, match="分片文件缺失: 1"):
        ah._merge_and_verify(sess, KEY)


def test_merge_verify_delegates_to_crypto_core(tmp_path, monkeypatch):
    sess = make_session(tmp_path, total=2, received=[0, 1])
    (sess["dir"] / "chunk_0000.bin").write_bytes(b"a")
    (sess["dir"] / "chunk_0001.bin").write_bytes(b"b")
    seen = {}
    import crypto_core as cc

    def fake_unpack(**kwargs):
        seen.update(kwargs)
        return b"merged"

    monkeypatch.setattr(cc, "unpack_archive", fake_unpack, raising=False)
    assert ah._merge_and_verify(sess, KEY) == b"merged"
    assert seen["chunks_data"] == [b"a", b"b"] and seen["master_key"] == KEY


# ----------------------------- _store_archive_data -----------------------------

def test_store_archive_data_rejects_invalid_json(db):
    with pytest.raises(ah.ArchiveError, match="非有效 JSON"):
        ah._store_archive_data(AID, "u1", b"not json")


def test_store_archive_data_imports_all_sections(db):
    payload = {
        "conversations": [{"role": "user", "content": "你好"}],
        "memories": [{"content": "记住", "importance": 0.9}],
        "user_state": {"persona": "老师", "settings": {"theme": "dark"}},
    }
    ah._store_archive_data(AID, "u1", __import__("json").dumps(payload).encode())
    kinds = [c[0] for c in db]
    assert "conv" in kinds and "memory" in kinds and "state" in kinds


def test_store_archive_data_skips_absent_sections(db):
    ah._store_archive_data(AID, "u1", b'{"conversations":[]}')
    assert [c[0] for c in db] == []


# ----------------------------- get_status / cancel_archive -----------------------------

def test_get_status_missing(db):
    r = ah.get_status(AID)
    assert r["ok"] is False and r["exists"] is False


def test_get_status_wrong_owner(tmp_path, db):
    make_session(tmp_path, received=[0])
    r = ah.get_status(AID, user_id="other")
    assert r["ok"] is False


def test_get_status_success(tmp_path, db):
    make_session(tmp_path, total=3, received=[0, 2], retry=2)
    r = ah.get_status(AID)
    assert r["ok"] is True and r["received"] == [0, 2]
    assert r["total_chunks"] == 3 and r["retry_count"] == 2


def test_cancel_archive_missing(db):
    assert ah.cancel_archive(AID)["ok"] is True


def test_cancel_archive_wrong_owner(tmp_path, db):
    make_session(tmp_path)
    with pytest.raises(ah.ArchiveError, match="无权"):
        ah.cancel_archive(AID, user_id="other")


def test_cancel_archive_success(tmp_path, db):
    make_session(tmp_path)
    assert ah.cancel_archive(AID)["ok"] is True
    assert AID not in ah._sessions
    assert any(c[0] == "status" for c in db)
