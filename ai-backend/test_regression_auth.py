"""回归测试（认证域）——密码 / 滑动拼图 / Token / 登录限流 / 管理员验证码 / 鉴权。

覆盖需求：
- 登录：滑动验证令牌正确/错误/缺失、登录限流、错误密码、
  管理员 16 位验证码（正确/错误/未配置）。
- 鉴权：/v1/auth/me 的 401 分支（无 token / 格式错误 / 无效 / 用户不存在）。
- 底层：PBKDF2 密码哈希、JWT 自实现签名（篡改 / 过期 / 换密钥）、
  验证码收敛（后端不再保留 Cloudflare Turnstile 残留）。

约束：全程单测/进程内，不访问外部网络；不写真实 data/users.json（打桩或临时目录）。
运行：cd ai-backend; python -m unittest test_regression_auth -v
"""
import hashlib
import hmac as hmac_mod
import json
import os
import time
import unittest
from unittest.mock import patch

# settings.py 在 import 期要求主密钥；测试机缺 .env 时给占位值（load_dotenv 不覆盖已存在变量）。
os.environ.setdefault("ARCHIVE_MASTER_KEY", "0" * 64)
os.environ.setdefault("STORAGE_MASTER_KEY", "1" * 64)

from fastapi.testclient import TestClient  # noqa: E402

import auth  # noqa: E402
from api_gateway import app  # noqa: E402
from routers import auth as auth_router  # noqa: E402

ADMIN_CODE = "1234567890123456"


def _user_record(username="reguser", role="user", password="TestPass123"):
    return {
        "password": auth.hash_password(password),
        "email": f"{username}@example.com",
        "created_at": "2026-01-01 00:00:00",
        "role": role,
    }


def _forge_token(payload, secret=None):
    """按 JWT_SECRET 自签一个 token，用于构造过期/篡改用例。"""
    header = {"alg": "HS256", "typ": "JWT"}
    h = auth._b64encode(json.dumps(header, separators=(",", ":")).encode())
    p = auth._b64encode(json.dumps(payload, separators=(",", ":")).encode())
    signing_input = f"{h}.{p}"
    key = (secret or auth.JWT_SECRET).encode()
    sig = auth._b64encode(
        hmac_mod.new(key, signing_input.encode(), hashlib.sha256).digest()
    )
    return f"{signing_input}.{sig}"


class PasswordHashTests(unittest.TestCase):
    def test_hash_verify_roundtrip(self):
        stored = auth.hash_password("Abcdef12345")
        self.assertTrue(auth.verify_password("Abcdef12345", stored))

    def test_wrong_password_rejected(self):
        stored = auth.hash_password("Abcdef12345")
        self.assertFalse(auth.verify_password("Abcdef12346", stored))

    def test_hash_is_salted(self):
        first = auth.hash_password("Abcdef12345")
        second = auth.hash_password("Abcdef12345")
        self.assertNotEqual(first, second)
        self.assertEqual(len(first.split("$")), 2)

    def test_malformed_stored_hash_returns_false(self):
        self.assertFalse(auth.verify_password("Abcdef12345", "not-a-valid-hash"))


class TokenTests(unittest.TestCase):
    def test_create_and_verify(self):
        token = auth.create_token("alice")
        payload = auth.verify_token(token)
        self.assertIsNotNone(payload)
        self.assertEqual(payload["username"], "alice")

    def test_expired_token_rejected(self):
        expired = _forge_token(
            {"username": "alice", "exp": int(time.time()) - 10, "iat": int(time.time()) - 100}
        )
        self.assertIsNone(auth.verify_token(expired))

    def test_tampered_payload_rejected(self):
        token = auth.create_token("alice")
        header_b64, payload_b64, sig_b64 = token.split(".")
        payload = json.loads(auth._b64decode(payload_b64))
        payload["username"] = "admin"
        forged_payload = auth._b64encode(
            json.dumps(payload, separators=(",", ":")).encode()
        )
        self.assertIsNone(
            auth.verify_token(f"{header_b64}.{forged_payload}.{sig_b64}")
        )

    def test_token_signed_with_other_secret_rejected(self):
        token = _forge_token(
            {"username": "alice", "exp": int(time.time()) + 3600},
            secret="another-secret",
        )
        self.assertIsNone(auth.verify_token(token))

    def test_malformed_token_rejected(self):
        for bad in ("", "abc", "a.b", "a.b.c", "Bearer x.y.z"):
            with self.subTest(bad=bad):
                self.assertIsNone(auth.verify_token(bad))


class CaptchaConvergenceTests(unittest.TestCase):
    """验证码收敛回归：后端统一使用 slide_captcha，不再保留 Turnstile。"""

    def test_auth_module_has_no_turnstile_residue(self):
        self.assertFalse(hasattr(auth, "verify_turnstile"))
        self.assertFalse(hasattr(auth, "TURNSTILE_SITE_KEY"))
        self.assertFalse(hasattr(auth, "TURNSTILE_SECRET_KEY"))

    def test_auth_router_only_uses_slide_verification(self):
        self.assertTrue(hasattr(auth_router, "verify_slide_token"))
        self.assertFalse(hasattr(auth_router, "verify_turnstile"))
        self.assertFalse(hasattr(auth_router, "TURNSTILE_SITE_KEY"))

    def test_slide_token_verification_fails_closed(self):
        from slide_captcha import verify_slide_token

        self.assertFalse(verify_slide_token(""))
        self.assertFalse(verify_slide_token("not-a-valid-token"))


class RegisterValidationTests(unittest.TestCase):
    def setUp(self):
        self.users = {}
        patches = [
            patch.object(auth, "_load_users", lambda: dict(self.users)),
            patch.object(auth, "_save_users", lambda users: self.users.update(users)),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def test_register_rejects_short_password(self):
        result = auth.register_user("newuser", "Ab12")
        self.assertFalse(result["ok"])
        self.assertIn("10 位", result["message"])

    def test_register_requires_letter_and_digit(self):
        self.assertFalse(auth.register_user("newuser", "abcdefghij")["ok"])
        self.assertFalse(auth.register_user("newuser", "1234567890")["ok"])

    def test_register_rejects_invalid_username(self):
        self.assertFalse(auth.register_user("ab", "Abcdef12345")["ok"])
        self.assertFalse(auth.register_user("bad/name", "Abcdef12345")["ok"])

    def test_register_ok_sets_user_role(self):
        result = auth.register_user("newuser", "Abcdef12345", "n@example.com")
        self.assertTrue(result["ok"])
        self.assertEqual(self.users["newuser"]["role"], "user")
        self.assertTrue(self.users["newuser"]["password"].count("$") == 1)

    def test_duplicate_username_rejected(self):
        self.users["dup"] = _user_record("dup")
        result = auth.register_user("dup", "Abcdef12345")
        self.assertFalse(result["ok"])
        self.assertIn("已被注册", result["message"])

    def test_admin_password_policy_stricter(self):
        # 11 位（<12）不允许；13 位含字母+数字允许
        self.assertFalse(auth.create_admin_user("root", "Admin123456")["ok"])
        self.assertTrue(auth.create_admin_user("root", "AdminPass1234")["ok"])
        self.assertEqual(self.users["root"]["role"], "admin")
        self.assertFalse(auth.create_admin_user("root2", "Abcdef12345")["ok"])


class LoginFlowTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.slide_patch = patch.object(auth_router, "verify_slide_token", return_value=True)
        self.slide_patch.start()
        self.addCleanup(self.slide_patch.stop)
        auth_router._login_attempts.clear()
        self.addCleanup(app.dependency_overrides.clear)
        self.addCleanup(auth_router._login_attempts.clear)

    def _post_login(self, **payload):
        payload.setdefault("slide_token", "test-token")
        return self.client.post("/v1/auth/login", json=payload)

    def test_turnstile_config_endpoint_removed(self):
        response = self.client.get("/v1/auth/turnstile-config")
        self.assertEqual(response.status_code, 404)

    def test_turnstile_widget_endpoint_removed(self):
        response = self.client.get("/v1/auth/turnstile-widget")
        self.assertEqual(response.status_code, 404)

    def test_graphical_captcha_endpoint_removed(self):
        response = self.client.get("/v1/auth/captcha")
        self.assertEqual(response.status_code, 404)

    def test_openapi_has_no_turnstile_routes(self):
        paths = app.openapi()["paths"]
        self.assertEqual([p for p in paths if "turnstile" in p], [])

    def test_valid_slide_token_allows_login(self):
        with patch.object(auth_router, "verify_slide_token", return_value=True), patch.object(
            auth_router,
            "login_user",
            return_value={"ok": True, "message": "success", "token": "tok", "username": "u"},
        ):
            response = self._post_login(username="u", password="p")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.assertEqual(response.json()["token"], "tok")

    def test_bad_slide_token_prevents_login(self):
        with patch.object(auth_router, "verify_slide_token", return_value=False), patch.object(
            auth_router, "login_user"
        ) as login_mock:
            response = self._post_login(username="u", password="p")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["ok"])
        self.assertIn("\u4eba\u673a\u9a8c\u8bc1", response.json()["message"])
        login_mock.assert_not_called()

    def test_login_without_slide_token_is_rejected(self):
        response = self.client.post("/v1/auth/login", json={"username": "u", "password": "p"})
        self.assertEqual(response.status_code, 422)

    def test_rate_limit_blocks_after_ten_tries(self):
        with patch.object(
            auth_router,
            "login_user",
            return_value={"ok": True, "message": "success", "token": "tok2", "username": "u"},
        ):
            statuses = [self._post_login(username="u", password="p").status_code for _ in range(10)]
            blocked = self._post_login(username="u", password="p")
        self.assertEqual(set(statuses), {200})
        self.assertEqual(blocked.status_code, 429)
        self.assertIn("\u9891\u7e41", blocked.json()["detail"])
        self.assertEqual(blocked.headers.get("Retry-After"), "60")

    def test_admin_login_requires_admin_code(self):
        users = {"admin": _user_record("admin", "admin", "x")}
        with patch.object(auth, "_load_users", return_value=users), patch.object(
            auth, "ADMIN_VERIFICATION_CODE", ADMIN_CODE
        ):
            missing = self._post_login(username="admin", password="x")
            wrong = self._post_login(username="admin", password="x", admin_code="0000000000000000")
            ok = self._post_login(username="admin", password="x", admin_code=ADMIN_CODE)
        self.assertEqual(missing.status_code, 200)
        self.assertFalse(missing.json()["ok"])
        self.assertIn("\u7ba1\u7406\u5458\u9a8c\u8bc1\u7801\u9519\u8bef", missing.json()["message"])
        self.assertFalse(wrong.json()["ok"])
        self.assertTrue(ok.json()["ok"])
        self.assertTrue(ok.json()["token"])

    def test_admin_login_blocked_when_code_not_configured(self):
        users = {"admin": _user_record("admin", "admin", "x")}
        with patch.object(auth, "_load_users", return_value=users), patch.object(
            auth, "ADMIN_VERIFICATION_CODE", ""
        ):
            response = self._post_login(username="admin", password="x")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["ok"])
        self.assertIn("\u672a\u914d\u7f6e", response.json()["message"])

    def test_admin_console_login_allows_admin_without_captcha(self):
        success = {"ok": True, "message": "登录成功", "token": "admin-token", "username": "admin"}
        with patch.object(auth_router, "login_user", return_value=success), patch.object(
            auth_router, "is_admin", return_value=True
        ), patch.object(auth_router, "verify_slide_token") as verify_mock:
            response = self.client.post(
                "/v1/admin/auth/login",
                json={"username": "admin", "password": "password", "admin_code": ADMIN_CODE},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["token"], "admin-token")
        verify_mock.assert_not_called()

    def test_admin_console_login_rejects_non_admin(self):
        success = {"ok": True, "message": "登录成功", "token": "user-token", "username": "alice"}
        with patch.object(auth_router, "login_user", return_value=success), patch.object(
            auth_router, "is_admin", return_value=False
        ):
            response = self.client.post(
                "/v1/admin/auth/login",
                json={"username": "alice", "password": "password"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["ok"])
        self.assertNotIn("token", response.json())

    def test_admin_console_login_keeps_ip_rate_limit(self):
        payload = {"username": "admin", "password": "password", "admin_code": ADMIN_CODE}
        with patch.object(
            auth_router,
            "login_user",
            return_value={"ok": True, "message": "success", "token": "tok", "username": "admin"},
        ), patch.object(auth_router, "is_admin", return_value=True):
            statuses = [
                self.client.post("/v1/admin/auth/login", json=payload).status_code
                for _ in range(10)
            ]
            blocked = self.client.post("/v1/admin/auth/login", json=payload)
        self.assertEqual(set(statuses), {200})
        self.assertEqual(blocked.status_code, 429)

    def test_wrong_password_returns_generic_message(self):
        users = {"alice": _user_record("alice")}
        with patch.object(auth, "_load_users", return_value=users):
            response = self._post_login(username="alice", password="wrong")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["ok"])
        self.assertEqual(response.json()["message"], "\u7528\u6237\u540d\u6216\u5bc6\u7801\u9519\u8bef")

    def test_login_missing_username_422(self):
        response = self.client.post("/v1/auth/login", json={"password": "x", "slide_token": "test-token"})
        self.assertEqual(response.status_code, 422)

    def test_registration_requires_slide_token(self):
        # RegisterRequest 只接受 slide_token（默认 ""），缺少人机验证字段不再被
        # Pydantic 拦截为 422，而是进入业务层返回 200，由 verify_slide_token
        # 对空 token fail-closed 给出 ok=False。
        # 本类 setUp 会把 verify_slide_token 打桩为 True，故此处显式覆盖为 False，
        # 并隔离 register_user，避免依赖/写入真实 data/users.json。
        with patch.object(auth_router, "verify_slide_token", return_value=False), patch.object(
            auth_router, "register_user"
        ) as register_mock:
            response = self.client.post(
                "/v1/auth/register",
                json={"username": "newuser", "password": "Abcdef12345"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["ok"])
        self.assertIn("\u4eba\u673a\u9a8c\u8bc1", response.json()["message"])
        register_mock.assert_not_called()

    def test_registration_bad_slide_token_fails(self):
        with patch.object(auth_router, "verify_slide_token", return_value=False):
            response = self.client.post(
                "/v1/auth/register",
                json={
                    "username": "newuser",
                    "password": "Abcdef12345",
                    "slide_token": "bad-token",
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["ok"])
        self.assertIn("\u4eba\u673a\u9a8c\u8bc1", response.json()["message"])


class CurrentUserTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.addCleanup(app.dependency_overrides.clear)

    def test_me_without_token_401(self):
        response = self.client.get("/v1/auth/me")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["detail"], "未提供认证令牌")

    def test_me_bad_scheme_401(self):
        response = self.client.get(
            "/v1/auth/me", headers={"Authorization": "Token abc"}
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["detail"], "认证令牌格式错误")

    def test_me_invalid_token_401(self):
        response = self.client.get(
            "/v1/auth/me", headers={"Authorization": "Bearer not.a.token"}
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["detail"], "认证令牌无效或已过期")

    def test_me_valid_token_200(self):
        token = auth.create_token("alice")
        record = _user_record("alice")
        with patch("dependencies.get_user", return_value=record):
            response = self.client.get(
                "/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
            )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["username"], "alice")
        self.assertEqual(payload["role"], "user")
        self.assertNotIn("password", payload)

    def test_me_deleted_user_401(self):
        token = auth.create_token("ghost")
        with patch("dependencies.get_user", return_value=None):
            response = self.client.get(
                "/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
            )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["detail"], "用户不存在")


if __name__ == "__main__":
    unittest.main()
