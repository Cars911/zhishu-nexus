"""回归测试（安全域）——P0 修复后的正式断言 + 前端 XSS 静态约束 + SSE/限流安全。

本文件在 P0 修复后更新：
- 原 @expectedFailure 的 archive 穿越、设备越权、admin DB 路径、decrypt-context 选择器、
  web_result 链接转义，已改为正常断言（修复回归时应当失败）。
- 登录限流已修复：直连对端非可信代理时 X-Forwarded-For 被忽略；可信代理多跳场景取最右非可信跳，
  客户端伪造的最左跳无法污染限流桶（见 test_client_ip_only_trusts_forward_headers_from_loopback）。
- 覆盖：错误报告脱敏、客户端错误上报限流、archive 参数校验、IDOR 403、设备归属、
  重启鉴权、广播多连接队列、SSE 管理流鉴权、前端 sanitizeHtml/DOMPurify 约束。

运行：cd ai-backend; python -m unittest test_regression_security -v
"""
import asyncio
import base64
import inspect
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("ARCHIVE_MASTER_KEY", "0" * 64)
os.environ.setdefault("STORAGE_MASTER_KEY", "1" * 64)

from fastapi.testclient import TestClient  # noqa: E402
from starlette.requests import Request as StarletteRequest  # noqa: E402

import pytest  # noqa: E402
import archive_handler  # noqa: E402
import auth  # noqa: E402
import error_reports  # noqa: E402
from api_gateway import app  # noqa: E402
from dependencies import get_current_user  # noqa: E402
from routers import admin as admin_router  # noqa: E402
from routers import auth as auth_router  # noqa: E402
from routers import broadcast as broadcast_router  # noqa: E402
from routers import context as context_router  # noqa: E402
from routers import data as data_router  # noqa: E402
from routers import forum as forum_router  # noqa: E402
from routers import system as system_router  # noqa: E402


@pytest.fixture(autouse=True)
def _clear_account_lockout():
    """账户锁定状态为模块级全局，测试间需隔离，避免相互污染。"""
    auth_router._failed_logins.clear()
    yield
    auth_router._failed_logins.clear()

BASE_DIR = Path(__file__).resolve().parent
FRONTEND_INDEX = BASE_DIR / "frontend" / "index.html"
ADMIN_ROUTER = BASE_DIR / "routers" / "admin.py"


def _make_request(host: str, headers=None) -> StarletteRequest:
    """构造一个带指定 TCP 对端地址/请求头的 ASGI Request，用于测 _client_ip。"""
    raw_headers = [
        (key.lower().encode("latin-1"), value.encode("latin-1"))
        for key, value in (headers or {}).items()
    ]
    return StarletteRequest(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/",
            "raw_path": b"/",
            "query_string": b"",
            "headers": raw_headers,
            "client": (host, 12345),
            "server": ("testserver", 80),
        }
    )


class _ApiTestCase(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.addCleanup(app.dependency_overrides.clear)

    def login_as(self, username="tester", role="user"):
        app.dependency_overrides[get_current_user] = lambda: {
            "username": username,
            "role": role,
            "email": "",
            "created_at": "",
        }


class ErrorReportHardeningTests(unittest.TestCase):
    def test_redact_error_text_masks_secrets(self):
        raw = "token=abc123 api_key: xyz Bearer eyJhbGciOi.payload.password=secret"
        redacted = error_reports._redact_error_text(raw)
        self.assertIn("[REDACTED]", redacted)
        for secret in ("abc123", "xyz", "eyJhbGciOi.payload", "password=secret"):
            self.assertNotIn(secret, redacted)

    def test_write_error_report_redacts_and_writes_atomically(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(error_reports, "ERROR_REPORT_DIR", Path(tmp)):
                report_id = error_reports._write_error_report(
                    RuntimeError("Authorization: Bearer topsecretvalue token=leakme"),
                    source="unit-test",
                    stack="Traceback ... api_key=stacksecret",
                )
            files = list(Path(tmp).glob("*.json"))
            self.assertEqual(len(files), 1)
            content = files[0].read_text(encoding="utf-8")
            self.assertIn(report_id, content)
            self.assertNotIn("topsecretvalue", content)
            self.assertNotIn("leakme", content)
            self.assertNotIn("stacksecret", content)

    def test_client_error_report_rate_limit(self):
        error_reports._CLIENT_ERROR_WINDOWS.clear()
        self.addCleanup(error_reports._CLIENT_ERROR_WINDOWS.clear)
        results = [error_reports._allow_client_error_report("10.0.0.1") for _ in range(31)]
        self.assertEqual(results[:30], [True] * 30)
        self.assertFalse(results[30])


class ArchiveValidationTests(unittest.TestCase):
    def test_rejects_too_many_chunks(self):
        with self.assertRaises(archive_handler.ArchiveError):
            archive_handler.init_session(
                archive_id="too-many",
                total_chunks=10001,
                chunk_hmacs=["00"] * 10001,
                file_hash="a" * 64,
                header_b64="",
                tail_b64="",
                user_id="alice",
                device_id="d",
            )

    def test_rejects_overlong_archive_id(self):
        with self.assertRaises(archive_handler.ArchiveError):
            archive_handler.init_session(
                archive_id="a" * 129,
                total_chunks=1,
                chunk_hmacs=["00" * 32],
                file_hash="a" * 64,
                header_b64="",
                tail_b64="",
                user_id="alice",
                device_id="d",
            )

    def test_rejects_hmac_count_mismatch(self):
        with self.assertRaises(archive_handler.ArchiveError):
            archive_handler.init_session(
                archive_id="mismatch",
                total_chunks=3,
                chunk_hmacs=["00" * 32],
                file_hash="a" * 64,
                header_b64="",
                tail_b64="",
                user_id="alice",
                device_id="d",
            )

    def test_receive_chunk_for_unknown_session(self):
        with self.assertRaises(archive_handler.ArchiveError):
            archive_handler.receive_chunk(
                archive_id="unknown-session",
                chunk_index=0,
                data_b64="AAAA",
                master_key=b"0" * 32,
            )

    def test_rejects_path_traversal_archive_ids(self):
        bad_ids = [
            "..\\escape_probe",
            "../escape_probe",
            "a/b",
            "with space",
            "abc",  # 少于 6 位
            "a" * 65,  # 超过 64 位
            "中文标识",
        ]
        for archive_id in bad_ids:
            with self.subTest(archive_id=archive_id):
                with self.assertRaises(archive_handler.ArchiveError):
                    archive_handler.init_session(
                        archive_id=archive_id,
                        total_chunks=1,
                        chunk_hmacs=["00" * 32],
                        file_hash="a" * 64,
                        header_b64="",
                        tail_b64="",
                        user_id="alice",
                        device_id="d",
                    )

    def test_accepts_whitelisted_archive_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive_root = Path(tmp) / "archive_tmp"
            archive_root.mkdir()
            archive_id = "qa-archive_001"
            with patch.object(archive_handler, "ARCHIVE_TMP", archive_root), patch.object(
                archive_handler.database, "create_archive", return_value=True
            ):
                try:
                    result = archive_handler.init_session(
                        archive_id=archive_id,
                        total_chunks=1,
                        chunk_hmacs=["00" * 32],
                        file_hash="a" * 64,
                        header_b64=base64.b64encode(b"x" * 49).decode(),
                        tail_b64=base64.b64encode(b"y" * 32).decode(),
                        user_id="alice",
                        device_id="d",
                    )
                    self.assertTrue(result["ok"])
                    self.assertTrue((archive_root / archive_id).is_dir())
                finally:
                    archive_handler._sessions.pop(archive_id, None)


class IdorFixTests(_ApiTestCase):
    """P0-1 / P0-3 修复后的正式回归断言。"""

    def test_conversations_other_user_forbidden(self):
        self.login_as("alice")
        with patch.object(
            data_router.database, "get_conversations", return_value=[]
        ) as mocked:
            response = self.client.get(
                "/v1/data/conversations", params={"user_id": "victim"}
            )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["detail"], "无权查看其他用户的数据")
        mocked.assert_not_called()

    def test_conversations_own_user_ok(self):
        self.login_as("alice")
        with patch.object(
            data_router.database, "get_conversations", return_value=[]
        ) as mocked:
            response = self.client.get(
                "/v1/data/conversations", params={"user_id": "alice"}
            )
        self.assertEqual(response.status_code, 200)
        mocked.assert_called_once_with("alice", 50)

    def test_conversations_admin_can_query_other(self):
        self.login_as("admin", role="admin")
        with patch.object(
            data_router.database, "get_conversations", return_value=[]
        ) as mocked:
            response = self.client.get(
                "/v1/data/conversations", params={"user_id": "victim"}
            )
        self.assertEqual(response.status_code, 200)
        mocked.assert_called_once_with("victim", 50)

    def test_memories_other_user_forbidden(self):
        self.login_as("alice")
        response = self.client.get("/v1/data/memories", params={"user_id": "victim"})
        self.assertEqual(response.status_code, 403)

    def test_memories_admin_can_query_other(self):
        self.login_as("admin", role="admin")
        with patch.object(
            data_router.database, "get_memories", return_value=[]
        ) as mocked:
            response = self.client.get(
                "/v1/data/memories", params={"user_id": "victim"}
            )
        self.assertEqual(response.status_code, 200)
        mocked.assert_called_once_with("victim", 100)

    def test_device_register_forces_current_user(self):
        self.login_as("alice")
        with patch.object(
            context_router.database, "register_device", return_value=True
        ) as mocked:
            response = self.client.post(
                "/v1/devices/register",
                json={"device_id": "dev-evil", "user_id": "victim"},
            )
        self.assertEqual(response.status_code, 200)
        mocked.assert_called_once_with("dev-evil", "alice")

    def test_device_register_rejects_empty_device_id(self):
        self.login_as("alice")
        response = self.client.post(
            "/v1/devices/register", json={"device_id": "   ", "user_id": "alice"}
        )
        self.assertEqual(response.status_code, 400)


class RestartAuthTests(_ApiTestCase):
    """P0-2 / P1-1 / P1-2 修复后：restart 必须管理员 token，脚本在项目根，Popen 打桩。"""

    def test_anonymous_denied(self):
        with patch.object(system_router.subprocess, "Popen") as popen:
            response = self.client.post("/v1/system/restart")
        self.assertEqual(response.status_code, 403)
        self.assertIn("仅允许管理员", response.json()["detail"])
        popen.assert_not_called()

    def test_normal_user_token_denied(self):
        token = auth.create_token("alice")
        with patch.object(
            system_router, "verify_token", return_value={"username": "alice"}
        ), patch.object(
            system_router, "get_user", return_value={"role": "user"}
        ), patch.object(system_router.subprocess, "Popen") as popen:
            response = self.client.post(
                "/v1/system/restart", headers={"Authorization": f"Bearer {token}"}
            )
        self.assertEqual(response.status_code, 403)
        popen.assert_not_called()

    def test_garbage_token_denied(self):
        response = self.client.post(
            "/v1/system/restart", headers={"Authorization": "Bearer a.b.c"}
        )
        self.assertEqual(response.status_code, 403)

    def test_admin_token_allowed_and_runs_project_root_script(self):
        token = auth.create_token("adminops")
        with patch.object(
            system_router, "verify_token", return_value={"username": "adminops"}
        ), patch.object(
            system_router, "get_user", return_value={"role": "admin"}
        ), patch.object(system_router.subprocess, "Popen") as popen:
            response = self.client.post(
                "/v1/system/restart", headers={"Authorization": f"Bearer {token}"}
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.assertEqual(popen.call_count, 1)
        command = " ".join(popen.call_args.args[0])
        self.assertIn("智枢控制台.ps1", command)
        self.assertIn("-Headless", command)
        self.assertIn("Restart", command)
        self.assertTrue((BASE_DIR.parent / "智枢控制台.ps1").exists())

    def test_restart_launcher_resolves_to_project_root(self):
        """P1-1 回归：routers/system.py 必须能找到项目根的 PowerShell 启动器。"""

        class _FakeClient:
            host = "127.0.0.1"

        class _FakeRequest:
            client = _FakeClient()

        with patch.object(
            system_router, "_is_admin_token", return_value=True
        ), patch.object(system_router.subprocess, "Popen"):
            result = system_router.system_restart(_FakeRequest())
        self.assertTrue(result["ok"])

    def test_is_admin_token_rejects_normal_user(self):
        token = auth.create_token("alice")
        with patch.object(
            system_router, "verify_token", return_value={"username": "alice"}
        ), patch.object(system_router, "get_user", return_value={"role": "user"}):
            self.assertFalse(system_router._is_admin_token(f"Bearer {token}"))

    def test_is_admin_token_rejects_garbage(self):
        self.assertFalse(system_router._is_admin_token(""))
        self.assertFalse(system_router._is_admin_token("Token abc"))
        self.assertFalse(system_router._is_admin_token("Bearer abc.def.ghi"))


class LoginRateLimitTests(_ApiTestCase):
    def setUp(self):
        super().setUp()
        from routers import auth as auth_router

        auth_router._login_attempts.clear()
        self.addCleanup(auth_router._login_attempts.clear)

    def _bad_login(self, xff=None, username="u"):
        from routers import auth as auth_router

        headers = {"X-Forwarded-For": xff} if xff else {}
        with patch.object(auth_router, "verify_slide_token", return_value=True):
            return self.client.post(
                "/v1/auth/login",
                json={"username": username, "password": "bad", "slide_token": "test-token"},
                headers=headers,
            )

    def test_xff_from_untrusted_peer_is_ignored(self):
        """P1-3 回归：直连对端不是本机反代时，X-Forwarded-For 必须被忽略。

        每次尝试使用独立用户名，确保仅验证「按 IP 限流」，不被「按账户锁定」干扰。
        """
        from routers import auth as auth_router

        with patch.object(
            auth_router,
            "login_user",
            return_value={"ok": False, "message": "用户名或密码错误"},
        ):
            for i in range(10):
                self.assertEqual(self._bad_login("1.1.1.1", username=f"u{i}").status_code, 200)
            blocked = self._bad_login("2.2.2.2", username="u10")
        self.assertEqual(blocked.status_code, 429)

    def test_same_forwarded_ip_is_rate_limited(self):
        from routers import auth as auth_router

        with patch.object(
            auth_router, "login_user", return_value={"ok": False, "message": "错误"}
        ):
            for i in range(10):
                self.assertEqual(self._bad_login("3.3.3.3", username=f"u{i}").status_code, 200)
            blocked = self._bad_login("3.3.3.3", username="u10")
        self.assertEqual(blocked.status_code, 429)

    def test_client_ip_only_trusts_forward_headers_from_loopback(self):
        from routers import auth as auth_router

        self.assertEqual(
            auth_router._client_ip(
                _make_request("127.0.0.1", {"cf-connecting-ip": "8.8.4.4"})
            ),
            "8.8.4.4",
        )
        self.assertEqual(
            auth_router._client_ip(
                _make_request("127.0.0.1", {"x-forwarded-for": "8.8.8.8, 10.0.0.1"})
            ),
            "10.0.0.1",  # 取最右非可信跳；最左的 8.8.8.8 可能是客户端伪造
        )
        self.assertEqual(
            auth_router._client_ip(
                _make_request("::1", {"x-forwarded-for": "7.7.7.7"})
            ),
            "7.7.7.7",
        )
        # 客户端在最左伪造一个 IP，不能污染限流桶：仍取真实客户端（右侧）
        self.assertEqual(
            auth_router._client_ip(
                _make_request("127.0.0.1", {"x-forwarded-for": "6.6.6.6, 8.8.8.8"})
            ),
            "8.8.8.8",
        )
        # 非本机对端：忽略伪造头
        self.assertEqual(
            auth_router._client_ip(
                _make_request("192.168.1.20", {"x-forwarded-for": "6.6.6.6"})
            ),
            "192.168.1.20",
        )
        self.assertEqual(
            auth_router._client_ip(_make_request("127.0.0.1")), "127.0.0.1"
        )

    def test_login_attempt_bucket_cap(self):
        from routers import auth as auth_router

        now = time.monotonic()
        for index in range(auth_router._LOGIN_MAX_BUCKETS + 8):
            auth_router._login_attempts[f"10.0.{index // 256}.{index % 256}"] = [
                now - auth_router._LOGIN_WINDOW_SECONDS - 1
            ]
        self.assertTrue(auth_router._allow_login_attempt("9.9.9.9"))
        self.assertLessEqual(
            len(auth_router._login_attempts), auth_router._LOGIN_MAX_BUCKETS
        )


class BroadcastMultiConnectionTests(unittest.TestCase):
    """P1：同一用户多标签页/多端应各自拿到独立队列，推送不丢。"""

    def test_multiple_connections_get_independent_queues(self):
        async def scenario():
            token1, queue1 = await broadcast_router._broadcast_register("qa-user")
            token2, queue2 = await broadcast_router._broadcast_register("qa-user")
            try:
                delivered = await broadcast_router._broadcast_push(
                    "qa-user", "hello", "info", "admin", 1
                )
                msg1 = queue1.get_nowait()
                msg2 = queue2.get_nowait()
            finally:
                await broadcast_router._broadcast_unregister("qa-user", token1)
                await broadcast_router._broadcast_unregister("qa-user", token2)
            return token1, token2, delivered, msg1, msg2

        token1, token2, delivered, msg1, msg2 = asyncio.run(scenario())
        self.assertNotEqual(token1, token2)
        self.assertEqual(delivered, 2)
        self.assertEqual(msg1["message"], "hello")
        self.assertEqual(msg2["message"], "hello")
        self.assertNotIn("qa-user", broadcast_router._broadcast_streams)

    def test_connection_cap_per_user(self):
        async def scenario():
            tokens = []
            for _ in range(broadcast_router._MAX_CONNECTIONS_PER_USER + 2):
                token, _queue = await broadcast_router._broadcast_register("qa-cap")
                tokens.append(token)
            try:
                count = len(broadcast_router._broadcast_streams.get("qa-cap", {}))
            finally:
                for token in tokens:
                    await broadcast_router._broadcast_unregister("qa-cap", token)
            return count

        count = asyncio.run(scenario())
        self.assertLessEqual(count, broadcast_router._MAX_CONNECTIONS_PER_USER)


class AdminSafetyTests(_ApiTestCase):
    def test_decrypt_context_requires_selector(self):
        # 修复后：使用 database.DB_PATH，先连库再判参数，返回 200 + ok=False
        self.login_as(username="admin", role="admin")
        response = self.client.get("/v1/admin/db/decrypt-context")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["ok"])
        self.assertIn("需提供", response.json()["message"])

    def test_admin_db_tables_uses_backend_db_path(self):
        self.login_as(username="admin", role="admin")
        response = self.client.get("/v1/admin/db/tables")
        self.assertEqual(response.status_code, 200)
        db_path = response.json()["db_path"]
        self.assertTrue(db_path.endswith("ai_gateway.db"))
        self.assertNotIn("routers", db_path.replace("\\", "/").lower())
        self.assertTrue(response.json()["tables"])

    def test_admin_stream_rejects_non_admin_token(self):
        token = auth.create_token("alice")
        with patch("auth.verify_token", return_value={"username": "alice"}), patch(
            "auth.get_user", return_value={"role": "user"}
        ):
            response = self.client.get(
                "/v1/admin/stream", headers={"Authorization": f"Bearer {token}"}
            )
        self.assertEqual(response.status_code, 403)

    def test_admin_stream_rejects_invalid_token(self):
        response = self.client.get(
            "/v1/admin/stream", headers={"Authorization": "Bearer a.b.c"}
        )
        self.assertEqual(response.status_code, 401)


class FrontendSecurityStaticTests(unittest.TestCase):
    """前端安全约束（行为式：不锁定具体行号/片段长度）。"""

    def setUp(self):
        # 前端内联脚本已拆为外部同源脚本（app.js / app-error.js）。
        # 安全约束针对的是「前端源码整体」，因此断言读取
        # index.html + 本地脚本/样式的合并内容，行为语义不变。
        parts = [FRONTEND_INDEX.read_text(encoding="utf-8")]
        for name in ("app.js", "app-error.js", "geek-widget.js", "theme.js", "app.css"):
            path = FRONTEND_INDEX.parent / name
            if path.exists():
                parts.append(path.read_text(encoding="utf-8"))
        self.html = "\n".join(parts)

    def test_dompurify_is_available(self):
        self.assertIn("DOMPurify", self.html)
        self.assertIn("dompurify", self.html.lower())

    def test_sanitize_html_wraps_dompurify(self):
        index = self.html.index("function sanitizeHtml")
        block = self.html[index : index + 900]
        self.assertIn("DOMPurify", block)
        self.assertIn("sanitize", block)

    def test_render_markdown_uses_sanitize_html(self):
        index = self.html.index("function renderMarkdown")
        block = self.html[index : index + 500]
        self.assertIn("sanitizeHtml(", block)

    def test_python_markdown_uses_sanitize_html(self):
        index = self.html.index("function renderPythonMarkdown")
        block = self.html[index : index + 500]
        self.assertIn("sanitizeHtml(", block)

    def test_feature_markdown_uses_sanitize_html(self):
        index = self.html.index("function renderFeatureMarkdown")
        block = self.html[index : index + 500]
        self.assertIn("sanitizeHtml(", block)

    def test_web_result_links_are_escaped(self):
        self.assertNotIn('href="${r.url}"', self.html)
        self.assertIn("safeUrl(", self.html)
        self.assertIn("escapeHtml(url)", self.html)
        self.assertIn("rel=\"noopener noreferrer\"", self.html)

    def test_marked_and_dompurify_are_served_locally(self):
        """marked / DOMPurify 必须走同源 vendor/，不能依赖 jsdelivr。

        国内网络下 jsdelivr 时常超时或被拦，首屏一旦拉不到这两个库，
        Markdown 渲染与 XSS 净化会整体失效（净化失效比不渲染更危险）。
        """
        html = FRONTEND_INDEX.read_text(encoding="utf-8")
        self.assertIn("vendor/marked.min.js", html)
        self.assertIn("vendor/dompurify.min.js", html)
        self.assertNotIn("cdn.jsdelivr.net/npm/marked", html)
        self.assertNotIn("cdn.jsdelivr.net/npm/dompurify", html)
        for name in ("marked.min.js", "dompurify.min.js"):
            path = FRONTEND_INDEX.parent / "vendor" / name
            self.assertTrue(path.exists(), f"缺少 vendor/{name}")
            self.assertGreater(path.stat().st_size, 10_000, f"vendor/{name} 体积异常")

    def test_admin_db_path_uses_database_db_path(self):
        source = ADMIN_ROUTER.read_text(encoding="utf-8")
        self.assertIn("database.DB_PATH", source)
        self.assertNotIn("os.path.join(os.path.dirname(__file__), 'data'", source)

    def test_token_is_not_written_into_url(self):
        self.assertNotIn("/v1/chat/stream?token=", self.html)


class RouteConcurrencyShapeTests(unittest.TestCase):
    """P1：论坛 CRUD 改回同步 def（FastAPI 线程池执行），避免同步 sqlite 阻塞事件循环。"""

    def test_forum_routes_are_sync_functions(self):
        for func in (
            forum_router.forum_tags,
            forum_router.forum_posts,
            forum_router.forum_post_detail,
            forum_router.forum_create_post,
            forum_router.forum_notifications,
        ):
            with self.subTest(func=func.__name__):
                self.assertFalse(inspect.iscoroutinefunction(func))

    def test_chat_routes_shape(self):
        # /v1/chat 需要 await to_thread 调用外部 API，保持 async；
        # /v1/persona 只是 DB 读写，应为同步 def（线程池执行）。
        from routers import chat as chat_router

        self.assertTrue(inspect.iscoroutinefunction(chat_router.unified_chat))
        self.assertFalse(inspect.iscoroutinefunction(chat_router.get_persona))
        self.assertFalse(inspect.iscoroutinefunction(chat_router.save_persona))


if __name__ == "__main__":
    unittest.main()
