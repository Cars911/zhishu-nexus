# ============================================================
#  tests/test_ocr_provider_auto.py — 自动生成的 ocr_provider.py 单元测试
#  仅覆盖，绝不修改业务代码。
#  通过 monkeypatch Config 与各 provider 的 _PROVIDERS 注册表，
#  用内存假 provider 替代真实网络调用。
# ============================================================
import sys
import asyncio
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ocr_provider
from config import Config

# 记录假 provider 的调用顺序
_CALL_LOG = []


# ----------------------------- 返回结构 -----------------------------

def test_ok_shape():
    res = ocr_provider._ok("标题", "baidu")
    assert res["ok"] is True
    assert res["text"] == "标题"
    assert res["provider"] == "baidu"
    assert res["error"] is None
    assert res["segments"][0]["text"] == "标题"
    assert res["segments"][0]["confidence"] == 1.0


def test_fail_shape():
    res = ocr_provider._fail("tencent", "boom")
    assert res["ok"] is False
    assert res["text"] == ""
    assert res["provider"] == "tencent"
    assert res["error"] == "boom"
    assert res["segments"] == []


# ----------------------------- 基类 -----------------------------

def test_base_provider_defaults():
    p = ocr_provider.OCRProvider()
    assert p.is_configured() is True

    async def run():
        try:
            await p.recognize(b"x", "image/png")
        except NotImplementedError:
            return True
        return False

    assert asyncio.run(run()) is True


# ----------------------------- 各 provider 的 is_configured -----------------------------

def test_baidu_is_configured(monkeypatch):
    monkeypatch.setattr(Config, "BAIDU_OCR_AK", "")
    monkeypatch.setattr(Config, "BAIDU_OCR_SK", "")
    assert ocr_provider.BaiduOCR().is_configured() is False
    monkeypatch.setattr(Config, "BAIDU_OCR_AK", "ak")
    monkeypatch.setattr(Config, "BAIDU_OCR_SK", "sk")
    assert ocr_provider.BaiduOCR().is_configured() is True


def test_aliyun_is_configured(monkeypatch):
    monkeypatch.setattr(Config, "ALIYUN_OCR_KEY", "")
    assert ocr_provider.AliyunOCR().is_configured() is False
    monkeypatch.setattr(Config, "ALIYUN_OCR_KEY", "appcode")
    assert ocr_provider.AliyunOCR().is_configured() is True


def test_tencent_is_configured(monkeypatch):
    monkeypatch.setattr(Config, "TENCENT_OCR_SECRET_ID", "")
    monkeypatch.setattr(Config, "TENCENT_OCR_SECRET_KEY", "")
    assert ocr_provider.TencentOCR().is_configured() is False
    monkeypatch.setattr(Config, "TENCENT_OCR_SECRET_ID", "id")
    monkeypatch.setattr(Config, "TENCENT_OCR_SECRET_KEY", "key")
    assert ocr_provider.TencentOCR().is_configured() is True


def test_deepseek_is_configured(monkeypatch):
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "")
    assert ocr_provider.DeepSeekMultimodalOCR().is_configured() is False
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "sk")
    assert ocr_provider.DeepSeekMultimodalOCR().is_configured() is True


# ----------------------------- recognize_image 编排（内存假 provider） -----------------------------

def _fake_provider_class(name, ok):
    """生成一个假 provider 类，记录被调用，并按 ok 返回成功/失败。"""

    class _P(ocr_provider.OCRProvider):
        def __init__(self):
            self.name = name
            self._ok = ok

        def is_configured(self):
            return True

        async def recognize(self, image_bytes, mime_type):
            _CALL_LOG.append(name)
            if self._ok:
                return ocr_provider._ok("识别结果", name)
            return ocr_provider._fail(name, "fake-error")

    return _P


def test_recognize_image_first_success_no_fallback(monkeypatch):
    _CALL_LOG.clear()
    fake = {
        "a": _fake_provider_class("a", ok=True),
        "b": _fake_provider_class("b", ok=True),
    }
    monkeypatch.setattr(ocr_provider, "_PROVIDERS", fake)
    monkeypatch.setattr(Config, "OCR_PROVIDER_PRIORITY", ["a", "b"])

    res = asyncio.run(ocr_provider.recognize_image(b"img", "image/png"))
    assert res["ok"] is True
    assert res["provider"] == "a"
    # b 不应被调用（a 已成功）
    assert _CALL_LOG == ["a"]


def test_recognize_image_fallback_to_second(monkeypatch):
    _CALL_LOG.clear()
    fake = {
        "a": _fake_provider_class("a", ok=False),
        "b": _fake_provider_class("b", ok=True),
    }
    monkeypatch.setattr(ocr_provider, "_PROVIDERS", fake)
    monkeypatch.setattr(Config, "OCR_PROVIDER_PRIORITY", ["a", "b"])

    res = asyncio.run(ocr_provider.recognize_image(b"img", "image/png"))
    assert res["ok"] is True
    assert res["provider"] == "b"
    assert _CALL_LOG == ["a", "b"]


def test_recognize_image_all_fail(monkeypatch):
    _CALL_LOG.clear()
    fake = {
        "a": _fake_provider_class("a", ok=False),
        "b": _fake_provider_class("b", ok=False),
    }
    monkeypatch.setattr(ocr_provider, "_PROVIDERS", fake)
    monkeypatch.setattr(Config, "OCR_PROVIDER_PRIORITY", ["a", "b"])

    res = asyncio.run(ocr_provider.recognize_image(b"img", "image/png"))
    assert res["ok"] is False
    assert "a" in res["error"] and "b" in res["error"]


def test_recognize_image_skips_unconfigured(monkeypatch):
    _CALL_LOG.clear()

    class _Unconfigured(ocr_provider.OCRProvider):
        def __init__(self):
            self.name = "u"

        def is_configured(self):
            return False

        async def recognize(self, b, m):
            _CALL_LOG.append("u")
            return ocr_provider._ok("x", "u")

    class _Good(ocr_provider.OCRProvider):
        def __init__(self):
            self.name = "g"

        def is_configured(self):
            return True

        async def recognize(self, b, m):
            _CALL_LOG.append("g")
            return ocr_provider._ok("good", "g")

    fake = {"u": _Unconfigured, "g": _Good}
    monkeypatch.setattr(ocr_provider, "_PROVIDERS", fake)
    monkeypatch.setattr(Config, "OCR_PROVIDER_PRIORITY", ["u", "g"])

    res = asyncio.run(ocr_provider.recognize_image(b"img", "image/png"))
    assert res["ok"] is True
    assert res["provider"] == "g"
    # 未配置的 u 不应被调用
    assert _CALL_LOG == ["g"]


def test_recognize_image_no_provider_configured(monkeypatch):
    # 真实 provider 全部未配置 key 时应返回“未配置”错误
    monkeypatch.setattr(Config, "BAIDU_OCR_AK", "")
    monkeypatch.setattr(Config, "BAIDU_OCR_SK", "")
    monkeypatch.setattr(Config, "ALIYUN_OCR_KEY", "")
    monkeypatch.setattr(Config, "TENCENT_OCR_SECRET_ID", "")
    monkeypatch.setattr(Config, "TENCENT_OCR_SECRET_KEY", "")
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "")
    # 保持真实优先级，但所有 provider 都未配置 key
    monkeypatch.setattr(Config, "OCR_PROVIDER_PRIORITY",
                        ["baidu", "aliyun", "tencent", "deepseek"])

    res = asyncio.run(ocr_provider.recognize_image(b"img", "image/png"))
    assert res["ok"] is False
    assert "未配置" in res["error"]
