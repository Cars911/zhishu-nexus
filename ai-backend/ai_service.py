"""LLM / 搜索 / 意图识别服务（重构版：修复乱码 + 支持流式输出）。"""
import time
import json
import requests

from services import http_session

from config import Config
from settings import SEARCH_API_KEY, SEARCH_API_URL
from upstream_transport import requests_transport_kwargs


def detect_intent(message: str) -> str:
    """
    返回：chat / draw / map / search
    先用关键词匹配，后面可以升级成本地 Qwen 判断
    """
    msg = message.lower()

    # 画图关键词
    draw_kw = ["画", "绘制", "画一", "生成图", "作图", "draw", "paint", "image of"]
    if any(k in msg for k in draw_kw):
        return "draw"

    # 地图关键词
    map_kw = ["怎么走", "路线", "附近", "导航", "多少公里", "在哪里", "位置", "天气", "地图"]
    if any(k in msg for k in map_kw):
        return "map"

    # 搜索关键词
    search_kw = ["最新", "新闻", "今天", "最近", "搜索", "查一下", "2024", "2025", "2026"]
    if any(k in msg for k in search_kw):
        return "search"

    return "chat"


# ==========================================
# 1. 非流式调用（原有接口，已修复乱码）
# ==========================================
def _deepseek_chat(
    messages: list,
    deep_thinking: bool = False,
    *,
    endpoint: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
) -> dict:
    """调用上游（非流式），返回 {reply, thought}。

    endpoint / api_key / model 默认沿用平台配置；BYOK 请求会显式传入用户
    自己的上游地址与密钥，绝不复用平台额度。
    """
    endpoint = endpoint or Config.DEEPSEEK_ENDPOINT
    key = Config.DEEPSEEK_API_KEY if api_key is None else api_key
    model = model or Config.DEEPSEEK_MODEL
    if not key and "127.0.0.1" not in endpoint:
        return {"reply": "[错误] 未配置 DEEPSEEK_API_KEY", "thought": ""}

    if deep_thinking:
        thinking_instruction = (
            "请先进行深入思考，然后给出最终答案。\n"
            "严格按照以下格式输出：\n"
            "<think>\n你的详细思考过程\n</think>\n"
            "最终答案内容"
        )
        messages = [{"role": "system", "content": thinking_instruction}] + messages

    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"

    try:
        for attempt in range(2):
            try:
                resp = http_session.post(
                    endpoint,
                    headers=headers,
                    json={
                        "model": model,
                        "messages": messages,
                        "stream": False,
                        "temperature": 0.7,
                        "max_tokens": 4096
                    },
                    timeout=120,
                    **requests_transport_kwargs(),
                )
                if resp.status_code >= 500 and attempt == 0:
                    time.sleep(0.25)
                    continue
                
                # 👇 核心修复：强制指定 utf-8 编码，解决乱码
                resp.encoding = 'utf-8'
                resp.raise_for_status()
                break
            except (requests.Timeout, requests.ConnectionError):
                if attempt:
                    raise
                time.sleep(0.25)

        # 兼容 Ollama 原生格式和云端 OpenAI 格式
        resp_json = resp.json()
        if "choices" in resp_json:
            content = resp_json["choices"][0]["message"]["content"].strip()
        else:
            content = resp_json.get("message", {}).get("content", "").strip()

        thought = ""
        reply = content
        if deep_thinking:
            if "<think>" in content and "</think>" in content:
                parts = content.split("</think>", 1)
                thought = parts[0].replace("<think>", "").strip()
                reply = parts[1].strip()
            elif "【思考】" in content and "【答案】" in content:
                parts = content.split("【答案】", 1)
                thought = parts[0].replace("【思考】", "").strip()
                reply = parts[1].strip()

        # usage 是上游给的权威计量（total_tokens）；有它就用它，没有才回退本地估算。
        return {"reply": reply, "thought": thought, "usage": resp_json.get("usage") or {}}
    except Exception as e:
        return {"reply": f"[错误] DeepSeek 调用失败: {e}", "thought": ""}


# ==========================================
# 2. 流式调用（新增接口，解决前端“转半天”）
# ==========================================
def _deepseek_chat_stream(messages: list, deep_thinking: bool = False):
    """流式调用，逐字产出字典：{"type": "thought/reply/error", "content": "..."} """
    if not getattr(Config, 'DEEPSEEK_API_KEY', None) and "127.0.0.1" not in Config.DEEPSEEK_ENDPOINT:
        yield {"type": "error", "content": "[错误] 未配置 DEEPSEEK_API_KEY"}
        return

    if deep_thinking:
        thinking_instruction = (
            "请先进行深入思考，然后给出最终答案。\n"
            "严格按照以下格式输出：\n"
            "<think>\n你的详细思考过程\n</think>\n"
            "最终答案内容"
        )
        messages = [{"role": "system", "content": thinking_instruction}] + messages

    headers = {"Content-Type": "application/json"}
    if getattr(Config, 'DEEPSEEK_API_KEY', None):
        headers["Authorization"] = f"Bearer {Config.DEEPSEEK_API_KEY}"

    try:
        resp = http_session.post(
            Config.DEEPSEEK_ENDPOINT,
            headers=headers,
            json={
                "model": Config.DEEPSEEK_MODEL,
                "messages": messages,
                "stream": True,  # 👈 开启流式
                "temperature": 0.7,
                "max_tokens": 4096
            },
            stream=True,
            timeout=120,
            **requests_transport_kwargs(),
        )
        resp.encoding = 'utf-8'
        resp.raise_for_status()

        in_think = False
        for line in resp.iter_lines():
            if not line:
                continue
            
            line_str = line.decode('utf-8')
            # 兼容云端 OpenAI 格式的 SSE 前缀
            if line_str.startswith("data: "):
                line_str = line_str[6:]
                if line_str.strip() == "[DONE]":
                    break
            
            try:
                data = json.loads(line_str)
            except json.JSONDecodeError:
                continue

            # 兼容不同接口的返回结构
            content = ""
            if "choices" in data:
                delta = data["choices"][0].get("delta", {})
                content = delta.get("content", "")
            else:
                content = data.get("message", {}).get("content", "")

            if not content:
                continue

            # 解析 think 标签状态
            if deep_thinking:
                if "<think>" in content:
                    in_think = True
                    content = content.replace("<think>", "")
                if "</think>" in content:
                    in_think = False
                    content = content.replace("</think>", "")
                
                if in_think:
                    yield {"type": "thought", "content": content}
                else:
                    yield {"type": "reply", "content": content}
            else:
                yield {"type": "reply", "content": content}
                
    except Exception as e:
        yield {"type": "error", "content": f"[错误] 流式调用失败: {e}"}


# ==========================================
# 3. 搜索服务（保持不变）
# ==========================================
def _web_search(query: str, limit: int = 5) -> list:
    """联网搜索：Tavily 为主，聚合平台 ``POST /search/aggregate`` 为 fallback。

    返回结构恒为 ``list[{"title", "url", "content"}]``，与
    ``routers/chat.py`` 中 ``ChatRequest.web_search=true`` 的 Prompt 拼接
    逻辑保持兼容，因此聊天侧无需任何改动。

    注意：主搜索源未配置时直接返回空列表（既有契约），聚合平台只在
    主源「已配置但调用失败或空结果」时补位，避免测试与离线环境产生
    任何外网请求。
    """
    if not SEARCH_API_KEY:
        return []
    try:
        resp = http_session.post(
            SEARCH_API_URL,
            json={"api_key": SEARCH_API_KEY, "query": query, "max_results": limit},
            timeout=15,
            **requests_transport_kwargs(),
        )
        resp.encoding = 'utf-8'
        if resp.status_code == 200:
            data = resp.json()
            results = []
            for r in data.get("results", []):
                results.append({
                    "title": r.get("title", ""),
                    "url": r.get("url", ""),
                    "content": r.get("content", "")
                })
            if results:
                return results
    except Exception:
        # 主搜索源异常时静默降级，不把第三方错误文本回传给用户
        pass

    return _aggregate_search(query, limit)


def _aggregate_search(query: str, limit: int) -> list:
    """上游 ``POST /search/aggregate`` 智能搜索（后端统一代理）。

    延迟导入避免模块加载期形成循环依赖；平台未配置时返回空列表，
    不会发起任何外网请求。
    """
    from services import tool_service
    return tool_service.search_aggregate(query, limit)


# 对外公开名称
deepseek_chat = _deepseek_chat
deepseek_chat_stream = _deepseek_chat_stream
web_search = _web_search