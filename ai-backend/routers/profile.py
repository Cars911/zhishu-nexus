"""个人资料：昵称、头像、账号信息。

安全要点（都在这一层挡住，不指望前端）：
* 昵称做「长度 + 危险字符」双重校验，禁止尖括号、控制字符与零宽字符；
* 头像走「后缀白名单 + 真实文件头 + Pillow 解码 + 强制重编码 + uuid 无关命名」，
  最终以 WebP 的 ``data:`` URI 存进 ``users.avatar_url`` —— 云托管重启不丢文件，
  也不会把用户上传的原始字节（可能是伪装成 png 的脚本）原样回给浏览器；
* 修改角色/权限这类高危字段一律 403，交给「盾牌」管理员验证流程；
* 这里不接受任何 URL：头像只能由本接口生成，避免存储型 SSRF / XSS。
"""

from __future__ import annotations

import base64
import io
import re
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field

import auth
import user_store
from dependencies import get_current_user

router = APIRouter()

MAX_AVATAR_BYTES = 2 * 1024 * 1024          # 原始上传 2MB 上限
AVATAR_EDGE = 256                            # 归一化到 256×256
AVATAR_MAX_DATA_URI = 400 * 1024             # 入库前的保险线
NICKNAME_MAX_LEN = 24
NICKNAME_MIN_LEN = 1

_ALLOWED_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")
_ALLOWED_CONTENT_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/webp"}
# 控制字符 + 零宽字符：昵称里藏这些只会让 UI 看起来「有字但看不见」
_BAD_CHARS = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\ufeff]")
_HIGH_RISK_FIELDS = frozenset({
    "role", "privileges", "uid", "username", "password", "password_hash",
    # 蓝V/官方认证同理：只能由管理员流程写，普通用户改昵称时夹带也一律 403。
    "is_verified", "verified", "official", "badge",
})


def _users_file():
    """跟随 ``auth.USERS_FILE``：测试会把整库重定向到 tmp，这里必须一起走。"""
    return getattr(auth, "USERS_FILE", None)


class ProfileUpdate(BaseModel):
    """昵称更新请求。多传的字段会被显式识别，用于拦截高危修改。"""

    nickname: Optional[str] = Field(default=None, max_length=200)
    model_config = {"extra": "allow"}


def _sanitize_nickname(raw: str) -> str:
    """校验并规整昵称；不合法直接 400。"""
    text = (raw or "").strip()
    if any(ch in text for ch in "<>"):
        raise HTTPException(status_code=400, detail="昵称不能包含尖括号等特殊符号")
    if _BAD_CHARS.search(text):
        raise HTTPException(status_code=400, detail="昵称包含不可见字符")
    text = re.sub(r"\s+", " ", text)
    if not (NICKNAME_MIN_LEN <= len(text) <= NICKNAME_MAX_LEN):
        raise HTTPException(status_code=400, detail=f"昵称长度需在 {NICKNAME_MIN_LEN}~{NICKNAME_MAX_LEN} 个字符之间")
    return text


def _profile_payload(username: str, record: dict) -> dict:
    nickname = (record.get("nickname") or "").strip()
    avatar_url = record.get("avatar_url") or ""
    return {
        "uid": record.get("uid") or "",
        "username": username,
        # 老用户没设昵称：回退用 username 展示（向后兼容）
        "nickname": nickname,
        "display_name": nickname or username,
        "avatar_url": avatar_url,
        "has_avatar": bool(avatar_url),
        "role": record.get("role") or "user",
    }


def _load_record(username: str) -> dict:
    record = user_store.load_users(_users_file()).get(username)
    if not record:
        raise HTTPException(status_code=404, detail="用户不存在")
    return record


def _reject_high_risk(extra: dict) -> None:
    touched = sorted(_HIGH_RISK_FIELDS & set(extra))
    if touched:
        raise HTTPException(
            status_code=403,
            detail=f"修改 {'/'.join(touched)} 需要管理员验证",
            headers={"X-Nexus-Admin-Required": "1"},
        )


# ---------------------------------------------------------------- 个人资料


@router.get("/v1/user/profile")
async def get_profile(current_user: dict = Depends(get_current_user)):
    username = current_user["username"]
    return _profile_payload(username, _load_record(username))


@router.post("/v1/user/profile")
async def update_profile(payload: ProfileUpdate, current_user: dict = Depends(get_current_user)):
    extra = getattr(payload, "model_extra", None) or {}
    _reject_high_risk(extra)

    username = current_user["username"]
    if payload.nickname is None:
        return _profile_payload(username, _load_record(username))

    nickname = _sanitize_nickname(payload.nickname)
    record = user_store.update_profile(username, nickname=nickname, users_file=_users_file())
    return _profile_payload(username, record)


# ---------------------------------------------------------------- 头像


def _sniff_image(data: bytes) -> str:
    """根据真实文件头判断格式；返回 'png' / 'jpeg' / 'webp' / ''。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return ""


def _normalize_avatar(data: bytes) -> str:
    """校验 → 解码 → 统一裁成 256×256 的 WebP → data URI。"""
    kind = _sniff_image(data)
    if not kind:
        raise HTTPException(status_code=400, detail="这不是有效的图片文件")

    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError:  # pragma: no cover - Pillow 随环境安装
        raise HTTPException(status_code=503, detail="服务器缺少图片处理组件")

    try:
        with Image.open(io.BytesIO(data)) as probe:
            probe.verify()  # 结构损坏的图片在这里就会抛错
        with Image.open(io.BytesIO(data)) as image:
            image = image.convert("RGBA")
            # 居中裁成正方形再缩放，避免头像被拉扁
            side = min(image.size)
            left = (image.width - side) // 2
            top = (image.height - side) // 2
            image = image.crop((left, top, left + side, top + side))
            # 透明图铺白底：多数聊天界面是浅色，透明 PNG 直接转 WebP 会发灰
            background = Image.new("RGB", image.size, (255, 255, 255))
            background.paste(image, mask=image.split()[-1])
            out = io.BytesIO()
            background.resize((AVATAR_EDGE, AVATAR_EDGE), Image.LANCZOS).save(
                out, format="WEBP", quality=88, method=4
            )
    except UnidentifiedImageError:
        raise HTTPException(status_code=400, detail="图片已损坏或格式不受支持")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="图片已损坏或格式不受支持")

    encoded = base64.b64encode(out.getvalue()).decode("ascii")
    data_uri = f"data:image/webp;base64,{encoded}"
    if len(data_uri) > AVATAR_MAX_DATA_URI:  # 正常 256×256 WebP 只有十几 KB，这里是保险
        raise HTTPException(status_code=400, detail="图片处理后仍然过大，请换一张")
    return data_uri


@router.post("/v1/user/avatar")
async def upload_avatar(
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    filename = (file.filename or "").lower()
    if filename and not filename.endswith(_ALLOWED_SUFFIXES):
        raise HTTPException(status_code=400, detail="只支持 png / jpg / webp 图片")
    if file.content_type and file.content_type.lower() not in _ALLOWED_CONTENT_TYPES:
        raise HTTPException(status_code=400, detail="只支持 png / jpg / webp 图片")

    # 先按上限+1 读，超了立刻停 —— 不把几十 MB 的请求体吃进内存
    data = await file.read(MAX_AVATAR_BYTES + 1)
    if len(data) > MAX_AVATAR_BYTES:
        raise HTTPException(status_code=413, detail="头像不能超过 2MB")
    if not data:
        raise HTTPException(status_code=400, detail="上传内容为空")

    data_uri = await __import__("asyncio").to_thread(_normalize_avatar, data)
    username = current_user["username"]
    record = user_store.update_profile(username, avatar_url=data_uri, users_file=_users_file())
    return {"ok": True, "avatar_url": data_uri, "profile": _profile_payload(username, record)}


@router.delete("/v1/user/avatar")
async def delete_avatar(current_user: dict = Depends(get_current_user)):
    username = current_user["username"]
    record = user_store.update_profile(username, avatar_url="", users_file=_users_file())
    return {"ok": True, "profile": _profile_payload(username, record)}
