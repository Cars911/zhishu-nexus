"""ECDH 密钥交换 + 对话上下文加密存档 + 设备管理。"""
import base64
import time
import uuid as _uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException

import archive_handler
import crypto_core
import database
from dependencies import get_current_user
from schemas import (
    ContextLoad,
    ContextSaveChunk,
    ContextSaveComplete,
    ContextSaveInit,
    DeviceRegister,
    EcdhKeyExchange,
)
from settings import STORAGE_KEY

router = APIRouter(tags=["context"])

_ecdh_sessions: dict[str, dict] = {}
ECDH_SESSION_TTL = 30 * 60  # 30 分钟
_MAX_ECDH_SESSIONS = 2000


def _store_ecdh_session(shared_secret: bytes, user_id: str) -> str:
    # 顺手清理过期会话，避免长期运行内存膨胀
    now = int(time.time())
    expired = [sid for sid, sess in _ecdh_sessions.items() if now - sess["created_at"] > ECDH_SESSION_TTL]
    for sid in expired:
        _ecdh_sessions.pop(sid, None)
    if len(_ecdh_sessions) >= _MAX_ECDH_SESSIONS:
        oldest = min(_ecdh_sessions, key=lambda s: _ecdh_sessions[s]["created_at"])
        _ecdh_sessions.pop(oldest, None)

    sid = _uuid.uuid4().hex
    _ecdh_sessions[sid] = {
        "shared_secret": shared_secret,
        "user_id": user_id,
        "created_at": now,
    }
    return sid


def _get_ecdh_session(sid: str, user_id: str) -> Optional[bytes]:
    """读取共享密钥：会话必须属于当前用户（修复会话串用/越权）。"""
    sess = _ecdh_sessions.get(sid)
    if not sess:
        return None
    if int(time.time()) - sess["created_at"] > ECDH_SESSION_TTL:
        _ecdh_sessions.pop(sid, None)
        return None
    if sess.get("user_id") != user_id:
        return None
    return sess["shared_secret"]


# ============================================================
#  路由：ECDH 密钥交换 + 对话上下文加密存档
# ============================================================
@router.post("/v1/context/key-exchange")
def context_key_exchange(req: EcdhKeyExchange,
                         current_user: dict = Depends(get_current_user)):
    """
    ECDH 密钥交换（P-256）。
    客户端发送公钥，服务端生成临时密钥对，计算共享密钥，返回服务端公钥 + session_id。
    后续上下文保存/读取使用 session_id 对应的共享密钥。
    """
    try:
        client_pubkey = base64.b64decode(req.client_pubkey)
        server_pubkey, shared_secret = crypto_core.ecdh_server_handshake(client_pubkey)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"密钥交换失败: {e}")

    session_id = _store_ecdh_session(shared_secret, current_user["username"])

    return {
        "ok": True,
        "session_id": session_id,
        "server_pubkey": base64.b64encode(server_pubkey).decode(),
        "message": "ECDH 密钥交换成功，会话 30 分钟有效",
    }


@router.post("/v1/context/save/init")
def context_save_init(info: ContextSaveInit,
                      current_user: dict = Depends(get_current_user)):
    """初始化对话上下文保存会话"""
    shared = _get_ecdh_session(info.session_id, current_user["username"])
    if not shared:
        raise HTTPException(status_code=401, detail="密钥会话不存在或已过期")

    try:
        return archive_handler.init_session(
            archive_id=info.archive_id,
            total_chunks=info.total_chunks,
            chunk_hmacs=info.chunk_hmacs,
            file_hash=info.file_hash,
            header_b64=info.header,
            tail_b64=info.tail,
            user_id=current_user["username"],
            device_id=current_user["username"],
        )
    except archive_handler.ArchiveError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/v1/context/save/chunk")
def context_save_chunk(chunk: ContextSaveChunk,
                       current_user: dict = Depends(get_current_user)):
    """上传单个上下文分片"""
    shared = _get_ecdh_session(chunk.session_id, current_user["username"])
    if not shared:
        raise HTTPException(status_code=401, detail="密钥会话不存在或已过期")

    try:
        return archive_handler.receive_chunk(
            archive_id=chunk.archive_id,
            chunk_index=chunk.chunk_index,
            data_b64=chunk.data,
            master_key=shared,
            user_id=current_user["username"],
        )
    except archive_handler.ArchiveError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/v1/context/save/complete")
def context_save_complete(info: ContextSaveComplete,
                          current_user: dict = Depends(get_current_user)):
    """完成上下文保存：校验 → 解密 → 用存储密钥再加密 → 入库"""
    shared = _get_ecdh_session(info.session_id, current_user["username"])
    if not shared:
        raise HTTPException(status_code=401, detail="密钥会话不存在或已过期")

    try:
        return archive_handler.complete_context_save(
            archive_id=info.archive_id,
            master_key=shared,
            storage_key=STORAGE_KEY,
            user_id=current_user["username"],
            context_name=info.context_name,
        )
    except archive_handler.ArchiveError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/v1/context/load")
def context_load(info: ContextLoad,
                 current_user: dict = Depends(get_current_user)):
    """
    读取对话上下文：
    从 DB 解密（存储密钥）→ 用 ECDH 共享密钥再加密 → 分片返回
    """
    shared = _get_ecdh_session(info.session_id, current_user["username"])
    if not shared:
        raise HTTPException(status_code=401, detail="密钥会话不存在或已过期")

    try:
        return archive_handler.load_context(
            user_id=current_user["username"],
            master_key=shared,
            storage_key=STORAGE_KEY,
            context_name=info.context_name,
        )
    except archive_handler.ArchiveError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/v1/context/list")
def context_list(current_user: dict = Depends(get_current_user)):
    """列出用户所有上下文存档"""
    return {"ok": True, "contexts": database.list_contexts(current_user["username"])}


# ============================================================
#  路由：设备管理
# ============================================================
@router.post("/v1/devices/register")
def register_device(req: DeviceRegister,
                    current_user: dict = Depends(get_current_user)):
    """注册新设备（管理员授权后可使用）。

    设备必须归属当前登录用户，忽略请求体里的 user_id（修复越权注册他人设备）。
    """
    device_id = (req.device_id or "").strip()
    if not device_id or len(device_id) > 128:
        raise HTTPException(status_code=400, detail="device_id 不合法")
    ok = database.register_device(device_id, current_user["username"])
    if ok:
        return {"ok": True, "message": "设备注册成功，等待管理员授权"}
    return {"ok": False, "message": "设备已存在"}


@router.get("/v1/devices")
def list_devices(current_user: dict = Depends(get_current_user)):
    """列出当前用户的所有设备"""
    conn = database.get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM devices WHERE user_id=? ORDER BY created_at DESC",
            (current_user["username"],)
        ).fetchall()
    finally:
        conn.close()
    return {"ok": True, "devices": [dict(r) for r in rows]}
