# ============================================================
#  tests/test_crypto_android_auto.py — 自动生成的
#  pair_package/android/crypto.py 单元测试（安卓客户端）。
#  仅覆盖，绝不修改业务代码。
#  网络函数通过 monkeypatch crypto.requests 进行模拟。
# ============================================================
import sys
import io
import base64
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# 导入安卓客户端 crypto 模块（位于 pair_package/android 下）
sys.path.insert(
    0,
    str(Path(__file__).resolve().parent.parent / "pair_package" / "android"),
)

import crypto
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


# ----------------------------- 密钥派生 -----------------------------

def test_derive_keys_deterministic_and_length():
    mk = b"\x00" * 32
    k1_enc, k1_mac = crypto.derive_keys(mk)
    k2_enc, k2_mac = crypto.derive_keys(mk)
    assert k1_enc == k2_enc
    assert k1_mac == k2_mac
    assert len(k1_enc) == 32 and len(k1_mac) == 32
    # enc 与 mac 派生盐不同，结果应不同
    assert k1_enc != k1_mac


# ----------------------------- AES-GCM 分片 -----------------------------

def test_encrypt_decrypt_roundtrip():
    enc_key = crypto.derive_keys(b"master" * 4)[0]
    pt = b"hello android client"
    blob = crypto.encrypt_chunk(enc_key, pt)
    assert blob[: crypto.NONCE_SIZE]  # 前 12 字节是 nonce
    assert crypto.decrypt_chunk(enc_key, blob) == pt


def test_decrypt_wrong_key_fails():
    enc_key = crypto.derive_keys(b"master" * 4)[0]
    wrong = crypto.derive_keys(b"other" * 4)[0]
    blob = crypto.encrypt_chunk(enc_key, b"secret")
    import pytest
    with pytest.raises(Exception):
        crypto.decrypt_chunk(wrong, blob)


# ----------------------------- HMAC -----------------------------

def test_hmac_sha256_deterministic_32bytes():
    mac_key = b"mac" * 8
    h1 = crypto.hmac_sha256(mac_key, b"data")
    h2 = crypto.hmac_sha256(mac_key, b"data")
    assert h1 == h2
    assert len(h1) == 32


# ----------------------------- 头部 / 尾部 -----------------------------

def test_build_header_size_and_hmac():
    mac_key = b"mac" * 8
    header = crypto.build_header(7, mac_key)
    assert len(header) == crypto.HEADER_SIZE
    core = header[: crypto.HEADER_SIZE - crypto.HMAC_SIZE]
    tail_hmac = header[crypto.HEADER_SIZE - crypto.HMAC_SIZE:]
    assert crypto.hmac_sha256(mac_key, core) == tail_hmac


def test_build_tail_matches_hmac():
    mac_key = b"mac" * 8
    chmacs = [crypto.hmac_sha256(mac_key, b"c1"), crypto.hmac_sha256(mac_key, b"c2")]
    tail = crypto.build_tail(chmacs, mac_key)
    assert tail == crypto.hmac_sha256(mac_key, b"".join(chmacs))


# ----------------------------- 本地数据管理 -----------------------------

def test_load_local_data_default(monkeypatch, tmp_path):
    f = tmp_path / "data.json"
    monkeypatch.setattr(crypto, "LOCAL_DATA", f)
    data = crypto.load_local_data()
    assert data == {"conversations": [], "memories": [], "user_state": {}}


def test_add_conversation_and_pending_and_mark_synced(monkeypatch, tmp_path):
    f = tmp_path / "data.json"
    monkeypatch.setattr(crypto, "LOCAL_DATA", f)
    crypto.add_conversation("user", "你好")
    pending = crypto.get_pending_items()
    assert len(pending["conversations"]) == 1
    assert pending["conversations"][0]["synced"] is False
    crypto.mark_all_synced()
    assert crypto.get_pending_items()["conversations"] == []


def test_get_device_id_stable(monkeypatch, tmp_path):
    f = tmp_path / "devid"
    monkeypatch.setattr(crypto, "DEVICE_ID_FILE", f)
    first = crypto.get_device_id()
    assert first
    assert crypto.get_device_id() == first  # 第二次读取一致


def test_get_battery_level_default(monkeypatch):
    # 非 Termux 环境下 popen 返回空 -> 异常 -> 默认 100
    monkeypatch.setattr(crypto.os, "popen", lambda cmd: io.StringIO(""))
    assert crypto.get_battery_level() == 100


# ----------------------------- 网络函数（模拟 requests） -----------------------------

class _FakeResp:
    def __init__(self, payload):
        self._p = payload

    def json(self):
        return self._p

    def raise_for_status(self):
        return None


def _server_keypair():
    priv = ec.generate_private_key(ec.SECP256R1())
    pub = priv.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return priv, pub


class _UploadMock:
    """模拟服务端：接受密钥交换、init/chunk/complete 全部成功。"""

    def __init__(self):
        self._priv, self._pub = _server_keypair()

    def post(self, url, json=None, headers=None, timeout=None):
        if "key-exchange" in url:
            return _FakeResp({
                "ok": True,
                "server_pubkey": base64.b64encode(self._pub).decode(),
                "session_id": "sess-1",
            })
        if "save/init" in url or "save/chunk" in url:
            return _FakeResp({"ok": True})
        if "save/complete" in url:
            return _FakeResp({"ok": True})
        return _FakeResp({"ok": False, "message": "unknown"})


def test_pack_and_upload_no_pending(monkeypatch, tmp_path):
    f = tmp_path / "data.json"
    monkeypatch.setattr(crypto, "LOCAL_DATA", f)
    monkeypatch.setattr(crypto, "SERVER_URL", "http://test")
    monkeypatch.setattr(crypto, "requests", _UploadMock())
    res = crypto.pack_and_upload("token")
    assert res["ok"] is False
    assert "没有待同步" in res["message"]


def test_pack_and_upload_success(monkeypatch, tmp_path):
    f = tmp_path / "data.json"
    monkeypatch.setattr(crypto, "LOCAL_DATA", f)
    monkeypatch.setattr(crypto, "SERVER_URL", "http://test")
    monkeypatch.setattr(crypto, "requests", _UploadMock())
    crypto.add_conversation("user", "待同步内容")
    res = crypto.pack_and_upload("token")
    assert res["ok"] is True
    # 成功后应标记已同步
    assert crypto.get_pending_items()["conversations"] == []


class _DownloadMock:
    """模拟服务端：密钥交换成功；load 返回待解密数据。"""

    def __init__(self, load_payload):
        self._load_payload = load_payload

    def post(self, url, json=None, headers=None, timeout=None):
        if "key-exchange" in url:
            _, pub = _server_keypair()
            return _FakeResp({
                "ok": True,
                "server_pubkey": base64.b64encode(pub).decode(),
                "session_id": "sess-2",
            })
        if "context/load" in url:
            return _FakeResp(self._load_payload)
        return _FakeResp({"ok": False})


def test_download_server_error(monkeypatch):
    monkeypatch.setattr(crypto, "SERVER_URL", "http://test")
    monkeypatch.setattr(crypto, "requests",
                        _DownloadMock({"ok": False, "message": "无存档"}))
    res = crypto.download_and_decrypt("token")
    assert res["ok"] is False
    assert "无存档" in res["message"]


def test_download_tail_hmac_mismatch(monkeypatch):
    # 提供一个错误的 tail，应触发尾部 HMAC 校验失败
    header = base64.b64encode(b"AIGW" + b"\x01" + b"\x00" * 15)
    tail = base64.b64encode(b"wrong-tail")
    chunks = [base64.b64encode(b"raw-encrypted-chunk")]
    payload = {"ok": True, "header": header.decode(),
               "tail": tail.decode(), "chunks": chunks}
    monkeypatch.setattr(crypto, "SERVER_URL", "http://test")
    monkeypatch.setattr(crypto, "requests", _DownloadMock(payload))
    res = crypto.download_and_decrypt("token")
    assert res["ok"] is False
    assert "尾部 HMAC" in res["message"]


def test_ecdh_handshake_client(monkeypatch):
    priv, pub = _server_keypair()
    payload = {
        "ok": True,
        "server_pubkey": base64.b64encode(pub).decode(),
        "session_id": "sess-x",
    }

    class _KM:
        def post(self, url, json=None, headers=None, timeout=None):
            return _FakeResp(payload)

    monkeypatch.setattr(crypto, "SERVER_URL", "http://test")
    monkeypatch.setattr(crypto, "requests", _KM())
    shared, sid = crypto.ecdh_client_handshake("token")
    assert sid == "sess-x"
    # ECDH(P-256) 共享密钥为 32 字节
    assert isinstance(shared, bytes) and len(shared) == 32


def test_ecdh_handshake_failure(monkeypatch):
    # 服务端返回 ok:False 应抛 RuntimeError
    class _KM:
        def post(self, url, json=None, headers=None, timeout=None):
            return _FakeResp({"ok": False, "message": "bad token"})

    monkeypatch.setattr(crypto, "SERVER_URL", "http://test")
    monkeypatch.setattr(crypto, "requests", _KM())
    import pytest
    with pytest.raises(RuntimeError):
        crypto.ecdh_client_handshake("token")
