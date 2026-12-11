"""词面重排：给向量检索的候选打一个「字面重叠」分。

为什么需要它：本地向量后端是字符哈希（``knowledge_service._hash_embed``），
256 维、按单字散列，几乎不保留词序与短语，所以「首 token 闸门」这种问法
向量分很低，而实测语料里它确实对应着一段真记录。纯靠调阈值救不回来——
阈值调高会连真命中一起丢掉（实测：0.40 阈值下 20 条抽样只活下 1 条，
放开到不过滤才 5 条）。

这个模块只做一件事：中文按**字二元组**、英文按词切特征，算「问题特征里
有多少比例在原片段中出现」。它不引入任何依赖、不做分词，因此也能在
Python 3.12 的容器里跑，不增加镜像体积。
"""
from __future__ import annotations

import re

_CJK_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_ASCII_WORD = re.compile(r"[a-z0-9_]{2,}")

# 单字特征噪声太大（「的」「了」几乎每段都有），只保留少量实词级别的单字。
_STOP_UNIGRAMS = frozenset("的了是在和与就都而及着过很也把被让给对从到")

# 问题里常见的疑问/语气词，参与匹配只会稀释分数。
_QUERY_FILLERS = ("什么", "怎么", "为什么", "如何", "是否", "可以", "一下", "帮我", "请问")


def normalize_query(text: str) -> str:
    """去掉疑问词与多余空白，减少「帮我看看 X 是什么」这类噪声。"""
    cleaned = (text or "").strip().lower()
    for filler in _QUERY_FILLERS:
        cleaned = cleaned.replace(filler, " ")
    return re.sub(r"\s+", " ", cleaned).strip()


def features(text: str) -> set[str]:
    """中文取字二元组（含少量实词单字），英文/数字取长度 ≥2 的词。"""
    lowered = (text or "").lower()
    result: set[str] = set()
    for run in _CJK_RUN.findall(lowered):
        if len(run) == 1:
            if run not in _STOP_UNIGRAMS:
                result.add(run)
            continue
        for index in range(len(run) - 1):
            result.add(run[index : index + 2])
    result.update(_ASCII_WORD.findall(lowered))
    return result


def lexical_score(query: str, text: str) -> float:
    """问题特征被片段覆盖的比例，0.0 ~ 1.0。

    只算「问题 → 片段」方向：片段很长时不应该因为字多就得分高。
    """
    query_features = features(normalize_query(query))
    if not query_features:
        return 0.0
    document_features = features(text)
    if not document_features:
        return 0.0
    return len(query_features & document_features) / len(query_features)


# 问题太短（「历史」「然后呢」）时，字面覆盖几乎必然接近 1.0，这个分数就失去区分度，
# 拿它当放宽阈值的依据会把弱相关片段也放进来。所以只有问题里有足够多特征时才启用。
MIN_QUERY_FEATURES = 3


def has_query_signal(query: str) -> bool:
    """问题是否有足够的字面特征，可用于放宽向量阈值。"""
    return len(features(normalize_query(query))) >= MIN_QUERY_FEATURES
