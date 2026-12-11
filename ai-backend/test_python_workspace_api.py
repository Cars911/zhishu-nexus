import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from api_gateway import app, get_current_user


class PythonWorkspaceApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {"username": "tester"}

    def tearDown(self):
        app.dependency_overrides.clear()

    def test_onboard_guide(self):
        with patch("routers.homework._deepseek_chat", return_value={"reply": "第一步：创建项目。第二步：写print('hello')。"}):
            response = self.client.post("/v1/python/onboard", json={"language": "python"})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("guide", payload)
        self.assertIn("第一步", payload["guide"])

    def test_create_and_save_project(self):
        response = self.client.post(
            "/v1/python/projects",
            json={"name": "my_first_project", "language": "python", "code": "print('hello')"},
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("project_id", payload)
        project_id = payload["project_id"]

        saved = self.client.post(
            f"/v1/python/projects/{project_id}/save",
            json={"name": "my_first_project", "language": "python", "code": "print('hello world')"},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["code"], "print('hello world')")


if __name__ == "__main__":
    unittest.main()
