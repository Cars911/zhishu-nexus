"""routers/forum.py 单元测试（仅新增测试，不改动业务代码）。

覆盖：
- _forum_public_user_record（匿名作者、开发者徽章、is_mine、liked/favorited 布尔化、剔除 user_id）
- 标签 / 帖子列表（含 mine_only 过滤）
- 发帖 / 匿名发帖 / 帖子详情（含 404）/ 评论（含 404）
- 点赞 / 收藏切换
- 删帖（本人 200 / 不存在 404 / 非本人非管理员 403）
- 树洞 列表 / 发布 / 回复 / 删除（404/403/200）
- 通知 列表（含 unread_count）/ 标记已读（404/200）
- 举报（event_bus 经 dummy 注入）
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database
import routers.forum as forum
from dependencies import get_current_user


@pytest.fixture(autouse=True)
def _setup(tmp_path, monkeypatch):
    db = tmp_path / "forum.sqlite"
    monkeypatch.setattr(database, "DB_PATH", db)
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    monkeypatch.setattr(forum, "get_user",
                        lambda u: {"nickname": "Nick", "role": "user"})
    yield


class _DummyBus:
    async def publish(self, *a, **k):
        return None


def _client(role="user", username="tester"):
    app = FastAPI()
    app.include_router(forum.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": username, "role": role}
    app.state.event_bus = _DummyBus()
    return TestClient(app)


# ---------------------------------------------------------------------------
# 记录公开化
# ---------------------------------------------------------------------------
def test_public_record_normal():
    rec = {"id": 1, "user_id": "tester", "_viewer": "tester", "like_count": 5}
    out = forum._forum_public_user_record(rec)
    assert out["author"] == "Nick"
    assert out["developer_badge"] is False
    assert out["is_mine"] is True
    assert "user_id" not in out


def test_public_record_anonymous():
    rec = {"id": 1, "user_id": "tester", "_viewer": "other", "is_anonymous": True}
    out = forum._forum_public_user_record(rec)
    assert out["author"] == "匿名同学"
    assert out["is_mine"] is False


def test_public_record_admin_badge():
    forum.get_user = lambda u: {"nickname": "Boss", "role": "admin"}
    rec = {"id": 1, "user_id": "admin", "_viewer": "x", "is_anonymous": False}
    out = forum._forum_public_user_record(rec)
    assert out["developer_badge"] is True
    assert out["author"] == "Boss"


def test_public_record_bool_flags():
    rec = {"id": 1, "user_id": "u", "_viewer": "x", "liked": 1, "favorited": 0, "is_anonymous": False}
    out = forum._forum_public_user_record(rec)
    assert out["liked"] is True
    assert out["favorited"] is False


# ---------------------------------------------------------------------------
# 标签 / 列表
# ---------------------------------------------------------------------------
def test_tags_empty():
    c = _client()
    r = c.get("/v1/forum/tags")
    assert r.status_code == 200
    assert r.json()["tags"] == []


def test_posts_list_after_create():
    c = _client()
    c.post("/v1/forum/posts", json={
        "title": "测试帖子标题", "content": "内容", "tags": ["闲聊"],
        "is_anonymous": False,
    })
    r = c.get("/v1/forum/posts")
    assert r.status_code == 200
    assert len(r.json()["posts"]) == 1


def test_posts_list_mine_only_filter(monkeypatch):
    base = {
        "id": 1, "user_id": "tester", "title": "t", "content": "c",
        "is_anonymous": 0, "status": "normal", "view_count": 0, "like_count": 0,
        "comment_count": 0, "created_at": 0, "updated_at": 0, "liked": 0,
        "favorited": 0, "tags": [],
    }

    def fake_list(user_id, tag="", sort="new", search="", unresolved=False, limit=50):
        return [
            dict(base, id=1, is_mine=True),
            dict(base, id=2, is_mine=False),
        ]

    monkeypatch.setattr(database, "list_forum_posts", fake_list)
    c = _client()
    assert len(c.get("/v1/forum/posts").json()["posts"]) == 2
    # mine_only 只保留 is_mine=True 的帖子
    assert len(c.get("/v1/forum/posts?mine_only=true").json()["posts"]) == 1


def test_create_anonymous_post_hides_author():
    c = _client()
    r = c.post("/v1/forum/posts", json={
        "title": "匿名发帖标题", "content": "内容", "tags": ["求助"],
        "is_anonymous": True,
    })
    assert r.status_code == 200
    post = r.json()["post"]
    assert post["author"] == "匿名同学"
    assert "user_id" not in post


# ---------------------------------------------------------------------------
# 帖子详情 / 评论
# ---------------------------------------------------------------------------
def test_post_detail_404():
    c = _client()
    r = c.get("/v1/forum/posts/99999")
    assert r.status_code == 404


def test_post_detail_and_comments():
    c = _client()
    created = c.post("/v1/forum/posts", json={
        "title": "详情测试标题", "content": "内容", "tags": [],
        "is_anonymous": False,
    }).json()["post"]
    pid = created["id"]
    # 详情
    r = c.get(f"/v1/forum/posts/{pid}")
    assert r.status_code == 200
    assert r.json()["post"]["id"] == pid
    # 评论
    rc = c.post(f"/v1/forum/posts/{pid}/comments", json={
        "content": "一条评论", "is_anonymous": False,
    })
    assert rc.status_code == 200
    assert rc.json()["comment"]["content"] == "一条评论"


def test_create_comment_missing_post_404():
    c = _client()
    r = c.post("/v1/forum/posts/99999/comments", json={
        "content": "x", "is_anonymous": False,
    })
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# 点赞 / 收藏
# ---------------------------------------------------------------------------
def test_toggle_like_and_favorite():
    c = _client()
    pid = c.post("/v1/forum/posts", json={
        "title": "点赞测试标题", "content": "内容", "tags": [],
        "is_anonymous": False,
    }).json()["post"]["id"]
    r1 = c.post(f"/v1/forum/posts/{pid}/like")
    assert r1.status_code == 200
    assert r1.json()["active"] is True
    r2 = c.post(f"/v1/forum/posts/{pid}/like")
    assert r2.json()["active"] is False
    rf = c.post(f"/v1/forum/posts/{pid}/favorite")
    assert rf.json()["active"] is True


def test_like_missing_post_404():
    c = _client()
    r = c.post("/v1/forum/posts/99999/like")
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# 删帖
# ---------------------------------------------------------------------------
def test_delete_post_owner_ok():
    c = _client()
    pid = c.post("/v1/forum/posts", json={
        "title": "删除测试标题", "content": "内容", "tags": [],
        "is_anonymous": False,
    }).json()["post"]["id"]
    r = c.delete(f"/v1/forum/posts/{pid}")
    assert r.status_code == 200
    assert r.json()["ok"] is True
    # 已删除
    assert c.get(f"/v1/forum/posts/{pid}").status_code == 404


def test_delete_post_not_found():
    c = _client()
    assert c.delete("/v1/forum/posts/99999").status_code == 404


def test_delete_post_forbidden_for_other():
    c = _client(username="tester")
    pid = c.post("/v1/forum/posts", json={
        "title": "他人帖子标题", "content": "内容", "tags": [],
        "is_anonymous": False,
    }).json()["post"]["id"]
    # 以另一个非管理员身份删除
    c.app.dependency_overrides[get_current_user] = lambda: {"username": "other", "role": "user"}
    r = c.delete(f"/v1/forum/posts/{pid}")
    assert r.status_code == 403


# ---------------------------------------------------------------------------
# 树洞
# ---------------------------------------------------------------------------
def test_treehole_create_and_list():
    c = _client()
    rc = c.post("/v1/forum/treeholes", json={
        "content": "树洞内容", "is_anonymous": True, "allow_reply": True,
    })
    assert rc.status_code == 200
    assert rc.json()["treehole"]["author"] == "匿名同学"
    rl = c.get("/v1/forum/treeholes")
    assert rl.status_code == 200
    assert len(rl.json()["treeholes"]) == 1


def test_treehole_reply_and_delete():
    c = _client()
    tid = c.post("/v1/forum/treeholes", json={
        "content": "可回复树洞", "is_anonymous": False, "allow_reply": True,
    }).json()["treehole"]["id"]
    rr = c.post(f"/v1/forum/treeholes/{tid}/replies", json={
        "content": "回复内容", "is_anonymous": False,
    })
    assert rr.status_code == 200
    # 删除（本人）
    rd = c.delete(f"/v1/forum/treeholes/{tid}")
    assert rd.status_code == 200


def test_treehole_delete_404_and_403():
    c = _client(username="tester")
    assert c.delete("/v1/forum/treeholes/99999").status_code == 404
    tid = c.post("/v1/forum/treeholes", json={
        "content": "他人树洞", "is_anonymous": False, "allow_reply": False,
    }).json()["treehole"]["id"]
    c.app.dependency_overrides[get_current_user] = lambda: {"username": "other", "role": "user"}
    assert c.delete(f"/v1/forum/treeholes/{tid}").status_code == 403


# ---------------------------------------------------------------------------
# 通知
# ---------------------------------------------------------------------------
def test_notifications_empty():
    c = _client()
    r = c.get("/v1/forum/notifications")
    assert r.status_code == 200
    assert r.json()["unread_count"] == 0


def test_notification_read_404_then_200():
    c = _client()
    # 不存在
    assert c.post("/v1/forum/notifications/99999/read").status_code == 404
    # 手动插入一条通知用于已读测试
    conn = database.get_conn()
    conn.execute(
        "INSERT INTO forum_notifications "
        "(user_id, kind, content, target_type, target_id, is_read, created_at) "
        "VALUES (?, 'like', '有人赞了你的帖子', 'post', 1, 0, ?)",
        ("tester", int(__import__("time").time())),
    )
    conn.commit()
    conn.close()
    nid = database.list_forum_notifications("tester")[0]["id"]
    r = c.post(f"/v1/forum/notifications/{nid}/read")
    assert r.status_code == 200
    assert r.json()["ok"] is True


# ---------------------------------------------------------------------------
# 举报
# ---------------------------------------------------------------------------
def test_report_creates():
    c = _client()
    r = c.post("/v1/forum/reports", json={
        "target_type": "post", "target_id": 1, "reason": "含有违规内容",
    })
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["report_id"] >= 1
