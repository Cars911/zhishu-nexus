"""Copilot 的 ReAct 循环与人机协同审批（挂起 / 唤醒）。

核心机制（也是本模块存在的原因）：
1. 模型要调高危工具时，**不在这里阻塞线程**，而是生成一个 ``task_id``，
   把 ``asyncio.Event`` 登记进 ``_PENDING``，然后 ``await event.wait()``；
2. ``POST /v1/agent/copilot/approve`` 带着 ``task_id`` 调 ``resolve()``：
   写入决定 → ``event.set()`` → 被挂起的那个 SSE 协程立刻继续；
3. 最多等 ``APPROVAL_TIMEOUT_SECONDS``（默认 60s）；超时按「拒绝」处理并清掉登记，
   避免用户关掉页面后协程永久占着 SSE 连接。

注意：``_PENDING`` 是**进程内**状态。单 worker 部署（本项目当前就是）够用；
将来要多 worker，需要把 event 换成 Redis pub/sub 或数据库轮询——不要直接假设它跨进程。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from config import Config
from services import http_session
from services import copilot_tools
from upstream_transport import requests_transport_kwargs

import requests

logger = logging.getLogger(__name__)

MAX_ITERATIONS = 5
APPROVAL_TIMEOUT_SECONDS = 60.0
VALID_MODES = ("auto", "manual", "smart")

SYSTEM_PROMPT = (
    "你是「智枢」侧边栏里的执行型 Agent。可以调用工具真正完成任务，而不是只给建议。\n"
    "规则：\n"
    "1. 先用一句中文说明你打算做什么（会展示给用户看），再调用工具；\n"
    "2. 一次只做必要的事，工具返回后判断是否还需要继续；\n"
    "3. 全部做完后，用中文给出最终答复，不要复述工具原始 JSON；\n"
    "4. 如果用户拒绝了某个高危操作，就换个不需要该操作的办法，或直接说明做不到。"
)

Emit = Callable[[dict[str, Any]], Awaitable[None]]


@dataclass
class PendingApproval:
    task_id: str
    tool_name: str
    args: dict[str, Any]
    uid: str = ""
    event: asyncio.Event = field(default_factory=asyncio.Event)
    decision: bool | None = None
    created_at: float = field(default_factory=time.time)


_PENDING: dict[str, PendingApproval] = {}
_LOCK = asyncio.Lock()


# ------------------------------------------------------------ 挂起 / 唤醒

async def park(
    task_id: str,
    tool_name: str,
    args: dict[str, Any],
    uid: str = "",
) -> PendingApproval:
    """登记一次待审批请求（幂等：同 task_id 重复登记返回旧的）。"""
    async with _LOCK:
        existing = _PENDING.get(task_id)
        if existing is not None:
            return existing
        approval = PendingApproval(
            task_id=task_id,
            tool_name=tool_name,
            args=dict(args or {}),
            uid=str(uid or ""),
        )
        _PENDING[task_id] = approval
        return approval


async def wait_decision(task_id: str, timeout: float = APPROVAL_TIMEOUT_SECONDS) -> bool | None:
    """挂起直到有人点同意/拒绝；超时/取消都会清掉登记。"""
    async with _LOCK:
        approval = _PENDING.get(task_id)
    if approval is None:
        return None
    try:
        await asyncio.wait_for(approval.event.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        async with _LOCK:
            _PENDING.pop(task_id, None)
        logger.info("copilot 审批超时 task=%s tool=%s", task_id, approval.tool_name)
        return None
    except asyncio.CancelledError:
        # 浏览器关页 / 前端点「停止」时 SSE 任务被取消；必须注销，
        # 否则审批会一直占着 _PENDING，直到 60 秒超时才释放。
        async with _LOCK:
            _PENDING.pop(task_id, None)
        logger.info("copilot 审批取消 task=%s tool=%s", task_id, approval.tool_name)
        raise
    return approval.decision


async def resolve(task_id: str, approved: bool, uid: str | None = None) -> bool:
    """唤醒等待中的协程。返回 False 表示不存在、已过期或不属于该用户。"""
    async with _LOCK:
        approval = _PENDING.get(task_id)
        if approval is None:
            return False
        # 没登记 uid 的旧调用（测试 / 内部调用）保持兼容；一旦登记了，
        # 只能由发起任务的那个账号审批，避免别处拿到 task_id 就能放行高危工具。
        if uid is not None and approval.uid and str(uid) != approval.uid:
            return False
        _PENDING.pop(task_id, None)
    approval.decision = bool(approved)
    approval.event.set()
    return True


async def discard(task_id: str) -> None:
    """取消一个尚未进入 wait_decision 的审批（例如 emit 阶段被取消）。"""
    async with _LOCK:
        _PENDING.pop(task_id, None)


def pending_count() -> int:
    return len(_PENDING)


async def clear_pending() -> None:
    """测试用：把所有挂起的请求按「拒绝」放行，避免用例互相污染。"""
    async with _LOCK:
        items = list(_PENDING.values())
        _PENDING.clear()
    for approval in items:
        approval.decision = False
        approval.event.set()


# ------------------------------------------------------------ 模型调用

@dataclass(frozen=True)
class ModelProvider:
    name: str
    endpoint: str
    api_key: str
    model: str


def _model_providers() -> list[ModelProvider]:
    """按「LongCat 主线路 → DeepSeek 备用」返回可用模型线路。

    Copilot 原来只直连 DEEPSEEK_ENDPOINT；当 SCNet 的 Token Plan 到期时，
    整条侧边栏会被一个 HTTPError 打穿。LongCat 的配置存在但历史 .env 用的是
    已经失效的域名，所以这里只把真正有 endpoint + key 的线路列为候选。
    """
    providers: list[ModelProvider] = []
    longcat_endpoint = (getattr(Config, "LONGCAT_ENDPOINT", "") or "").strip()
    longcat_key = (getattr(Config, "LONGCAT_API_KEY", "") or "").strip()
    if longcat_endpoint and longcat_key:
        providers.append(
            ModelProvider(
                name="longcat",
                endpoint=longcat_endpoint,
                api_key=longcat_key,
                model=(getattr(Config, "LONGCAT_MODEL", "") or "").strip(),
            )
        )

    deepseek_key = (getattr(Config, "DEEPSEEK_API_KEY", "") or "").strip()
    if deepseek_key or "127.0.0.1" in (Config.DEEPSEEK_ENDPOINT or ""):
        providers.append(
            ModelProvider(
                name="deepseek",
                endpoint=Config.DEEPSEEK_ENDPOINT,
                api_key=deepseek_key,
                model=Config.DEEPSEEK_MODEL,
            )
        )
    return providers


def _llm_tool_round(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
    """非流式调用一次模型，返回 ``{"content": str, "tool_calls": list}``。

    单独抽出来是为了让测试能直接 monkeypatch 掉，不用起假上游。
    主线路失败会自动尝试备用线路，避免一个过期的订阅把整个 Copilot 打死。
    """
    providers = _model_providers()
    if not providers:
        return {"content": "[错误] 未配置可用的模型线路（LONGCAT_* 或 DEEPSEEK_*）", "tool_calls": []}

    payload_base: dict[str, Any] = {
        "messages": messages,
        "stream": False,
        "temperature": 0.3,
        "max_tokens": 2048,
    }
    if tools:
        payload_base["tools"] = tools
        payload_base["tool_choice"] = "auto"

    failures: list[str] = []
    for provider in providers:
        headers = {"Content-Type": "application/json"}
        if provider.api_key:
            headers["Authorization"] = f"Bearer {provider.api_key}"
        payload = {**payload_base, "model": provider.model}
        try:
            resp = http_session.post(
                provider.endpoint,
                headers=headers,
                json=payload,
                timeout=120,
                **requests_transport_kwargs(),
            )
            resp.encoding = "utf-8"
            if resp.status_code >= 400:
                body = (resp.text or "")[:240].replace("\n", " ")
                failures.append(f"{provider.name}: HTTP {resp.status_code}")
                logger.warning(
                    "copilot 模型线路失败 provider=%s status=%s body=%s",
                    provider.name,
                    resp.status_code,
                    body,
                )
                continue
            data = resp.json()
            if isinstance(data, dict) and data.get("error"):
                failures.append(f"{provider.name}: {data.get('error')}")
                logger.warning("copilot 模型线路返回错误 provider=%s error=%s", provider.name, data.get("error"))
                continue
            message = ((data.get("choices") or [{}])[0] or {}).get("message") or {}
            return {
                "content": str(message.get("content") or "").strip(),
                "tool_calls": message.get("tool_calls") or [],
            }
        except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
            failures.append(f"{provider.name}: {type(exc).__name__}")
            logger.warning(
                "copilot 模型线路异常 provider=%s type=%s detail=%s",
                provider.name,
                type(exc).__name__,
                str(exc)[:240],
            )

    detail = "；".join(failures[:3]) or "未知原因"
    raise RuntimeError(f"模型服务暂时不可用，请稍后重试（{detail}）")


# ------------------------------------------------------------ ReAct 循环

def _needs_approval(mode: str, spec: copilot_tools.ToolSpec | None) -> bool:
    if spec is None:
        return False        # 未知工具直接返回错误给模型，不需要人点
    if mode == "manual":
        return True
    # requires_approval=True 是硬闸门：即使调用方选了 auto，也不能绕过高危确认。
    return bool(spec.requires_approval)


def _tool_message(call: dict[str, Any], payload: str) -> dict[str, Any]:
    return {
        "role": "tool",
        "tool_call_id": call.get("id") or "",
        "content": payload,
    }


def _observation_text(payload: str) -> tuple[bool, str]:
    try:
        data = json.loads(payload)
    except (TypeError, ValueError):
        return True, payload[:300]
    ok = bool(data.get("ok", True))
    if ok:
        detail = data.get("message") or data.get("url") or data.get("deleted")
        return True, "执行成功" + (f"：{detail}" if detail not in (None, "") else "")
    return False, f"执行失败：{data.get('error') or '未知原因'}"


async def run_agent(query: str, mode: str, uid: str, emit: Emit) -> None:
    """跑完一次 Copilot 任务：边跑边把事件推给调用方（SSE 里就是 yield）。"""
    mode = mode if mode in VALID_MODES else "smart"
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": query},
    ]
    tools = copilot_tools.tool_schemas()
    tools_used: list[str] = []
    total_tools = 0

    for _ in range(MAX_ITERATIONS):
        message = await asyncio.to_thread(_llm_tool_round, messages, tools)
        content = str(message.get("content") or "").strip()
        tool_calls = list(message.get("tool_calls") or [])

        if content:
            await emit({"type": "thought", "content": content})
        if not tool_calls:
            await emit({"type": "content", "content": content or "（模型没有返回内容）"})
            break

        # 把这一轮模型的自然语言也放进上下文，保持多轮一致
        messages.append({"role": "assistant", "content": content, "tool_calls": tool_calls})

        for call in tool_calls:
            fn = (call or {}).get("function") or {}
            name = str(fn.get("name") or "")
            args = copilot_tools.parse_arguments(fn.get("arguments"))
            spec = copilot_tools.get_spec(name)
            label = spec.label if spec else name

            await emit({"type": "action", "content": f"调用{label}", "tool_name": name, "args": args})

            if _needs_approval(mode, spec):
                task_id = uuid.uuid4().hex
                await park(task_id, name, args, uid=uid)
                try:
                    await emit(
                        {
                            "type": "approval_required",
                            "task_id": task_id,
                            "tool_name": name,
                            "tool_label": label,
                            "args": json.dumps(args, ensure_ascii=False),
                            "timeout": APPROVAL_TIMEOUT_SECONDS,
                        }
                    )
                    decision = await wait_decision(task_id)
                except asyncio.CancelledError:
                    # SSE 在 emit 与 wait 之间断开时也要清理，避免 task_id 悬挂。
                    await discard(task_id)
                    raise
                if not decision:
                    reason = "用户拒绝了这个操作" if decision is False else "等待审批超时，已按拒绝处理"
                    await emit({"type": "observation", "content": reason, "ok": False})
                    messages.append(_tool_message(call, json.dumps({"ok": False, "error": reason}, ensure_ascii=False)))
                    continue
                await emit({"type": "observation", "content": "已获得人工批准", "ok": True})

            payload = await copilot_tools.run_tool(name, args, {"uid": uid, "mode": mode})
            ok, text = _observation_text(payload)
            await emit({"type": "observation", "content": text, "ok": ok, "tool_name": name})
            messages.append(_tool_message(call, payload))
            total_tools += 1
            if label not in tools_used:
                tools_used.append(label)
    else:
        await emit(
            {
                "type": "error",
                "content": f"已达到 {MAX_ITERATIONS} 轮工具调用上限，先停在这里，可以再发一次让我继续。",
            }
        )

    await emit({"type": "summary", "total_tools": total_tools, "tools_used": tools_used})
