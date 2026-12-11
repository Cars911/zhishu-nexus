import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from api_gateway import app, get_current_user


class ChatRouterTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {
            "username": "chat_router_test",
            "role": "user",
        }

    def tearDown(self):
        app.dependency_overrides.clear()

    @patch("routers.chat.database.add_conversation")
    @patch("routers.chat.database.get_user_state", return_value={"persona": {"description": "你是女仆"}})
    @patch("routers.chat._deepseek_chat", return_value={"reply": "你好呀，我是女仆", "thought": "思考过程"})
    def test_chat_route_uses_role_mode_and_saves_history(self, deepseek_chat, _get_state, add_conversation):
        response = self.client.post(
            "/v1/chat",
            json={"message": "你好", "mode": "role", "deep_thinking": True},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["reply"], "你好呀，我是女仆")
        self.assertEqual(payload["mode"], "role")
        self.assertEqual(payload["thought"], "思考过程")
        self.assertEqual(add_conversation.call_count, 2)
        deepseek_chat.assert_called_once()


if __name__ == "__main__":
    unittest.main()
