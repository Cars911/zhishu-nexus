import asyncio

from services import upstream_gate
import contextlib
import json
import logging
import os
import re
import threading

import requests
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import iterate_in_threadpool

import database
from config import Config
from dependencies import get_current_user
from middleware.rate_limit_asgi import shared_quota_service
from upstream_transport import requests_transport_kwargs
from schemas import ChatRequest, ChatResponse, PersonaRequest
from services import chat_tools
from services import imported_rag
from services import past_memory as past_memory_svc
from services import user_memory as user_memory_svc
from services.byok import ByokConfig, ByokError, from_headers as byok_from_headers
from services.robust_ai_adapter import default_adapter

router = APIRouter(tags=["chat"])
logger = logging.getLogger(__name__)

# 中日韩表意文字 + 假名 + 谚文：这些字符大约 1 字 1 Token；
# 英文/代码/符号按 4 字符 1 Token 粗估。只用于「每日 Token 配额」这个
# 粗粒度的成本闸门，不追求与分词器逐字对齐。
from services.token_estimate import CJK_CHAR as _CJK_CHAR  # noqa: F401  向后兼容导出
from services.token_estimate import estimate_tokens  # noqa: F401  向后兼容导出
from services.token_estimate import total_from_usage as _upstream_total_tokens


def _bill_tokens(uid: str | None, *texts: str, upstream_tokens: int = 0) -> int:
    """把一次对话的用量记进每日配额，返回记入的 Token 数。

    为什么要业务侧主动记账：流式响应一旦开始发送，中间件就没机会再补
    ``X-Total-Tokens`` 头，SSE 也不会被当作 JSON 解析——只靠中间件计费的话，
    走 ``/v1/chat/stream`` 的请求在配额里**永远是 0**（这正是本次修的 bug）。
    计费失败只记 warning，绝不让对话本身失败。
    """
    if not uid:
        return 0
    estimated = estimate_tokens(*texts)
    tokens = int(upstream_tokens) if upstream_tokens and upstream_tokens > 0 else estimated
    if tokens != estimated:
        # 上游给了权威数字：顺手记一笔漂移，日后要调估算系数时这就是证据
        logger.info("token 计量：上游 %s / 本地估算 %s", tokens, estimated)
    if tokens <= 0:
        return 0
    try:
        shared_quota_service().record_token_usage(uid, tokens)
    except Exception:  # noqa: BLE001 - 计费是旁路，不能影响对话
        logger.warning("记录 Token 用量失败 uid=%s tokens=%s", uid, tokens, exc_info=True)
        return 0
    return tokens


# ---------------------------------------------------------------------------
#  个性化上下文（Memory + 历史 RAG）注入
#
#  两个开关默认全关：PAST_MEMORY_ENABLED / USER_MEMORY_ENABLED。
#  关着时 _inject_system 原样返回 messages，SSE 与非流式行为零变化；
#  任何检索/抽取异常都就地降级，绝不把 5xx 抛给聊天请求。
# ---------------------------------------------------------------------------
def _context_enabled(uid: str | None, username: str | None = None) -> bool:
    # 记忆按 uid 存，导入上下文按 username 存；二者任一命中都要允许组装上下文。
    owner = username or uid
    if not owner:
        return False
    if uid and (past_memory_svc.enabled() or user_memory_svc.enabled()):
        return True
    try:
        # 外部导入的分享对话 / 历史文件导入都是一份持久的“当前上下文”，
        # 不应依赖两个灰度记忆开关。
        return (
            database.has_imported_context(owner)
            or database.has_imported_conversation(owner)
        )
    except Exception:  # noqa: BLE001 - 上下文探测失败不能影响聊天
        logger.warning("探测导入上下文失败，已按无上下文处理", exc_info=True)
        return False


def _collect_context(message: str, uid: str | None, username: str | None = None) -> list[str]:
    blocks: list[str] = []
    owner = username or uid
    if not owner:
        return blocks
    try:
        imported = database.get_latest_imported_context(owner)
        if imported and imported.get("content"):
            host = imported.get("source_host") or "导入"
            title = imported.get("title") or "导入的对话"
            blocks.append(
                f"【导入的对话上下文｜{host}｜{title}】\n"
                f"{str(imported['content'])[:8000]}"
            )
    except Exception:  # noqa: BLE001 - 导入上下文是旁路能力
        logger.exception("导入上下文注入失败，已降级")
    try:
        history = database.get_latest_imported_conversation(owner)
        if history and history.get("content"):
            title = history.get("conversation_title") or database.HISTORY_IMPORT_TITLE
            blocks.append(
                f"【历史导入对话｜{title}】\n"
                f"{str(history['content'])[:8000]}"
            )
    except Exception:  # noqa: BLE001 - 历史导入是旁路能力
        logger.exception("历史导入对话注入失败，已降级")
    try:
        rag_block = imported_rag.build_context_block(message, owner)
        if rag_block:
            blocks.append(rag_block)
    except Exception:  # noqa: BLE001 - FTS 检索是旁路能力
        logger.exception("导入记忆 FTS 检索注入失败，已降级")
    if uid and user_memory_svc.enabled():
        try:
            block = user_memory_svc.build_memory_prompt(uid)
            if block:
                blocks.append(block)
        except Exception:  # noqa: BLE001 - 记忆是旁路能力
            logger.exception("用户记忆注入失败，已降级")
    if uid and past_memory_svc.enabled():
        try:
            block = past_memory_svc.build_context_block(message, uid)
            if block:
                blocks.append(block)
        except Exception:  # noqa: BLE001 - 检索是旁路能力
            logger.exception("历史记忆注入失败，已降级")
    return blocks


def _inject_system(messages: list, blocks: list[str]) -> list:
    """把上下文合并进已有的 system 消息；没有就新建一条 system 消息。"""
    if not blocks:
        return messages
    injection = "\n\n".join(blocks)
    if messages and messages[0].get("role") == "system":
        merged = dict(messages[0])
        merged["content"] = merged.get("content", "") + "\n\n" + injection
        return [merged] + list(messages[1:])
    return [{"role": "system", "content": injection}] + list(messages)


def _remember(uid: str | None, user_text: str, assistant_text: str) -> None:
    """对话结束后抽取长期记忆；失败静默，绝不影响已发出的回答。"""
    if not (uid and user_memory_svc.enabled()):
        return
    try:
        user_memory_svc.extract_and_store(uid, user_text, assistant_text)
    except Exception:  # noqa: BLE001 - 记忆是旁路能力
        logger.exception("记忆抽取失败，已降级")

# 复用 ai_service 中的实现；保留同名别名，兼容既有测试对
# routers.chat._deepseek_chat / routers.chat._web_search 的 patch。
from ai_service import deepseek_chat as _deepseek_chat  # noqa: E402
from ai_service import detect_intent  # noqa: E402
from ai_service import web_search as _web_search  # noqa: E402


def _byok_from_request(request: Request | None) -> ByokConfig | None:
    """解析并校验 BYOK 头；非法配置返回 400，不能落到外层 500。"""
    if request is None:
        return None
    try:
        return byok_from_headers(request.headers)
    except ByokError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/v1/chat")
async def unified_chat(
    req: ChatRequest,
    current_user: dict = Depends(get_current_user),
    request: Request = None,
):
    byok = _byok_from_request(request)
    upstream_kwargs = (
        {}
        if byok is None
        else {
            "endpoint": byok.endpoint,
            "api_key": byok.api_key,
            "model": byok.model,
        }
    )
    model_used = byok.model if byok is not None else Config.DEEPSEEK_MODEL
    try:
        username = current_user["username"]
        reply = ""
        thought = ""
        web_results = None

        # 用局部变量承载可能被增强的消息，绝不回写 req.message
        # （Pydantic 的 max_length 校验只作用于入参，回写会让超长内容绕过限制）。
        message = req.message
        uid = current_user.get("uid") if isinstance(current_user, dict) else None
        context_blocks = (
            await asyncio.to_thread(_collect_context, req.message, uid, username)
            if _context_enabled(uid, username) else []
        )

        if req.web_search:
            web_results = await asyncio.to_thread(_web_search, message)
            if web_results:
                search_ctx = "\n".join(
                    f"[{i + 1}] {r['title']}\n{r['content'][:300]}"
                    for i, r in enumerate(web_results[:5])
                )
                message = f"【联网搜索结果】\n{search_ctx}\n\n【用户问题】\n{message}"

        if req.mode == "auto":
            intent_type = detect_intent(message)
            if intent_type == "draw":
                return ChatResponse(
                    reply="[画图请求] 请切换到画图模式或调用 /v1/draw 接口",
                    mode="auto->draw",
                    model_used="pollinations",
                )
            elif intent_type == "map":
                return ChatResponse(
                    reply="[地图请求] 请调用 /v1/map 接口",
                    mode="auto->map",
                    model_used="高德地图",
                )
            req.mode = "role"

        result: dict = {}
        if req.mode in ("work", "workflow"):
            messages = _inject_system([{"role": "user", "content": message}], context_blocks)
            result = await _call_upstream(
                _deepseek_chat, messages, req.deep_thinking, **upstream_kwargs
            )
            reply = result["reply"]
            thought = result["thought"]

        elif req.mode in ("role", "direct"):
            persona = req.persona
            if not persona:
                state = await asyncio.to_thread(database.get_user_state, username)
                persona = (state or {}).get("persona", {})
                persona_text = persona.get("description", "") if isinstance(persona, dict) else str(persona)
            else:
                persona_text = persona

            system_prompt = (
                f"你现在扮演以下角色，请始终以该角色的身份和语气回复用户.\n"
                f"角色设定：\n{persona_text}\n\n"
                f"请直接以角色身份回复，不要提及你是 AI。"
            ) if persona_text else "你是智枢 (Nexus AI) 的智能助手。"

            messages = _inject_system(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": message},
                ],
                context_blocks,
            )
            result = await _call_upstream(
                _deepseek_chat, messages, req.deep_thinking, **upstream_kwargs
            )
            reply = result["reply"]
            thought = result["thought"]

        else:
            reply = "未知模式"
            model_used = "unknown"

        if reply.startswith("[错误]"):
            raise RuntimeError(reply)

        await asyncio.to_thread(database.add_conversation, username, "user", req.message, model_used)
        await asyncio.to_thread(database.add_conversation, username, "assistant", reply, model_used)
        if uid and user_memory_svc.enabled():
            await asyncio.to_thread(_remember, uid, req.message, reply)
        if byok is None:
            await asyncio.to_thread(
                _bill_tokens, uid, req.message, reply,
                upstream_tokens=_upstream_total_tokens(result.get("usage")),
            )
        # 历史记忆写入走后台队列：不拖慢本次回复，队列满就少记一轮。
        past_memory_svc.enqueue_turn(uid, req.message, reply)

        return ChatResponse(
            reply=reply,
            mode=req.mode,
            model_used=model_used,
            thought=thought if req.deep_thinking else None,
            web_results=web_results,
        )

    except Exception as e:
        raise HTTPException(status_code=500, detail="项目有错误，请联系管理员") from e


@router.get("/v1/persona")
def get_persona(current_user: dict = Depends(get_current_user)):
    """获取当前用户的人设"""
    state = database.get_user_state(current_user["username"])
    persona = (state or {}).get("persona", {})
    return {"ok": True, "persona": persona}


@router.post("/v1/persona")
def save_persona(req: PersonaRequest, current_user: dict = Depends(get_current_user)):
    """保存用户人设"""
    persona = {"name": req.name, "description": req.description}
    database.save_user_state(current_user["username"], persona=persona)
    return {"ok": True, "message": "人设保存成功", "persona": persona}


# ============================================================
#  流式对话（SSE）
#  - reasoning_content → {"type": "thinking"}，content → {"type": "content"}
#  - 收到即推送：循环内不 sleep、不缓存整段答案
#  - tool_calls 碎片按 index 拼接，完整后才执行并推送 {"type": "action"}
# ============================================================
_MAX_TOOL_ROUNDS = 3

# SSE 心跳间隔：上游首 token 最长可等 120s，空闲连接容易被隧道判死，
# 每隔这么久没新事件就补一帧注释（": ping"），客户端按规范直接忽略。
_HEARTBEAT_SECONDS = 15.0

# 心跳泵的队列上限：pump 任务会尽可能快地把上游 token 搬进队列，而消费者
# 每吐一帧都要等 ``send()``（客户端读得慢就卡在这里）。队列无界时，
# 上游吐完 5000 个 token、客户端只读到第 10 个，剩下的 4990 个全在内存里排队。
# 给个上限后 ``queue.put`` 会阻塞，pump 停止读上游 socket，TCP 窗口把压力
# 传回模型服务，这就是我们要的背压。
_STREAM_QUEUE_MAX = 256

# 非流式聊天对上游的并发闸门：`_deepseek_chat` 是阻塞调用（requests，超时 120s），
# 走 `asyncio.to_thread` 会占 anyio 线程池（默认 40）。没有任何上限时，
# 几十个并发聊天就能把线程池吃光——论坛、登录、日志这些同步端点会一起卡住。
# 实测：16 个并发 /v1/chat 会真的同时打 16 个上游请求。
_CHAT_UPSTREAM_DEFAULT_LIMIT = 8
_CHAT_UPSTREAM_DEFAULT_QUEUE_TIMEOUT = 5.0
_upstream_sem: "asyncio.Semaphore | None" = None
_upstream_sem_limit: "int | None" = None


def _upstream_limit() -> int:
    return upstream_gate.limit()


def _upstream_queue_timeout() -> float:
    return upstream_gate.queue_timeout()


def _upstream_gate() -> "asyncio.Semaphore":
    return upstream_gate.gate()


async def _call_upstream(fn, messages, deep_thinking=False, **kwargs):
    """在并发闸门内跑阻塞的上游调用；排队超时给 503，而不是无限挂着。

    闸门实体在 `services/upstream_gate.py`，与讲题/作文/摘要/翻译/知识库问答
    共用同一个信号量（那些接口原来直连 `asyncio.to_thread`，绕过了闸门）。
    kwargs 用于 BYOK 的 endpoint / api_key / model；普通请求不传，保持旧行为。
    """
    return await upstream_gate.call_upstream(fn, messages, deep_thinking, **kwargs)

# ---------------------------------------------------------------------------
#  灰度开关：USE_ROBUST_ADAPTER=true 时走多线路容灾适配器（LongCat → DeepSeek），
#  否则保持原 requests + to_thread 链路。默认关闭，保证既有 SSE 行为不变。
# ---------------------------------------------------------------------------
_ADAPTER_LOCK = threading.Lock()
_adapter = None


def _use_robust_adapter() -> bool:
    """每次调用读取环境变量，便于灰度期不重启进程也能切换（测试也依赖这一点）。"""
    return os.getenv("USE_ROBUST_ADAPTER", "").strip().lower() in ("1", "true", "yes", "on")


def _get_adapter():
    """惰性构建单例适配器：复用同一个 httpx 连接池，避免每请求握手。"""
    global _adapter
    with _ADAPTER_LOCK:
        if _adapter is None:
            _adapter = default_adapter()
        return _adapter


def _can_fallback_to_longcat() -> bool:
    """原 DeepSeek 直连 401/403/429 时，是否还有 LongCat 可以接管。"""
    return bool(
        (getattr(Config, "LONGCAT_ENDPOINT", "") or "").strip()
        and (getattr(Config, "LONGCAT_API_KEY", "") or "").strip()
    )


def reset_adapter() -> None:
    """仅测试用：清空单例，避免用例之间互相污染连接池。"""
    global _adapter
    with _ADAPTER_LOCK:
        _adapter = None


async def close_adapter() -> None:
    """应用 shutdown 钩子：释放适配器自建的连接池。"""
    global _adapter
    with _ADAPTER_LOCK:
        adapter, _adapter = _adapter, None
    if adapter is not None:
        await adapter.aclose()

_THINKING_INSTRUCTION = (
    "请先进行深入、严谨的推理，再给出最终答案；"
    "推理过程与最终答案会分别展示，直接输出即可，不要解释这条要求。"
)


def _sse(event: dict) -> str:
    """序列化一条 SSE 事件：data 单行 JSON，避免破坏 EventSource 的分帧。"""
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


def _merge_tool_call(slots: dict, fragment: dict) -> None:
    """把流式 tool_calls 碎片按 index 累加为完整调用。

    id / name / arguments 都可能被拆到多个 chunk 里，必须逐字段拼接，
    不能在收到第一个碎片时就执行（参数往往只到一半）。
    """
    index = fragment.get("index")
    if not isinstance(index, int):
        index = 0
    slot = slots.setdefault(
        index,
        {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
    )
    if fragment.get("id"):
        slot["id"] = fragment["id"]
    if fragment.get("type"):
        slot["type"] = fragment["type"]
    function = fragment.get("function") or {}
    if function.get("name"):
        slot["function"]["name"] += function["name"]
    if function.get("arguments"):
        slot["function"]["arguments"] += function["arguments"]


def _open_upstream(messages: list, tools, byok: ByokConfig | None = None):
    """在后台线程发起上游流式请求（阻塞调用，交给 to_thread）。"""
    endpoint = byok.endpoint if byok else Config.DEEPSEEK_ENDPOINT
    api_key = byok.api_key if byok else Config.DEEPSEEK_API_KEY
    model = byok.model if byok else Config.DEEPSEEK_MODEL
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    body = {
        "model": model,
        "messages": messages,
        "stream": True,
        "temperature": 0.7,
        "max_tokens": 4096,
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    return requests.post(
        endpoint,
        headers=headers,
        json=body,
        stream=True,
        timeout=120,
        **requests_transport_kwargs(),
    )


def _close_when_ready(task: "asyncio.Future") -> None:
    """上游请求在取消之后才拿到响应时，立刻关掉它，别让连接挂在后台。"""
    if task.cancelled():
        return
    try:
        resp = task.result()
    except Exception:  # noqa: BLE001 - 打开失败的连接没什么可关的
        return
    try:
        resp.close()
    except Exception:  # noqa: BLE001
        pass


async def _stream_upstream(
    messages: list,
    tools,
    sink: dict,
    byok: ByokConfig | None = None,
):
    """流式回答的入口：先占一格流式槽位，整条流结束才释放。

    流式请求在整个回答期间都占着一个 anyio 线程；没有额度限制时，几十个并发流
    就能把登录/论坛等同步端点一起饿死。这里有界 + 排队超时，用 503 快速失败
    而不是无限挂着。
    """
    async with upstream_gate.stream_slot():
        async for event in _stream_upstream_locked(messages, tools, sink, byok=byok):
            yield event


async def _stream_upstream_locked(
    messages: list,
    tools,
    sink: dict,
    byok: ByokConfig | None = None,
):
    """逐块解析上游 SSE，产出增量事件。

    ``sink`` 用于把「生成器无法 return」的信息带出循环：累积的 tool_calls、
    finish_reason、是否已推送过 error。事件只携带增量，绝不在此聚合正文。
    """
    # BYOK 必须直连用户指定的上游，不能走平台的多线路容灾适配器。
    if byok is None and _use_robust_adapter():
        async for event in _stream_via_adapter(messages, tools, sink):
            yield event
        return

    # 打开上游是阻塞调用，走线程；这里用 shield + done_callback 兜住「打开过程中被取消」：
    # 客户端在首 token 之前断开会取消本协程，若直接 await，resp 拿不回来也就没人 close()，
    # 上游连接会一直留在后台直到超时（模型那边继续算，钱照烧）。
    open_task = asyncio.ensure_future(
        asyncio.to_thread(
            _open_upstream,
            messages,
            tools,
            **({} if byok is None else {"byok": byok}),
        )
    )
    try:
        resp = await asyncio.shield(open_task)
    except asyncio.CancelledError:
        open_task.add_done_callback(_close_when_ready)
        raise
    try:
        resp.encoding = "utf-8"
        if resp.status_code >= 400:
            logger.warning("模型流式接口返回 %s", resp.status_code)
            # 平台直连线路的订阅过期时通常返回 403；此时不要把 403 直接甩给用户，
            # 有 LongCat 就切过去。BYOK 必须尊重用户自己指定的上游，不能偷偷换线。
            if (
                byok is None
                and resp.status_code in (401, 403, 429)
                and _can_fallback_to_longcat()
            ):
                try:
                    resp.close()
                except Exception:  # noqa: BLE001 - 关闭失败不影响切线路
                    pass
                logger.warning("平台线路不可用，切换 LongCat 容灾 status=%s", resp.status_code)
                async for event in _stream_via_adapter(messages, tools, sink):
                    yield event
                return
            sink["error"] = True
            yield {"type": "error", "message": f"模型服务返回 {resp.status_code}，请稍后重试"}
            return

        async for line in iterate_in_threadpool(resp.iter_lines(decode_unicode=True)):
            if not line:
                continue
            text = line.strip()
            if not text.startswith("data:"):
                continue                      # 注释帧 / keep-alive（": ping"）忽略
            payload = text[5:].strip()
            if payload == "[DONE]":
                break
            try:
                data = json.loads(payload)
            except json.JSONDecodeError:
                continue                      # 单条坏帧不影响整条流
            # 有的上游在最后一帧塞 usage（choices 为空），先捡再说，认不出就忽略
            frame_usage = data.get("usage")
            if isinstance(frame_usage, dict) and frame_usage:
                sink["usage"] = frame_usage
            choices = data.get("choices") or []
            if not choices:
                continue
            choice = choices[0]
            delta = choice.get("delta") or {}

            # 1) 思考：与正文严格分离，互不污染
            reasoning = delta.get("reasoning_content")
            if reasoning:
                yield {"type": "thinking", "content": reasoning}

            # 2) 正文：收到即推送，不做聚合缓存、不做 sleep 节奏控制
            content = delta.get("content")
            if content:
                yield {"type": "content", "content": content}

            # 3) 工具调用：只累积碎片，等流结束再统一执行
            for fragment in delta.get("tool_calls") or []:
                _merge_tool_call(sink.setdefault("tool_calls", {}), fragment)

            if choice.get("finish_reason"):
                sink["finish_reason"] = choice["finish_reason"]
    finally:
        try:
            resp.close()
        except Exception:  # noqa: BLE001 - 关闭失败不影响已发送的帧
            pass


async def _stream_via_adapter(messages: list, tools, sink: dict):
    """新链路：消费 RobustAIAdapter，把事件翻译成与旧链路完全一致的形状。

    适配器内部已完成「主线路失败 → 备用线路」的切换，这里只做协议转换：
    * ``thinking`` / ``content`` 原样透传；
    * ``tool_call`` 碎片还原成 OpenAI 分片，交给 ``_merge_tool_call`` 累积；
    * ``system_notice`` 原样上报，前端据此提示「已切换备用线路」；
    * ``error`` 标记 sink["error"]，让编排层停止后续轮次并跳过 done。
    """
    params: dict = {"temperature": 0.7, "max_tokens": 4096}
    if tools:
        params["tools"] = tools
        params["tool_choice"] = "auto"

    adapter = _get_adapter()
    async for event in adapter.chat_stream(messages, **params):
        event_type = event.get("type")
        if event_type in ("thinking", "content"):
            yield {"type": event_type, "content": event.get("content", "")}
        elif event_type == "tool_call":
            _merge_tool_call(
                sink.setdefault("tool_calls", {}),
                {
                    "index": event.get("index", 0),
                    "id": event.get("id", ""),
                    "function": {
                        "name": event.get("name", ""),
                        "arguments": event.get("arguments", ""),
                    },
                },
            )
        elif event_type == "usage":
            payload_usage = event.get("usage")
            if isinstance(payload_usage, dict) and payload_usage:
                sink["usage"] = payload_usage
        elif event_type == "system_notice":
            yield {"type": "system_notice", "content": event.get("content", "")}
        elif event_type == "error":
            sink["error"] = True
            yield {"type": "error", "message": event.get("message") or "模型服务暂时不可用"}


async def _build_stream_messages(req: ChatRequest, username: str, uid: str | None = None):
    """组装 messages 与上下文元信息；联网结果只在这里取一次。"""
    message = req.message
    context_blocks = (
        await asyncio.to_thread(_collect_context, req.message, uid, username)
        if _context_enabled(uid, username) else []
    )
    web_results = None
    if req.web_search:
        web_results = await asyncio.to_thread(_web_search, message)
        if web_results:
            search_ctx = "\n".join(
                f"[{i + 1}] {r['title']}\n{r['content'][:300]}"
                for i, r in enumerate(web_results[:5])
            )
            message = f"【联网搜索结果】\n{search_ctx}\n\n【用户问题】\n{message}"

    if req.mode in ("role", "direct"):
        persona_text = req.persona or ""
        if not persona_text:
            state = await asyncio.to_thread(database.get_user_state, username)
            persona = (state or {}).get("persona", {})
            persona_text = (
                persona.get("description", "") if isinstance(persona, dict) else str(persona)
            )
        system_prompt = (
            "你现在扮演以下角色，请始终以该角色的身份和语气回复用户.\n"
            f"角色设定：\n{persona_text}\n\n请直接以角色身份回复。"
        ) if persona_text else "你是智枢 (Nexus AI) 的智能助手。"
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": message},
        ]
    else:
        messages = [{"role": "user", "content": message}]

    # 个性化上下文合并进 system；深思考指令单独前置，保持既有顺序语义
    messages = _inject_system(messages, context_blocks)
    if req.deep_thinking:
        messages = [{"role": "system", "content": _THINKING_INSTRUCTION}] + messages

    return messages, {"web_results": web_results}


async def _iter_with_heartbeat(
    source,
    interval: float = _HEARTBEAT_SECONDS,
    maxsize: int = _STREAM_QUEUE_MAX,
):
    """给上游异步迭代器套心跳：超过 ``interval`` 秒没有新事件就吐一帧注释。

    为什么需要：上游首 token 最长能等到 120 秒（``ai_service`` 的 httpx
    timeout），中间还隔着 frp / cloudflare 隧道，空闲连接很容易被中间层先
    判死，用户看到的就是「转圈转到一半连接断了」。

    实现注意：**不能**用 ``asyncio.wait_for(anext(...))`` —— 超时会把上游
    协程取消掉，异步生成器随之关闭，后面的 token 全部丢失。这里改成「后台
    任务灌队列，消费者带超时取」，超时只打断 ``queue.get()``。

    产出是 ``("event", 事件)`` 或 ``("heartbeat", None)``；上游抛的异常会在
    这里重新抛出，语义与直接 ``async for`` 一致。

    队列是**有界**的（``maxsize``）：客户端读得慢时 pump 会阻塞在 ``put`` 上，
    不再继续从上游读，靠 TCP 窗口把背压传上去，避免把整段回答攒在内存里。
    """
    queue: asyncio.Queue = asyncio.Queue(maxsize=max(1, int(maxsize)))

    async def pump() -> None:
        try:
            async for item in source:
                await queue.put(("event", item))
        except asyncio.CancelledError:
            # 上游被取消（典型场景：客户端断开）要透传，不能悄悄变成「正常结束」。
            # 这里必须用 put_nowait：取消往往发生在消费者已经不取的时候，队列多半是满的，
            # 用 await put 会永远等下去（第一次实现就是这么把测试挂死的）。
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(("cancelled", None))
            raise
        except Exception as exc:  # noqa: BLE001 - 交给消费端统一处理
            await queue.put(("error", exc))
        else:
            await queue.put(("done", None))

    task = asyncio.create_task(pump())
    try:
        while True:
            try:
                kind, payload = await asyncio.wait_for(queue.get(), timeout=interval)
            except asyncio.TimeoutError:
                yield ("heartbeat", None)
                continue
            if kind == "done":
                return
            if kind == "cancelled":
                raise asyncio.CancelledError()
            if kind == "error":
                raise payload
            yield ("event", payload)
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(BaseException):
                await task


async def _chat_events(
    req: ChatRequest,
    username: str,
    uid: str | None = None,
    byok: ByokConfig | None = None,
):
    """SSE 事件生成器：实时推送 + 工具调用编排。"""
    model_used = byok.model if byok is not None else Config.DEEPSEEK_MODEL
    try:
        messages, meta = await _build_stream_messages(req, username, uid)
    except Exception:
        logger.exception("构建对话消息失败")
        yield _sse({"type": "error", "message": "项目有错误，请联系管理员"})
        return

    tools = chat_tools.TOOL_SCHEMAS if req.enable_tools else None
    answer_parts: list[str] = []     # 仅用于结束后落库，不参与实时输出
    round_index = 0
    last_usage: dict = {}            # 上游若给了 usage，就以它为准

    try:
        while True:
            sink: dict = {}
            upstream = (
                _stream_upstream(messages, tools, sink)
                if byok is None
                else _stream_upstream(messages, tools, sink, byok=byok)
            )
            async for kind, payload in _iter_with_heartbeat(upstream):
                if kind == "heartbeat":
                    # SSE 注释帧：客户端按规范忽略，只为把「连接还活着」发出去
                    yield ": ping\n\n"
                    continue
                event = payload
                if event["type"] == "content":
                    answer_parts.append(event["content"])
                yield _sse(event)
            if isinstance(sink.get("usage"), dict) and sink["usage"]:
                last_usage = sink["usage"]
            if sink.get("error"):
                return

            calls = sink.get("tool_calls") or {}
            if not calls:
                break

            # 协议要求：先回灌 assistant 的 tool_calls，再逐条回填工具结果
            ordered = [calls[i] for i in sorted(calls)]
            messages.append({
                "role": "assistant",
                "content": "".join(answer_parts) or None,
                "tool_calls": ordered,
            })
            for index, call in enumerate(ordered):
                function = call.get("function") or {}
                name = function.get("name") or ""
                arguments = function.get("arguments") or "{}"
                yield _sse({"type": "action", "content": f"调用工具 {name}"})
                result = await asyncio.to_thread(chat_tools.run_tool, name, arguments)
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.get("id") or f"call_{index}",
                    "content": result,
                })

            round_index += 1
            if round_index >= _MAX_TOOL_ROUNDS:
                logger.warning("工具调用达到 %s 轮上限，终止后续调用", _MAX_TOOL_ROUNDS)
                break

        if meta["web_results"]:
            yield _sse({"type": "web_results", "results": meta["web_results"]})
        yield _sse({"type": "done"})

        assistant_text = "".join(answer_parts)
        if assistant_text:
            await asyncio.to_thread(
                database.add_conversation, username, "user",
                req.message, model_used,
            )
            await asyncio.to_thread(
                database.add_conversation, username, "assistant",
                assistant_text, model_used,
            )
            if uid and user_memory_svc.enabled():
                await asyncio.to_thread(_remember, uid, req.message, assistant_text)
            if byok is None:
                await asyncio.to_thread(
                    _bill_tokens, uid, req.message, assistant_text,
                    upstream_tokens=_upstream_total_tokens(last_usage),
                )
            past_memory_svc.enqueue_turn(uid, req.message, assistant_text)
    except asyncio.CancelledError:
        # 客户端断开：静默收尾，不补发错误帧。
        # 但已经吐出去的内容上游是收过钱的，这里照样记账——
        # 否则「开了流立刻断开」就能白嫖额度（断开即免费是上一版的取舍，现在改掉）。
        produced = "".join(answer_parts)
        if produced:
            try:
                if byok is None:
                    _bill_tokens(uid, req.message, produced,
                                 upstream_tokens=_upstream_total_tokens(last_usage))
            except Exception:  # noqa: BLE001 - 取消路径上绝不能再抛
                logger.warning("客户端断开后补记账失败", exc_info=True)
            past_memory_svc.enqueue_turn(uid, req.message, produced)
        logger.info("流式对话被客户端取消（已记账 %s 字）", len(produced))
        raise
    except Exception:
        logger.exception("流式对话异常")
        yield _sse({"type": "error", "message": "项目有错误，请联系管理员"})


@router.post("/v1/chat/stream")
async def chat_stream(
    req: ChatRequest,
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    """SSE 流式输出：thinking / content 分离，支持服务端工具调用。"""
    byok = _byok_from_request(request)
    events = (
        _chat_events(req, current_user["username"], current_user.get("uid"))
        if byok is None
        else _chat_events(
            req,
            current_user["username"],
            current_user.get("uid"),
            byok=byok,
        )
    )
    return StreamingResponse(
        events,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
