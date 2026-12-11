"""杂项模块的分支补充测试（只加测试，不改生产逻辑）。

覆盖：routers/tools（答案之书、时间差、随机图重定向、头像回源、壁纸下载）、
routers/broadcast（注销空用户、日志异常、SSE 鉴权/重放/推送/心跳）、
error_reports（写文件失败兜底、线程钩子）、services/security_headers（CSP 各开关）、
routers/system（重启失败、错误上报带 token）、routers/recruitment（桶溢出清理）、
routers/pair（文件缺失 404）、routers/security（安全态势检查项）、
slide_captcha（payload 非法）、routers/forum（收藏/树洞回复 404）、
events（历史回放触发 QueueFull）、workflow（多模型中间步）。
"""
import asyncio
import base64
import hashlib
import hmac
import json
import sys
import time
import types
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request
from starlette.responses import Response

import database
import error_reports
import events as events_mod
import workflow
from dependencies import get_current_user, require_admin
from routers import broadcast as bc
from routers import forum as forum_router
from routers import pair as pair_router
from routers import recruitment as rec_router
from routers import security as security_router
from routers import system as system_router
from routers import tools as tools_router
from services import security_headers as sh
from services import tool_service


async def _receive():
    return {"type": "http.request", "body": b"", "more_body": False}


def _request(path="/", headers=None, scheme="http", client=("127.0.0.1", 1)):
    return Request({
        "type": "http", "method": "GET", "path": path,
        "headers": headers or [], "query_string": b"", "scheme": scheme,
        "server": ("testserver", 443 if scheme == "https" else 80), "client": client,
    }, receive=_receive)


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "misc.sqlite")
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    database.get_conn().close()


# ---------------------------------------------------------------------------
# routers/tools
# ---------------------------------------------------------------------------
@pytest.fixture
def tools_client(monkeypatch):
    app = FastAPI()
    app.include_router(tools_router.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": "alice"}
    return TestClient(app)


def test_answerbook_endpoint_delegates(tools_client, monkeypatch):
    monkeypatch.setattr(
        tool_service, "ask_answerbook",
        lambda q: {"code": 0, "msg": "ok", "data": {"question": q, "answer": "顺其自然"}},
    )
    r = tools_client.get("/v1/tools/answerbook", params={"question": "要不要继续"})
    assert r.status_code == 200 and r.json()["data"]["answer"] == "顺其自然"


def test_date_diff_endpoint_delegates(tools_client, monkeypatch):
    monkeypatch.setattr(
        tool_service, "date_diff",
        lambda s, e: {"code": 0, "msg": "ok", "data": {"days": 1}},
    )
    r = tools_client.post("/v1/tools/date-diff", json={
        "start_date": "2026-01-01 00:00:00", "end_date": "2026-01-02 00:00:00",
    })
    assert r.status_code == 200 and r.json()["data"]["days"] == 1


def test_random_image_redirects(tools_client, monkeypatch):
    monkeypatch.setattr(
        tool_service, "resolve_random_image",
        lambda: {"kind": "redirect", "url": "https://img.test/a.jpg"},
    )
    r = tools_client.get("/v1/tools/random-image", follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"] == "https://img.test/a.jpg"


def test_random_image_serves_bytes(tools_client, monkeypatch):
    monkeypatch.setattr(
        tool_service, "resolve_random_image",
        lambda: {"kind": "image", "content": b"RAWIMAGE", "content_type": "image/png"},
    )
    r = tools_client.get("/v1/tools/random-image")
    assert r.status_code == 200
    assert r.content == b"RAWIMAGE" and r.headers["content-type"] == "image/png"


def test_avatar_serves_remote_bytes(tools_client, monkeypatch):
    monkeypatch.setattr(tool_service, "build_gravatar", lambda e, s, d: {"url": "https://g/x"})
    monkeypatch.setattr(tool_service, "fetch_remote_image", lambda url, timeout=4: b"AVATAR")
    r = tools_client.get("/v1/tools/avatar", params={"email": "a@b.com"})
    assert r.status_code == 200
    assert r.content == b"AVATAR" and r.headers["content-type"] == "image/jpeg"


def test_wallpaper_download_sets_attachment(tools_client, monkeypatch):
    monkeypatch.setattr(
        tool_service, "wallpaper_download",
        lambda: (b"IMG", "image/jpeg", "bing-wallpaper-2026-11-15.jpg"),
    )
    r = tools_client.get("/v1/tools/wallpaper/download")
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    assert r.content == b"IMG"


# ---------------------------------------------------------------------------
# routers/broadcast
# ---------------------------------------------------------------------------
def test_unregister_unknown_user_is_noop():
    bc._broadcast_streams.clear()
    asyncio.run(bc._broadcast_unregister("nobody", "token"))
    assert bc._broadcast_streams == {}


@pytest.fixture
def bc_client(db, monkeypatch):
    bc._broadcast_streams.clear()
    monkeypatch.setattr(bc, "verify_token", lambda t: {"username": "alice"} if t == "good" else None)
    monkeypatch.setattr(bc, "get_user", lambda u: {"username": u, "role": "admin"})
    app = FastAPI()
    app.include_router(bc.router)
    app.dependency_overrides[require_admin] = lambda: {"username": "admin", "role": "admin"}
    app.dependency_overrides[get_current_user] = lambda: {"username": "admin", "role": "admin"}
    yield TestClient(app)
    bc._broadcast_streams.clear()


def test_admin_broadcast_survives_log_failure(bc_client, monkeypatch):
    monkeypatch.setattr(database, "create_broadcast", lambda *a, **k: 7)
    monkeypatch.setattr(bc, "_broadcast_push", lambda *a, **k: asyncio.sleep(0, result=0))
    monkeypatch.setattr(database, "add_user_log", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("log down")))
    r = bc_client.post("/v1/admin/broadcast", json={"message": "通知", "level": "info", "target": "all"})
    assert r.status_code == 200 and r.json()["ok"] is True


def test_broadcast_subscribe_rejects_bad_header(bc_client):
    r = bc_client.get("/v1/broadcast/subscribe", headers={"Authorization": "Token abc"})
    assert r.status_code == 401
    assert "格式错误" in r.json()["detail"]


def test_broadcast_stream_replays_and_pushes(bc_client, monkeypatch):
    monkeypatch.setattr(
        database, "get_broadcasts",
        lambda user_id, after_id=0: [{"id": 3, "message": "历史"}],
    )

    async def scenario():
        response = await bc.broadcast_subscribe(
            _request("/v1/broadcast/subscribe",
                     headers=[(b"authorization", b"Bearer good")],
                     client=("127.0.0.1", 1)),
            authorization="Bearer good",
            **{"last_event_id": "not-a-number", "token": None},
        )
        agen = response.body_iterator
        first = await agen.__anext__()    # hello
        second = await agen.__anext__()   # 历史重放
        # 推一条实时消息后读取
        user_id = next(iter(bc._broadcast_streams))
        queue = next(iter(bc._broadcast_streams[user_id].values()))
        await queue.put({"id": 4, "message": "实时"})
        third = await agen.__anext__()
        await agen.aclose()
        return first, second, third

    first, second, third = asyncio.run(scenario())
    assert "hello" in first
    assert '"历史"' in second and "id: 3" in second
    assert '"实时"' in third and "id: 4" in third


def test_broadcast_stream_heartbeat(bc_client, monkeypatch):
    monkeypatch.setattr(database, "get_broadcasts", lambda user_id, after_id=0: [])

    async def fake_wait_for(coro, timeout=None):
        coro.close()
        raise asyncio.TimeoutError()

    async def scenario():
        response = await bc.broadcast_subscribe(
            _request("/v1/broadcast/subscribe",
                     headers=[(b"authorization", b"Bearer good")],
                     client=("127.0.0.1", 1)),
            authorization="Bearer good",
            **{"last_event_id": "0", "token": None},
        )
        agen = response.body_iterator
        await agen.__anext__()          # hello
        chunk = await agen.__anext__()  # ping（超时分支）
        await agen.aclose()
        return chunk

    monkeypatch.setattr(
        bc, "asyncio", SimpleNamespace(wait_for=fake_wait_for, TimeoutError=asyncio.TimeoutError, Queue=asyncio.Queue)
    )
    assert "event: ping" in asyncio.run(scenario())


# ---------------------------------------------------------------------------
# error_reports
# ---------------------------------------------------------------------------
def test_write_report_survives_unwritable_dir(tmp_path, monkeypatch):
    broken = tmp_path / "as-file"
    broken.write_text("x", encoding="utf-8")     # 作为目录使用时 mkdir 会失败
    monkeypatch.setattr(error_reports, "ERROR_REPORT_DIR", broken / "sub")
    report_id = error_reports._write_error_report(RuntimeError("boom"), source="test")
    assert report_id and len(report_id) == 12


def test_global_exception_handler_logs_to_stdout_when_file_unwritable(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(error_reports, "ERROR_REPORT_DIR", tmp_path)
    (tmp_path / "as-file").write_text("x", encoding="utf-8")
    monkeypatch.setattr(error_reports, "ERROR_LOG_FILE", tmp_path / "as-file" / "unreachable.log")
    monkeypatch.setattr(error_reports.sys, "__excepthook__", lambda *a: None)

    try:
        raise ValueError("uncaught")
    except ValueError:
        info = sys.exc_info()
        error_reports.global_exception_handler(*info)

    out = capsys.readouterr().out
    assert "FATAL: 无法写入错误日志文件" in out


def test_thread_exception_handler_records_thread_name(tmp_path, monkeypatch):
    captured = {}
    monkeypatch.setattr(
        error_reports, "_write_error_report",
        lambda exc, source=None, stack=None, context=None: captured.update({"source": source}),
    )

    class _Thread:
        name = "worker-1"

    try:
        raise RuntimeError("thread boom")
    except RuntimeError:
        info = sys.exc_info()
        error_reports.global_thread_exception_handler(
            SimpleNamespace(exc_type=info[0], exc_value=info[1], exc_traceback=info[2], thread=_Thread())
        )
    assert captured["source"] == "thread:worker-1"


# ---------------------------------------------------------------------------
# services/security_headers
# ---------------------------------------------------------------------------
async def _run_middleware(monkeypatch, *, headers_env, scheme="http"):
    for key, value in headers_env.items():
        monkeypatch.setenv(key, value)
    middleware = sh.SecurityHeadersMiddleware(app=lambda scope, receive, send: None)
    return await middleware.dispatch(_request("/", scheme=scheme), lambda request: _resp())


async def _resp():
    return Response("ok")


def test_env_flag_and_list_defaults(monkeypatch):
    monkeypatch.delenv("SOME_FLAG", raising=False)
    assert sh._env_flag("SOME_FLAG", default=True) is True
    assert sh._env_flag("SOME_FLAG", default=False) is False
    monkeypatch.setenv("SOME_LIST", "  a   b  ")
    assert sh._env_list("SOME_LIST", ["x"]) == ["a", "b"]
    monkeypatch.delenv("SOME_LIST", raising=False)
    assert sh._env_list("SOME_LIST", ["x"]) == ["x"]


def test_middleware_disabled_returns_plain_response(monkeypatch):
    response = asyncio.run(_run_middleware(monkeypatch, headers_env={"SECURITY_HEADERS_ENABLED": "0"}))
    assert "content-security-policy" not in response.headers


def test_middleware_report_only_mode(monkeypatch):
    response = asyncio.run(_run_middleware(monkeypatch, headers_env={
        "SECURITY_HEADERS_ENABLED": "1", "CSP_REPORT_ONLY": "1",
    }))
    assert "content-security-policy-report-only" in response.headers
    assert "content-security-policy" not in response.headers


def test_middleware_https_adds_upgrade_and_hsts(monkeypatch):
    response = asyncio.run(_run_middleware(
        monkeypatch, headers_env={"SECURITY_HEADERS_ENABLED": "1", "CSP_REPORT_ONLY": "0"},
        scheme="https",
    ))
    csp = response.headers["content-security-policy"]
    assert "upgrade-insecure-requests" in csp
    assert response.headers["strict-transport-security"].startswith("max-age=")


def test_middleware_http_has_no_hsts(monkeypatch):
    response = asyncio.run(_run_middleware(
        monkeypatch, headers_env={"SECURITY_HEADERS_ENABLED": "1", "CSP_REPORT_ONLY": "0"},
        scheme="http",
    ))
    assert "strict-transport-security" not in response.headers
    assert "upgrade-insecure-requests" not in response.headers["content-security-policy"]


# ---------------------------------------------------------------------------
# routers/system
# ---------------------------------------------------------------------------
@pytest.fixture
def system_client(monkeypatch):
    app = FastAPI()
    app.include_router(system_router.router)
    return TestClient(app)


def test_system_restart_reports_popen_failure(system_client, tmp_path, monkeypatch):
    entry = tmp_path / "launcher" / "智枢控制台.ps1"
    entry.parent.mkdir()
    entry.write_text("# fake", encoding="utf-8")
    monkeypatch.setattr(system_router, "_is_admin_token", lambda auth: True)
    monkeypatch.setattr(system_router, "LAUNCHER_ENTRY", entry)
    monkeypatch.setattr(
        system_router.subprocess, "Popen",
        lambda *a, **k: (_ for _ in ()).throw(OSError("no launcher")),
    )
    r = system_client.post("/v1/system/restart")
    assert r.status_code == 500
    assert "重启失败" in r.json()["detail"]


def test_system_restart_reports_missing_launcher(system_client, tmp_path, monkeypatch):
    monkeypatch.setattr(system_router, "_is_admin_token", lambda auth: True)
    monkeypatch.setattr(system_router, "LAUNCHER_ENTRY", tmp_path / "absent" / "智枢控制台.ps1")
    r = system_client.post("/v1/system/restart")
    assert r.status_code == 500
    assert "启动器不存在" in r.json()["detail"]


def test_client_error_uses_token_username(system_client, db, monkeypatch):
    monkeypatch.setattr(system_router, "verify_token", lambda t: {"username": "alice"} if t == "good" else None)
    monkeypatch.setattr(system_router, "get_user", lambda u: {"username": u, "role": "user"})
    seen = {}
    monkeypatch.setattr(
        system_router, "_write_error_report",
        lambda message, source=None, stack=None, context=None: seen.update(context) or "rid",
    )
    monkeypatch.setattr(database, "add_user_log", lambda *a, **k: None)
    r = system_client.post(
        "/v1/client/error",
        json={"message": "前端崩了", "source": "ui", "stack": "trace"},
        headers={"Authorization": "Bearer good"},
    )
    assert r.status_code == 200 and r.json()["ok"] is True
    assert seen["user"] == "alice"


# ---------------------------------------------------------------------------
# routers/recruitment / pair / security
# ---------------------------------------------------------------------------
def test_submission_buckets_pruned_when_overflow(monkeypatch):
    now = time.monotonic()
    monkeypatch.setattr(rec_router, "_SUBMISSION_MAX_BUCKETS", 3)
    rec_router._submission_attempts.clear()
    for i in range(4):
        rec_router._submission_attempts[f"ip{i}"] = [now]     # 近期，不会被过期清理
    rec_router._submission_attempts["stale"] = [now - 10_000]  # 过期桶，应被逐条清理
    assert rec_router._allow_submission("fresh") is True
    assert "stale" not in rec_router._submission_attempts
    assert len(rec_router._submission_attempts) == 1


def test_pair_downloads_404_when_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(pair_router, "PAIR_DIR", tmp_path)
    app = FastAPI()
    app.include_router(pair_router.router)
    client = TestClient(app)
    for path in (
        "/pair/android/setup_android.sh",
        "/pair/ios/crypto_web.js",
        "/pair/ios/client.js",
        "/pair/ios/setup.js",
    ):
        r = client.get(path)
        assert r.status_code == 404, path


def test_security_flag_default(monkeypatch):
    monkeypatch.delenv("SOME_SEC_FLAG", raising=False)
    assert security_router._flag("SOME_SEC_FLAG", default=True) is True


def test_security_overview_flags_fail_and_warn(monkeypatch):
    app = FastAPI()
    app.include_router(security_router.router)
    app.dependency_overrides[require_admin] = lambda: {"username": "admin", "role": "admin"}
    client = TestClient(app)

    monkeypatch.setenv("SECURITY_HEADERS_ENABLED", "0")
    body = client.get("/v1/admin/security/overview").json()
    header_check = next(c for c in body["checks"] if c["id"] == "headers")
    assert header_check["status"] == "fail"

    monkeypatch.setenv("SECURITY_HEADERS_ENABLED", "1")
    monkeypatch.setenv("CSP_REPORT_ONLY", "1")
    body = client.get("/v1/admin/security/overview").json()
    header_check = next(c for c in body["checks"] if c["id"] == "headers")
    assert header_check["status"] == "warn"


# ---------------------------------------------------------------------------
# slide_captcha
# ---------------------------------------------------------------------------
def test_verify_slide_token_rejects_malformed_payload(monkeypatch):
    import slide_captcha as sc

    monkeypatch.setattr(sc, "SLIDE_SECRET", "secret")
    payload_b64 = "!!!not-base64!!!"
    signature = hmac.new(b"secret", payload_b64.encode(), hashlib.sha256).hexdigest()
    assert sc.verify_slide_token(f"{payload_b64}.{signature}") is False


# ---------------------------------------------------------------------------
# routers/forum
# ---------------------------------------------------------------------------
def test_forum_favorite_missing_post_404(db, monkeypatch):
    app = FastAPI()
    app.include_router(forum_router.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": "alice"}
    client = TestClient(app)
    r = client.post("/v1/forum/posts/999/favorite")
    assert r.status_code == 404


def test_forum_treehole_reply_missing_404(db, monkeypatch):
    monkeypatch.setattr(forum_router, "_require_no_profanity", lambda text, where: None)
    app = FastAPI()
    app.include_router(forum_router.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": "alice"}
    client = TestClient(app)
    r = client.post("/v1/forum/treeholes/999/replies", json={"content": "回复"})
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# events
# ---------------------------------------------------------------------------
def test_subscribe_breaks_when_history_exceeds_queue():
    bus = events_mod.EventBus()
    bus.history = [{"type": "x", "id": i} for i in range(520)]
    q = bus.subscribe()
    assert q.qsize() == 500
    bus.unsubscribe(q)
    assert q not in bus.subscribers


# ---------------------------------------------------------------------------
# workflow
# ---------------------------------------------------------------------------
def test_run_multi_uses_detail_prompt_for_middle_model(monkeypatch):
    prompts = []

    def fake_call(model_key, prompt, timeout=180):
        prompts.append(prompt)
        return f"{model_key}-结果"

    monkeypatch.setattr(workflow, "_call_model", fake_call)
    out = workflow._run_multi("怎么做", ["qwen", "llama", "deepseek"])
    assert out["models"] == ["qwen", "llama", "deepseek"]
    assert out["answer"]
    assert len(prompts) == 3
    assert "细节补充专家" in prompts[1]
    assert "最终优化专家" in prompts[2]
