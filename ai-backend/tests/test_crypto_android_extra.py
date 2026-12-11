"""pair_package/android/crypto.py 分支补充测试（只加测试，不改生产逻辑）。

补充点：
* 依赖缺失时的启动守卫（cryptography / requests 未安装）；
* 上传流程的 init 失败、补传重试、超过最大重试、空分片兜底；
* 下载流程的完整成功链路（真实 ECDH + AES-GCM + HMAC + gzip）；
* 设备登录的三种结局（授权成功 / 过期 / slow_down）与命令行入口全部分支。

全部离线：requests 用假实现替换，ECDH 由测试侧扮演"服务端"。
"""
import base64
import builtins
import gzip
import importlib.util
import io
import json
import runpy
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import (
    Encoding, PublicFormat, load_der_public_key,
)

CRYPTO_PATH = Path(__file__).resolve().parent.parent / "pair_package" / "android" / "crypto.py"
sys.path.insert(0, str(CRYPTO_PATH.parent))

import crypto  # noqa: E402


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


class _FakeResp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


# ---------------------------------------------------------------------------
# 启动守卫：缺少依赖时必须提示并退出
# ---------------------------------------------------------------------------
def _load_with_blocked(monkeypatch, blocked_prefix):
    real_import = builtins.__import__

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == blocked_prefix or name.startswith(blocked_prefix + "."):
            raise ImportError(f"blocked: {name}")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    spec = importlib.util.spec_from_file_location("crypto_probe_dep", CRYPTO_PATH)
    module = importlib.util.module_from_spec(spec)
    with pytest.raises(SystemExit):
        spec.loader.exec_module(module)


def test_exits_when_cryptography_missing(monkeypatch, capsys):
    _load_with_blocked(monkeypatch, "cryptography")
    assert "pip install cryptography" in capsys.readouterr().out


def test_exits_when_requests_missing(monkeypatch, capsys):
    _load_with_blocked(monkeypatch, "requests")
    assert "pip install requests" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# 电量：Termux 可用时读取真实百分比
# ---------------------------------------------------------------------------
def test_battery_level_reads_percentage(monkeypatch):
    monkeypatch.setattr(crypto.os, "popen", lambda cmd: io.StringIO('{"percentage": 55}'))
    assert crypto.get_battery_level() == 55


# ---------------------------------------------------------------------------
# 上传：init 失败 / 补传重试 / 超限 / 空分片
# ---------------------------------------------------------------------------
class _UploadServer:
    """模拟 /v1/context/save/* 的各类返回。"""

    def __init__(self, init=None, completes=None):
        self._priv = ec.generate_private_key(ec.SECP256R1())
        self._pub = self._priv.public_key().public_bytes(
            Encoding.DER, PublicFormat.SubjectPublicKeyInfo
        )
        self._init = init if init is not None else {"ok": True}
        self._completes = list(completes or [{"ok": True}])
        self.calls = []

    def post(self, url, **kw):
        self.calls.append(url)
        if "key-exchange" in url:
            return _FakeResp({"ok": True, "server_pubkey": _b64(self._pub), "session_id": "sess"})
        if "save/init" in url:
            return _FakeResp(self._init)
        if "save/chunk" in url:
            return _FakeResp({"ok": True})
        if "save/complete" in url:
            item = self._completes.pop(0) if len(self._completes) > 1 else self._completes[0]
            return _FakeResp(item)
        return _FakeResp({"ok": False, "message": "unknown"})


@pytest.fixture
def local_data(monkeypatch, tmp_path):
    monkeypatch.setattr(crypto, "LOCAL_DATA", tmp_path / "data.json")
    monkeypatch.setattr(crypto, "SERVER_URL", "http://test")
    return monkeypatch


def test_upload_returns_init_error(local_data):
    server = _UploadServer(init={"ok": False, "message": "session 过期"})
    local_data.setattr(crypto, "requests", server)
    crypto.add_conversation("user", "待同步")
    result = crypto.pack_and_upload("token")
    assert result == {"ok": False, "message": "session 过期"}


def test_upload_retries_missing_chunks(local_data):
    server = _UploadServer(completes=[
        {"ok": False, "retry": True, "missing_chunks": [0]},
        {"ok": True},
    ])
    local_data.setattr(crypto, "requests", server)
    crypto.add_conversation("user", "待同步")
    result = crypto.pack_and_upload("token")
    assert result["ok"] is True
    # init + 分片 + complete + 补传 + complete
    assert sum(1 for u in server.calls if "save/chunk" in u) == 2


def test_upload_gives_up_after_max_retries(local_data):
    server = _UploadServer(completes=[{"ok": False, "retry": True, "missing_chunks": []}])
    local_data.setattr(crypto, "requests", server)
    crypto.add_conversation("user", "待同步")
    result = crypto.pack_and_upload("token")
    assert result == {"ok": False, "message": "超过最大重试次数"}


def test_upload_returns_plain_failure(local_data):
    server = _UploadServer(completes=[{"ok": False, "message": "HMAC 不匹配"}])
    local_data.setattr(crypto, "requests", server)
    crypto.add_conversation("user", "待同步")
    result = crypto.pack_and_upload("token")
    assert result == {"ok": False, "message": "HMAC 不匹配"}


def test_upload_handles_empty_compressed_chunks(local_data):
    """gzip 返回空串时仍应产出一个空分片，而不是零分片。"""
    local_data.setattr(crypto.gzip, "compress", lambda data: b"")
    server = _UploadServer()
    local_data.setattr(crypto, "requests", server)
    crypto.add_conversation("user", "待同步")
    result = crypto.pack_and_upload("token")
    assert result["ok"] is True


# ---------------------------------------------------------------------------
# 下载：完整成功链路
# ---------------------------------------------------------------------------
class _DownloadServer:
    """扮演服务端：解析客户端公钥，用共享密钥加密一份存档回传。"""

    def __init__(self, payload):
        self._priv = ec.generate_private_key(ec.SECP256R1())
        self._pub = self._priv.public_key().public_bytes(
            Encoding.DER, PublicFormat.SubjectPublicKeyInfo
        )
        self.payload = payload
        self._client_pub = None

    def post(self, url, **kw):
        if "key-exchange" in url:
            body = kw.get("json") or {}
            self._client_pub = body["client_pubkey"]
            return _FakeResp({"ok": True, "server_pubkey": _b64(self._pub), "session_id": "sess"})
        if "context/load" in url:
            client_pub = load_der_public_key(base64.b64decode(self._client_pub))
            shared = self._priv.exchange(ec.ECDH(), client_pub)
            enc_key = HKDF(
                algorithm=hashes.SHA256(), length=32,
                salt=b"aigw-encryption-v1", info=b"archive-encryption-key",
            ).derive(shared)
            mac_key = HKDF(
                algorithm=hashes.SHA256(), length=32,
                salt=b"aigw-mac-v1", info=b"archive-mac-key",
            ).derive(shared)
            plain = json.dumps(self.payload, ensure_ascii=False).encode("utf-8")
            compressed = gzip.compress(plain)
            nonce = crypto.os.urandom(crypto.NONCE_SIZE)
            blob = nonce + AESGCM(enc_key).encrypt(nonce, compressed, None)
            chunk_hmacs = [crypto.hmac_sha256(mac_key, blob)]
            return _FakeResp({
                "ok": True,
                "header": _b64(crypto.build_header(1, mac_key)),
                "chunks": [_b64(blob)],
                "tail": _b64(crypto.build_tail(chunk_hmacs, mac_key)),
            })
        return _FakeResp({"ok": False})


def test_download_success_roundtrip(local_data):
    payload = {"conversations": [{"role": "user", "content": "hi"}], "memories": []}
    local_data.setattr(crypto, "requests", _DownloadServer(payload))
    result = crypto.download_and_decrypt("token")
    assert result["ok"] is True
    assert result["data"] == payload


# ---------------------------------------------------------------------------
# 设备登录：成功 / 过期 / slow_down / 超时
# ---------------------------------------------------------------------------
class _LoginServer:
    def __init__(self, statuses, start=None):
        self._statuses = list(statuses)
        self._start = start if start is not None else {
            "ok": True,
            "verification_uri": "https://sso.test/device",
            "user_code": "ABCD-1234",
            "device_code": "dev-code",
            "interval": 0,
            "expires_in": 5,
        }

    def post(self, url, **kw):
        if "device/start" in url:
            return _FakeResp(self._start)
        if "device/token" in url:
            item = self._statuses.pop(0) if len(self._statuses) > 1 else self._statuses[0]
            return _FakeResp(item)
        return _FakeResp({"ok": False})


@pytest.fixture
def fast_sleep(monkeypatch):
    monkeypatch.setattr(crypto.time, "sleep", lambda seconds: None)


def test_login_success(local_data, fast_sleep):
    server = _LoginServer([
        {"status": "authorization_pending"},
        {"status": "approved", "token": "tok-1", "username": "alice"},
    ])
    local_data.setattr(crypto, "requests", server)
    token, username = crypto.login()
    assert (token, username) == ("tok-1", "alice")


def test_login_slow_down_then_approved(local_data, fast_sleep):
    server = _LoginServer([
        {"status": "slow_down", "interval": 1},
        {"status": "approved", "token": "tok-2", "username": "bob"},
    ])
    local_data.setattr(crypto, "requests", server)
    assert crypto.login() == ("tok-2", "bob")


def test_login_expired_token(local_data, fast_sleep):
    local_data.setattr(crypto, "requests", _LoginServer([{"status": "expired_token"}]))
    with pytest.raises(RuntimeError, match="已过期"):
        crypto.login()


def test_login_start_rejected(local_data, fast_sleep):
    server = _LoginServer([{"status": "approved"}], start={"ok": False, "detail": "设备未授权"})
    local_data.setattr(crypto, "requests", server)
    with pytest.raises(RuntimeError, match="设备未授权"):
        crypto.login()


def test_login_times_out_without_approval(local_data, fast_sleep):
    # expires_in=0 → 循环一次都不进，直接判定过期
    server = _LoginServer(
        [{"status": "authorization_pending"}],
        start={"ok": True, "verification_uri": "https://sso.test/d", "user_code": "X",
               "device_code": "d", "interval": 0, "expires_in": 0},
    )
    local_data.setattr(crypto, "requests", server)
    with pytest.raises(RuntimeError, match="已过期"):
        crypto.login()


# ---------------------------------------------------------------------------
# 命令行入口 main()
# ---------------------------------------------------------------------------
def test_main_requires_server_url(monkeypatch):
    monkeypatch.setattr(crypto, "SERVER_URL", "")
    with pytest.raises(SystemExit) as exc:
        crypto.main()
    assert "服务器地址未配置" in str(exc.value)


def test_main_prints_usage_without_command(local_data, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["crypto.py"])
    with pytest.raises(SystemExit) as exc:
        crypto.main()
    assert exc.value.code == 0
    assert "用法" in capsys.readouterr().out


def test_main_login_branch(local_data, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["crypto.py", "login"])
    monkeypatch.setattr(crypto, "login", lambda: ("tok", "alice"))
    crypto.main()
    assert "Token: tok" in capsys.readouterr().out


def test_main_sync_branch(local_data, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["crypto.py", "sync", "tok"])
    monkeypatch.setattr(crypto, "pack_and_upload", lambda token: {"ok": True})
    crypto.main()  # 不抛异常即通过


def test_main_sync_without_token(local_data, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["crypto.py", "sync"])
    with pytest.raises(SystemExit):
        crypto.main()


def test_main_load_branch_ok(local_data, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["crypto.py", "load", "tok"])
    monkeypatch.setattr(crypto, "download_and_decrypt", lambda token: {"ok": True, "data": {"a": 1}})
    crypto.main()
    assert '"a": 1' in capsys.readouterr().out


def test_main_load_branch_failure(local_data, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["crypto.py", "load", "tok"])
    monkeypatch.setattr(
        crypto, "download_and_decrypt", lambda token: {"ok": False, "message": "无存档"}
    )
    crypto.main()
    assert "失败: 无存档" in capsys.readouterr().out


def test_main_load_without_token(local_data, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["crypto.py", "load"])
    with pytest.raises(SystemExit):
        crypto.main()


def test_main_add_branch(local_data, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["crypto.py", "add", "user", "你好"])
    crypto.main()
    assert "对话已添加" in capsys.readouterr().out
    assert crypto.get_pending_items()["conversations"][0]["content"] == "你好"


def test_main_add_without_text(local_data, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["crypto.py", "add", "user"])
    with pytest.raises(SystemExit):
        crypto.main()


def test_main_status_branch(local_data, monkeypatch, capsys):
    crypto.add_conversation("user", "一条待同步")
    monkeypatch.setattr(sys, "argv", ["crypto.py", "status"])
    crypto.main()
    out = capsys.readouterr().out
    assert "待同步对话: 1" in out
    assert "待同步记忆: 0" in out


# ---------------------------------------------------------------------------
# 以脚本方式执行（覆盖 __main__ 守卫）
# ---------------------------------------------------------------------------
def test_module_runs_as_script_and_exits_without_server(monkeypatch):
    monkeypatch.delenv("AI_SERVER_URL", raising=False)
    with pytest.raises(SystemExit):
        runpy.run_path(str(CRYPTO_PATH), run_name="__main__")
