"""历史记忆的保留策略：只回收自动写入的轮次，用户资料一条不碰。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from services import past_memory as pm  # noqa: E402


class FakeCollection:
    def __init__(self, metadatas):
        self.metadatas = metadatas
        self.deleted = []

    def get(self, where=None, include=None):
        # 真实 chroma 会按 where 过滤，这里故意返回全量：正好验证代码自己也按 kind 过滤
        return {"metadatas": list(self.metadatas)}

    def delete(self, where=None):
        self.deleted.append(where)


def meta(doc_id, created, kind="turn"):
    return {"owner": "NX_lifecycle", "doc_id": doc_id, "kind": kind, "created_at": created}


def test_turn_limit_defaults_and_parsing(monkeypatch):
    monkeypatch.delenv("PAST_MEMORY_MAX_TURNS", raising=False)
    assert pm.turn_limit() == 2000
    monkeypatch.setenv("PAST_MEMORY_MAX_TURNS", "10")
    assert pm.turn_limit() == 10
    monkeypatch.setenv("PAST_MEMORY_MAX_TURNS", "0")
    assert pm.turn_limit() == 0
    monkeypatch.setenv("PAST_MEMORY_MAX_TURNS", "-5")
    assert pm.turn_limit() == 0
    monkeypatch.setenv("PAST_MEMORY_MAX_TURNS", "not-a-number")
    assert pm.turn_limit() == 2000


def test_prune_turns_keeps_newest_and_deletes_oldest(monkeypatch):
    rows = [meta(f"d{i}", f"2026-11-23T00:0{i}:00+00:00") for i in range(5)]
    col = FakeCollection(rows)
    deleted = []
    monkeypatch.setattr(pm.ks, "_get_collection", lambda *a, **k: col)
    monkeypatch.setattr(pm.li, "delete_document", lambda doc_id, *a, **k: deleted.append(doc_id) or 1)

    removed = pm.prune_turns("NX_lifecycle", keep=3)

    assert removed == 2
    assert deleted == ["d0", "d1"]  # 最老的两条；剩下 d2/d3/d4
    assert len(col.deleted) == 2
    assert col.deleted[0] == {"$and": [{"doc_id": "d0"}, {"owner": "NX_lifecycle"}]}


def test_prune_turns_never_touches_notes_or_uploads(monkeypatch):
    rows = [
        meta("n1", "2026-11-20T00:00:00+00:00", kind="note"),
        meta("s1", "2026-11-20T00:00:00+00:00", kind="session"),
        meta("t1", "2026-11-23T00:00:00+00:00"),
        meta("t2", "2026-11-23T00:00:01+00:00"),
    ]
    col = FakeCollection(rows)
    deleted = []
    monkeypatch.setattr(pm.ks, "_get_collection", lambda *a, **k: col)
    monkeypatch.setattr(pm.li, "delete_document", lambda doc_id, *a, **k: deleted.append(doc_id) or 1)

    removed = pm.prune_turns("NX_lifecycle", keep=1)

    assert removed == 1
    assert deleted == ["t1"]
    assert all("n1" not in str(where) and "s1" not in str(where) for where in col.deleted)


def test_prune_turns_noop_when_under_limit(monkeypatch):
    col = FakeCollection([meta("d0", "2026-11-23T00:00:00+00:00")])
    monkeypatch.setattr(pm.ks, "_get_collection", lambda *a, **k: col)
    assert pm.prune_turns("NX_lifecycle", keep=5) == 0
    assert col.deleted == []


def test_prune_turns_disabled_by_env(monkeypatch):
    monkeypatch.setenv("PAST_MEMORY_MAX_TURNS", "0")
    col = FakeCollection([meta(f"d{i}", f"2026-11-23T00:0{i}:00+00:00") for i in range(9)])
    monkeypatch.setattr(pm.ks, "_get_collection", lambda *a, **k: col)
    assert pm.prune_turns("NX_lifecycle") == 0
    assert col.deleted == []


def test_prune_turns_survives_store_errors(monkeypatch):
    class Broken:
        def get(self, *a, **k):
            raise RuntimeError("chroma exploded")

    monkeypatch.setattr(pm.ks, "_get_collection", lambda *a, **k: Broken())
    assert pm.prune_turns("NX_lifecycle", keep=1) == 0


@pytest.mark.parametrize(
    "call, expected_kind",
    [
        (lambda: pm.index_turn("NX_lifecycle", "你好", "你好呀", tag="t1"), "turn"),
        (lambda: pm.index_note("NX_lifecycle", "一段资料", title="笔记"), "note"),
        (lambda: pm.index_session("NX_lifecycle", "s1", "整段会话"), "session"),
    ],
)
def test_writes_tag_kind_metadata(monkeypatch, call, expected_kind):
    captured = {}

    def fake_index_document(owner, filename, text, *args, **kwargs):
        captured.update(kwargs)
        return {"doc_id": "d1", "chunks": 1}

    monkeypatch.setattr(pm.ks, "index_document", fake_index_document)
    monkeypatch.setattr(pm, "_sync_lexical", lambda *a, **k: 0)

    call()

    assert captured.get("extra_metadata") == {"kind": expected_kind}


def test_write_path_prunes_every_n_turns(monkeypatch):
    monkeypatch.setenv("PAST_MEMORY_MAX_TURNS", "5")
    monkeypatch.setattr(pm, "index_turn", lambda *a, **k: {"doc_id": "x"})
    calls = []
    monkeypatch.setattr(pm, "prune_turns", lambda uid, **k: calls.append(uid) or 0)
    monkeypatch.setattr(pm, "_turn_counter", pm.PRUNE_EVERY_TURNS - 1, raising=False)

    pm._write_one(("NX_lifecycle", "问", "答", "chat", "t1"))

    assert calls == ["NX_lifecycle"]
