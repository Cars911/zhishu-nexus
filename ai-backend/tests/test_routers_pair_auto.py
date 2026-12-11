"""routers/pair.py 单元测试（仅新增测试，不改动业务代码）。

覆盖：
- detect_os 的 UA 分发逻辑（wechat / iOS / iPad / Android / 桌面 Mac / unknown）
- 配对网关与安卓/iOS 引导页、各包下载端点（文件缺失→404 / 存在→200 返回内容）
- 旧版兼容下载路径（指向 android/iOS 文件）
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import routers.pair as pair


@pytest.fixture
def client_with_pair_dir(tmp_path, monkeypatch):
    # 构造完整的 pair 目录结构
    files = {
        "gateway/index.html": "<h1>gateway</h1>",
        "android/setup.html": "<h1>android setup</h1>",
        "ios/setup.html": "<h1>ios setup</h1>",
        "android/crypto.py": "print('android crypto')",
        "android/setup_android.sh": "echo setup",
        "ios/crypto_web.js": "console.log('ios crypto')",
        "ios/client.js": "console.log('ios client')",
        "ios/setup.js": "console.log('ios setup')",
    }
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    monkeypatch.setattr(pair, "PAIR_DIR", tmp_path)
    app = FastAPI()
    app.include_router(pair.router)
    return TestClient(app)


# ---------------------------------------------------------------------------
# detect_os
# ---------------------------------------------------------------------------
def test_detect_os_wechat():
    assert pair.detect_os("Mozilla/5.0 MicroMessenger/8.0") == "wechat"


def test_detect_os_iphone():
    assert pair.detect_os("Mozilla/5.0 (iPhone; CPU iPhone OS)") == "ios"


def test_detect_os_ipad():
    assert pair.detect_os("Mozilla/5.0 (iPad; CPU OS)") == "ios"


def test_detect_os_ipod():
    assert pair.detect_os("Mozilla/5.0 (iPod touch)") == "ios"


def test_detect_os_android():
    assert pair.detect_os("Mozilla/5.0 (Linux; Android 13)") == "android"


def test_detect_os_desktop_mac():
    # Macintosh 且不含 mobile -> 可能是 iPad 桌面模式
    assert pair.detect_os("Mozilla/5.0 (Macintosh; Intel Mac OS X)") == "ios_possible_ipad"


def test_detect_os_unknown_empty():
    assert pair.detect_os("") == "unknown"


def test_detect_os_unknown_bot():
    assert pair.detect_os("SomeRandomBot/1.0") == "unknown"


# ---------------------------------------------------------------------------
# 端点：文件存在 -> 200
# ---------------------------------------------------------------------------
def test_pair_setup_ok(client_with_pair_dir):
    r = client_with_pair_dir.get("/pair/setup")
    assert r.status_code == 200
    assert "gateway" in r.text


def test_android_setup_ok(client_with_pair_dir):
    r = client_with_pair_dir.get("/pair/android/setup")
    assert r.status_code == 200
    assert "android setup" in r.text


def test_ios_setup_ok(client_with_pair_dir):
    r = client_with_pair_dir.get("/pair/ios/setup")
    assert r.status_code == 200
    assert "ios setup" in r.text


def test_android_crypto_download_ok(client_with_pair_dir):
    r = client_with_pair_dir.get("/pair/android/crypto.py")
    assert r.status_code == 200
    assert "android crypto" in r.text


def test_android_setup_sh_download_ok(client_with_pair_dir):
    r = client_with_pair_dir.get("/pair/android/setup_android.sh")
    assert r.status_code == 200


def test_ios_crypto_web_download_ok(client_with_pair_dir):
    r = client_with_pair_dir.get("/pair/ios/crypto_web.js")
    assert r.status_code == 200


def test_ios_client_download_ok(client_with_pair_dir):
    r = client_with_pair_dir.get("/pair/ios/client.js")
    assert r.status_code == 200


def test_ios_setup_js_download_ok(client_with_pair_dir):
    r = client_with_pair_dir.get("/pair/ios/setup.js")
    assert r.status_code == 200


def test_legacy_crypto_py_ok(client_with_pair_dir):
    r = client_with_pair_dir.get("/pair/crypto.py")
    assert r.status_code == 200
    assert "android crypto" in r.text


def test_legacy_crypto_js_ok(client_with_pair_dir):
    r = client_with_pair_dir.get("/pair/crypto.js")
    assert r.status_code == 200
    assert "ios client" in r.text


# ---------------------------------------------------------------------------
# 端点：文件缺失 -> 404
# ---------------------------------------------------------------------------
def test_pair_setup_missing_404(tmp_path, monkeypatch):
    monkeypatch.setattr(pair, "PAIR_DIR", tmp_path)  # 空目录
    app = FastAPI()
    app.include_router(pair.router)
    c = TestClient(app)
    assert c.get("/pair/setup").status_code == 404
    assert c.get("/pair/android/setup").status_code == 404
    assert c.get("/pair/ios/setup").status_code == 404
    assert c.get("/pair/android/crypto.py").status_code == 404
