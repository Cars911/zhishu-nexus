"""个人资料接口：昵称 / 头像 / 高危字段拦截。

重点在安全边界，不在「能跑通」：
* 昵称挡 XSS（尖括号）、控制字符、零宽字符、超长；
* 头像挡伪装文件（扩展名对、文件头不对）、超大文件、非白名单格式；
* 入库的是服务端重编码后的 WebP data URI，不是用户原始字节；
* role / uid / password 这类高危字段一律 403，交给管理员验证流程。
"""

from __future__ import annotations

import base64
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import auth
import routers.profile as profile_router
import user_store
from dependencies import get_current_user

USERNAME = "profile-tester"


def _png_bytes(size: tuple[int, int] = (64, 64), color=(30, 120, 220)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def users_file(tmp_path, monkeypatch):
    path = tmp_path / "users.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(auth, "USERS_FILE", path)
    monkeypatch.setattr(auth, "DATA_DIR", tmp_path)
    return path


@pytest.fixture()
def client(users_file):
    # 直接建一个干净用户，避免依赖线上库
    auth.register_user(USERNAME, "Passw0rd!2026")

    app = FastAPI()
    app.include_router(profile_router.router)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": USERNAME,
        "uid": user_store.load_users().get(USERNAME, {}).get("uid", ""),
        "role": "user",
    }
    return TestClient(app)


# ---------------------------------------------------------------- 读取


def test_profile_falls_back_to_username_for_legacy_user(client):
    body = client.get("/v1/user/profile").json()

    assert body["username"] == USERNAME
    assert body["nickname"] == ""
    assert body["display_name"] == USERNAME, "没设昵称的老用户要用 username 展示"
    assert body["has_avatar"] is False
    assert body["uid"].startswith("NX_")


# ---------------------------------------------------------------- 昵称


def test_nickname_can_be_updated_and_persists(client):
    resp = client.post("/v1/user/profile", json={"nickname": "奶龙"})

    assert resp.status_code == 200
    assert resp.json()["display_name"] == "奶龙"

    again = client.get("/v1/user/profile").json()
    assert again["nickname"] == "奶龙"


@pytest.mark.parametrize(
    "bad",
    [
        "<script>alert(1)</script>",
        "奶龙<img src=x onerror=alert(1)>",
        "   ",
        "a" * 25,
        "奶龙\u200b隐藏",
        "奶龙\n换行",
    ],
)
def test_nickname_rejects_dangerous_input(client, bad):
    resp = client.post("/v1/user/profile", json={"nickname": bad})
    assert resp.status_code == 400, resp.text


def test_nickname_rejects_high_risk_fields(client):
    resp = client.post("/v1/user/profile", json={"nickname": "改名", "role": "admin"})

    assert resp.status_code == 403
    assert resp.headers.get("x-nexus-admin-required") == "1"
    assert "管理员验证" in resp.json()["detail"]


# ---------------------------------------------------------------- 头像


def test_avatar_upload_is_reencoded_to_webp_data_uri(client):
    resp = client.post(
        "/v1/user/avatar",
        files={"file": ("me.png", _png_bytes((300, 180)), "image/png")},
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    avatar = body["avatar_url"]
    assert avatar.startswith("data:image/webp;base64,")
    assert len(avatar) < 400 * 1024
    # 服务端重编码过：解出来的图必须是 256×256
    decoded = base64.b64decode(avatar.split(",", 1)[1])
    with Image.open(io.BytesIO(decoded)) as image:
        assert image.size == (256, 256)
        assert image.format == "WEBP"

    assert client.get("/v1/user/profile").json()["has_avatar"] is True


def test_avatar_rejects_fake_png(client):
    resp = client.post(
        "/v1/user/avatar",
        files={"file": ("evil.png", b"#!/bin/sh\nrm -rf /\n", "image/png")},
    )
    assert resp.status_code == 400
    assert "有效的图片" in resp.json()["detail"]


def test_avatar_rejects_non_whitelisted_suffix(client):
    resp = client.post(
        "/v1/user/avatar",
        files={"file": ("me.gif", _png_bytes(), "image/gif")},
    )
    assert resp.status_code == 400


def test_avatar_rejects_oversized_upload(client):
    big = _png_bytes((1200, 1200)) + b"\x00" * (2 * 1024 * 1024)
    resp = client.post("/v1/user/avatar", files={"file": ("big.png", big, "image/png")})
    assert resp.status_code == 413


def test_avatar_can_be_deleted(client):
    client.post("/v1/user/avatar", files={"file": ("me.png", _png_bytes(), "image/png")})
    assert client.get("/v1/user/profile").json()["has_avatar"] is True

    resp = client.delete("/v1/user/avatar")

    assert resp.status_code == 200
    assert resp.json()["profile"]["has_avatar"] is False


# ---------------------------------------------------------------- 迁移


def test_profile_columns_migration_is_idempotent(tmp_path):
    from sqlalchemy import create_engine

    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}", future=True)
    with engine.begin() as conn:
        # 模拟迁移前的老库：没有 nickname / avatar_url
        conn.exec_driver_sql(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, uid VARCHAR(20), username VARCHAR(64),"
            " password_hash TEXT, email VARCHAR(255), role VARCHAR(32), created_at VARCHAR(64),"
            " extra_json TEXT)"
        )
    user_store._ensure_profile_columns(engine)
    user_store._ensure_profile_columns(engine)  # 第二次必须什么都不做

    with engine.connect() as conn:
        cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(users)")}
    assert {"nickname", "avatar_url"} <= cols
