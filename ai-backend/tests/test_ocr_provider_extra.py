# ============================================================
#  tests/test_ocr_provider_extra.py
#  补充覆盖 ocr_provider.py 中各厂商的真实请求路径与错误分支。
#  原则：只通过 monkeypatch 替换 httpx.AsyncClient / 聚合平台代理，
#        绝不修改任何生产代码，也不发起真实外网请求。
# ============================================================
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

import ocr_provider
from config import Config


class FakeResponse:
    """httpx.Response 的最小替身。"""

    def __init__(self, data=None, exc=None, status=200):
        self._data = {} if data is None else data
        self._exc = exc
        self.status_code = status

    def raise_for_status(self):
        if self._exc is not None:
            raise self._exc

    def json(self):
        return self._data


class FakeAsyncClient:
    """按队列返回预设响应，并记录每次 post 的 url / kwargs。"""

    responses = []
    calls = []

    def __init__(self, *args, **kwargs):
        self.init_kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.responses:
            return self.responses.pop(0)
        return FakeResponse({})


@pytest.fixture
def http(monkeypatch):
    FakeAsyncClient.responses = []
    FakeAsyncClient.calls = []
    monkeypatch.setattr(ocr_provider.httpx, "AsyncClient", FakeAsyncClient)
    return FakeAsyncClient


def run(coro):
    return asyncio.run(coro)


def _cached_baidu_token(token="TOK"):
    ocr_provider.BaiduOCR._token_cache.clear()
    ocr_provider.BaiduOCR._token_cache.update(
        {"token": token, "expire": time.time() + 99999}
    )


# ----------------------------- 百度 OCR -----------------------------

def test_baidu_token_cache_hit_skips_http(http):
    _cached_baidu_token("CACHED")
    assert run(ocr_provider.BaiduOCR()._get_access_token()) == "CACHED"
    assert http.calls == []


def test_baidu_token_fetch_success_and_cache(http, monkeypatch):
    monkeypatch.setattr(Config, "BAIDU_OCR_AK", "ak", raising=False)
    monkeypatch.setattr(Config, "BAIDU_OCR_SK", "sk", raising=False)
    ocr_provider.BaiduOCR._token_cache.clear()
    http.responses = [FakeResponse({"access_token": "NEWTOK", "expires_in": 7200})]

    assert run(ocr_provider.BaiduOCR()._get_access_token()) == "NEWTOK"
    assert ocr_provider.BaiduOCR._token_cache["token"] == "NEWTOK"
    assert ocr_provider.BaiduOCR._token_cache["expire"] > time.time()
    assert http.calls[0][1]["params"]["client_id"] == "ak"
    assert http.calls[0][1]["params"]["client_secret"] == "sk"


def test_baidu_token_expired_refetches(http, monkeypatch):
    monkeypatch.setattr(Config, "BAIDU_OCR_AK", "ak", raising=False)
    monkeypatch.setattr(Config, "BAIDU_OCR_SK", "sk", raising=False)
    ocr_provider.BaiduOCR._token_cache.clear()
    ocr_provider.BaiduOCR._token_cache.update(
        {"token": "OLD", "expire": time.time() - 1}
    )
    http.responses = [FakeResponse({"access_token": "FRESH"})]
    assert run(ocr_provider.BaiduOCR()._get_access_token()) == "FRESH"
    assert len(http.calls) == 1


def test_baidu_token_missing_raises(http, monkeypatch):
    monkeypatch.setattr(Config, "BAIDU_OCR_AK", "ak", raising=False)
    monkeypatch.setattr(Config, "BAIDU_OCR_SK", "sk", raising=False)
    ocr_provider.BaiduOCR._token_cache.clear()
    http.responses = [FakeResponse({"error": "invalid_client"})]
    with pytest.raises(RuntimeError, match="access_token"):
        run(ocr_provider.BaiduOCR()._get_access_token())


def test_baidu_recognize_success(http):
    _cached_baidu_token()
    http.responses = [FakeResponse({
        "words_result": [{"words": "题目一"}, {"words": "题目二"}]
    })]
    r = run(ocr_provider.BaiduOCR().recognize(b"img", "image/png"))
    assert r["ok"] is True
    assert r["text"] == "题目一\n题目二"
    assert r["provider"] == "baidu"
    assert len(r["segments"]) == 2
    assert r["segments"][0]["confidence"] == 1.0
    assert http.calls[0][1]["params"]["access_token"] == "TOK"


def test_baidu_recognize_error_code(http):
    _cached_baidu_token()
    http.responses = [FakeResponse({"error_code": 17, "error_msg": "quota"})]
    r = run(ocr_provider.BaiduOCR().recognize(b"img", "image/png"))
    assert r["ok"] is False
    assert "百度 OCR 错误 17" in r["error"]


def test_baidu_recognize_empty_words(http):
    _cached_baidu_token()
    http.responses = [FakeResponse({"words_result": []})]
    r = run(ocr_provider.BaiduOCR().recognize(b"img", "image/png"))
    # _ok() 在 segments 为空时会补一个默认 segment，这里断言实际契约
    assert r["ok"] is True and r["text"] == ""
    assert len(r["segments"]) == 1 and r["segments"][0]["text"] == ""


def test_baidu_is_configured(monkeypatch):
    monkeypatch.setattr(Config, "BAIDU_OCR_AK", "ak", raising=False)
    monkeypatch.setattr(Config, "BAIDU_OCR_SK", "sk", raising=False)
    assert ocr_provider.BaiduOCR().is_configured() is True
    monkeypatch.setattr(Config, "BAIDU_OCR_AK", "", raising=False)
    assert ocr_provider.BaiduOCR().is_configured() is False


# ----------------------------- 阿里云 OCR -----------------------------

def test_aliyun_recognize_dict_items(http, monkeypatch):
    monkeypatch.setattr(Config, "ALIYUN_OCR_KEY", "appcode", raising=False)
    http.responses = [FakeResponse({
        "data": [{"words": "第一行"}, {"text": "第二行"}, {"content": "第三行"}]
    })]
    r = run(ocr_provider.AliyunOCR().recognize(b"img", "image/jpeg"))
    assert r["ok"] is True
    assert r["text"] == "第一行\n第二行\n第三行"
    assert len(r["segments"]) == 3
    assert http.calls[0][1]["headers"]["Authorization"] == "APPCODE appcode"


def test_aliyun_recognize_string_content(http):
    http.responses = [FakeResponse({"content": "整段文字"})]
    r = run(ocr_provider.AliyunOCR().recognize(b"img", "image/jpeg"))
    assert r["ok"] is True and r["text"] == "整段文字"


def test_aliyun_recognize_error_code(http):
    http.responses = [FakeResponse({"code": 400, "message": "bad"})]
    r = run(ocr_provider.AliyunOCR().recognize(b"img", "image/jpeg"))
    assert r["ok"] is False and "阿里云 OCR 错误" in r["error"]


def test_aliyun_recognize_accepts_zero_and_200_code(http):
    for code in (0, "0", "200", None):
        http.responses = [FakeResponse({"code": code, "data": [{"words": "ok"}]})]
        r = run(ocr_provider.AliyunOCR().recognize(b"img", "image/jpeg"))
        assert r["ok"] is True, code


def test_aliyun_recognize_empty_items(http):
    http.responses = [FakeResponse({})]
    r = run(ocr_provider.AliyunOCR().recognize(b"img", "image/jpeg"))
    assert r["ok"] is True and r["text"] == ""


def test_aliyun_is_configured(monkeypatch):
    monkeypatch.setattr(Config, "ALIYUN_OCR_KEY", "", raising=False)
    assert ocr_provider.AliyunOCR().is_configured() is False
    monkeypatch.setattr(Config, "ALIYUN_OCR_KEY", "k", raising=False)
    assert ocr_provider.AliyunOCR().is_configured() is True


# ----------------------------- 腾讯云 OCR -----------------------------

def test_tencent_recognize_success(http, monkeypatch):
    monkeypatch.setattr(Config, "TENCENT_OCR_SECRET_ID", "sid", raising=False)
    monkeypatch.setattr(Config, "TENCENT_OCR_SECRET_KEY", "skey", raising=False)
    http.responses = [FakeResponse({"Response": {
        "TextDetections": [
            {"DetectedText": "第一题", "Confidence": 88},
            {"DetectedText": "第二题", "Confidence": 0},
        ]
    }})]
    r = run(ocr_provider.TencentOCR().recognize(b"img", "image/png"))
    assert r["ok"] is True
    assert r["text"] == "第一题\n第二题"
    assert r["segments"][0]["confidence"] == 0.88
    assert r["segments"][1]["confidence"] == 1.0
    assert "TC3-HMAC-SHA256" in http.calls[0][1]["headers"]["Authorization"]


def test_tencent_recognize_api_error(http, monkeypatch):
    monkeypatch.setattr(Config, "TENCENT_OCR_SECRET_ID", "sid", raising=False)
    monkeypatch.setattr(Config, "TENCENT_OCR_SECRET_KEY", "skey", raising=False)
    http.responses = [FakeResponse({"Response": {
        "Error": {"Code": "AuthFailure", "Message": "签名错误"}
    }})]
    r = run(ocr_provider.TencentOCR().recognize(b"img", "image/png"))
    assert r["ok"] is False and "AuthFailure" in r["error"]


def test_tencent_recognize_exception_is_wrapped(http, monkeypatch):
    monkeypatch.setattr(Config, "TENCENT_OCR_SECRET_ID", "sid", raising=False)
    monkeypatch.setattr(Config, "TENCENT_OCR_SECRET_KEY", "skey", raising=False)
    http.responses = [FakeResponse(exc=RuntimeError("network down"))]
    r = run(ocr_provider.TencentOCR().recognize(b"img", "image/png"))
    assert r["ok"] is False and "腾讯云 OCR 调用失败" in r["error"]


def test_tencent_is_configured(monkeypatch):
    monkeypatch.setattr(Config, "TENCENT_OCR_SECRET_ID", "sid", raising=False)
    monkeypatch.setattr(Config, "TENCENT_OCR_SECRET_KEY", "", raising=False)
    assert ocr_provider.TencentOCR().is_configured() is False


# ----------------------------- DeepSeek 多模态 -----------------------------

def test_deepseek_recognize_success(http, monkeypatch):
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "dk", raising=False)
    http.responses = [FakeResponse({
        "choices": [{"message": {"content": "1. 第一题\n2. 第二题"}}]
    })]
    r = run(ocr_provider.DeepSeekMultimodalOCR().recognize(b"img", "image/png"))
    assert r["ok"] is True
    assert r["text"] == "1. 第一题\n2. 第二题"
    assert r["segments"][0]["confidence"] == 0.85
    assert http.calls[0][1]["headers"]["Authorization"] == "Bearer dk"


def test_deepseek_bad_response_structure(http):
    http.responses = [FakeResponse({"choices": []})]
    r = run(ocr_provider.DeepSeekMultimodalOCR().recognize(b"img", "image/png"))
    assert r["ok"] is False and "返回结构异常" in r["error"]


def test_deepseek_empty_content(http):
    http.responses = [FakeResponse({"choices": [{"message": {"content": "   "}}]})]
    r = run(ocr_provider.DeepSeekMultimodalOCR().recognize(b"img", "image/png"))
    assert r["ok"] is False and "返回空内容" in r["error"]


def test_deepseek_is_configured(monkeypatch):
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "", raising=False)
    assert ocr_provider.DeepSeekMultimodalOCR().is_configured() is False


# ----------------------------- OCR.space -----------------------------

def test_ocrspace_recognize_success(http, monkeypatch):
    monkeypatch.setattr(Config, "OCR_SPACE_API_KEY", "key", raising=False)
    http.responses = [FakeResponse({"ParsedResults": [
        {"ParsedText": "段落一"}, {"ParsedText": "段落二"}
    ]})]
    r = run(ocr_provider.OCRSpaceOCR().recognize(b"img", "image/png"))
    assert r["ok"] is True and r["text"] == "段落一\n段落二"
    assert http.calls[0][1]["data"]["language"] == "chs"


def test_ocrspace_processing_error_list(http):
    http.responses = [FakeResponse({
        "IsErroredOnProcessing": True, "ErrorMessage": ["超时", "重试"]
    })]
    r = run(ocr_provider.OCRSpaceOCR().recognize(b"img", "image/png"))
    assert r["ok"] is False and "超时; 重试" in r["error"]


def test_ocrspace_processing_error_string(http):
    http.responses = [FakeResponse({
        "IsErroredOnProcessing": True, "ErrorDetails": "invalid key"
    })]
    r = run(ocr_provider.OCRSpaceOCR().recognize(b"img", "image/png"))
    assert r["ok"] is False and "invalid key" in r["error"]


def test_ocrspace_no_text(http):
    http.responses = [FakeResponse({"ParsedResults": [{"ParsedText": "  "}]})]
    r = run(ocr_provider.OCRSpaceOCR().recognize(b"img", "image/png"))
    assert r["ok"] is False and "未识别到文本" in r["error"]


def test_ocrspace_is_configured(monkeypatch):
    monkeypatch.setattr(Config, "OCR_SPACE_API_KEY", "", raising=False)
    assert ocr_provider.OCRSpaceOCR().is_configured() is False


# ----------------------------- 聚合平台 fallback -----------------------------

def test_aggregator_recognize_success(monkeypatch):
    from services import tool_service
    monkeypatch.setattr(tool_service, "ocr_image",
                        lambda b, m: {"ok": True, "text": "甲\n乙"})
    r = run(ocr_provider.AggregatorOCR().recognize(b"img", "image/jpeg"))
    assert r["ok"] is True and r["text"] == "甲\n乙"
    assert len(r["segments"]) == 2


def test_aggregator_recognize_failure(monkeypatch):
    from services import tool_service
    monkeypatch.setattr(tool_service, "ocr_image",
                        lambda b, m: {"ok": False, "error": "上游不可用"})
    r = run(ocr_provider.AggregatorOCR().recognize(b"img", "image/jpeg"))
    assert r["ok"] is False and "上游不可用" in r["error"]


def test_aggregator_failure_without_error(monkeypatch):
    from services import tool_service
    monkeypatch.setattr(tool_service, "ocr_image", lambda b, m: {"ok": False})
    r = run(ocr_provider.AggregatorOCR().recognize(b"img", "image/jpeg"))
    assert r["ok"] is False and "未识别到文本" in r["error"]


def test_aggregator_is_configured(monkeypatch):
    from services import tool_service
    monkeypatch.setattr(tool_service, "platform_ready", lambda: True)
    assert ocr_provider.AggregatorOCR().is_configured() is True
    monkeypatch.setattr(tool_service, "platform_ready", lambda: False)
    assert ocr_provider.AggregatorOCR().is_configured() is False


# ----------------------------- recognize_image 回退链 -----------------------------

def test_recognize_image_skips_unconfigured(monkeypatch):
    monkeypatch.setattr(Config, "OCR_PROVIDER_PRIORITY", ["baidu"], raising=False)

    class NeverConfigured(ocr_provider.OCRProvider):
        name = "dummy"

        def is_configured(self):
            return False

    monkeypatch.setitem(ocr_provider._PROVIDERS, "baidu", NeverConfigured)
    r = run(ocr_provider.recognize_image(b"img", "image/png"))
    assert r["ok"] is False and "未配置任何 OCR provider" in r["error"]


def test_recognize_image_unknown_provider_skipped(monkeypatch):
    monkeypatch.setattr(Config, "OCR_PROVIDER_PRIORITY", ["not_exist"], raising=False)
    r = run(ocr_provider.recognize_image(b"img", "image/png"))
    assert r["ok"] is False


def test_recognize_image_falls_back_then_succeeds(monkeypatch):
    class Failing(ocr_provider.OCRProvider):
        name = "failing"

        async def recognize(self, b, m):
            return ocr_provider._fail(self.name, "boom")

    class Working(ocr_provider.OCRProvider):
        name = "working"

        async def recognize(self, b, m):
            return ocr_provider._ok("成功", self.name)

    monkeypatch.setitem(ocr_provider._PROVIDERS, "failing", Failing)
    monkeypatch.setitem(ocr_provider._PROVIDERS, "working", Working)
    monkeypatch.setattr(Config, "OCR_PROVIDER_PRIORITY", ["failing", "working"], raising=False)
    r = run(ocr_provider.recognize_image(b"img", "image/png"))
    assert r["ok"] is True and r["provider"] == "working"


def test_recognize_image_catches_exception(monkeypatch):
    class Exploding(ocr_provider.OCRProvider):
        name = "exploding"

        async def recognize(self, b, m):
            raise ValueError("爆炸")

    monkeypatch.setitem(ocr_provider._PROVIDERS, "exploding", Exploding)
    monkeypatch.setattr(Config, "OCR_PROVIDER_PRIORITY", ["exploding"], raising=False)
    r = run(ocr_provider.recognize_image(b"img", "image/png"))
    assert r["ok"] is False and "爆炸" in r["error"]


def test_recognize_image_all_fail_reports_last(monkeypatch):
    class Failing(ocr_provider.OCRProvider):
        name = "failing"

        async def recognize(self, b, m):
            return ocr_provider._fail(self.name, "最后一次错误")

    monkeypatch.setitem(ocr_provider._PROVIDERS, "failing", Failing)
    monkeypatch.setattr(Config, "OCR_PROVIDER_PRIORITY", ["failing"], raising=False)
    r = run(ocr_provider.recognize_image(b"img", "image/png"))
    assert r["ok"] is False and "最后一次错误" in r["error"]
