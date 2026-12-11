"""Copilot 侧边栏：ReAct 循环 + 人机协同审批的测试。

不碰真模型、不碰真工具：
* ``copilot_agent._llm_tool_round`` 被替换成「按剧本返回」的假模型；
* ``copilot_tools.run_tool`` 被替换成记录调用次数的假工具。

重点验证三件事：
1. 单次 / 多次工具调用能把 thought→action→observation→content→summary 串起来；
2. 第 5 轮还没收尾就熔断，不能无限循环；
3. 高危工具会真的**挂起**（endpoint 发出 approval_required），
   只有 ``/approve`` 才会唤醒；拒绝时把「用户拒绝了」写回模型上下文。
"""
from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

import auth
from services import copilot_agent, copilot_tools
from routers import copilot as copilot_router


def _call(name: str, args: dict, call_id: str = "call_1") -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
    }


def _script(*rounds):
    """按顺序返回剧本里的模型输出，用完之后一直返回最后一条。"""
    queue = list(rounds)

    def _fake(messages, tools):
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return _fake


class _ToolSpy:
    def __init__(self, payload=None):
        self.calls: list[tuple[str, dict]] = []
        self.payload = payload or json.dumps({"ok": True, "message": "执行成功"}, ensure_ascii=False)

    async def __call__(self, name, args, ctx=None):
        self.calls.append((name, args))
        return self.payload


def _collect():
    events: list[dict] = []

    async def emit(event):
        events.append(event)

    return events, emit


# ----------------------------------------------------------------- 基本循环

def test_llm_falls_back_when_primary_subscription_expired(monkeypatch):
    monkeypatch.setattr(copilot_agent.Config, "LONGCAT_ENDPOINT", "https://longcat.test/v1/chat/completions")
    monkeypatch.setattr(copilot_agent.Config, "LONGCAT_API_KEY", "k-longcat")
    monkeypatch.setattr(copilot_agent.Config, "LONGCAT_MODEL", "LongCat-2.5")
    monkeypatch.setattr(copilot_agent.Config, "DEEPSEEK_ENDPOINT", "https://deepseek.test/v1/chat/completions")
    monkeypatch.setattr(copilot_agent.Config, "DEEPSEEK_API_KEY", "k-deepseek")
    monkeypatch.setattr(copilot_agent.Config, "DEEPSEEK_MODEL", "deepseek-flash")

    class _Resp:
        def __init__(self, status, payload):
            self.status_code = status
            self._payload = payload
            self.text = json.dumps(payload, ensure_ascii=False)
            self.encoding = "utf-8"

        def json(self):
            return self._payload

    calls = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs["json"]["model"]))
        if len(calls) == 1:
            return _Resp(403, {"error": {"message": "Token Plan subscription is expired"}})
        return _Resp(200, {"choices": [{"message": {"content": "备用线路正常", "tool_calls": []}}]})

    monkeypatch.setattr(copilot_agent.http_session, "post", fake_post)
    result = copilot_agent._llm_tool_round([{"role": "user", "content": "你好"}], [])
    assert result["content"] == "备用线路正常"
    assert [call[0] for call in calls] == [
        "https://longcat.test/v1/chat/completions",
        "https://deepseek.test/v1/chat/completions",
    ]


def test_llm_reports_friendly_error_when_all_lines_fail(monkeypatch):
    monkeypatch.setattr(copilot_agent.Config, "LONGCAT_ENDPOINT", "https://longcat.test/v1/chat/completions")
    monkeypatch.setattr(copilot_agent.Config, "LONGCAT_API_KEY", "k-longcat")
    monkeypatch.setattr(copilot_agent.Config, "DEEPSEEK_ENDPOINT", "https://deepseek.test/v1/chat/completions")
    monkeypatch.setattr(copilot_agent.Config, "DEEPSEEK_API_KEY", "k-deepseek")

    class _Resp:
        status_code = 403
        text = '{"error":{"message":"expired"}}'
        encoding = "utf-8"

        def json(self):
            return {}

    monkeypatch.setattr(copilot_agent.http_session, "post", lambda *args, **kwargs: _Resp())
    with pytest.raises(RuntimeError, match="模型服务暂时不可用"):
        copilot_agent._llm_tool_round([{"role": "user", "content": "你好"}], [])


def test_single_tool_call_then_final_answer(monkeypatch):
    monkeypatch.setattr(
        copilot_agent,
        "_llm_tool_round",
        _script(
            {"content": "我需要查一下天气", "tool_calls": [_call("get_weather", {"city": "深圳"})]},
            {"content": "深圳今天晴，26 度。", "tool_calls": []},
        ),
    )
    spy = _ToolSpy()
    monkeypatch.setattr(copilot_agent.copilot_tools, "run_tool", spy)
    events, emit = _collect()

    asyncio.run(copilot_agent.run_agent("深圳天气", "smart", "NX_abcdefgh12345678", emit))

    types = [e["type"] for e in events]
    assert types[0] == "thought"
    assert "action" in types and "observation" in types
    assert events[-2] == {"type": "content", "content": "深圳今天晴，26 度。"}
    assert events[-1] == {"type": "summary", "total_tools": 1, "tools_used": ["天气查询"]}
    assert [c[0] for c in spy.calls] == ["get_weather"]


def test_two_tool_calls_in_one_round(monkeypatch):
    monkeypatch.setattr(
        copilot_agent,
        "_llm_tool_round",
        _script(
            {
                "content": "先搜资料再写作文",
                "tool_calls": [
                    _call("web_search", {"query": "环保"}, "call_a"),
                    _call("write_essay", {"topic": "环保"}, "call_b"),
                ],
            },
            {"content": "写完了", "tool_calls": []},
        ),
    )
    spy = _ToolSpy()
    monkeypatch.setattr(copilot_agent.copilot_tools, "run_tool", spy)
    events, emit = _collect()

    asyncio.run(copilot_agent.run_agent("写篇环保作文", "auto", "NX_abcdefgh12345678", emit))

    summary = events[-1]
    assert summary["type"] == "summary"
    assert summary["total_tools"] == 2
    assert summary["tools_used"] == ["联网搜索", "作文生成"]
    assert [c[0] for c in spy.calls] == ["web_search", "write_essay"]


def test_iteration_cap_breaks_runaway_loop(monkeypatch):
    monkeypatch.setattr(
        copilot_agent,
        "_llm_tool_round",
        lambda messages, tools: {
            "content": "再查一次",
            "tool_calls": [_call("web_search", {"query": "again"})],
        },
    )
    spy = _ToolSpy()
    monkeypatch.setattr(copilot_agent.copilot_tools, "run_tool", spy)
    events, emit = _collect()

    asyncio.run(copilot_agent.run_agent("死循环", "auto", "NX_abcdefgh12345678", emit))

    assert len(spy.calls) == copilot_agent.MAX_ITERATIONS == 5
    errors = [e for e in events if e["type"] == "error"]
    assert errors and "5 轮" in errors[0]["content"]
    assert events[-1]["type"] == "summary"


# ----------------------------------------------------------------- 审批语义

@pytest.mark.parametrize(
    "mode,expected",
    [("auto", True), ("manual", True), ("smart", True)],
)
def test_high_risk_tool_needs_approval_by_mode(mode, expected):
    """requires_approval=True 是硬闸门，连 auto 也不能绕过。"""
    spec = copilot_tools.get_spec("run_python")
    assert copilot_agent._needs_approval(mode, spec) is expected


@pytest.mark.parametrize("mode,expected", [("auto", False), ("manual", True), ("smart", False)])
def test_safe_tool_only_asks_in_manual_mode(mode, expected):
    spec = copilot_tools.get_spec("write_essay")
    assert copilot_agent._needs_approval(mode, spec) is expected


def test_reject_tells_model_and_skips_tool(monkeypatch):
    monkeypatch.setattr(
        copilot_agent,
        "_llm_tool_round",
        _script(
            {"content": "要跑一段代码", "tool_calls": [_call("run_python", {"code": "print(1)"})]},
            {"content": "那我换个办法", "tool_calls": []},
        ),
    )
    spy = _ToolSpy()
    monkeypatch.setattr(copilot_agent.copilot_tools, "run_tool", spy)

    async def _reject(task_id, timeout=None):
        return False

    monkeypatch.setattr(copilot_agent, "wait_decision", _reject)
    events, emit = _collect()

    asyncio.run(copilot_agent.run_agent("跑代码", "smart", "NX_abcdefgh12345678", emit))

    assert spy.calls == []          # 拒绝了就绝不执行
    rejected = [e for e in events if e["type"] == "observation" and e.get("ok") is False]
    assert rejected and "用户拒绝" in rejected[0]["content"]
    assert events[-1]["total_tools"] == 0


def test_approval_suspends_then_resolve_wakes(monkeypatch):
    """核心：run_agent 会真的停在 wait_decision 上，直到 resolve 被调用。"""
    monkeypatch.setattr(
        copilot_agent,
        "_llm_tool_round",
        _script(
            {"content": "跑一段代码", "tool_calls": [_call("run_python", {"code": "print(2)"})]},
            {"content": "执行完了", "tool_calls": []},
        ),
    )
    spy = _ToolSpy(json.dumps({"ok": True, "message": "输出：2"}, ensure_ascii=False))
    monkeypatch.setattr(copilot_agent.copilot_tools, "run_tool", spy)
    asyncio.run(copilot_agent.clear_pending())
    events, emit = _collect()

    async def _scenario():
        task = asyncio.create_task(copilot_agent.run_agent("跑代码", "smart", "NX_abcdefgh12345678", emit))
        for _ in range(100):                       # 等它挂起（最多 1s）
            if copilot_agent.pending_count() == 1:
                break
            await asyncio.sleep(0.01)
        assert copilot_agent.pending_count() == 1, "应该有一个审批挂在等待"

        approval_event = [e for e in events if e["type"] == "approval_required"]
        assert approval_event and approval_event[0]["tool_name"] == "run_python"
        task_id = approval_event[0]["task_id"]

        assert await copilot_agent.resolve(task_id, True) is True
        await asyncio.wait_for(task, timeout=3)

    asyncio.run(_scenario())

    assert [c[0] for c in spy.calls] == ["run_python"]
    assert events[-1]["total_tools"] == 1
    assert any(e["type"] == "observation" and e.get("ok") and "批准" in e["content"] for e in events)


def test_resolve_unknown_task_returns_false():
    async def _run():
        await copilot_agent.clear_pending()
        return await copilot_agent.resolve("0123456789abcdef", True)

    assert asyncio.run(_run()) is False


def test_concurrent_resolve_only_one_wins():
    """并发点两次审批，只有一次能拿到 task，不能重复唤醒。"""
    async def _run():
        await copilot_agent.clear_pending()
        task_id = "b" * 32
        await copilot_agent.park(task_id, "run_python", {"code": "print(1)"})
        waiter = asyncio.create_task(copilot_agent.wait_decision(task_id, timeout=2))
        await asyncio.sleep(0.02)

        results = await asyncio.gather(
            copilot_agent.resolve(task_id, True),
            copilot_agent.resolve(task_id, False),
        )
        assert sorted(results) == [False, True]
        assert await asyncio.wait_for(waiter, timeout=1) is True
        assert copilot_agent.pending_count() == 0

    asyncio.run(_run())


def test_approval_timeout_cleans_pending():
    """60 秒（测试用短超时）到期后必须清掉登记，避免协程泄漏。"""
    async def _run():
        await copilot_agent.clear_pending()
        task_id = "c" * 32
        await copilot_agent.park(task_id, "delete_data", {"conversation_id": 1})
        assert await copilot_agent.wait_decision(task_id, timeout=0.05) is None
        assert copilot_agent.pending_count() == 0

    asyncio.run(_run())


def test_cancel_wait_cleans_pending():
    """前端 abort / 断开 SSE 时，被取消的等待也要注销审批。"""
    async def _run():
        await copilot_agent.clear_pending()
        task_id = "d" * 32
        await copilot_agent.park(task_id, "run_python", {"code": "print(1)"})
        waiter = asyncio.create_task(copilot_agent.wait_decision(task_id, timeout=5))
        await asyncio.sleep(0.02)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert copilot_agent.pending_count() == 0

    asyncio.run(_run())


def test_resolve_rejects_other_user():
    """task_id 只能由发起任务的那个用户审批。"""
    async def _run():
        await copilot_agent.clear_pending()
        task_id = "e" * 32
        await copilot_agent.park(task_id, "run_python", {"code": "print(1)"}, uid="owner")
        assert await copilot_agent.resolve(task_id, True, uid="attacker") is False
        assert copilot_agent.pending_count() == 1
        assert await copilot_agent.resolve(task_id, True, uid="owner") is True
        assert copilot_agent.pending_count() == 0

    asyncio.run(_run())


def test_approval_timeout_is_sixty_seconds():
    assert copilot_agent.APPROVAL_TIMEOUT_SECONDS == 60.0


def test_tool_registry_marks_high_risk_tools():
    registry = copilot_tools.TOOL_REGISTRY
    assert isinstance(registry, copilot_tools.ToolRegistry)
    assert registry.get("run_python").requires_approval is True
    assert registry.get("delete_data").requires_approval is True
    assert registry.get("web_search").requires_approval is False
    assert len(registry.schemas()) == len(registry.specs) >= 6


# ----------------------------------------------------------------- HTTP 接口

@pytest.fixture()
def client():
    import api_gateway

    with TestClient(api_gateway.app) as c:
        yield c


def _token() -> str:
    return auth.create_token("admin123")


def test_endpoint_requires_token(client):
    resp = client.get("/v1/agent/copilot", params={"query": "你好", "mode": "smart"})
    assert resp.status_code == 401


def test_endpoint_rejects_bad_mode(client):
    resp = client.get(
        "/v1/agent/copilot",
        params={"query": "你好", "mode": "turbo", "token": _token()},
    )
    assert resp.status_code == 400
    assert "mode" in resp.json()["detail"]


def test_endpoint_streams_approval_required_and_resumes(client, monkeypatch):
    """endpoint 层：必须真的发出 approval_required，批准后继续跑完。"""
    monkeypatch.setattr(
        copilot_agent,
        "_llm_tool_round",
        _script(
            {"content": "要执行代码", "tool_calls": [_call("run_python", {"code": "print(3)"})]},
            {"content": "好了", "tool_calls": []},
        ),
    )
    spy = _ToolSpy(json.dumps({"ok": True, "message": "输出：3"}, ensure_ascii=False))
    monkeypatch.setattr(copilot_agent.copilot_tools, "run_tool", spy)

    async def _auto_approve(task_id, timeout=None):
        # endpoint 测试里没有第二个线程点按钮：走真正的 resolve 路径（会清掉登记），
        # 这样 pending_count 不会残留，后面的用例才互不污染。
        await copilot_agent.resolve(task_id, True)
        return True

    monkeypatch.setattr(copilot_agent, "wait_decision", _auto_approve)

    events = []
    with client.stream(
        "GET",
        "/v1/agent/copilot",
        params={"query": "跑代码", "mode": "smart", "token": _token()},
    ) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        for line in resp.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))

    types = [e["type"] for e in events]
    assert "approval_required" in types
    approval = next(e for e in events if e["type"] == "approval_required")
    assert approval["tool_name"] == "run_python"
    assert "print(3)" in approval["args"]
    assert types[-1] == "summary"
    assert events[-1]["total_tools"] == 1


def test_endpoint_reports_friendly_model_error(client, monkeypatch):
    def broken(_messages, _tools):
        raise RuntimeError("模型服务暂时不可用，请稍后重试")

    monkeypatch.setattr(copilot_agent, "_llm_tool_round", broken)
    events = []
    with client.stream(
        "GET",
        "/v1/agent/copilot",
        params={"query": "你好", "mode": "smart", "token": _token()},
    ) as resp:
        assert resp.status_code == 200
        for line in resp.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))

    errors = [e for e in events if e["type"] == "error"]
    assert errors
    assert "模型服务暂时不可用" in errors[0]["content"]
    assert events[-1]["type"] == "error"


def test_approve_endpoint_404_for_unknown_task(client):
    resp = client.post(
        "/v1/agent/copilot/approve",
        json={"task_id": "deadbeefdeadbeef", "approved": True},
        headers={"Authorization": f"Bearer {_token()}"},
    )
    assert resp.status_code == 404


def test_e2e_suspend_then_endpoint_approve_resumes(monkeypatch):
    """完整闭环：协程挂起等待 → 调真实 approve 路由处理器唤醒 → 工具恢复执行。

    说明：TestClient 的 ASGI 传输会缓冲 SSE，流未结束前读不到中段事件，
    所以这里在同一事件循环内驱动 ``run_agent`` 任务，唤醒步骤直接调用
    ``/v1/agent/copilot/approve`` 对应的路由处理器（含鉴权归属校验 + resolve），
    不绕开接口代码。
    """
    monkeypatch.setattr(
        copilot_agent,
        "_llm_tool_round",
        _script(
            {"content": "执行一段代码", "tool_calls": [_call("run_python", {"code": "print(7)"})]},
            {"content": "完成", "tool_calls": []},
        ),
    )
    spy = _ToolSpy(json.dumps({"ok": True, "message": "输出：7"}, ensure_ascii=False))
    monkeypatch.setattr(copilot_agent.copilot_tools, "run_tool", spy)
    asyncio.run(copilot_agent.clear_pending())

    token = _token()
    uid = str(auth.verify_token(token)["uid"])
    events, emit = _collect()

    async def _scenario() -> None:
        task = asyncio.create_task(copilot_agent.run_agent("跑代码", "smart", uid, emit))

        # 等后端把审批挂起（最多 2 秒）
        for _ in range(200):
            if copilot_agent.pending_count() == 1:
                break
            await asyncio.sleep(0.01)
        assert copilot_agent.pending_count() == 1, "审批应挂起等待中"

        approval = next((e for e in events if e["type"] == "approval_required"), None)
        assert approval is not None, "应发出 approval_required 事件"
        assert approval["tool_name"] == "run_python"
        task_id = approval["task_id"]

        # 走真实的 approve 路由处理器：鉴权归属校验 + event.set() 唤醒。
        payload = copilot_router.ApprovalRequest(task_id=task_id, approved=True)
        result = await copilot_router.approve(payload, request=None, token=token)
        assert result == {"ok": True, "task_id": task_id, "approved": True}

        await asyncio.wait_for(task, timeout=3)

    asyncio.run(_scenario())

    assert [c[0] for c in spy.calls] == ["run_python"]
    assert events[-1]["type"] == "summary"
    assert copilot_agent.pending_count() == 0


def test_approve_endpoint_wakes_pending(client):
    task_id = "a" * 32
    asyncio.run(copilot_agent.park(task_id, "run_python", {"code": "print(1)"}))

    resp = client.post(
        "/v1/agent/copilot/approve",
        json={"task_id": task_id, "approved": True},
        headers={"Authorization": f"Bearer {_token()}"},
    )
    assert resp.status_code == 200
    assert resp.json()["approved"] is True
    assert copilot_agent.pending_count() == 0
