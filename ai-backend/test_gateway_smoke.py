"""拆分路由后的基础冒烟测试：鉴权、纯函数路由、健康检查。"""
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from api_gateway import app, get_current_user


class GatewaySmokeTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()

    def _login_as(self, username="smoke_user", role="user"):
        app.dependency_overrides[get_current_user] = lambda: {
            "username": username,
            "role": role,
        }

    def test_health(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "ok")
        self.assertIn("聊天对话", payload["features"])

    def test_protected_route_requires_token(self):
        response = self.client.get("/v1/auth/me")
        self.assertEqual(response.status_code, 401)

    def test_current_user_route(self):
        self._login_as()
        response = self.client.get("/v1/auth/me")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["username"], "smoke_user")

    def test_intent_detection(self):
        self._login_as()
        response = self.client.post("/v1/intent", json={"message": "帮我画一只鲸鱼"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["intent"], "draw")

    def test_calc_route(self):
        self._login_as()
        response = self.client.post(
            "/v1/calc", json={"expression": "1+2*3", "confirm_big": False}
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["result"], "7")

    def test_calc_rejects_unsafe_expression(self):
        self._login_as()
        response = self.client.post(
            "/v1/calc", json={"expression": "__import__('os')"}
        )
        self.assertEqual(response.status_code, 400)

    def test_admin_route_forbidden_for_normal_user(self):
        self._login_as(role="user")
        response = self.client.get("/v1/admin/users")
        self.assertEqual(response.status_code, 403)

    def test_web_search_without_key_returns_empty(self):
        import ai_service

        with patch.object(ai_service, "SEARCH_API_KEY", ""):
            self.assertEqual(ai_service._web_search("任何问题"), [])

    def test_admin_broadcast_uses_admin_dependency(self):
        self._login_as(username="admin", role="admin")
        with patch("routers.broadcast.database.create_broadcast", return_value=1), patch(
            "routers.broadcast.database.add_user_log"
        ), patch("routers.broadcast._broadcast_push", return_value=0):
            response = self.client.post(
                "/v1/admin/broadcast", json={"message": "冒烟测试", "target": "all"}
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])


if __name__ == "__main__":
    unittest.main()
