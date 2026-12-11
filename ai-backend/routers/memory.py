"""用户级长期记忆 · HTTP 接口。

所有路由都只认 ``Depends(get_current_user)`` 返回的 ``uid``：
请求体里携带的 uid / username 一律忽略（Pydantic 默认忽略多余字段）。
没有 uid 的历史 token 直接 403，绝不退化成按用户名共享记忆。

这些路由以 ``include_in_schema=False`` 注册，保持 OpenAPI 99-op 契约不变。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from dependencies import get_current_user
from services import call_quota
from services import past_memory as past_svc
from services import user_memory as svc

router = APIRouter(tags=["memory"])


def _current_uid(current_user: dict) -> str:
    try:
        return svc.normalize_uid((current_user or {}).get("uid"))
    except svc.MemoryAccessError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


class MemoryAddRequest(BaseModel):
    content: str = Field(..., min_length=2, max_length=200)
    category: str = Field("preference", max_length=32)
    importance: float = Field(0.5, ge=0.0, le=1.0)


class MemoryExtractRequest(BaseModel):
    user_message: str = Field(..., min_length=1, max_length=6000)
    assistant_message: str = Field("", max_length=6000)


class MemorySearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    top_k: int = Field(3, ge=1, le=10)


class MemoryIndexRequest(BaseModel):
    text: str = Field(..., min_length=2, max_length=20000)
    title: str = Field("", max_length=80)


@router.get("/v1/memory")
def list_my_memories(current_user: dict = Depends(get_current_user)):
    uid = _current_uid(current_user)
    items = svc.list_memories(uid)
    return {"ok": True, "uid": uid, "count": len(items), "items": items}


@router.post("/v1/memory")
def add_my_memory(req: MemoryAddRequest, current_user: dict = Depends(get_current_user)):
    uid = _current_uid(current_user)
    try:
        item = svc.add_memory(uid, req.category, req.content, req.importance, "manual")
    except svc.MemoryAccessError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "item": item}


@router.post("/v1/memory/extract")
def extract_my_memories(req: MemoryExtractRequest, current_user: dict = Depends(get_current_user)):
    """显式触发一次「小模型/启发式」抽取并入库（也可由聊天链路自动调用）。"""
    uid = _current_uid(current_user)
    items = svc.extract_and_store(uid, req.user_message, req.assistant_message)
    return {"ok": True, "uid": uid, "stored": len(items), "items": items}


@router.post("/v1/memory/clear")
def clear_my_memories(current_user: dict = Depends(get_current_user)):
    uid = _current_uid(current_user)
    return {"ok": True, "deleted": svc.clear_memories(uid)}


@router.delete("/v1/memory/{memory_id}")
def delete_my_memory(memory_id: int, current_user: dict = Depends(get_current_user)):
    uid = _current_uid(current_user)
    deleted = svc.delete_memory(uid, memory_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="记忆不存在或无权删除")
    return {"ok": True, "deleted": deleted}


@router.post("/v1/memory/index")
def index_my_note(req: MemoryIndexRequest, current_user: dict = Depends(get_current_user)):
    """手动「记住这段」：把一段资料立刻写进个人历史记忆（同步，写完即可检索）。"""
    uid = _current_uid(current_user)
    # 向量化是 CPU 成本，先按「每日次数」预扣，超额直接 429。
    call_quota.charge(uid, "index")
    try:
        result = past_svc.index_note(uid, req.text, title=req.title)
    except ValueError as exc:
        # 内容本身不合法，这次没有真的向量化，把预扣的额度退回去。
        call_quota.refund(uid, "index")
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - 向量库异常给 503，别抛 500
        call_quota.refund(uid, "index")
        raise HTTPException(status_code=503, detail=f"历史记忆暂不可用：{exc}") from exc
    return {
        "ok": True,
        "uid": uid,
        "doc_id": (result or {}).get("doc_id", ""),
        "chunks": (result or {}).get("chunks", 0),
    }


@router.post("/v1/memory/search")
def search_my_past(query: MemorySearchRequest, current_user: dict = Depends(get_current_user)):
    """检索个人历史对话向量库（owner 强制等于当前 uid）。"""
    uid = _current_uid(current_user)
    hits = past_svc.search_past_memory(query.query, uid=uid, top_k=query.top_k)
    return {"ok": True, "uid": uid, "count": len(hits), "hits": hits}


@router.get("/v1/memory/prompt")
def preview_my_memory_prompt(current_user: dict = Depends(get_current_user)):
    """调试用：查看下一轮会被注入 System Prompt 的记忆块。"""
    uid = _current_uid(current_user)
    return {"ok": True, "uid": uid, "prompt": svc.build_memory_prompt(uid)}
