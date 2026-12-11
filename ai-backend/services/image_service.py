"""高质量生图服务：主通道 NexaAPI（FLUX.1 Pro），备用通道 Cloudflare Workers AI（FLUX.1 schnell）。

设计要点：
- 对外只有一个入口 ``generate_image()``，返回「图片 URL」或「data: URI」，调用方不必关心走了哪家。
- 主通道超时 / 429 / 5xx / 网络错误立即静默降级到备用通道；两条都挂才抛 ``ImageServiceError``。
- API Key 全部来自环境变量，代码里不出现任何密钥；没配 key 时 ``configured_channels()`` 为空，
  调用方（``/v1/draw``）据此回退到旧的多 provider 链，功能不会因为还没申请 key 就断掉。
"""

from __future__ import annotations

import base64
import logging
import os
from typing import Iterable

import httpx

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------- 常量

NEXA_ENDPOINT = "https://nexa-api.com/v1/images/generate"
NEXA_MODEL = "flux-pro"
CLOUDFLARE_ENDPOINT = (
    "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/"
    "@cf/black-forest-labs/flux-1-schnell"
)

DEFAULT_MAIN_TIMEOUT = 20.0
DEFAULT_BACKUP_TIMEOUT = 10.0
DEFAULT_FETCH_TIMEOUT = 20.0

FRIENDLY_ERROR = "生图服务暂时繁忙，请稍后再试"
CLOUDFLARE_MEDIA_TYPE = "image/jpeg"


class ImageServiceError(RuntimeError):
    """两条通道都失败，或者调用参数有问题；消息可直接回给用户。"""


class ImageServiceNotConfigured(ImageServiceError):
    """两个通道的 key 都没配 —— 这不是故障，调用方应回退到旧链路。"""


# ---------------------------------------------------------------- 配置读取
# 注意：这些函数每次调用都读环境变量，方便测试用 monkeypatch.setenv 覆盖，
# 也方便运维改完 .env 重启即生效（不要写成模块级常量）。


def _env_float(name: str, default: float, *, low: float = 0.5, high: float = 120.0) -> float:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        logger.warning("生图配置 %s=%r 不是数字，回落 %.1fs", name, raw, default)
        return default
    # 小于 low 会让请求几乎必然超时，大于 high 又等于没设——两头都夹住
    return min(high, max(low, value))


def main_timeout() -> float:
    return _env_float("IMAGE_MAIN_TIMEOUT", DEFAULT_MAIN_TIMEOUT)


def backup_timeout() -> float:
    return _env_float("IMAGE_BACKUP_TIMEOUT", DEFAULT_BACKUP_TIMEOUT)


def fetch_timeout() -> float:
    return _env_float("IMAGE_FETCH_TIMEOUT", DEFAULT_FETCH_TIMEOUT)


def nexa_key() -> str:
    return (os.getenv("NEXA_API_KEY") or "").strip()


def cloudflare_account_id() -> str:
    return (os.getenv("CLOUDFLARE_ACCOUNT_ID") or "").strip()


def cloudflare_api_token() -> str:
    return (os.getenv("CLOUDFLARE_API_TOKEN") or "").strip()


def _cloudflare_ready() -> bool:
    return bool(cloudflare_account_id() and cloudflare_api_token())


def configured_channels() -> tuple[str, ...]:
    """按优先级返回已配置的通道名；空元组表示「一条都没配」。"""
    channels: list[str] = []
    if nexa_key():
        channels.append("nexa")
    if _cloudflare_ready():
        channels.append("cloudflare")
    return tuple(channels)


# ---------------------------------------------------------------- HTTP 客户端


def _make_client(timeout: float) -> httpx.AsyncClient:
    """建一个一次性客户端。

    显式 ``trust_env=False``：这台机器上装过 MITM 代理（127.0.0.1:26561），
    走系统代理会拿到自签证书直接 CERTIFICATE_VERIFY_FAILED。
    测试会 monkeypatch 掉这个函数，换成带 MockTransport 的客户端。
    """
    return httpx.AsyncClient(timeout=timeout, trust_env=False, follow_redirects=True)


# ---------------------------------------------------------------- 通道实现


def _should_failover(status: int) -> bool:
    """只有『这家现在不行了』才值得换另一家：限流与 5xx。"""
    return status == 429 or status >= 500


def _pick_url(payload: dict) -> str:
    """从 NexaAPI 的几种返回形状里挑出图片地址。"""
    if not isinstance(payload, dict):
        return ""
    for key in ("url", "image_url"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    urls = payload.get("urls")
    if isinstance(urls, list) and urls and isinstance(urls[0], str) and urls[0].strip():
        return urls[0].strip()
    data = payload.get("data")
    if isinstance(data, list) and data and isinstance(data[0], dict):
        for key in ("url", "image_url", "b64_json"):
            value = data[0].get(key)
            if isinstance(value, str) and value.strip():
                if key == "b64_json":
                    return "data:image/png;base64," + value.strip()
                return value.strip()
    job = payload.get("job")
    if isinstance(job, dict):
        result = job.get("result")
        if isinstance(result, dict):
            url = result.get("url")
            if isinstance(url, str) and url.strip():
                return url.strip()
    return ""


async def _generate_nexa(prompt: str, width: int, height: int) -> str:
    payload = {
        "model": NEXA_MODEL,
        "prompt": prompt,
        "width": int(width),
        "height": int(height),
        "num_images": 1,
        "output_format": "png",
        "wait": True,  # 同步等结果，前端不需要轮询
    }
    headers = {
        "Authorization": f"Bearer {nexa_key()}",
        "Content-Type": "application/json",
    }
    async with _make_client(main_timeout()) as client:
        resp = await client.post(NEXA_ENDPOINT, json=payload, headers=headers)
        if resp.status_code != 200:
            raise _ChannelFailed(f"nexa HTTP {resp.status_code}: {resp.text[:200]}")
        try:
            body = resp.json()
        except ValueError as exc:  # 返回了 HTML 之类
            raise _ChannelFailed(f"nexa 返回非 JSON: {exc}") from exc
        url = _pick_url(body)
        if not url:
            raise _ChannelFailed(f"nexa 返回里没有图片地址: {str(body)[:200]}")
        return url


async def _generate_cloudflare(prompt: str) -> str:
    url = CLOUDFLARE_ENDPOINT.format(account_id=cloudflare_account_id())
    headers = {
        "Authorization": f"Bearer {cloudflare_api_token()}",
        "Content-Type": "application/json",
    }
    # schnell 是蒸馏模型，步数少即可；多了只是白花钱
    payload = {"prompt": prompt, "steps": 4}
    async with _make_client(backup_timeout()) as client:
        resp = await client.post(url, json=payload, headers=headers)
        if resp.status_code != 200:
            raise _ChannelFailed(f"cloudflare HTTP {resp.status_code}: {resp.text[:200]}")
        try:
            body = resp.json()
        except ValueError as exc:
            raise _ChannelFailed(f"cloudflare 返回非 JSON: {exc}") from exc
        result = body.get("result") if isinstance(body, dict) else None
        image = ""
        if isinstance(result, dict):
            image = result.get("image") or ""
        if not isinstance(image, str) or not image.strip():
            raise _ChannelFailed(f"cloudflare 返回里没有 image: {str(body)[:200]}")
        image = image.strip()
        if image.startswith("data:"):
            return image
        return f"data:{CLOUDFLARE_MEDIA_TYPE};base64,{image}"


class _ChannelFailed(Exception):
    """单个通道失败的内部信号（不对外暴露）。"""


async def _run_channel(name: str, factory) -> str:
    try:
        return await factory()
    except (httpx.TimeoutException, httpx.NetworkError, _ChannelFailed) as exc:
        raise _ChannelFailed(f"{name}: {exc}") from exc
    except Exception as exc:  # 兜底：任何异常都不能把 500 抛给用户
        raise _ChannelFailed(f"{name}: {type(exc).__name__}: {exc}") from exc


# ---------------------------------------------------------------- 对外入口


async def generate_image(prompt: str, width: int = 1024, height: int = 1024) -> str:
    """生成一张图，返回图片 URL 或 ``data:`` URI。

    - 主通道 NexaAPI 超时 / 429 / 5xx / 网络错误 → 静默切备用通道 Cloudflare；
    - 备用也失败 → 抛 :class:`ImageServiceError`（消息可直接展示给用户）；
    - 两个 key 都没配 → 抛 :class:`ImageServiceNotConfigured`，调用方回退旧链路。
    """
    text = (prompt or "").strip()
    if not text:
        raise ImageServiceError("画面描述不能为空")
    if not (64 <= int(width) <= 4096 and 64 <= int(height) <= 4096):
        raise ImageServiceError("图片尺寸超出范围（64~4096）")

    channels = configured_channels()
    if not channels:
        raise ImageServiceNotConfigured("未配置 NexaAPI / Cloudflare 生图通道")

    errors: list[str] = []

    if "nexa" in channels:
        try:
            url = await _run_channel("nexa", lambda: _generate_nexa(text, width, height))
            logger.info("生图成功：通道=nexa 尺寸=%sx%s", width, height)
            return url
        except _ChannelFailed as exc:
            errors.append(str(exc))
            logger.warning("生图主通道 NexaAPI 失败，降级到 Cloudflare：%s", exc)

    if "cloudflare" in channels:
        try:
            data_uri = await _run_channel("cloudflare", lambda: _generate_cloudflare(text))
            logger.info("生图成功：通道=cloudflare 尺寸=%sx%s", width, height)
            return data_uri
        except _ChannelFailed as exc:
            errors.append(str(exc))
            logger.error("生图备用通道 Cloudflare 失败：%s", exc)

    logger.error("生图全部通道失败：%s", " | ".join(errors))
    raise ImageServiceError(FRIENDLY_ERROR)


# ---------------------------------------------------------------- 取回字节（给 /v1/draw 用）


def guess_media_type(url_or_data_uri: str, content: bytes | None = None) -> str:
    """判断图片 MIME：先看 data URI 前缀，再看字节魔数，最后看后缀。"""
    value = (url_or_data_uri or "").strip()
    if value.startswith("data:"):
        head = value[5:].split(";", 1)[0].strip().lower()
        if head.startswith("image/"):
            return head
    if content:
        if content.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"
        if content.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"
        if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
            return "image/webp"
        if content[:6] in (b"GIF87a", b"GIF89a"):
            return "image/gif"
    lowered = value.lower().split("?", 1)[0]
    for suffix, media in ((".png", "image/png"), (".jpg", "image/jpeg"), (".jpeg", "image/jpeg"),
                          (".webp", "image/webp"), (".gif", "image/gif")):
        if lowered.endswith(suffix):
            return media
    return "image/png"


def decode_data_uri(value: str) -> bytes | None:
    """``data:image/png;base64,xxxx`` → 原始字节；不是 data URI 返回 None。"""
    if not value.startswith("data:"):
        return None
    try:
        _, _, encoded = value.partition(",")
        if not encoded:
            return None
        return base64.b64decode(encoded, validate=False)
    except Exception:  # 损坏的 base64 按失败处理
        return None


async def fetch_image_bytes(url_or_data_uri: str) -> bytes:
    """把生成结果取成字节，供 /v1/draw 直接回二进制（前端渲染逻辑不用改）。"""
    data = decode_data_uri(url_or_data_uri)
    if data is not None:
        if not data:
            raise ImageServiceError(FRIENDLY_ERROR)
        return data
    try:
        async with _make_client(fetch_timeout()) as client:
            resp = await client.get(url_or_data_uri)
            if resp.status_code != 200:
                raise ImageServiceError(FRIENDLY_ERROR)
            return resp.content
    except ImageServiceError:
        raise
    except Exception as exc:
        logger.error("取回生成图片失败：%s", exc)
        raise ImageServiceError(FRIENDLY_ERROR) from exc


def channel_summary() -> str:
    """给日志/健康检查用的一行摘要（不含任何密钥）。"""
    channels: Iterable[str] = configured_channels()
    names = " / ".join(channels) if channels else "未配置"
    return f"生图通道：{names}（主 {main_timeout():.0f}s / 备 {backup_timeout():.0f}s）"
