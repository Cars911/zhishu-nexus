"""词面重排的单元测试：只看「字面重叠」这一层，不碰向量库。"""
from __future__ import annotations

import pytest

from services.lexical_rerank import features, has_query_signal, lexical_score, normalize_query


def test_features_use_cjk_bigrams():
    feats = features("多线路容灾")
    assert "多线" in feats and "线路" in feats and "容灾" in feats
    # 单字不该出现在里面（噪声太大）
    assert "多" not in feats


def test_features_keep_ascii_words():
    feats = features("开启 USE_ROBUST_ADAPTER 开关")
    assert "use_robust_adapter" in feats or "use" in feats


def test_stopword_unigram_is_ignored():
    assert "的" not in features("的")
    assert "好" in features("好")  # 非停用单字仍保留


def test_lexical_score_full_overlap_is_one():
    assert lexical_score("首 token 闸门", "首 token 闸门必须存在") == 1.0


def test_lexical_score_unrelated_is_zero():
    assert lexical_score("俄罗斯方块", "城市模拟堵车攻略") == 0.0


def test_lexical_score_is_directional():
    """片段再长也不该因为字多就加分：只算「问题 → 片段」的覆盖率。"""
    short_doc = lexical_score("容灾", "容灾")
    long_doc = lexical_score("容灾", "容灾" + "别的字" * 200)
    assert abs(short_doc - long_doc) < 0.2


def test_empty_query_scores_zero():
    assert lexical_score("", "任何片段") == 0.0
    assert lexical_score("   ", "任何片段") == 0.0


@pytest.mark.parametrize("filler", ["帮我", "请问", "一下", "什么"])
def test_query_fillers_are_stripped(filler):
    assert filler not in normalize_query(f"帮我看看 {filler} 是什么")


def test_short_query_has_no_signal():
    """「历史」这种两字问题字面覆盖几乎必然 1.0，不能拿它当放宽阈值的依据。"""
    assert has_query_signal("历史") is False
    assert has_query_signal("多线路容灾 首 token 闸门") is True
