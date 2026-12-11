"""Token 粗估口径：全站唯一实现，配额闸门与业务侧记账共用。

中文（含假名、谚文）按 1 字 1 Token，其余按 4 字符 1 Token。
只服务「每日 Token 配额」这种粗粒度成本闸门，不追求与分词器逐字对齐。
"""
from __future__ import annotations

import re

CJK_CHAR = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")


def estimate_tokens(*texts: str) -> int:
    """按字符构成粗估 Token 数。"""
    total = 0.0
    for text in texts:
        if not text:
            continue
        cjk = len(CJK_CHAR.findall(text))
        total += cjk + max(0, len(text) - cjk) / 4.0
    return max(0, int(round(total)))


def total_from_usage(usage) -> int:
    """从上游 usage 里取总 Token 数；认不出就返回 0（调用方回退本地估算）。"""
    if not isinstance(usage, dict):
        return 0
    for key in ("total_tokens", "totalTokens", "total"):
        value = usage.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)) and value > 0:
            return int(value)
    prompt = usage.get("prompt_tokens") or usage.get("promptTokens") or 0
    completion = usage.get("completion_tokens") or usage.get("completionTokens") or 0
    try:
        total = int(prompt) + int(completion)
    except (TypeError, ValueError):
        return 0
    return total if total > 0 else 0
