"""历史检索双通道合并：词面独有候选的准入、两条通道的合并与去重。"""
from __future__ import annotations

from pathlib import Path

import pytest

from services import lexical_index as li
from services import past_memory as pm

UID = "NX_test_owner"


@pytest.fixture()
def fts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "fts.db"
    monkeypatch.setenv("PAST_MEMORY_FTS_PATH", str(path))
    monkeypatch.setenv("PAST_MEMORY_LEXICAL_INDEX", "1")
    monkeypatch.setenv("PAST_MEMORY_ENABLED", "1")
    li.index_rows(
        [
            {
                "text": "首 token 闸门：只在首个有效 token 之前重试，避免重复吐话。",
                "owner": UID,
                "doc_id": "doc-gate",
                "chunk_index": 0,
                "filename": "session_gate.json",
            },
            {
                "text": "今天晚饭吃什么都行，随便点点外卖。",
                "owner": UID,
                "doc_id": "doc-dinner",
                "chunk_index": 0,
                "filename": "session_dinner.json",
            },
        ]
    )
    return path


def _patch_vector(monkeypatch: pytest.MonkeyPatch, sources: list[dict]) -> None:
    monkeypatch.setattr(pm.ks, "retrieve", lambda *_args, **_kwargs: sources)


def test_lexical_only_candidate_is_returned(monkeypatch: pytest.MonkeyPatch, fts: Path) -> None:
    """向量 top-N 里完全没有的片段，只要字面够硬就能被词面通道捞回来。"""
    _patch_vector(monkeypatch, [])
    hits = pm.search_past_memory("首 token 闸门 重复吐话", uid=UID, top_k=5)
    assert hits, "词面通道应该给出结果"
    assert hits[0]["match"] == "lexical"
    assert hits[0]["score"] == 0.0
    assert "闸门" in hits[0]["text"]


def test_lexical_channel_does_not_cross_topics(monkeypatch: pytest.MonkeyPatch, fts: Path) -> None:
    """词面通道是字面的：查闸门时不能把「晚饭」片段带出来。

    注意反例——查「今天晚饭吃什么」命中晚饭片段**不是**噪声，
    那几段字面完全对得上；这条通道的准头正是靠「字面真的对得上」。
    """
    _patch_vector(monkeypatch, [])
    hits = pm.search_past_memory("首 token 闸门 重复吐话", uid=UID, top_k=5)
    assert hits
    assert all("外卖" not in hit["text"] for hit in hits)

    dinner = pm.search_past_memory("今天晚饭吃什么", uid=UID, top_k=5)
    assert dinner and all(hit["match"] == "lexical" for hit in dinner)


def test_both_channels_merge_without_duplicates(monkeypatch: pytest.MonkeyPatch, fts: Path) -> None:
    source = {
        "text": "首 token 闸门：只在首个有效 token 之前重试，避免重复吐话。",
        "score": 0.7,
        "distance": 0.3,
        "filename": "session_gate.json",
        "chunk_index": 0,
        "doc_id": "doc-gate",
    }
    _patch_vector(monkeypatch, [source])
    hits = pm.search_past_memory("首 token 闸门 重复吐话", uid=UID, top_k=5)
    gate_hits = [hit for hit in hits if hit["session_id"] == "doc-gate"]
    assert len(gate_hits) == 1, "同一片段不能在结果里出现两次"
    assert gate_hits[0]["match"] == "both"
    assert gate_hits[0]["score"] == pytest.approx(0.7)


def test_disabled_channel_falls_back_to_vector(monkeypatch: pytest.MonkeyPatch, fts: Path) -> None:
    monkeypatch.setenv("PAST_MEMORY_LEXICAL_INDEX", "0")
    _patch_vector(monkeypatch, [])
    assert pm.search_past_memory("首 token 闸门 重复吐话", uid=UID, top_k=5) == []


def test_other_owner_does_not_leak(monkeypatch: pytest.MonkeyPatch, fts: Path) -> None:
    _patch_vector(monkeypatch, [])
    assert pm.search_past_memory("首 token 闸门", uid="NX_someone_else", top_k=5) == []


def test_sync_lexical_noop_without_doc_id(monkeypatch: pytest.MonkeyPatch, fts: Path) -> None:
    assert pm._sync_lexical(UID, "", pm.COLLECTION, None) == 0
