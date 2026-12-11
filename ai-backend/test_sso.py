import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import auth
import database
from api_gateway import app
from routers import sso


def _challenge(verifier):
    import base64

    return base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).rstrip(b"=").decode("ascii")


class SsoFlowTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.db_path_patch = patch.object(
            database, "DB_PATH", Path(self.temporary_directory.name) / "sso-test.db"
        )
        self.schema_patch = patch.object(database, "_SCHEMA_READY", False)
        self.db_path_patch.start()
        self.schema_patch.start()
        self.addCleanup(self.schema_patch.stop)
        self.addCleanup(self.db_path_patch.stop)
        self.addCleanup(self.temporary_directory.cleanup)
        self.login_limit_patch = patch.object(sso, "_allow_login_attempt", return_value=True)
        self.login_limit_patch.start()
        self.addCleanup(self.login_limit_patch.stop)
        self.slide_patch = patch.object(sso, "verify_slide_token", return_value=True)
        self.slide_patch.start()
        self.addCleanup(self.slide_patch.stop)
        self.user_patch = patch.object(sso, "get_user", return_value={"role": "user"})
        self.user_patch.start()
        self.addCleanup(self.user_patch.stop)
        self.client = TestClient(app)
        self.origin_patch = patch.dict(os.environ, {"SSO_ALLOWED_ORIGINS": "https://client.example"})
        self.origin_patch.start()
        self.addCleanup(self.origin_patch.stop)

    def test_pkce_code_is_bound_to_client_and_consumed_once(self):
        verifier = "v" * 64
        with patch.object(
            sso,
            "login_user",
            return_value={"ok": True, "username": "alice", "token": "legacy-token"},
        ):
            authorized = self.client.post(
                "/v1/sso/authorize",
                json={
                    "username": "alice",
                    "password": "password",
                    "slide_token": "captcha",
                    "client_id": "main-web",
                    "client_origin": "https://client.example",
                    "state": "s" * 24,
                    "code_challenge": _challenge(verifier),
                },
            )
        self.assertEqual(authorized.status_code, 200)
        code = authorized.json()["code"]
        exchange_payload = {
            "code": code,
            "client_id": "main-web",
            "client_origin": "https://client.example",
            "code_verifier": verifier,
        }
        wrong_client = self.client.post(
            "/v1/sso/token", json={**exchange_payload, "client_id": "campus-forum"}
        )
        self.assertEqual(wrong_client.status_code, 400)
        exchanged = self.client.post("/v1/sso/token", json=exchange_payload)
        self.assertEqual(exchanged.status_code, 200)
        self.assertEqual(exchanged.json()["username"], "alice")
        self.assertTrue(auth.verify_token(exchanged.json()["token"]))
        reused = self.client.post("/v1/sso/token", json=exchange_payload)
        self.assertEqual(reused.status_code, 400)

    def test_admin_console_only_authorizes_admins(self):
        with patch.object(
            sso,
            "login_user",
            return_value={"ok": True, "username": "alice", "token": "user-token"},
        ), patch.object(sso, "is_admin", return_value=False):
            response = self.client.post(
                "/v1/sso/authorize",
                json={
                    "username": "alice",
                    "password": "password",
                    "slide_token": "captcha",
                    "client_id": "admin-console",
                    "client_origin": "https://client.example",
                    "state": "s" * 24,
                    "code_challenge": _challenge("v" * 64),
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["ok"])
        self.assertNotIn("code", response.json())

    def test_browser_sso_session_skips_repeated_credentials(self):
        verifier = "x" * 64
        challenge = _challenge(verifier)
        with patch.object(
            sso,
            "login_user",
            return_value={"ok": True, "username": "alice", "token": "legacy-token"},
        ), patch.object(sso, "verify_slide_token", return_value=True) as verify_mock:
            first = self.client.post(
                "/v1/sso/authorize",
                json={
                    "username": "alice",
                    "password": "password",
                    "slide_token": "captcha",
                    "client_id": "main-web",
                    "client_origin": "https://client.example",
                    "state": "a" * 24,
                    "code_challenge": challenge,
                },
            )
            self.assertIn("HttpOnly", first.headers["set-cookie"])
            session = self.client.get("/v1/sso/session")
            second = self.client.post(
                "/v1/sso/authorize",
                json={
                    "slide_token": "second-captcha",
                    "client_id": "campus-forum",
                    "client_origin": "https://client.example",
                    "state": "b" * 24,
                    "code_challenge": _challenge("y" * 64),
                },
            )
        self.assertEqual(session.json()["username"], "alice")
        self.assertFalse(session.json()["admin_authenticated"])
        self.assertTrue(second.json()["ok"])
        self.assertEqual(verify_mock.call_count, 2)

    def test_browser_session_still_requires_captcha(self):
        with patch.object(
            sso,
            "login_user",
            return_value={"ok": True, "username": "alice", "token": "legacy-token"},
        ):
            first = self.client.post(
                "/v1/sso/authorize",
                json={
                    "username": "alice",
                    "password": "password",
                    "slide_token": "captcha",
                    "client_id": "main-web",
                    "client_origin": "https://client.example",
                    "state": "a" * 24,
                    "code_challenge": _challenge("a" * 64),
                },
            )
        self.assertTrue(first.json()["ok"])
        with patch.object(sso, "verify_slide_token", return_value=False) as verify_mock:
            response = self.client.post(
                "/v1/sso/authorize",
                json={
                    "slide_token": "invalid-captcha",
                    "client_id": "campus-forum",
                    "client_origin": "https://client.example",
                    "state": "b" * 24,
                    "code_challenge": _challenge("b" * 64),
                },
            )
            missing_token = self.client.post(
                "/v1/sso/authorize",
                json={
                    "client_id": "campus-forum",
                    "client_origin": "https://client.example",
                    "state": "c" * 24,
                    "code_challenge": _challenge("c" * 64),
                },
            )
        self.assertFalse(response.json()["ok"])
        self.assertIn("人机验证", response.json()["message"])
        self.assertFalse(missing_token.json()["ok"])
        verify_mock.assert_called_once()
        self.assertEqual(verify_mock.call_args.args[0], "invalid-captcha")

    def test_browser_session_exposes_admin_authorization_only_to_admins(self):
        with patch.object(
            sso,
            "login_user",
            return_value={"ok": True, "username": "admin", "token": "admin-token"},
        ), patch.object(sso, "get_user", return_value={"role": "admin"}), patch.object(
            sso, "is_admin", return_value=True
        ):
            authorized = self.client.post(
                "/v1/sso/authorize",
                json={
                    "username": "admin",
                    "password": "password",
                    "admin_code": "1234567890123456",
                    "slide_token": "captcha",
                    "client_id": "admin-console",
                    "client_origin": "https://client.example",
                    "state": "a" * 24,
                    "code_challenge": _challenge("a" * 64),
                },
            )
            session = self.client.get("/v1/sso/session")
        self.assertTrue(authorized.json()["ok"])
        self.assertTrue(session.json()["admin_authenticated"])

    def test_sso_logout_clears_browser_session(self):
        with patch.object(
            sso,
            "login_user",
            return_value={"ok": True, "username": "alice", "token": "legacy-token"},
        ):
            self.client.post(
                "/v1/sso/authorize",
                json={
                    "username": "alice",
                    "password": "password",
                    "slide_token": "captcha",
                    "client_id": "main-web",
                    "client_origin": "https://client.example",
                    "state": "a" * 24,
                    "code_challenge": _challenge("z" * 64),
                },
            )
        self.assertTrue(self.client.get("/v1/sso/session").json()["authenticated"])
        self.assertTrue(self.client.post("/v1/sso/logout").json()["ok"])
        self.assertFalse(self.client.get("/v1/sso/session").json()["authenticated"])

    def test_disallowed_web_origin_is_rejected(self):
        response = self.client.post(
            "/v1/sso/authorize",
            json={
                "username": "alice",
                "password": "password",
                "slide_token": "captcha",
                "client_id": "main-web",
                "client_origin": "https://attacker.example",
                "state": "s" * 24,
                "code_challenge": _challenge("v" * 64),
            },
        )
        self.assertEqual(response.status_code, 400)

    def test_device_code_authorization_is_single_use(self):
        started = self.client.post(
            "/v1/sso/device/start", json={"client_id": "android"}
        )
        self.assertEqual(started.status_code, 200)
        device = started.json()
        with patch.object(
            sso,
            "login_user",
            return_value={"ok": True, "username": "alice", "token": "legacy-token"},
        ):
            authorized = self.client.post(
                "/v1/sso/device/authorize",
                json={
                    "client_id": "android",
                    "user_code": device["user_code"],
                    "slide_token": "captcha",
                    "username": "alice",
                    "password": "password",
                    "slide_token": "captcha",
                },
            )
        self.assertTrue(authorized.json()["ok"])
        poll_payload = {
            "client_id": "android",
            "device_code": device["device_code"],
        }
        token = self.client.post("/v1/sso/device/token", json=poll_payload)
        self.assertEqual(token.status_code, 200)
        self.assertTrue(token.json()["ok"])
        self.assertEqual(token.json()["username"], "alice")
        self.assertTrue(auth.verify_token(token.json()["token"]))
        second_poll = self.client.post("/v1/sso/device/token", json=poll_payload)
        self.assertEqual(second_poll.json()["status"], "expired_token")

    def test_static_gateway_is_served_from_the_separate_directory(self):
        response = self.client.get("/login-gateway/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("统一登录", response.text)


if __name__ == "__main__":
    unittest.main()
