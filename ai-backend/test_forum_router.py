import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from api_gateway import app, get_current_user


class ForumRouterTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {
            "username": "forum_router_test",
            "role": "user",
        }

    def tearDown(self):
        app.dependency_overrides.clear()

    def test_forum_read_routes(self):
        with patch("routers.forum.database.list_forum_tags", return_value=[]), patch(
            "routers.forum.database.list_forum_posts", return_value=[]
        ), patch("routers.forum.database.list_forum_treeholes", return_value=[]), patch(
            "routers.forum.database.list_forum_notifications", return_value=[]
        ):
            self.assertEqual(self.client.get("/v1/forum/tags").status_code, 200)
            self.assertEqual(self.client.get("/v1/forum/posts").json(), {"ok": True, "posts": []})
            self.assertEqual(self.client.get("/v1/forum/treeholes").json(), {"ok": True, "treeholes": []})
            self.assertEqual(
                self.client.get("/v1/forum/notifications").json()["unread_count"],
                0,
            )

    @patch("routers.forum.database.add_user_log")
    @patch("routers.forum.database.create_forum_post")
    def test_create_post_preserves_public_response(self, create_post, _log):
        create_post.return_value = {
            "id": 41,
            "user_id": "forum_router_test",
            "title": "路由测试帖子",
            "content": "验证论坛路由模块",
            "is_anonymous": True,
            "created_at": 1,
            "tags": ["校园生活"],
        }
        response = self.client.post(
            "/v1/forum/posts",
            json={
                "title": "路由测试帖子",
                "content": "验证论坛路由模块",
                "tags": ["校园生活"],
                "is_anonymous": True,
            },
        )
        self.assertEqual(response.status_code, 200)
        post = response.json()["post"]
        self.assertEqual(post["author"], "匿名同学")
        self.assertNotIn("user_id", post)
        self.assertFalse(post["developer_badge"])
        create_post.assert_called_once_with(
            "forum_router_test", "路由测试帖子", "验证论坛路由模块", True, ["校园生活"]
        )

    @patch("routers.forum.database.add_user_log")
    @patch("routers.forum.database.create_forum_treehole")
    def test_create_treehole_without_captcha_uses_user_scope(self, create_treehole, _log):
        create_treehole.return_value = {
            "id": 52,
            "user_id": "forum_router_test",
            "content": "树洞路由验证",
            "is_anonymous": True,
            "allow_reply": True,
            "created_at": 1,
            "replies": [],
        }
        response = self.client.post(
            "/v1/forum/treeholes",
            json={
                "content": "树洞路由验证",
                "is_anonymous": True,
                "allow_reply": True,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["treehole"]["id"], 52)
        create_treehole.assert_called_once_with("forum_router_test", "树洞路由验证", True, True)

    @patch("routers.forum.database.mark_forum_notification_read", return_value=True)
    def test_notification_read_route(self, _mark_read):
        response = self.client.post("/v1/forum/notifications/7/read")
        self.assertEqual(response.status_code, 200)
        _mark_read.assert_called_once_with("forum_router_test", 7)


if __name__ == "__main__":
    unittest.main()
