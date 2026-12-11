"""词面索引（FTS5）单测：切词、MATCH 表达式、写入/覆盖/查询/隔离。"""
from __future__ import annotations

from pathlib import Path

import pytest

from services import lexical_index as li


def _rows(owner: str = "uid-a", doc_id: str = "doc1", texts: list[str] | None = None) -> list[dict]:
    texts = texts or ["微信网页授权回调域名配置", "多线路容灾首 token 闸门"]
    return [
        {"text": text, "owner": owner, "doc_id": doc_id, "chunk_index": index, "filename": f"session_{doc_id}.json"}
        for index, text in enumerate(texts)
    ]


@pytest.fixture()
def tmp_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "fts.db"
    monkeypatch.setenv("PAST_MEMORY_FTS_PATH", str(path))
    monkeypatch.setenv("PAST_MEMORY_LEXICAL_INDEX", "1")
    return path


def test_expand_splits_chinese_into_bigrams() -> None:
    assert li.expand("容灾闸门") == "容灾 灾闸 闸门"


def test_expand_keeps_single_char_and_ascii_words() -> None:
    expanded = li.expand("首 token 闸门")
    assert "首" in expanded.split()
    assert "token" in expanded.split()
    assert "闸门" in expanded.split()


def test_expand_strips_punctuation() -> None:
    assert li.expand("回调，域名！") .split() == ["回调", "域名"]


def test_build_match_query_quotes_and_ors() -> None:
    match = li.build_match_query("回调 域名")
    assert match == '"回调" OR "域名"'


def test_build_match_query_dedupes_and_caps() -> None:
    match = li.build_match_query("灾灾灾灾灾")
    assert match.count('"') == 2 * len(set(match.replace('"', " ").split()))
    long_match = li.build_match_query("一" * 80)
    assert len(long_match.split(" OR ")) <= 32


def test_build_match_query_empty() -> None:
    assert li.build_match_query("") == ""


def test_index_and_search_roundtrip(tmp_index: Path) -> None:
    assert li.index_rows(_rows()) == 2
    hits = li.search("微信回调", "uid-a", limit=5)
    assert hits and hits[0]["chunk_index"] == 0
    assert "微信" in hits[0]["text"]


def test_search_requires_owner(tmp_index: Path) -> None:
    li.index_rows(_rows())
    assert li.search("微信回调", "uid-b", limit=5) == []


def test_search_missing_db_returns_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAST_MEMORY_FTS_PATH", str(tmp_path / "nope.db"))
    assert li.search("微信", "uid-a", limit=5) == []


def test_search_disabled_returns_empty(tmp_index: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    li.index_rows(_rows())
    monkeypatch.setenv("PAST_MEMORY_LEXICAL_INDEX", "0")
    assert li.search("微信", "uid-a", limit=5) == []


def test_replace_document_is_idempotent(tmp_index: Path) -> None:
    li.index_rows(_rows(texts=["微信回调", "容灾闸门", "多余片段"]))
    li.replace_document(_rows(texts=["微信回调", "容灾闸门"]))
    assert li.count() == 2
    assert li.search("多余片段", "uid-a", limit=5) == []


def test_replace_document_overwrites_text(tmp_index: Path) -> None:
    li.index_rows(_rows(texts=["旧内容"]))
    li.replace_document(_rows(texts=["新内容"]))
    hits = li.search("新内容", "uid-a", limit=5)
    assert hits and hits[0]["text"] == "新内容"


def test_two_char_query_matches(tmp_index: Path) -> None:
    """trigram 分词器做不到的两字词，这里必须能召回。"""
    li.index_rows(_rows(texts=["多线路容灾与首 token 闸门设计"]))
    hits = li.search("容灾", "uid-a", limit=5)
    assert hits, "两字中文词应能命中"


def test_count_and_is_ready(tmp_index: Path) -> None:
    assert li.count() == 0
    assert li.is_ready() is False
    li.index_rows(_rows())
    assert li.count() == 2
    assert li.is_ready() is True
