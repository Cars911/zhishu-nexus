"""公开招聘报名提交与管理员收件箱。"""
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

import database
from dependencies import _client_ip, require_admin

router = APIRouter(tags=["recruitment"])

DEPARTMENTS = {
    "游戏部（动漫部）",
    "女生部",
    "保密部",
    "财务部",
    "文化部",
    "文武宣传部",
    "体育监督岗",
    "美术设计部",
    "信息编程部",
    "信息部",
    "入/退伍部",
    "自然生物部",
}
_SUBMISSION_WINDOW_SECONDS = 600
_SUBMISSION_MAX_ATTEMPTS = 5
_SUBMISSION_MAX_BUCKETS = 4096
_submission_attempts: dict[str, list[float]] = {}


class ApplicationRequest(BaseModel):
    name: str = Field(min_length=1, max_length=30)
    department: str = Field(min_length=1, max_length=30)


class ApplicationStatusRequest(BaseModel):
    status: Literal["new", "reviewed"]


def _allow_submission(ip: str) -> bool:
    now = time.monotonic()
    if len(_submission_attempts) > _SUBMISSION_MAX_BUCKETS:
        for key in [key for key, values in _submission_attempts.items()
                    if not values or now - values[-1] > _SUBMISSION_WINDOW_SECONDS]:
            _submission_attempts.pop(key, None)
        if len(_submission_attempts) > _SUBMISSION_MAX_BUCKETS:
            _submission_attempts.clear()

    attempts = [
        submitted_at
        for submitted_at in _submission_attempts.get(ip, [])
        if now - submitted_at < _SUBMISSION_WINDOW_SECONDS
    ]
    if len(attempts) >= _SUBMISSION_MAX_ATTEMPTS:
        _submission_attempts[ip] = attempts
        return False
    attempts.append(now)
    _submission_attempts[ip] = attempts
    return True


@router.post("/v1/recruitment/applications", status_code=201)
def submit_application(req: ApplicationRequest, request: Request):
    name = req.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="请填写姓名")
    if req.department not in DEPARTMENTS:
        raise HTTPException(status_code=422, detail="请选择有效的意向部门")
    if not _allow_submission(_client_ip(request)):
        raise HTTPException(
            status_code=429,
            detail="提交过于频繁，请稍后再试",
            headers={"Retry-After": str(_SUBMISSION_WINDOW_SECONDS)},
        )

    application_id = database.create_recruitment_application(name, req.department)
    return {"ok": True, "id": application_id}


@router.get("/v1/admin/recruitment/applications")
def list_applications(
    limit: int = 100,
    offset: int = 0,
    current_user: dict = Depends(require_admin),
):
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    return {"ok": True, **database.get_recruitment_applications(limit, offset)}


@router.patch("/v1/admin/recruitment/applications/{application_id}")
def update_application_status(
    application_id: int,
    req: ApplicationStatusRequest,
    current_user: dict = Depends(require_admin),
):
    if not database.update_recruitment_application_status(application_id, req.status):
        raise HTTPException(status_code=404, detail="报名记录不存在")
    return {"ok": True, "id": application_id, "status": req.status}
