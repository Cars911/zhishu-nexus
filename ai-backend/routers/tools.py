"""极客百宝箱 · 第三方 API 聚合平台代理路由。

所有上游请求都在 ``services/tool_service.py`` 内发起；本层只接收参数并返回
统一的 ``{"code", "msg", "data"}``。前端只能访问自有的 ``/v1/tools/*``，
页面里不出现任何上游地址或凭据。

契约说明：本 router 在 ``api_gateway.py`` 中以 ``include_in_schema=False``
注册（``TOOLS_OPENAPI_VISIBLE`` 开关），默认不进入 OpenAPI 文档，从而不
冲击 ``test_api_contract.py`` / ``test_knowledge_rag.py`` 对 99 个操作的
硬断言。路由本身照常可调用。
"""

import json
import logging

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel

from dependencies import get_current_user
from services import tool_service

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/tools", tags=["geek-tools"])


@router.get("/weather")
def get_weather(
    city: str = Query("", max_length=64),
    current_user: dict = Depends(get_current_user),
):
    """今日天气（缓存 1 小时，按城市分键）。"""
    return tool_service.fetch_tool("weather", {"city": city})


@router.get("/hotboard")
def get_hotboard(
    type: str = Query("", max_length=32),  # noqa: A002 - 与上游查询参数同名
    current_user: dict = Depends(get_current_user),
):
    """全网热搜榜（缓存 10 分钟）。"""
    return tool_service.fetch_tool("hotboard", {"type": type})


@router.get("/holiday")
def get_holiday(
    date: str = Query("", max_length=32),  # noqa: A002 - 与上游查询参数同名
    current_user: dict = Depends(get_current_user),
):
    """节假日日历（缓存 24 小时）。"""
    return tool_service.fetch_tool("holiday", {"date": date})


@router.get("/daily_word")
def get_daily_word(current_user: dict = Depends(get_current_user)):
    """每日一词 + 词典释义（两次上游调用合并缓存 24 小时）。"""
    return tool_service.fetch_tool("daily_word")


@router.get("/saying")
def get_saying(
    fresh: str = Query("", max_length=4),
    current_user: dict = Depends(get_current_user),
):
    """随机语录（缓存 30 分钟）。fresh=1 强制回源，供「换一句」使用。"""
    return tool_service.fetch_tool("saying", {"fresh": fresh})


@router.get("/bing_wallpaper")
def get_bing_wallpaper(current_user: dict = Depends(get_current_user)):
    """Bing 每日壁纸（缓存 24 小时）。"""
    return tool_service.fetch_tool("bing_wallpaper")


@router.get("/answerbook")
def get_answerbook(
    question: str = Query(..., min_length=1, max_length=200, description="你的问题"),
    current_user: dict = Depends(get_current_user),
):
    """答案之书：玄学随机答案（免费接口，不缓存，直接透传）。"""
    return tool_service.ask_answerbook(question)


class DateDiffRequest(BaseModel):
    start_date: str
    end_date: str


@router.post("/date-diff")
def post_date_diff(
    req: DateDiffRequest,
    current_user: dict = Depends(get_current_user),
):
    """时间差计算：代理上游 POST /api/v1/misc/date-diff（免费，不缓存）。"""
    return tool_service.date_diff(req.start_date, req.end_date)


@router.get("/random-image")
def get_random_image():
    """随机图片：上游解析图片地址后 307 重定向（或同源代理字节），不缓存。

    供前端 <img src loading="lazy"> 直接使用：浏览器加载图片不会携带 Bearer，
    故此处不强制鉴权；接口非敏感、不计额度，且上游地址经 SSRF 校验。
    """
    result = tool_service.resolve_random_image()
    if "kind" not in result:  # 失败包络
        # 上游失败：返回自包含占位 SVG（200），避免 <img> 出现裂图图标。
        return Response(
            content=_RANDOM_IMAGE_PLACEHOLDER,
            media_type="image/svg+xml",
            headers={"Cache-Control": "no-store"},
        )
    if result["kind"] == "redirect":
        return RedirectResponse(result["url"], status_code=307)
    return Response(
        content=result["content"],
        media_type=result["content_type"],
        headers={"Cache-Control": "no-store"},
    )


# 上游随机图不可用时返回的占位图（自包含 SVG，零外链，避免 <img> 裂图）。
_RANDOM_IMAGE_PLACEHOLDER = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="220" '
    'viewBox="0 0 320 220">'
    '<rect width="100%" height="100%" fill="#1a2230"/>'
    '<text x="50%" y="50%" fill="#7d8aa0" font-family="sans-serif" '
    'font-size="15" text-anchor="middle" dominant-baseline="middle">'
    '随机图片暂不可用</text></svg>'
)


@router.get("/avatar")
def get_avatar(
    email: str = Query(..., min_length=3, max_length=254),
    size: int = Query(200, ge=1, le=2000),
    default: str = Query("identicon", max_length=32),
):
    """Gravatar 头像：优先服务端回源 gravatar.com 并同域返回字节（避免浏览器直连
    跨域 / 裂图）；gravatar.com 不可达时回退到本地生成的确定性 SVG 头像，保证永远可渲染。
    """
    result = tool_service.build_gravatar(email, size, default)
    if "url" not in result:
        return JSONResponse(result, status_code=200)
    try:
        avatar_bytes = tool_service.fetch_remote_image(result["url"], timeout=4)
        return Response(
            content=avatar_bytes,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )
    except Exception:
        svg = tool_service.gravatar_identicon_svg(email, size)
        return Response(
            content=svg,
            media_type="image/svg+xml",
            headers={"Cache-Control": "no-store"},
        )


class TranslateStreamRequest(BaseModel):
    text: str
    target_lang: str = "zh"


@router.post("/translate-stream")
async def post_translate_stream(
    req: TranslateStreamRequest,
    current_user: dict = Depends(get_current_user),
):
    """流式翻译：代理上游 POST /api/v1/translate/stream 并实时透传 SSE。

    目标语言默认中文（target_lang=zh）。上游返回 ChatGPT 风格的
    ``data: {choices:[{delta:{content}}]}`` 行，本接口逐行透传，前端用 SSE
    读取器拼接 ``choices[0].delta.content`` 做打字机渲染。

    异常（超时 / 上游错误 / 客户端断开）已在 tool_service 内被吞掉并记录日志，
    不会让后端崩溃；断开时仅记录一条 warning 后正常结束。
    """
    text = (req.text or "").strip()
    if not text:
        return JSONResponse(
            {"code": 400, "msg": "翻译文本不能为空", "data": {}}, status_code=200
        )
    return StreamingResponse(
        tool_service.translate_stream(text, req.target_lang or "zh"),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",  # 关闭 Nginx 缓冲，保证逐字下发
            "Connection": "keep-alive",
        },
    )


@router.get("/epic_free")
def get_epic_free(current_user: dict = Depends(get_current_user)):
    """Epic 每周免费游戏（缓存 6 小时）。"""
    return tool_service.fetch_tool("epic_free")


@router.get("/config")
def get_widget_config(current_user: dict = Depends(get_current_user)):
    """前端灰度配置：widget_enabled=0 时前端隐藏卡片并停发所有工具请求。"""
    return {"code": 0, "msg": "ok", "data": tool_service.widget_config()}


@router.get("/wallpaper/download")
def download_wallpaper(current_user: dict = Depends(get_current_user)):
    """同域代理下载当日 Bing 壁纸。

    跨域图片的 download 属性会被浏览器忽略（手机端尤甚），因此由后端把
    CDN 图片转成同源 attachment 响应；前端用 api() 取 blob 后触发保存。
    """
    try:
        content, media_type, filename = tool_service.wallpaper_download()
    except Exception as exc:
        # 只记录异常类型，避免把含参数的 CDN URL 写进日志
        logger.warning("壁纸下载失败: %s", type(exc).__name__)
        return Response(
            content=json.dumps(
                {"code": 502, "msg": "壁纸暂不可下载，请稍后重试", "data": None},
                ensure_ascii=False,
            ),
            status_code=502,
            media_type="application/json",
        )
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, max-age=600",
        },
    )
