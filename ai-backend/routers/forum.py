import asyncio
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request

import auth
import database
from auth import get_user
from dependencies import get_current_user
from services import tool_service
from schemas import (
    ForumCommentRequest,
    ForumPostRequest,
    ForumReportRequest,
    ForumTreeholeReplyRequest,
    ForumTreeholeRequest,
)


router = APIRouter(prefix="/v1/forum", tags=["forum"])


# 论坛所有写接口都要求登录态；人机验证只在登录/注册入口完成一次，
# 发帖、评论、树洞和树洞回复不再重复打断用户。


def _forum_public_user_record(record: dict) -> dict:
    """把数据库行脱敏成前端可直接渲染的公开结构。

    * 匿名帖不泄露任何身份：昵称、uid、角色、蓝V 一律抹掉；
    * 实名帖带 ``author_uid``（业务 NX_UID，不是登录名）供主页跳转与关注使用；
    * ``following`` 由调用方一次性查好关注集合传入，避免 N 条帖子打 N 次库。
    """
    username = record.get("user_id", "")
    user = get_user(username) or {}
    anonymous = bool(record.get("is_anonymous"))
    viewer = record.pop("_viewer", "")
    following_ids = record.pop("_following_ids", None) or set()

    author_uid = "" if anonymous else (user.get("uid") or "")
    role = "" if anonymous else (user.get("role") or "user")
    verified = bool(
        not anonymous
        and (user.get("role") == "admin" or user.get("is_verified") is True)
    )

    record["author"] = "匿名同学" if anonymous else user.get("nickname") or username
    record["developer_badge"] = user.get("role") == "admin"
    record["author_uid"] = author_uid
    record["author_role"] = role
    record["author_verified"] = verified
    record["following"] = bool(author_uid and author_uid in following_ids)
    record["is_mine"] = bool(username and viewer == username)
    record.pop("user_id", None)
    record["is_anonymous"] = anonymous
    if "liked" in record:
        record["liked"] = bool(record["liked"])
    if "favorited" in record:
        record["favorited"] = bool(record["favorited"])
    return record


def _decorate(items: list[dict], current_user: dict) -> list[dict]:
    """一次性取关注集合，批量装饰帖子/评论。"""
    following_ids = database.list_following(current_user.get("uid") or "")
    return [
        _forum_public_user_record(
            {**item, "_viewer": current_user["username"], "_following_ids": following_ids}
        )
        for item in items
    ]


def _resolve_target(user_id: str, current_user: dict) -> dict:
    """按 uid（兼容用户名）定位目标用户；找不到 404，关注自己 400。"""
    key = (user_id or "").strip()[:64]
    target = (auth.get_user_by_uid(key) or get_user(key)) if key else None
    if not target:
        raise HTTPException(status_code=404, detail="用户不存在")
    if target.get("uid") and target.get("uid") == current_user.get("uid"):
        raise HTTPException(status_code=400, detail="不能关注自己")
    return target


def _public_identity(record: dict) -> dict:
    """对外身份卡：只给 uid / 昵称 / 头像 / 角色 / 认证态，绝不下发登录名。"""
    nickname = (record.get("nickname") or "").strip()
    role = record.get("role") or "user"
    return {
        "uid": record.get("uid") or "",
        "nickname": nickname or "同学",
        "display_name": nickname or "同学",
        "avatar_url": record.get("avatar_url") or "",
        "role": role,
        "verified": bool(role == "admin" or record.get("is_verified") is True),
        "official": role == "admin",
        "joined_at": record.get("created_at") or "",
    }


def _require_no_profanity(text: str, label: str) -> None:
    """内容安全网关：命中敏感词直接拦截（HTTP 400）。

    调用 ``tool_service.check_profanity``，其本身 fail-open（远端超时 / 失败
    时本地兜底，再不可用则放行），绝不会因为审核服务异常而阻塞用户发帖。
    """
    result = tool_service.check_profanity(text)
    if result.hit:
        raise HTTPException(status_code=400, detail="您发布的内容包含敏感词，请修改后重试")


@router.get("/tags")
def forum_tags(current_user: dict = Depends(get_current_user)):
    return {"ok": True, "tags": database.list_forum_tags()}


@router.get("/posts")
def forum_posts(
    tag: str = "",
    sort: Literal["new", "hot"] = "new",
    q: str = "",
    unresolved: bool = False,
    mine_only: bool = False,
    current_user: dict = Depends(get_current_user),
):
    posts = database.list_forum_posts(
        user_id=current_user["username"], tag=tag[:40], sort=sort,
        search=q[:100], unresolved=unresolved, limit=50,
    )
    if mine_only:
        posts = [post for post in posts if post.get("is_mine")]
    return {"ok": True, "posts": _decorate(posts, current_user)}


@router.post("/posts")
def forum_create_post(req: ForumPostRequest, current_user: dict = Depends(get_current_user)):
    _require_no_profanity(f"{req.title or ''} {req.content or ''}", "帖子")
    tags = [tag.strip()[:24] for tag in req.tags if tag.strip()][:3]
    post = database.create_forum_post(
        current_user["username"], req.title.strip(), req.content.strip(), req.is_anonymous, tags,
    )
    database.add_user_log(current_user["username"], "forum_post", req.title.strip()[:100], "success")
    return {"ok": True, "post": _decorate([post], current_user)[0]}


@router.get("/posts/{post_id}")
def forum_post_detail(post_id: int, current_user: dict = Depends(get_current_user)):
    post = database.get_forum_post(post_id, increment_view=True)
    if not post:
        raise HTTPException(status_code=404, detail="帖子不存在或已删除")
    following_ids = database.list_following(current_user.get("uid") or "")
    post["comments"] = [
        _forum_public_user_record(
            {**comment, "_viewer": current_user["username"], "_following_ids": following_ids}
        )
        for comment in post["comments"]
    ]
    return {
        "ok": True,
        "post": _forum_public_user_record(
            {**post, "_viewer": current_user["username"], "_following_ids": following_ids}
        ),
    }


@router.post("/posts/{post_id}/comments")
def forum_create_comment(post_id: int, req: ForumCommentRequest, current_user: dict = Depends(get_current_user)):
    _require_no_profanity(req.content or "", "评论")
    comment = database.create_forum_comment(
        current_user["username"], post_id, req.content.strip(), req.is_anonymous,
    )
    if not comment:
        raise HTTPException(status_code=404, detail="帖子不存在或已删除")
    comment["post_id"] = post_id
    return {"ok": True, "comment": _decorate([comment], current_user)[0]}


@router.post("/posts/{post_id}/like")
def forum_toggle_like(post_id: int, current_user: dict = Depends(get_current_user)):
    active = database.toggle_forum_relation(current_user["username"], post_id, "like")
    if active is None:
        raise HTTPException(status_code=404, detail="帖子不存在或已删除")
    post = database.get_forum_post(post_id)
    return {"ok": True, "active": active, "like_count": post["like_count"] if post else 0}


@router.post("/posts/{post_id}/favorite")
def forum_toggle_favorite(post_id: int, current_user: dict = Depends(get_current_user)):
    active = database.toggle_forum_relation(current_user["username"], post_id, "favorite")
    if active is None:
        raise HTTPException(status_code=404, detail="帖子不存在或已删除")
    return {"ok": True, "active": active}


@router.delete("/posts/{post_id}")
def forum_delete_post(post_id: int, current_user: dict = Depends(get_current_user)):
    post = database.get_forum_post(post_id)
    if not post:
        raise HTTPException(status_code=404, detail="帖子不存在或已删除")
    if post["user_id"] != current_user["username"] and current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="只能删除自己的帖子")
    conn = database.get_conn()
    try:
        conn.execute("UPDATE forum_posts SET status='deleted', updated_at=? WHERE id=?", (int(time.time()), post_id))
        conn.execute("DELETE FROM forum_posts_fts WHERE rowid=?", (post_id,))
        conn.commit()
    finally:
        conn.close()
    return {"ok": True}


@router.get("/treeholes")
def forum_treeholes(mine_only: bool = False, current_user: dict = Depends(get_current_user)):
    entries = database.list_forum_treeholes(current_user["username"], mine_only)
    output = []
    for entry in entries:
        viewer = current_user["username"]
        replies = [_forum_public_user_record({**reply, "_viewer": viewer}) for reply in entry.pop("replies", [])]
        entry["replies"] = replies
        entry["allow_reply"] = bool(entry["allow_reply"])
        entry["_viewer"] = viewer
        output.append(_forum_public_user_record(entry))
    return {"ok": True, "treeholes": output}


@router.post("/treeholes")
def forum_create_treehole(req: ForumTreeholeRequest, current_user: dict = Depends(get_current_user)):
    _require_no_profanity(req.content or "", "树洞")
    entry = database.create_forum_treehole(
        current_user["username"], req.content.strip(), req.is_anonymous, req.allow_reply,
    )
    database.add_user_log(current_user["username"], "forum_treehole", "发布树洞", "success")
    entry["_viewer"] = current_user["username"]
    return {"ok": True, "treehole": _forum_public_user_record(entry)}


@router.post("/treeholes/{treehole_id}/replies")
def forum_create_treehole_reply(treehole_id: int, req: ForumTreeholeReplyRequest, current_user: dict = Depends(get_current_user)):
    _require_no_profanity(req.content or "", "树洞回复")
    reply = database.create_treehole_reply(
        current_user["username"], treehole_id, req.content.strip(), req.is_anonymous,
    )
    if not reply:
        raise HTTPException(status_code=404, detail="树洞不存在或未开放回复")
    return {"ok": True, "reply": _forum_public_user_record({**reply, "_viewer": current_user["username"]})}


@router.delete("/treeholes/{treehole_id}")
def forum_delete_treehole(treehole_id: int, current_user: dict = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        entry = conn.execute("SELECT user_id FROM forum_treeholes WHERE id=? AND status='normal'", (treehole_id,)).fetchone()
        if not entry:
            raise HTTPException(status_code=404, detail="树洞不存在或已删除")
        if entry["user_id"] != current_user["username"] and current_user.get("role") != "admin":
            raise HTTPException(status_code=403, detail="只能删除自己的树洞")
        conn.execute("UPDATE forum_treeholes SET status='deleted' WHERE id=?", (treehole_id,))
        conn.commit()
    finally:
        conn.close()
    return {"ok": True}


@router.get("/notifications")
def forum_notifications(current_user: dict = Depends(get_current_user)):
    notifications = database.list_forum_notifications(current_user["username"])
    unread_count = sum(not item["is_read"] for item in notifications)
    return {"ok": True, "notifications": notifications, "unread_count": unread_count}


@router.post("/notifications/{notification_id}/read")
def forum_notification_read(notification_id: int, current_user: dict = Depends(get_current_user)):
    if not database.mark_forum_notification_read(current_user["username"], notification_id):
        raise HTTPException(status_code=404, detail="通知不存在")
    return {"ok": True}


@router.post("/reports")
async def forum_report(req: ForumReportRequest, request: Request, current_user: dict = Depends(get_current_user)):
    report_id = database.add_forum_report(
        current_user["username"], req.target_type, req.target_id, req.reason.strip(),
    )
    asyncio.create_task(request.app.state.event_bus.publish("forum_report", f"举报编号={report_id}", "warning"))
    return {"ok": True, "report_id": report_id}


# ---------------------------------------------------------------- 关注与主页


@router.post("/follow/{user_id}")
def forum_follow(user_id: str, current_user: dict = Depends(get_current_user)):
    """关注某人。user_id 是业务 uid；重复关注幂等返回 200。"""
    target = _resolve_target(user_id, current_user)
    follower = current_user.get("uid") or ""
    if not follower:
        raise HTTPException(status_code=401, detail="登录状态异常，请重新登录")
    database.follow_user(follower, target["uid"])
    stats = database.follow_stats(target["uid"])
    return {
        "ok": True, "is_following": True, "uid": target["uid"],
        "followers": stats["followers"], "following": stats["following"],
    }


@router.delete("/unfollow/{user_id}")
def forum_unfollow(user_id: str, current_user: dict = Depends(get_current_user)):
    """取消关注。本来就是未关注状态也返回 200（幂等）。"""
    key = (user_id or "").strip()[:64]
    target = (auth.get_user_by_uid(key) or get_user(key)) if key else None
    if not target:
        raise HTTPException(status_code=404, detail="用户不存在")
    follower = current_user.get("uid") or ""
    if not follower:
        raise HTTPException(status_code=401, detail="登录状态异常，请重新登录")
    database.unfollow_user(follower, target["uid"])
    stats = database.follow_stats(target["uid"])
    return {
        "ok": True, "is_following": False, "uid": target["uid"],
        "followers": stats["followers"], "following": stats["following"],
    }


@router.get("/users/{user_id}")
def forum_user_card(user_id: str, current_user: dict = Depends(get_current_user)):
    """主页/名片数据：公开身份 + 粉丝数 + 我是否已关注 + 近期实名帖。"""
    key = (user_id or "").strip()[:64]
    target = (auth.get_user_by_uid(key) or get_user(key)) if key else None
    if not target:
        raise HTTPException(status_code=404, detail="用户不存在")

    uid = target.get("uid") or ""
    viewer = current_user.get("uid") or ""
    stats = database.follow_stats(uid)
    return {
        "ok": True,
        "user": _public_identity(target),
        "followers": stats["followers"],
        "following": stats["following"],
        "is_self": bool(uid and uid == viewer),
        "is_following": bool(viewer and uid and database.is_following(viewer, uid)),
        "posts": database.list_user_public_posts(target.get("username") or "", limit=6),
    }
