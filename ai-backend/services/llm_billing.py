"""大模型调用记账：把任何一条走 LLM 的业务链路都记进每日 Token 配额。

背景：全局限流中间件只认得 /v1/chat* 三条路径，摘要 / 翻译 / 作文 / 讲题 /
知识库问答 / 编程引导这些接口同样在烧钱，却一分都不记账——等于开了六个
免费通道。这里给它们一个统一的记账入口。
"""
from __future__ import annotations

import logging

from services.token_estimate import estimate_tokens, total_from_usage

logger = logging.getLogger(__name__)


def bill_llm_call(uid: str | None, prompt_text: str, reply_text: str, usage=None) -> int:
    """记一次 LLM 调用用量，返回记入的 Token 数。

    - 有上游 ``usage`` 就以上游为准，否则按本地估算；
    - 没有 uid（未登录链路）直接跳过；
    - 任何异常只记 warning，绝不让业务请求失败。
    """
    if not uid:
        return 0
    tokens = total_from_usage(usage)
    estimated = estimate_tokens(prompt_text, reply_text)
    if tokens <= 0:
        tokens = estimated
    if tokens <= 0:
        return 0
    try:
        from middleware.rate_limit_asgi import shared_quota_service

        shared_quota_service().record_token_usage(uid, tokens)
    except Exception:  # pragma: no cover - 记账失败不影响业务
        logger.warning("LLM 用量记账失败（uid=%s tokens=%s）", uid, tokens)
        return 0
    return tokens
