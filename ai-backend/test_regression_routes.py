"""回归测试（路由域）——各 router 关键 200/400/401/403/404/422 路径 + 统一错误格式。

覆盖：
- system：/health、/docs、/openapi.json、静态首页 /、/v1/public-links、/v1/client/log、
  /v1/client/error（含 429 限流）、/v1/context。
- data / chat / persona / calc / chat-stream、homework（含防幻觉约束 / OCR 端点已下线）、essay、
  python workspace、forum（含隐私字段剥离、越权删除 403）、admin（401/403/200、白名单）、
  archive / context / devices。
- 错误处理：401/403/400/404/422 结构，以及 500 统一返回「项目有错误，请联系管理员」+ error_id
  且不泄露内部异常文本。

约束：所有外部 API（DeepSeek/Tavily/高德/OCR/画图 provider）与数据库写入全部打桩；
不访问网络、不写真实 data/ai_gateway.db。
运行：cd ai-backend; python -m unittest test_regression_routes -v
"""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("ARCHIVE_MASTER_KEY", "0" * 64)
os.environ.setdefault("STORAGE_MASTER_KEY", "1" * 64)

from fastapi.testclient import TestClient  # noqa: E402

import auth  # noqa: E402
import database  # noqa: E402
from api_gateway import app  # noqa: E402
from dependencies import get_current_user  # noqa: E402
from routers import admin as admin_router  # noqa: E402
from routers import ai_tools as ai_tools_router  # noqa: E402
from routers import archive as archive_router  # noqa: E402
from routers import chat as chat_router  # noqa: E402
from routers import context as context_router  # noqa: E402
from routers import data as data_router  # noqa: E402
from routers import forum as forum_router  # noqa: E402
from routers import homework as homework_router  # noqa: E402
from routers import system as system_router  # noqa: E402

GENERIC_500 = "项目有错误，请联系管理员"


class ApiTestCase(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.addCleanup(app.dependency_overrides.clear)

    def login_as(self, username="tester", role="user"):
        app.dependency_overrides[get_current_user] = lambda: {
            "username": username,
            "role": role,
            "email": f"{username}@example.com",
            "created_at": "2026-01-01 00:00:00",
        }


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class _FakeConn:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, sql, params=()):
        return _FakeCursor(self._rows)

    def close(self):
        pass


class _FakeStreamResponse:
    def __init__(self, lines, status_code=200):
        self._lines = lines
        self.status_code = status_code
        self.encoding = ""

    def iter_lines(self, decode_unicode=False):
        return iter(self._lines)

    def close(self):
        pass


class SystemRouteTests(ApiTestCase):
    def test_health_ok(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")
        self.assertIn("聊天对话", response.json()["features"])

    def test_docs_and_openapi(self):
        self.assertEqual(self.client.get("/docs").status_code, 200)
        openapi = self.client.get("/openapi.json")
        self.assertEqual(openapi.status_code, 200)
        self.assertIn("/v1/chat", openapi.json()["paths"])

    def test_static_index_served(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response.headers.get("content-type", ""))

    def test_public_links_filters_non_https(self):
        with patch.dict(os.environ, {"ELECTRON_PUBLIC_URL": "http://insecure.test"}):
            response = self.client.get("/v1/public-links")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["electron_url"], "")

    def test_public_links_accepts_https(self):
        with patch.dict(os.environ, {"ELECTRON_PUBLIC_URL": "https://ok.test"}):
            response = self.client.get("/v1/public-links")
        self.assertEqual(response.json()["electron_url"], "https://ok.test")

    def test_client_log_requires_auth(self):
        response = self.client.post("/v1/client/log", json={"action": "x"})
        self.assertEqual(response.status_code, 401)

    def test_client_log_ok(self):
        self.login_as()
        with patch.object(system_router.database, "add_user_log", return_value=1):
            response = self.client.post(
                "/v1/client/log", json={"action": "draw", "detail": "d", "level": "info"}
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])

    def test_client_error_rate_limited(self):
        with patch.object(system_router, "_allow_client_error_report", return_value=False):
            response = self.client.post(
                "/v1/client/error", json={"message": "boom", "source": "test"}
            )
        self.assertEqual(response.status_code, 429)
        self.assertIn("频繁", response.json()["detail"])

    def test_client_error_reports_and_returns_id(self):
        with patch.object(
            system_router, "_allow_client_error_report", return_value=True
        ), patch.object(system_router, "_write_error_report", return_value="rid-1"), patch.object(
            system_router.database, "add_user_log", return_value=1
        ):
            response = self.client.post(
                "/v1/client/error",
                json={"message": "前端错误", "source": "test", "stack": "at x"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["report_id"], "rid-1")

    def test_build_context(self):
        self.login_as()
        with patch.object(
            system_router.database, "build_context_prompt", return_value="PROMPT"
        ) as mocked:
            response = self.client.get("/v1/context", params={"message": "你好"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["prompt"], "PROMPT")
        mocked.assert_called_once_with("tester", "你好")


class DataRouteTests(ApiTestCase):
    def test_conversations_scoped_to_current_user(self):
        self.login_as("alice")
        with patch.object(
            data_router.database, "get_conversations", return_value=[]
        ) as mocked:
            response = self.client.get("/v1/data/conversations")
        self.assertEqual(response.status_code, 200)
        mocked.assert_called_once_with("alice", 50)

    def test_memories_scoped_to_current_user(self):
        self.login_as("alice")
        with patch.object(
            data_router.database, "get_memories", return_value=[]
        ) as mocked:
            response = self.client.get("/v1/data/memories")
        self.assertEqual(response.status_code, 200)
        mocked.assert_called_once_with("alice", 100)

    def test_state(self):
        self.login_as("alice")
        with patch.object(
            data_router.database, "get_user_state", return_value={"persona": {}}
        ):
            response = self.client.get("/v1/data/state")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["state"], {"persona": {}})

    def test_sync(self):
        self.login_as("alice")
        with patch.object(data_router.database, "mark_synced", return_value=None) as mocked:
            response = self.client.post("/v1/data/sync", json=[1, 2, 3])
        self.assertEqual(response.status_code, 200)
        mocked.assert_called_once_with("alice", [1, 2, 3])


class ChatRouteTests(ApiTestCase):
    def test_chat_requires_auth(self):
        response = self.client.post("/v1/chat", json={"message": "hi"})
        self.assertEqual(response.status_code, 401)

    def test_chat_role_mode(self):
        self.login_as("alice")
        with patch.object(
            chat_router, "_deepseek_chat", return_value={"reply": "你好", "thought": ""}
        ), patch.object(chat_router.database, "add_conversation", return_value=1) as save_mock:
            response = self.client.post(
                "/v1/chat",
                json={"message": "hi", "mode": "role", "persona": "猫娘"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["reply"], "你好")
        self.assertEqual(save_mock.call_count, 2)

    def test_chat_invalid_mode_422(self):
        self.login_as()
        response = self.client.post(
            "/v1/chat", json={"message": "hi", "mode": "not-a-mode"}
        )
        self.assertEqual(response.status_code, 422)

    def test_chat_upstream_failure_is_generic_500(self):
        self.login_as()
        with patch.object(
            chat_router, "_deepseek_chat", side_effect=RuntimeError("SECRET_TRACE_SHOULD_NOT_LEAK")
        ), patch("api_gateway._write_error_report", return_value="rid-chat"):
            response = self.client.post(
                "/v1/chat", json={"message": "hi", "mode": "role", "persona": "p"}
            )
        self.assertEqual(response.status_code, 500)
        body = response.json()
        self.assertEqual(body["detail"], GENERIC_500)
        self.assertEqual(body["error_id"], "rid-chat")
        self.assertNotIn("SECRET_TRACE_SHOULD_NOT_LEAK", response.text)

    def test_chat_stream_emits_answer_and_done(self):
        self.login_as()
        lines = [
            'data: {"choices":[{"delta":{"content":"你好"}}]}',
            "data: [DONE]",
        ]
        with patch.object(
            chat_router.requests, "post", return_value=_FakeStreamResponse(lines)
        ), patch.object(chat_router.database, "add_conversation", return_value=1):
            response = self.client.post(
                "/v1/chat/stream",
                json={"message": "hi", "mode": "direct", "persona": "助手"},
            )
        self.assertEqual(response.status_code, 200)
        # 重构后正文事件为 content（旧协议为 answer）；thinking 由 reasoning_content 单独推送
        self.assertIn('"type": "content"', response.text)
        self.assertIn("done", response.text)
        self.assertIn("你好", response.text)

    def test_persona_get(self):
        self.login_as("alice")
        with patch.object(
            chat_router.database, "get_user_state", return_value={"persona": {"name": "猫娘"}}
        ):
            response = self.client.get("/v1/persona")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["persona"]["name"], "猫娘")

    def test_persona_save(self):
        self.login_as("alice")
        with patch.object(
            chat_router.database, "save_user_state", return_value=None
        ) as mocked:
            response = self.client.post(
                "/v1/persona", json={"name": "猫娘", "description": "喵"}
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        mocked.assert_called_once_with(
            "alice", persona={"name": "猫娘", "description": "喵"}
        )


class CalcRouteTests(ApiTestCase):
    def test_calc_ok(self):
        self.login_as()
        response = self.client.post("/v1/calc", json={"expression": "1+2*3"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"], "7")

    def test_calc_empty_400(self):
        self.login_as()
        response = self.client.post("/v1/calc", json={"expression": "   "})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"], "表达式为空")

    def test_calc_too_long_400(self):
        self.login_as()
        response = self.client.post("/v1/calc", json={"expression": "1+" * 300})
        self.assertEqual(response.status_code, 400)
        self.assertIn("表达式过长", response.json()["detail"])

    def test_calc_blocks_unsafe_expression(self):
        self.login_as()
        for expression in ("__import__('os')", "open('/etc/passwd')", "eval('1')"):
            with self.subTest(expression=expression):
                response = self.client.post(
                    "/v1/calc", json={"expression": expression}
                )
                self.assertEqual(response.status_code, 400)

    def test_calc_huge_number_needs_confirm(self):
        self.login_as()
        response = self.client.post("/v1/calc", json={"expression": "factorial(120)"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["ok"])
        self.assertTrue(response.json()["need_confirm"])

    def test_calc_requires_auth(self):
        response = self.client.post("/v1/calc", json={"expression": "1+1"})
        self.assertEqual(response.status_code, 401)


class IntentRouteTests(ApiTestCase):
    def test_intent_is_public_and_detects(self):
        cases = {
            "帮我画一只鲸鱼": "draw",
            "今天天气怎么样": "map",
            "最近有什么新闻": "search",
            "讲个故事": "chat",
        }
        for message, expected in cases.items():
            with self.subTest(message=message):
                response = self.client.post("/v1/intent", json={"message": message})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["intent"], expected)


class HomeworkRouteTests(ApiTestCase):
    def test_solve_empty_400(self):
        self.login_as()
        response = self.client.post("/v1/homework/solve", json={"text": "   "})
        self.assertEqual(response.status_code, 400)

    def test_solve_too_long_413(self):
        self.login_as()
        response = self.client.post(
            "/v1/homework/solve", json={"text": "x" * 30001}
        )
        self.assertEqual(response.status_code, 413)

    def test_solve_success(self):
        self.login_as()
        with patch.object(
            homework_router, "_deepseek_chat", return_value={"reply": "答案是 2"}
        ), patch.object(
            homework_router.database, "add_conversation", return_value=1
        ):
            response = self.client.post(
                "/v1/homework/solve", json={"text": "1+1=?", "action": "solve"}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["reply"], "答案是 2")

    def test_recognize_endpoint_removed(self):
        self.login_as()
        response = self.client.post(
            "/v1/homework/recognize",
            files={"file": ("a.png", b"\x89PNG", "image/png")},
        )
        # 完整 app 把 StaticFiles 挂在 "/"，未知路径的 POST 会返回 405；
        # 独立 router 下为 404。两者都说明该端点已不再注册。
        self.assertIn(response.status_code, (404, 405))

    def test_essay_success(self):
        self.login_as()
        with patch.object(
            homework_router, "_deepseek_chat", return_value={"reply": "作文正文"}
        ), patch.object(homework_router.database, "add_conversation", return_value=1):
            response = self.client.post(
                "/v1/essay/generate",
                json={"topic": "我的家乡", "style": "记叙文", "length": 600},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["content"], "作文正文")

    def test_essay_topic_too_long_422(self):
        self.login_as()
        response = self.client.post(
            "/v1/essay/generate", json={"topic": "x" * 1001}
        )
        self.assertEqual(response.status_code, 422)

    def test_python_project_create_and_get(self):
        self.login_as("alice")
        project = {
            "id": 7,
            "user_id": "alice",
            "name": "p",
            "language": "python",
            "code": "print(1)",
            "description": "d",
            "created_at": 1,
            "updated_at": 1,
            "deleted": 0,
        }
        with patch.object(
            homework_router.database, "create_python_project", return_value=dict(project)
        ):
            created = self.client.post(
                "/v1/python/projects", json={"name": "p", "code": "print(1)"}
            )
        self.assertEqual(created.status_code, 200)
        self.assertEqual(created.json()["project_id"], 7)
        self.assertNotIn("id", created.json())

        with patch.object(
            homework_router.database, "get_python_project", return_value=None
        ):
            missing = self.client.get("/v1/python/projects/999")
        self.assertEqual(missing.status_code, 404)


class ForumRouteTests(ApiTestCase):
    def _post_record(self, user_id="victim"):
        return {
            "id": 1,
            "user_id": user_id,
            "title": "测试标题",
            "content": "正文",
            "is_anonymous": False,
            "status": "normal",
            "view_count": 0,
            "like_count": 0,
            "comment_count": 0,
            "created_at": 1,
            "updated_at": 1,
            "liked": 0,
            "favorited": 0,
            "tags": [],
        }

    def test_posts_strip_user_id(self):
        self.login_as("alice")
        with patch.object(
            forum_router.database, "list_forum_posts", return_value=[self._post_record()]
        ), patch.object(forum_router, "get_user", return_value={"nickname": "Nick"}):
            response = self.client.get("/v1/forum/posts")
        self.assertEqual(response.status_code, 200)
        post = response.json()["posts"][0]
        self.assertNotIn("user_id", post)
        self.assertEqual(post["author"], "Nick")
        self.assertFalse(post["is_mine"])

    def test_create_post_success_without_captcha(self):
        self.login_as("alice")
        created = self._post_record(user_id="alice")
        with patch.object(
            forum_router.database, "create_forum_post", return_value=dict(created)
        ), patch.object(forum_router.database, "add_user_log", return_value=1), patch.object(
            forum_router, "get_user", return_value={"nickname": "Nick"}
        ):
            response = self.client.post(
                "/v1/forum/posts",
                json={
                    "title": "测试标题",
                    "content": "正文",
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.assertNotIn("user_id", response.json()["post"])

    def test_post_detail_404(self):
        self.login_as()
        with patch.object(
            forum_router.database, "get_forum_post", return_value=None
        ):
            response = self.client.get("/v1/forum/posts/123")
        self.assertEqual(response.status_code, 404)

    def test_delete_other_users_post_403(self):
        self.login_as("alice")
        post = self._post_record(user_id="bob")
        post["comments"] = []
        with patch.object(forum_router.database, "get_forum_post", return_value=post):
            response = self.client.delete("/v1/forum/posts/1")
        self.assertEqual(response.status_code, 403)

    def test_notifications_unread_count(self):
        self.login_as("alice")
        rows = [
            {"id": 1, "kind": "reply", "content": "c", "target_type": "post",
             "target_id": 1, "is_read": 0, "created_at": 1},
            {"id": 2, "kind": "reply", "content": "c2", "target_type": "post",
             "target_id": 1, "is_read": 1, "created_at": 2},
        ]
        with patch.object(
            forum_router.database, "list_forum_notifications", return_value=rows
        ):
            response = self.client.get("/v1/forum/notifications")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["unread_count"], 1)


class AdminRouteTests(ApiTestCase):
    def test_admin_requires_auth_401(self):
        response = self.client.get("/v1/admin/users")
        self.assertEqual(response.status_code, 401)

    def test_admin_forbidden_for_normal_user_403(self):
        self.login_as(role="user")
        response = self.client.get("/v1/admin/users")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["detail"], "权限不足，需要管理员账号")

    def test_admin_users_ok_and_hides_password(self):
        self.login_as(username="admin", role="admin")
        users = {
            "admin": {"email": "a@x", "role": "admin", "created_at": "t", "password": "hash$xx"},
            "alice": {"email": "b@x", "role": "user", "created_at": "t", "password": "hash$yy"},
        }
        with patch.object(auth, "_load_users", return_value=users):
            response = self.client.get("/v1/admin/users")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["total"], 2)
        for item in payload["users"]:
            self.assertNotIn("password", item)

    def test_admin_chat_stats(self):
        self.login_as(username="admin", role="admin")
        with patch.object(
            database, "get_conversations_stats", return_value=[{"user_id": "alice", "msg_count": 3}]
        ):
            response = self.client.get("/v1/admin/chat-stats")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["stats"][0]["msg_count"], 3)

    def test_admin_chat_history(self):
        self.login_as(username="admin", role="admin")
        with patch.object(
            database,
            "search_conversations",
            return_value={"messages": [], "total": 0},
        ) as mocked:
            response = self.client.get(
                "/v1/admin/chat-history", params={"user_id": "alice", "keyword": "hi"}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["total"], 0)
        self.assertEqual(mocked.call_args.kwargs["user_id"], "alice")

    def test_admin_risk_logs(self):
        self.login_as(username="admin", role="admin")
        with patch.object(database, "get_risk_logs", return_value=[]):
            response = self.client.get("/v1/admin/risk-logs")
        self.assertEqual(response.status_code, 200)

    def test_admin_realtime_stats(self):
        self.login_as(username="admin", role="admin")
        with patch.object(
            database, "get_realtime_stats", return_value={"total_messages": 1}
        ):
            response = self.client.get("/v1/stats/realtime")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["stats"]["total_messages"], 1)

    def test_admin_archives_fake_conn(self):
        self.login_as(username="admin", role="admin")
        with patch.object(
            admin_router.database, "get_conn", return_value=_FakeConn([{"archive_id": "a"}])
        ):
            response = self.client.get("/v1/admin/archives")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["archives"], [{"archive_id": "a"}])

    def test_admin_db_query_rejects_non_whitelisted_table(self):
        self.login_as(username="admin", role="admin")
        for table in ("sqlite_master", "users", "nonexistent"):
            with self.subTest(table=table):
                response = self.client.get(
                    "/v1/admin/db/query", params={"table": table}
                )
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.json()["ok"])

    def test_admin_broadcast_forbidden_for_normal_user(self):
        self.login_as(role="user")
        response = self.client.post("/v1/admin/broadcast", json={"message": "hi"})
        self.assertEqual(response.status_code, 403)

    def test_admin_stream_requires_token(self):
        response = self.client.get("/v1/admin/stream")
        self.assertEqual(response.status_code, 401)


class ArchiveContextDeviceTests(ApiTestCase):
    def test_archive_status(self):
        self.login_as()
        with patch.object(
            archive_router.archive_handler, "get_status", return_value={"ok": True, "exists": False}
        ):
            response = self.client.get(
                "/v1/archive/status", params={"archive_id": "abc"}
            )
        self.assertEqual(response.status_code, 200)

    def test_archive_cancel(self):
        self.login_as()
        with patch.object(
            archive_router.archive_handler, "cancel_archive", return_value={"ok": True}
        ):
            response = self.client.post(
                "/v1/archive/cancel", json={"archive_id": "abc"}
            )
        self.assertEqual(response.status_code, 200)

    def test_archive_init_rejects_zero_chunks(self):
        self.login_as()
        with patch.object(
            archive_router.device_risk,
            "assess_risk",
            return_value={"level": "green", "action": "allow", "reason": "正常"},
        ):
            response = self.client.post(
                "/v1/archive/init",
                json={
                    "archive_id": "regression-zero",
                    "total_chunks": 0,
                    "chunk_hmacs": [],
                    "file_hash": "",
                    "header": "",
                    "tail": "",
                    "device_id": "dev-1",
                },
            )
        self.assertEqual(response.status_code, 400)

    def test_context_list(self):
        self.login_as("alice")
        with patch.object(
            context_router.database, "list_contexts", return_value=[]
        ) as mocked:
            response = self.client.get("/v1/context/list")
        self.assertEqual(response.status_code, 200)
        mocked.assert_called_once_with("alice")

    def test_key_exchange_rejects_bad_pubkey(self):
        self.login_as()
        response = self.client.post(
            "/v1/context/key-exchange", json={"client_pubkey": "not-base64!!"}
        )
        self.assertEqual(response.status_code, 400)

    def test_context_save_init_unknown_session_401(self):
        self.login_as()
        response = self.client.post(
            "/v1/context/save/init",
            json={
                "archive_id": "ctx-1",
                "session_id": "no-such-session",
                "total_chunks": 1,
                "chunk_hmacs": ["00" * 32],
                "file_hash": "f" * 64,
                "header": "",
                "tail": "",
            },
        )
        self.assertEqual(response.status_code, 401)

    def test_devices_register(self):
        self.login_as("alice")
        with patch.object(
            context_router.database, "register_device", return_value=True
        ) as mocked:
            response = self.client.post(
                "/v1/devices/register", json={"device_id": "dev-1", "user_id": "alice"}
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        mocked.assert_called_once_with("dev-1", "alice")

    def test_devices_list(self):
        self.login_as("alice")
        with patch.object(
            context_router.database,
            "get_conn",
            return_value=_FakeConn([{"device_id": "d1", "user_id": "alice"}]),
        ):
            response = self.client.get("/v1/devices")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["devices"], [{"device_id": "d1", "user_id": "alice"}])


class DrawRouteErrorTests(ApiTestCase):
    def test_draw_url_requires_auth(self):
        response = self.client.get("/v1/draw/url", params={"prompt": "cat"})
        self.assertEqual(response.status_code, 401)

    def test_draw_url_ok(self):
        self.login_as()
        response = self.client.get(
            "/v1/draw/url", params={"prompt": "cat", "width": 512, "height": 512}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("pollinations", response.json()["url"])

    def test_draw_total_failure_hides_internal_error(self):
        self.login_as()
        with patch.object(
            ai_tools_router,
            "_draw_with_pollinations",
            side_effect=RuntimeError("PIPE-SECRET-INTERNAL"),
        ), patch.object(
            ai_tools_router, "_draw_with_agnes", side_effect=RuntimeError("AGNES-PRIVATE")
        ), patch.object(
            ai_tools_router.database, "add_user_log", return_value=1
        ), patch("api_gateway._write_error_report", return_value="rid-draw"):
            response = self.client.post(
                "/v1/draw",
                json={
                    "prompt": "cat",
                    "width": 512,
                    "height": 512,
                    "provider": "pollinations",
                },
            )
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["detail"], GENERIC_500)
        self.assertNotIn("PIPE-SECRET-INTERNAL", response.text)
        self.assertNotIn("AGNES-PRIVATE", response.text)
        self.assertIn("error_id", response.json())


class UnifiedErrorFormatTests(ApiTestCase):
    def test_401_format(self):
        response = self.client.get("/v1/data/conversations")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(set(response.json()), {"detail"})
        self.assertEqual(response.json()["detail"], "未提供认证令牌")

    def test_400_format(self):
        self.login_as()
        response = self.client.post("/v1/calc", json={"expression": ""})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"detail": "表达式为空"})

    def test_404_format(self):
        response = self.client.get("/v1/definitely-not-a-route")
        self.assertEqual(response.status_code, 404)

    def test_422_format(self):
        self.login_as()
        response = self.client.post("/v1/calc", json={})
        self.assertEqual(response.status_code, 422)
        self.assertIsInstance(response.json()["detail"], list)

    def test_unhandled_500_is_generic_and_has_error_id(self):
        self.login_as("alice")
        client = TestClient(app, raise_server_exceptions=False)
        with patch.object(
            data_router.database,
            "get_conversations",
            side_effect=RuntimeError("boom stack /secret/path token=abc"),
        ), patch("api_gateway._write_error_report", return_value="rid-500"):
            response = client.get("/v1/data/conversations")
        self.assertEqual(response.status_code, 500)
        payload = response.json()
        self.assertEqual(payload["detail"], GENERIC_500)
        self.assertEqual(payload["error_id"], "rid-500")
        self.assertNotIn("boom", response.text)
        self.assertNotIn("secret", response.text.lower())
        self.assertNotIn("traceback", response.text.lower())


class InputValidationTests(ApiTestCase):
    """P2 输入校验回归：超长/越界参数必须 422，且不得触发外部 API。"""

    def test_chat_message_too_long_422(self):
        self.login_as()
        response = self.client.post(
            "/v1/chat", json={"message": "x" * 20001, "mode": "role", "persona": "p"}
        )
        self.assertEqual(response.status_code, 422)

    def test_search_limit_out_of_range_422(self):
        self.login_as()
        for limit in (0, 11):
            with self.subTest(limit=limit):
                response = self.client.post(
                    "/v1/search", json={"query": "q", "limit": limit}
                )
                self.assertEqual(response.status_code, 422)

    def test_search_query_too_long_422(self):
        self.login_as()
        response = self.client.post(
            "/v1/search", json={"query": "x" * 501, "limit": 5}
        )
        self.assertEqual(response.status_code, 422)

    def test_map_query_too_long_422(self):
        self.login_as()
        response = self.client.post("/v1/map", json={"query": "x" * 501})
        self.assertEqual(response.status_code, 422)

    def test_draw_invalid_dimensions_422(self):
        self.login_as()
        with patch.object(
            ai_tools_router, "_draw_with_pollinations", side_effect=AssertionError("不应被调用")
        ):
            for width, height in ((10, 512), (512, 5000), (0, 0)):
                with self.subTest(width=width, height=height):
                    response = self.client.post(
                        "/v1/draw",
                        json={"prompt": "cat", "width": width, "height": height,
                              "provider": "pollinations"},
                    )
                    self.assertEqual(response.status_code, 422)

    def test_draw_valid_dimensions_reach_provider(self):
        self.login_as()
        with patch.object(
            ai_tools_router, "_draw_with_pollinations", return_value=b"fake-image"
        ), patch.object(ai_tools_router.database, "add_user_log", return_value=1):
            response = self.client.post(
                "/v1/draw",
                json={"prompt": "cat", "width": 256, "height": 256,
                      "provider": "pollinations"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"fake-image")
        self.assertIn("image/", response.headers.get("content-type", ""))

    def test_client_log_rejects_overlong_detail(self):
        self.login_as("alice")
        response = self.client.post(
            "/v1/client/log", json={"action": "draw", "detail": "x" * 4001}
        )
        self.assertEqual(response.status_code, 422)

    def test_client_log_rejects_overlong_action_and_bad_level(self):
        self.login_as("alice")
        self.assertEqual(
            self.client.post("/v1/client/log", json={"action": "a" * 65}).status_code,
            422,
        )
        self.assertEqual(
            self.client.post("/v1/client/log", json={"level": "debug"}).status_code,
            422,
        )

    def test_admin_chat_history_clamps_pagination(self):
        self.login_as(username="admin", role="admin")
        with patch.object(
            database, "search_conversations", return_value={"messages": [], "total": 0}
        ) as mocked:
            response = self.client.get(
                "/v1/admin/chat-history",
                params={"user_id": "alice", "limit": 99999, "offset": -5},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mocked.call_args.kwargs["limit"], 1000)
        self.assertEqual(mocked.call_args.kwargs["offset"], 0)

    def test_admin_logs_clamps_pagination(self):
        self.login_as(username="admin", role="admin")
        with patch.object(
            database, "get_user_logs", return_value={"logs": [], "total": 0}
        ) as mocked:
            response = self.client.get(
                "/v1/admin/logs", params={"limit": 99999, "offset": -3}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mocked.call_args.kwargs["limit"], 1000)
        self.assertEqual(mocked.call_args.kwargs["offset"], 0)

    def test_admin_db_query_clamps_pagination(self):
        self.login_as(username="admin", role="admin")

        class _Cursor:
            def __init__(self):
                self._mode = None
                self.last_params = None

            def execute(self, sql, params=()):
                if sql.startswith("PRAGMA"):
                    self._mode = "pragma"
                elif "COUNT(*)" in sql:
                    self._mode = "count"
                else:
                    self._mode = "rows"
                    self.last_params = params
                return self

            def fetchall(self):
                if self._mode == "pragma":
                    return [{"name": "id"}]
                return []

            def fetchone(self):
                if self._mode == "count":
                    return {"count": 0}
                return None

        class _Conn:
            def __init__(self):
                self.cur = _Cursor()

            def cursor(self):
                return self.cur

            def close(self):
                pass

        conn = _Conn()
        with patch.object(admin_router.database, "get_conn", return_value=conn):
            response = self.client.get(
                "/v1/admin/db/query",
                params={"table": "conversations", "limit": 99999, "offset": -9},
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.assertEqual(conn.cur.last_params, (1000, 0))

    def test_mark_synced_caps_ids(self):
        class _RecordingConn:
            def __init__(self):
                self.params = None

            def execute(self, sql, params=()):
                self.params = params
                return self

            def commit(self):
                pass

            def close(self):
                pass

        conn = _RecordingConn()
        with patch.object(database, "get_conn", return_value=conn):
            database.mark_synced("alice", list(range(1000)))
        self.assertIsNotNone(conn.params)
        self.assertEqual(len(conn.params), 501)  # user_id + 最多 500 个 id

    def test_realtime_stats_shape_has_no_wrong_total_users(self):
        class _StatsConn:
            def execute(self, sql, params=()):
                return self

            def fetchone(self):
                return (1,)

            def close(self):
                pass

        with patch.object(database, "get_conn", return_value=_StatsConn()):
            stats = database.get_realtime_stats()
        self.assertEqual(
            set(stats),
            {"total_messages", "today_messages", "today_draws", "today_errors",
             "active_users_24h"},
        )

    def test_schema_initialised_once(self):
        database._SCHEMA_READY = False
        conn = database.get_conn()
        try:
            self.assertTrue(database._SCHEMA_READY)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
