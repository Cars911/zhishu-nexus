# DEPRECATED: 前端已迁移至 /v1/context/*。保留代码是为了过契约测试。
"""加密存档分片接收。"""
from fastapi import APIRouter, Depends, HTTPException, Request

import archive_handler
import device_risk
from dependencies import _client_ip, get_current_user
from schemas import ArchiveChunk, ArchiveComplete, ArchiveInit
from settings import MASTER_KEY

router = APIRouter(tags=["archive"])


# ============================================================
#  路由：存档接收（HMAC 三重校验 + 分片 + 补包 + 5次熔断）
# ============================================================
@router.post("/v1/archive/init")
def archive_init(info: ArchiveInit, request: Request,
                       current_user: dict = Depends(get_current_user)):
    """客户端发起存档，服务端建会话 + 设备风险评估"""
    # 获取客户端 IP（信任 Cloudflare 转发头）
    client_ip = _client_ip(request)

    # 设备风险评估
    risk = device_risk.assess_risk(
        device_id=info.device_id,
        user_id=current_user["username"],
        ip=client_ip,
        gps=info.encrypted_gps,
        client_timestamp=info.client_timestamp,
    )

    # 红色及以上：暂扣/拒绝
    if risk["action"] in ("quarantine", "reject"):
        raise HTTPException(
            status_code=403,
            detail=f"设备风险等级过高（{risk['level']}）：{risk['reason']}"
        )

    try:
        result = archive_handler.init_session(
            archive_id=info.archive_id,
            total_chunks=info.total_chunks,
            chunk_hmacs=info.chunk_hmacs,
            file_hash=info.file_hash,
            header_b64=info.header,
            tail_b64=info.tail,
            user_id=current_user["username"],
            device_id=info.device_id,
        )
        result["risk_level"] = risk["level"]
        result["risk_action"] = risk["action"]
        return result
    except archive_handler.ArchiveError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/v1/archive/chunk")
def archive_chunk(chunk: ArchiveChunk,
                        current_user: dict = Depends(get_current_user)):
    """接收单片，HMAC 校验后落盘"""
    try:
        return archive_handler.receive_chunk(
            archive_id=chunk.archive_id,
            chunk_index=chunk.chunk_index,
            data_b64=chunk.data,
            master_key=MASTER_KEY,
            user_id=current_user["username"],
        )
    except archive_handler.ArchiveError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/v1/archive/complete")
def archive_complete(info: ArchiveComplete,
                           current_user: dict = Depends(get_current_user)):
    """客户端声明上传完成，服务端检查完整性并合并"""
    try:
        return archive_handler.complete_archive(
            archive_id=info.archive_id,
            master_key=MASTER_KEY,
            user_id=current_user["username"],
        )
    except archive_handler.ArchiveError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/v1/archive/status")
def archive_status(archive_id: str,
                         current_user: dict = Depends(get_current_user)):
    """客户端断点续传时查询已接收分片"""
    return archive_handler.get_status(archive_id, user_id=current_user["username"])


@router.post("/v1/archive/cancel")
def archive_cancel(info: ArchiveComplete,
                         current_user: dict = Depends(get_current_user)):
    """客户端取消上传"""
    return archive_handler.cancel_archive(info.archive_id, user_id=current_user["username"])