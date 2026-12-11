# ocr_provider.py
# 拍照搜题功能：统一 OCR 抽象层
# 支持 4 家 provider：百度 / 阿里 / 腾讯 / DeepSeek 多模态
# 按 OCR_PROVIDER_PRIORITY 顺序调用，第一家失败自动 fallback 到下一家

import asyncio
import base64
import json
import logging
import os
import time

import httpx

from config import Config
from upstream_transport import httpx_transport_kwargs

logger = logging.getLogger(__name__)

# 一次 OCR 请求允许消耗的总时间（秒）。各 provider 自己的 httpx 超时是 15~60s，
# 串行 fallback 最坏能拖到两分半，所以必须有整请求预算：超了就停手，把额度退给用户。
DEFAULT_TOTAL_BUDGET_SECONDS = 45.0
MIN_ATTEMPT_SECONDS = 0.5


def total_budget_seconds() -> float:
    """读 OCR_TOTAL_BUDGET，非法值回落到默认值。"""
    raw = os.getenv("OCR_TOTAL_BUDGET")
    if raw is None or not raw.strip():
        return DEFAULT_TOTAL_BUDGET_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_TOTAL_BUDGET_SECONDS
    return value if value > 0 else DEFAULT_TOTAL_BUDGET_SECONDS


# ---------------------------------------------------------------------------
# 统一返回结构
# {
#   "ok": bool,
#   "text": str,                    # 拼接后的全文
#   "segments": [                   # 分段（每行/每题）
#     {"text": str, "bbox": [...], "confidence": float}
#   ],
#   "provider": str,                # 实际生效的 provider 名
#   "error": str | None
# }
# ---------------------------------------------------------------------------


def _ok(text: str, provider: str, segments=None) -> dict:
    return {
        "ok": True,
        "text": text,
        "segments": segments or [{"text": text, "bbox": None, "confidence": 1.0}],
        "provider": provider,
        "error": None,
    }


def _fail(provider: str, error: str) -> dict:
    return {
        "ok": False,
        "text": "",
        "segments": [],
        "provider": provider,
        "error": error,
    }


# ===========================================================================
# Provider 基类
# ===========================================================================
class OCRProvider:
    name = "base"

    def is_configured(self) -> bool:
        """是否配置了 key（决定要不要尝试这一家）"""
        return True

    async def recognize(self, image_bytes: bytes, mime_type: str) -> dict:
        raise NotImplementedError


# ===========================================================================
# 百度云 OCR
# 文档：https://ai.baidu.com/ai-doc/OCR/Ck3h7y2ia
# ===========================================================================
class BaiduOCR(OCRProvider):
    name = "baidu"
    TOKEN_URL = "https://aip.baidubce.com/oauth/2.0/token"
    OCR_URL = "https://aip.baidubce.com/rest/2.0/ocr/v1/general_basic"

    # access_token 缓存（进程内）
    _token_cache: dict = {}

    def is_configured(self) -> bool:
        return bool(Config.BAIDU_OCR_AK and Config.BAIDU_OCR_SK)

    async def _get_access_token(self) -> str:
        cache = BaiduOCR._token_cache
        now = time.time()
        if cache.get("token") and cache.get("expire", 0) > now + 60:
            return cache["token"]

        params = {
            "grant_type": "client_credentials",
            "client_id": Config.BAIDU_OCR_AK,
            "client_secret": Config.BAIDU_OCR_SK,
        }
        async with httpx.AsyncClient(timeout=15, **httpx_transport_kwargs()) as client:
            r = await client.post(self.TOKEN_URL, params=params)
            r.raise_for_status()
            data = r.json()

        token = data.get("access_token")
        if not token:
            raise RuntimeError(f"百度 access_token 获取失败: {data}")
        cache["token"] = token
        cache["expire"] = now + float(data.get("expires_in", 2592000))
        return token

    async def recognize(self, image_bytes: bytes, mime_type: str) -> dict:
        token = await self._get_access_token()
        img_b64 = base64.b64encode(image_bytes).decode()

        async with httpx.AsyncClient(timeout=20, **httpx_transport_kwargs()) as client:
            r = await client.post(
                self.OCR_URL,
                params={"access_token": token},
                data={"image": img_b64, "language_type": "CHN_ENG"},
            )
            r.raise_for_status()
            data = r.json()

        if data.get("error_code"):
            return _fail(self.name, f"百度 OCR 错误 {data['error_code']}: {data.get('error_msg')}")

        words = data.get("words_result") or []
        text = "\n".join(w["words"] for w in words)
        segments = [
            {"text": w["words"], "bbox": None, "confidence": 1.0}
            for w in words
        ]
        return _ok(text, self.name, segments)


# ===========================================================================
# 阿里云 OCR（OCR-API 形式，APPCode 鉴权）
# 文档：https://market.aliyun.com/products/57124001/cmapi021858.html
# ===========================================================================
class AliyunOCR(OCRProvider):
    name = "aliyun"
    URL = "https://ocr-api.cn-hangzhou.aliyuncs.com/ocr-api/ocr"

    def is_configured(self) -> bool:
        return bool(Config.ALIYUN_OCR_KEY)

    async def recognize(self, image_bytes: bytes, mime_type: str) -> dict:
        img_b64 = base64.b64encode(image_bytes).decode()
        headers = {
            "Authorization": f"APPCODE {Config.ALIYUN_OCR_KEY}",
            "Content-Type": "application/json; charset=UTF-8",
        }
        body = {"img": img_b64}

        async with httpx.AsyncClient(timeout=20, **httpx_transport_kwargs()) as client:
            r = await client.post(self.URL, headers=headers, json=body)
            r.raise_for_status()
            data = r.json()

        # 不同版本的阿里云 OCR-API 返回结构略有差异，这里做兼容
        if isinstance(data, dict) and data.get("code") not in (None, 0, "0", "200"):
            return _fail(self.name, f"阿里云 OCR 错误: {data}")

        items = data.get("data") or data.get("content") or []
        if isinstance(items, str):
            return _ok(items, self.name)

        # items 可能是 [{words:..}, {text:..}, ...]
        lines = []
        segments = []
        for it in items:
            t = it.get("words") or it.get("text") or it.get("content") or ""
            if t:
                lines.append(t)
                segments.append({"text": t, "bbox": None, "confidence": 1.0})
        text = "\n".join(lines)
        return _ok(text, self.name, segments)


# ===========================================================================
# 腾讯云 OCR
# 用 TC3-HMAC-SHA256 签名。这里简化实现，签名失败时直接抛错让上层 fallback。
# 文档：https://cloud.tencent.com/document/product/866/33518
# ===========================================================================
class TencentOCR(OCRProvider):
    name = "tencent"
    HOST = "ocr.tencentcloudapi.com"
    ENDPOINT = "https://ocr.tencentcloudapi.com"

    def is_configured(self) -> bool:
        return bool(Config.TENCENT_OCR_SECRET_ID and Config.TENCENT_OCR_SECRET_KEY)

    async def recognize(self, image_bytes: bytes, mime_type: str) -> dict:
        # 腾讯云签名较复杂，这里实现一个简化版（GeneralBasicOCR）
        try:
            result = await self._call_general_basic(image_bytes)
            return result
        except Exception as e:
            return _fail(self.name, f"腾讯云 OCR 调用失败: {e}")

    async def _call_general_basic(self, image_bytes: bytes) -> dict:
        import hashlib
        import hmac

        service = "ocr"
        action = "GeneralBasicOCR"
        version = "2018-11-19"
        region = "ap-guangzhou"
        timestamp = int(time.time())
        date = time.strftime("%Y-%m-%d", time.gmtime(timestamp))

        img_b64 = base64.b64encode(image_bytes).decode()
        payload = {"ImageBase64": img_b64, "IsPdf": False, "LanguageType": "auto"}

        # 1. 拼接规范请求串
        canonical_uri = "/"
        canonical_querystring = ""
        canonical_headers = (
            f"content-type:application/json; charset=utf-8\n"
            f"host:{self.HOST}\n"
            f"x-tc-action:{action.lower()}\n"
        )
        signed_headers = "content-type;host;x-tc-action"
        hashed_payload = hashlib.sha256(json.dumps(payload).encode()).hexdigest()
        canonical_request = (
            f"POST\n{canonical_uri}\n{canonical_querystring}\n"
            f"{canonical_headers}\n{signed_headers}\n{hashed_payload}"
        )

        # 2. 拼接签名串
        algorithm = "TC3-HMAC-SHA256"
        hashed_canonical_request = hashlib.sha256(
            canonical_request.encode()
        ).hexdigest()
        credential_scope = f"{date}/{service}/tc3_request"
        string_to_sign = (
            f"{algorithm}\n{timestamp}\n{credential_scope}\n"
            f"{hashed_canonical_request}"
        )

        # 3. 计算签名
        def _hmac_sha256(key: bytes, msg: str) -> bytes:
            return hmac.new(key, msg.encode(), hashlib.sha256).digest()

        secret_date = _hmac_sha256(
            ("TC3" + Config.TENCENT_OCR_SECRET_KEY).encode(), date
        )
        secret_service = _hmac_sha256(secret_date, service)
        secret_signing = _hmac_sha256(secret_service, "tc3_request")
        signature = hmac.new(
            secret_signing, string_to_sign.encode(), hashlib.sha256
        ).hexdigest()

        authorization = (
            f"{algorithm} Credential={Config.TENCENT_OCR_SECRET_ID}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )

        headers = {
            "Authorization": authorization,
            "Content-Type": "application/json; charset=utf-8",
            "Host": self.HOST,
            "X-TC-Action": action,
            "X-TC-Version": version,
            "X-TC-Timestamp": str(timestamp),
            "X-TC-Region": region,
        }

        async with httpx.AsyncClient(timeout=20, **httpx_transport_kwargs()) as client:
            r = await client.post(
                self.ENDPOINT, headers=headers, params={}, json=payload
            )
            r.raise_for_status()
            data = r.json()

        resp = data.get("Response", {})
        if resp.get("Error"):
            return _fail(
                self.name,
                f"腾讯云错误 {resp['Error'].get('Code')}: {resp['Error'].get('Message')}"
            )

        items = resp.get("TextDetections") or []
        lines = []
        segments = []
        for it in items:
            t = it.get("DetectedText") or ""
            if t:
                lines.append(t)
                confidence = it.get("Confidence", 0)
                segments.append({
                    "text": t,
                    "bbox": None,
                    "confidence": float(confidence) / 100.0 if confidence else 1.0,
                })
        text = "\n".join(lines)
        return _ok(text, self.name, segments)


# ===========================================================================
# DeepSeek 多模态 fallback
# 把图片 base64 后塞进 messages 的 image_url，让 DeepSeek 直接读题
# ===========================================================================
class DeepSeekMultimodalOCR(OCRProvider):
    name = "deepseek"

    def is_configured(self) -> bool:
        return bool(Config.DEEPSEEK_API_KEY)

    async def recognize(self, image_bytes: bytes, mime_type: str) -> dict:
        img_b64 = base64.b64encode(image_bytes).decode()
        data_url = f"data:{mime_type or 'image/jpeg'};base64,{img_b64}"

        system_prompt = (
            "你是一个题目 OCR 引擎。用户会给你一张作业/试题图片。"
            "请把图片里所有的题目文字按出现顺序逐行输出，"
            "保持原题号（如 1. 2. 3.），不要解答，不要解释，不要加任何前后缀。"
            "如果是数学题里的公式，用纯文本尽量还原（如 sqrt(2)、x^2+1=0）。"
        )

        body = {
            "model": Config.DEEPSEEK_MULTIMODAL_MODEL,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "请识别这张图片里的所有题目文字，按行输出。"
                        },
                        {
                            "type": "image_url",
                            "image_url": {"url": data_url},
                        },
                    ],
                },
            ],
            "temperature": 0.1,
            "stream": False,
        }

        headers = {
            "Authorization": f"Bearer {Config.DEEPSEEK_API_KEY}",
            "Content-Type": "application/json",
        }

        async with httpx.AsyncClient(timeout=60, **httpx_transport_kwargs()) as client:
            r = await client.post(
                Config.DEEPSEEK_ENDPOINT, headers=headers, json=body
            )
            r.raise_for_status()
            data = r.json()

        try:
            text = data["choices"][0]["message"]["content"].strip()
        except (KeyError, IndexError):
            return _fail(self.name, f"DeepSeek 多模态返回结构异常: {data}")

        if not text:
            return _fail(self.name, "DeepSeek 多模态返回空内容")

        segments = [
            {"text": line, "bbox": None, "confidence": 0.85}
            for line in text.split("\n") if line.strip()
        ]
        return _ok(text, self.name, segments)


# ===========================================================================
# OCR.space（免费版：邮箱注册即可，单 API Key，免信用卡）
# 文档：https://ocr.space/api
# 免费版每月 2.5 万次；支持 base64 / URL；简体中文用 language=chs
# ===========================================================================
class OCRSpaceOCR(OCRProvider):
    name = "ocrspace"
    URL = "https://api.ocr.space/parse/image"

    def is_configured(self) -> bool:
        return bool(Config.OCR_SPACE_API_KEY)

    async def recognize(self, image_bytes: bytes, mime_type: str) -> dict:
        img_b64 = base64.b64encode(image_bytes).decode()
        data = {
            "apikey": Config.OCR_SPACE_API_KEY,
            "base64image": f"data:{mime_type or 'image/jpeg'};base64,{img_b64}",
            "language": "chs",
            "isOverlayRequired": "false",
            "scale": "true",
            "OCREngine": "1",
            "filetype": (mime_type or "jpg").split("/")[-1],
        }
        async with httpx.AsyncClient(timeout=30, **httpx_transport_kwargs()) as client:
            r = await client.post(self.URL, data=data)
            r.raise_for_status()
            resp = r.json()

        if resp.get("IsErroredOnProcessing"):
            errs = resp.get("ErrorMessage") or resp.get("ErrorDetails") or ["未知错误"]
            msg = "; ".join(errs) if isinstance(errs, list) else str(errs)
            return _fail(self.name, f"OCR.space 处理失败: {msg}")

        parsed = resp.get("ParsedResults") or []
        lines: list = []
        segments: list = []
        for pr in parsed:
            text = (pr.get("ParsedText") or "").strip()
            if text:
                lines.append(text)
                segments.append({"text": text, "bbox": None, "confidence": 1.0})
        full = "\n".join(lines).strip()
        if not full:
            return _fail(self.name, "OCR.space 未识别到文本")
        return _ok(full, self.name, segments)


# ===========================================================================
# 第三方 API 聚合平台 OCR（POST /image/ocr）
# 作为 OCR.space 失败后的 fallback；请求统一走 services/tool_service.py 代理，
# 密钥只从后端 .env 读取，图片内容不缓存但仍计入日熔断。
# ===========================================================================
class AggregatorOCR(OCRProvider):
    name = "aggregator"

    def is_configured(self) -> bool:
        # 延迟导入，避免 ocr_provider 在模块加载期依赖 services 包
        from services import tool_service
        return tool_service.platform_ready()

    async def recognize(self, image_bytes: bytes, mime_type: str) -> dict:
        from services import tool_service

        result = await asyncio.to_thread(
            tool_service.ocr_image, image_bytes, mime_type or "image/jpeg"
        )
        if not result.get("ok"):
            return _fail(
                self.name, result.get("error") or "聚合平台 OCR 未识别到文本"
            )
        text = result.get("text", "")
        segments = [
            {"text": line, "bbox": None, "confidence": 0.9}
            for line in text.split("\n") if line.strip()
        ]
        return _ok(text, self.name, segments)


# ===========================================================================
# Provider 注册表
# ===========================================================================
_PROVIDERS = {
    "ocrspace": OCRSpaceOCR,
    "aggregator": AggregatorOCR,
    "baidu": BaiduOCR,
    "aliyun": AliyunOCR,
    "tencent": TencentOCR,
    "deepseek": DeepSeekMultimodalOCR,
}


async def recognize_image(image_bytes: bytes, mime_type: str) -> dict:
    """按 OCR_PROVIDER_PRIORITY 顺序调用，第一家失败 fallback 到下一家。

    返回结构：
    {
      "ok": bool,
      "text": str,
      "segments": [{"text":..., "bbox":..., "confidence":...}],
      "provider": str,
      "error": str | None
    }

    如果优先级里所有 provider 都未配置 key，会跳过；
    如果都试过都失败，返回最后一个 provider 的错误。
    """
    priority = Config.OCR_PROVIDER_PRIORITY or ["baidu", "aliyun", "tencent", "deepseek"]
    last_error = "未配置任何 OCR provider"
    deadline = time.monotonic() + total_budget_seconds()

    for name in priority:
        provider_cls = _PROVIDERS.get(name)
        if not provider_cls:
            continue
        provider = provider_cls()
        if not provider.is_configured():
            logger.info("OCR provider %s 未配置 key，跳过", name)
            continue

        remaining = deadline - time.monotonic()
        if remaining < MIN_ATTEMPT_SECONDS:
            last_error = f"OCR 总耗时超过 {total_budget_seconds():.0f}s 预算，已中止"
            logger.warning("OCR 总预算用尽，放弃后续 provider（最后一个错误：%s）", last_error)
            break

        try:
            result = await asyncio.wait_for(
                provider.recognize(image_bytes, mime_type), timeout=remaining
            )
            if result.get("ok"):
                logger.info("OCR 成功，provider=%s", name)
                return result
            last_error = f"{name}: {result.get('error')}"
            logger.warning("OCR provider %s 失败：%s", name, result.get("error"))
        except asyncio.TimeoutError:
            last_error = f"{name}: 超时（总预算 {total_budget_seconds():.0f}s 用尽）"
            logger.warning("OCR provider %s 超时，预算已用尽", name)
            break
        except Exception as e:
            last_error = f"{name}: {e}"
            logger.exception("OCR provider %s 抛异常", name)

    return {
        "ok": False,
        "text": "",
        "segments": [],
        "provider": "",
        "error": f"所有 OCR provider 都失败。最近一次错误：{last_error}",
    }
