"""知识库的 owner 隔离：同一个 collection、同一个文件名，两个用户会不会串。

这条链路以前只在单用户场景下测过。多用户时有三处容易出事：
1. `doc_id` 只按文件名算 → 后上传的人会覆盖前一个人的切片；
2. 检索只按相似度取 → 不加 owner 过滤就会把别人的资料喂进我的 prompt；
3. 上传返回 `total_in_collection = col.count()` → 把别人的片段数透给我。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

import knowledge_service as svc

ALICE_TEXT = "爱丽丝的私人笔记：三月十五日在杭州参加机器人比赛。"
BOB_TEXT = "鲍勃的私人笔记：下周要去青岛参加帆船训练。"


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path, monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_PERSIST_DIR", str(tmp_path / "chroma"))
    monkeypatch.setenv("KNOWLEDGE_EMBED_BACKEND", "hash")
    yield


def test_same_filename_two_owners_do_not_overwrite():
    a = svc.index_document("alice", "笔记.txt", ALICE_TEXT, "shared")
    b = svc.index_document("bob", "笔记.txt", BOB_TEXT, "shared")

    assert a["doc_id"] != b["doc_id"], "doc_id 必须把 owner 算进去，否则会互相覆盖"

    # 后上传的人不能把前一个人的切片删掉
    alice_hits = svc.retrieve("alice", "机器人比赛 杭州", "shared", top_k=5)
    assert any("爱丽丝" in hit["text"] for hit in alice_hits), "alice 的资料被 bob 的上传冲掉了"
    assert all("鲍勃" not in hit["text"] for hit in alice_hits), "alice 检索到了 bob 的资料"


def test_retrieval_is_scoped_to_owner():
    svc.index_document("alice", "a.txt", ALICE_TEXT, "shared")
    svc.index_document("bob", "b.txt", BOB_TEXT, "shared")

    bob_hits = svc.retrieve("bob", "帆船训练 青岛", "shared", top_k=5)
    assert bob_hits, "bob 应该能检索到自己的资料"
    assert all("爱丽丝" not in hit["text"] for hit in bob_hits)


def test_upload_reports_only_own_chunk_count():
    a = svc.index_document("alice", "a.txt", ALICE_TEXT, "shared")
    b = svc.index_document("bob", "b.txt", BOB_TEXT, "shared")

    # 两个人各只有自己的那点切片，不能把对方的一起算进来
    assert a["total_in_collection"] == a["chunks"]
    assert b["total_in_collection"] == b["chunks"]


def test_reindex_same_owner_replaces_without_duplicating():
    first = svc.index_document("alice", "笔记.txt", ALICE_TEXT, "shared")
    second = svc.index_document("alice", "笔记.txt", ALICE_TEXT, "shared")
    assert first["doc_id"] == second["doc_id"]
    assert second["total_in_collection"] == second["chunks"]
