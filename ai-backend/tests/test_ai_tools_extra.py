"""routers/ai_tools.py 分支补充测试（只加测试，不改生产逻辑）。

此处补齐此前完全没有用例触达的部分：
* 四个生图 provider（Agnes / HF / 百炼 / Pollinations）的成功与全部失败路径；
* /v1/draw 的 provider 选择、尺寸缩放与 fallback 兜底；
* 计算器 AST 白名单的每一条拒绝分支、超大数确认与异常映射；
* 高德地图 POI / 天气 / 上游报错，联网搜索失败；
* PDF 摘要与翻译的解析失败、截断、模型异常。

全部离线：requests 一律替换为假实现。
"""
import ast
import base64
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database
from dependencies import get_current_user
from routers import ai_tools
from schemas import DrawRequest


# ---------------------------------------------------------------------------
# 假响应 / 假 requests
# ---------------------------------------------------------------------------
class _R:
    def __init__(self, status=200, payload=None, content=b"img-bytes",
                 ctype="image/png", text="upstream-text"):
        self.status_code = status
        self._payload = payload
        self.content = content
        self.text = text
        self.headers = {"content-type": ctype}

    def json(self):
        return self._payload


class _FakeRequests:
    """按需返回预设响应或抛异常；列表多于 1 项时依次消费，否则复用末项。

    生产代码通过 ``requests.Timeout`` / ``requests.RequestException`` 取异常类，
    因此替身必须暴露同名属性（指向真实的 requests 异常）。
    """

    Timeout = requests.Timeout
    RequestException = requests.RequestException

    def __init__(self, posts=None, gets=None):
        self._posts = list(posts or [])
        self._gets = list(gets or [])
        self.post_urls = []
        self.get_urls = []

    @staticmethod
    def _pick(seq):
        item = seq.pop(0) if len(seq) > 1 else seq[0]
        if isinstance(item, BaseException):
            raise item
        return item

    def post(self, url, json=None, headers=None, timeout=None):
        self.post_urls.append(url)
        return self._pick(self._posts)

    def get(self, url, timeout=None, stream=False, params=None, allow_redirects=True):
        self.get_urls.append(url)
        return self._pick(self._gets)


B64 = base64.b64encode(b"decoded-image").decode()


# ---------------------------------------------------------------------------
# _draw_with_agnes
# ---------------------------------------------------------------------------
def test_agnes_returns_bytes_from_url(monkeypatch):
    fake = _FakeRequests(
        posts=[_R(payload={"data": [{"url": "https://img.test/1.png"}]})],
        gets=[_R(content=b"PNG-FROM-URL")],
    )
    monkeypatch.setattr(ai_tools, "requests", fake)
    assert ai_tools._draw_with_agnes("猫", 1024, 1024, "") == b"PNG-FROM-URL"
    assert len(fake.post_urls) == 1


def test_agnes_returns_bytes_from_b64(monkeypatch):
    fake = _FakeRequests(posts=[_R(payload={"data": [{"b64_json": B64}]})])
    monkeypatch.setattr(ai_tools, "requests", fake)
    assert ai_tools._draw_with_agnes("猫", 1024, 1024, "m") == b"decoded-image"


def test_agnes_auth_failure_raises_immediately(monkeypatch):
    fake = _FakeRequests(posts=[_R(status=401, text="bad key")])
    monkeypatch.setattr(ai_tools, "requests", fake)
    with pytest.raises(RuntimeError, match="key 失效"):
        ai_tools._draw_with_agnes("猫", 1024, 1024, "")
    assert len(fake.post_urls) == 1, "401 不应重试"


def test_agnes_forbidden_raises_immediately(monkeypatch):
    fake = _FakeRequests(posts=[_R(status=403)])
    monkeypatch.setattr(ai_tools, "requests", fake)
    with pytest.raises(RuntimeError, match="key 失效"):
        ai_tools._draw_with_agnes("猫", 1024, 1024, "")


def test_agnes_retries_three_times_on_http_error(monkeypatch):
    fake = _FakeRequests(posts=[_R(status=500, text="boom")])
    monkeypatch.setattr(ai_tools, "requests", fake)
    with pytest.raises(RuntimeError, match="重试3次"):
        ai_tools._draw_with_agnes("猫", 1024, 1024, "")
    assert len(fake.post_urls) == 3


def test_agnes_empty_data_keeps_retrying(monkeypatch):
    fake = _FakeRequests(posts=[_R(payload={})])
    monkeypatch.setattr(ai_tools, "requests", fake)
    with pytest.raises(RuntimeError, match="重试3次"):
        ai_tools._draw_with_agnes("猫", 1024, 1024, "")


def test_agnes_payload_without_image(monkeypatch):
    fake = _FakeRequests(posts=[_R(payload={"data": [{"foo": "bar"}]})])
    monkeypatch.setattr(ai_tools, "requests", fake)
    with pytest.raises(RuntimeError, match="重试3次"):
        ai_tools._draw_with_agnes("猫", 1024, 1024, "")


def test_agnes_recovers_after_timeout(monkeypatch):
    fake = _FakeRequests(
        posts=[requests.Timeout("slow"), _R(payload={"data": [{"b64_json": B64}]})]
    )
    monkeypatch.setattr(ai_tools, "requests", fake)
    assert ai_tools._draw_with_agnes("猫", 1024, 1024, "") == b"decoded-image"


def test_agnes_swallows_unexpected_exception(monkeypatch):
    fake = _FakeRequests(posts=[ValueError("weird")])
    monkeypatch.setattr(ai_tools, "requests", fake)
    with pytest.raises(RuntimeError, match="重试3次"):
        ai_tools._draw_with_agnes("猫", 1024, 1024, "")


def test_agnes_image_download_failure(monkeypatch):
    fake = _FakeRequests(
        posts=[_R(payload={"data": [{"url": "https://img.test/1.png"}]})],
        gets=[_R(status=404)],
    )
    monkeypatch.setattr(ai_tools, "requests", fake)
    with pytest.raises(RuntimeError, match="重试3次"):
        ai_tools._draw_with_agnes("猫", 1024, 1024, "")


@pytest.mark.parametrize(
    "width,height,ratio,size",
    [
        (1024, 1024, "1:1", "2K"),
        (1536, 1024, "3:2", "3K"),
        (2048, 2048, "2048:2048", "4K"),
        (3000, 3000, "3000:3000", "4K"),
    ],
)
def test_agnes_size_and_ratio_mapping(monkeypatch, width, height, ratio, size):
    captured = {}

    class _Recorder(_FakeRequests):
        def post(self, url, json=None, headers=None, timeout=None):
            captured.update(json or {})
            return _R(payload={"data": [{"b64_json": B64}]})

    monkeypatch.setattr(ai_tools, "requests", _Recorder(posts=[_R()]))
    ai_tools._draw_with_agnes("猫", width, height, "model-x")
    assert captured["size"] == size
    assert captured["ratio"] == ratio


def test_agnes_keeps_prompt_when_quality_words_present(monkeypatch):
    captured = {}

    class _Recorder:
        def post(self, url, json=None, headers=None, timeout=None):
            captured.update(json or {})
            return _R(payload={"data": [{"b64_json": B64}]})

    monkeypatch.setattr(ai_tools, "requests", _Recorder())
    ai_tools._draw_with_agnes("一只猫，高质量", 1024, 1024, "")
    assert captured["prompt"] == "一只猫，高质量"


# ---------------------------------------------------------------------------
# _draw_with_hf
# ---------------------------------------------------------------------------
def test_hf_requires_token(monkeypatch):
    monkeypatch.setattr(ai_tools, "HF_TOKEN", "")
    with pytest.raises(RuntimeError, match="HF_TOKEN"):
        ai_tools._draw_with_hf("猫", 512, 512)


def test_hf_http_error(monkeypatch):
    monkeypatch.setattr(ai_tools, "HF_TOKEN", "tok")
    monkeypatch.setattr(ai_tools, "requests", _FakeRequests(posts=[_R(status=503, text="busy")]))
    with pytest.raises(RuntimeError, match="HF 返回 503"):
        ai_tools._draw_with_hf("猫", 512, 512)


def test_hf_rejects_non_image_content_type(monkeypatch):
    monkeypatch.setattr(ai_tools, "HF_TOKEN", "tok")
    fake = _FakeRequests(posts=[_R(ctype="application/json", payload={})])
    monkeypatch.setattr(ai_tools, "requests", fake)
    with pytest.raises(RuntimeError, match="非图片"):
        ai_tools._draw_with_hf("猫", 512, 512)


def test_hf_success(monkeypatch):
    monkeypatch.setattr(ai_tools, "HF_TOKEN", "tok")
    fake = _FakeRequests(posts=[_R(ctype="image/jpeg", content=b"HF-IMG")])
    monkeypatch.setattr(ai_tools, "requests", fake)
    assert ai_tools._draw_with_hf("猫", 512, 512) == b"HF-IMG"


# ---------------------------------------------------------------------------
# _draw_with_qwen
# ---------------------------------------------------------------------------
def test_qwen_http_error(monkeypatch):
    monkeypatch.setattr(ai_tools, "requests", _FakeRequests(posts=[_R(status=400, text="bad")]))
    with pytest.raises(RuntimeError, match="百炼生图失败"):
        ai_tools._draw_with_qwen("猫", 1024, 1024, "qwen-image")


def test_qwen_empty_data(monkeypatch):
    monkeypatch.setattr(ai_tools, "requests", _FakeRequests(posts=[_R(payload={"data": []})]))
    with pytest.raises(RuntimeError, match="百炼返回异常"):
        ai_tools._draw_with_qwen("猫", 1024, 1024, "qwen-image")


def test_qwen_missing_url(monkeypatch):
    monkeypatch.setattr(
        ai_tools, "requests", _FakeRequests(posts=[_R(payload={"data": [{"no": "url"}]})])
    )
    with pytest.raises(RuntimeError, match="无图片 URL"):
        ai_tools._draw_with_qwen("猫", 1024, 1024, "qwen-image")


def test_qwen_download_failure(monkeypatch):
    fake = _FakeRequests(
        posts=[_R(payload={"data": [{"url": "https://img.test/q.png"}]})],
        gets=[_R(status=500)],
    )
    monkeypatch.setattr(ai_tools, "requests", fake)
    with pytest.raises(RuntimeError, match="下载图片失败"):
        ai_tools._draw_with_qwen("猫", 1024, 1024, "qwen-image")


def test_qwen_success(monkeypatch):
    fake = _FakeRequests(
        posts=[_R(payload={"data": [{"url": "https://img.test/q.png"}]})],
        gets=[_R(content=b"QWEN-IMG")],
    )
    monkeypatch.setattr(ai_tools, "requests", fake)
    assert ai_tools._draw_with_qwen("猫", 1024, 1024, "qwen-image") == b"QWEN-IMG"


# ---------------------------------------------------------------------------
# _draw_with_pollinations
# ---------------------------------------------------------------------------
def test_pollinations_http_error(monkeypatch):
    monkeypatch.setattr(ai_tools, "requests", _FakeRequests(gets=[_R(status=502)]))
    with pytest.raises(RuntimeError, match="Pollinations 返回 502"):
        ai_tools._draw_with_pollinations("猫", 512, 512, "flux")


def test_pollinations_empty_content(monkeypatch):
    monkeypatch.setattr(ai_tools, "requests", _FakeRequests(gets=[_R(content=b"")]))
    with pytest.raises(RuntimeError, match="空内容"):
        ai_tools._draw_with_pollinations("猫", 512, 512, "flux")


def test_pollinations_success(monkeypatch):
    monkeypatch.setattr(ai_tools, "requests", _FakeRequests(gets=[_R(content=b"POLL")]))
    assert ai_tools._draw_with_pollinations("猫", 512, 512, "flux") == b"POLL"


# ---------------------------------------------------------------------------
# /v1/draw 端点
# ---------------------------------------------------------------------------
@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "db.sqlite")
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    app = FastAPI()
    app.include_router(ai_tools.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": "tester"}
    return TestClient(app)


def _no_paid_providers(monkeypatch):
    monkeypatch.setattr(ai_tools, "DASHSCOPE_API_KEY", "")
    monkeypatch.setattr(ai_tools, "AGNES_API_KEY", "")
    monkeypatch.setattr(ai_tools, "HF_TOKEN", "")


def test_draw_auto_uses_pollinations(client, monkeypatch):
    seen = {}

    def fake(prompt, width, height, model):
        seen["model"] = model
        return b"auto-img"

    monkeypatch.setattr(ai_tools, "_draw_with_pollinations", fake)
    r = client.post("/v1/draw", json={"prompt": "风景", "provider": "auto"})
    assert r.status_code == 200
    assert r.content == b"auto-img"
    assert seen["model"] == "flux"


def test_draw_qwen_scales_up_small_request(client, monkeypatch):
    seen = {}

    def fake(prompt, width, height, model):
        seen["size"] = (width, height)
        return b"qwen-img"

    monkeypatch.setattr(ai_tools, "_draw_with_qwen", fake)
    r = client.post(
        "/v1/draw",
        json={"prompt": "风景", "provider": "qwen", "width": 100, "height": 100},
    )
    assert r.status_code == 200
    w, h = seen["size"]
    assert w * h >= 512 * 512, "百炼要求总像素不低于 512*512"


def test_draw_qwen_max_allowed_size_passes_through(client, monkeypatch):
    """DrawRequest 限死 width/height <= 2048，故总像素不会超过上限：
    缩小分支属防御代码，这里验证上限尺寸原样透传、不被误缩放。
    """
    seen = {}

    def fake(prompt, width, height, model):
        seen["size"] = (width, height)
        return b"qwen-img"

    monkeypatch.setattr(ai_tools, "_draw_with_qwen", fake)
    r = client.post(
        "/v1/draw",
        json={"prompt": "风景", "provider": "qwen", "width": 2048, "height": 2048},
    )
    assert r.status_code == 200
    assert seen["size"] == (2048, 2048)


def test_draw_agnes_provider(client, monkeypatch):
    monkeypatch.setattr(ai_tools, "_draw_with_agnes", lambda *a: b"agnes-img")
    r = client.post("/v1/draw", json={"prompt": "风景", "provider": "agnes"})
    assert r.status_code == 200
    assert r.content == b"agnes-img"


def test_draw_hf_provider(client, monkeypatch):
    monkeypatch.setattr(ai_tools, "_draw_with_hf", lambda *a: b"hf-img")
    r = client.post("/v1/draw", json={"prompt": "风景", "provider": "hf"})
    assert r.status_code == 200
    assert r.content == b"hf-img"


def test_draw_all_providers_timeout_returns_504(client, monkeypatch):
    # 全是超时 = 上游慢/不可用，应给 504（网关超时）而不是 500（内部错误），
    # 这样前端能区分「重试可能有用」和「服务端真有 bug」。
    _no_paid_providers(monkeypatch)

    def slow(*a):
        raise requests.Timeout("slow")

    monkeypatch.setattr(ai_tools, "_draw_with_pollinations", slow)
    r = client.post("/v1/draw", json={"prompt": "风景", "provider": "pollinations"})
    assert r.status_code == 504
    assert "超时" in r.json()["detail"]


def test_draw_all_providers_error_returns_500(client, monkeypatch):
    _no_paid_providers(monkeypatch)

    def boom(*a):
        raise RuntimeError("provider down")

    monkeypatch.setattr(ai_tools, "_draw_with_pollinations", boom)
    r = client.post("/v1/draw", json={"prompt": "风景", "provider": "pollinations"})
    assert r.status_code == 500
    assert "provider down" in r.json()["detail"]


def test_draw_falls_back_to_pollinations(client, monkeypatch):
    """首选 provider 失败后应自动降级到免费的 Pollinations。"""
    _no_paid_providers(monkeypatch)

    def broken(*a):
        raise RuntimeError("agnes down")

    monkeypatch.setattr(ai_tools, "_draw_with_agnes", broken)
    monkeypatch.setattr(ai_tools, "_draw_with_pollinations", lambda *a: b"fallback")
    r = client.post("/v1/draw", json={"prompt": "风景", "provider": "agnes"})
    assert r.status_code == 200
    assert r.content == b"fallback"


# ---------------------------------------------------------------------------
# 计算器：_const_int / AST 白名单的每条拒绝分支
# ---------------------------------------------------------------------------
def test_const_int_returns_none_for_non_integer():
    node = ast.parse("1.5", mode="eval").body
    assert ai_tools._const_int(node) is None


def test_calc_rejects_non_constant_power_exponent():
    with pytest.raises(ValueError, match="指数必须是整数常量"):
        ai_tools._validate_calc_ast(ast.parse("2**x", mode="eval"))


def test_calc_warns_for_large_but_allowed_power():
    warn = ai_tools._validate_calc_ast(ast.parse("2**1000", mode="eval"))
    assert "2**1000" in warn


def test_calc_rejects_unknown_bare_name():
    with pytest.raises(ValueError, match="不允许的名称"):
        ai_tools._validate_calc_ast(ast.parse("foo + 1", mode="eval"))


def test_calc_rejects_foreign_attribute_access():
    with pytest.raises(ValueError, match="不允许的属性访问"):
        ai_tools._validate_calc_ast(ast.parse("foo.bar", mode="eval"))


def test_calc_rejects_private_math_attribute():
    with pytest.raises(ValueError, match="不允许的函数"):
        ai_tools._validate_calc_ast(ast.parse("math._secret", mode="eval"))


def test_calc_rejects_private_math_call():
    with pytest.raises(ValueError, match="不允许的函数"):
        ai_tools._validate_calc_ast(ast.parse("math._secret(1)", mode="eval"))


def test_calc_rejects_lazy_iterator_directly():
    with pytest.raises(ValueError, match="不支持 range"):
        ai_tools._validate_calc_ast(ast.parse("range(5)", mode="eval"))


def test_calc_rejects_consumer_without_args():
    with pytest.raises(ValueError, match="需要参数"):
        ai_tools._validate_calc_ast(ast.parse("sum()", mode="eval"))


def test_calc_rejects_factorial_non_int():
    with pytest.raises(ValueError, match="整数常量"):
        ai_tools._validate_calc_ast(ast.parse("factorial(1.5)", mode="eval"))


def test_calc_rejects_pow_non_int_exponent():
    with pytest.raises(ValueError, match="pow 指数必须是整数常量"):
        ai_tools._validate_calc_ast(ast.parse("pow(2, 1.5)", mode="eval"))


def test_calc_rejects_pow_huge_exponent():
    with pytest.raises(ValueError, match="幂运算指数过大"):
        ai_tools._validate_calc_ast(ast.parse("pow(2, 200000)", mode="eval"))


def test_calc_warns_for_pow_large_result():
    warn = ai_tools._validate_calc_ast(ast.parse("pow(2, 1000)", mode="eval"))
    assert "2**1000" in warn


# ---------------------------------------------------------------------------
# 计算器：_run_calc 的结果类型与截断
# ---------------------------------------------------------------------------
def test_run_calc_collection_result():
    out = ai_tools._run_calc("[1, 2, 3]", False)
    assert out["kind"] == "list"
    assert out["truncated"] is False


def test_run_calc_other_object_result():
    # math 模块本身是白名单名称，但其类型不属标量 / 序列 → repr 分支
    out = ai_tools._run_calc("math", False)
    assert out["kind"] == "module"


def test_run_calc_truncates_long_text():
    out = ai_tools._run_calc("'x' * 6000", False)
    assert out["truncated"] is True
    assert "已截断" in out["value"]


def test_run_calc_huge_mode_restores_limit(monkeypatch):
    """allow_huge 时关闭位数上限，结束后必须恢复；恢复失败也只能吞掉。"""
    calls = {"n": 0}

    def fake_set(value):
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("restore failed")

    monkeypatch.setattr(ai_tools.sys, "set_int_max_str_digits", fake_set)
    out = ai_tools._run_calc("2**64", True)
    assert out["value"] == str(2 ** 64)
    assert calls["n"] == 2


def test_run_calc_huge_mode_tolerates_missing_api(monkeypatch):
    monkeypatch.setattr(
        ai_tools.sys, "get_int_max_str_digits",
        lambda: (_ for _ in ()).throw(RuntimeError("not supported")),
    )
    monkeypatch.setattr(ai_tools.sys, "set_int_max_str_digits", lambda value: None)
    assert ai_tools._run_calc("1+1", True)["value"] == "2"


# ---------------------------------------------------------------------------
# /v1/calc 端点：语法错误与各类运行异常的映射
# ---------------------------------------------------------------------------
def test_calc_endpoint_syntax_error(client):
    r = client.post("/v1/calc", json={"expression": "1+"})
    assert r.status_code == 400
    assert "语法错误" in r.json()["detail"]


def test_calc_endpoint_too_long(client):
    r = client.post("/v1/calc", json={"expression": "1+" * 400})
    assert r.status_code == 400
    assert "过长" in r.json()["detail"]


def test_calc_endpoint_zero_division(client):
    r = client.post("/v1/calc", json={"expression": "1/0"})
    assert r.status_code == 400
    assert r.json()["detail"] == "除零错误"


def test_calc_endpoint_overflow(client):
    r = client.post("/v1/calc", json={"expression": "10.0**400"})
    assert r.status_code == 400
    assert r.json()["detail"] == "数值溢出"


@pytest.mark.parametrize(
    "exc,expected",
    [
        (SyntaxError("bad syntax"), "语法错误"),
        (NameError("name 'x' is not defined"), "未定义的名称"),
        (RecursionError("too deep"), "递归过深"),
        (ValueError("Exceeds the limit (4300 digits)"), "结果整数过大"),
        (ValueError("domain error"), "数值错误"),
        (RuntimeError("boom"), "计算错误"),
    ],
)
def test_calc_endpoint_maps_runtime_errors(client, monkeypatch, exc, expected):
    def boom(expr, allow_huge):
        raise exc

    monkeypatch.setattr(ai_tools, "_run_calc", boom)
    r = client.post("/v1/calc", json={"expression": "1+1"})
    assert r.status_code == 400
    assert expected in r.json()["detail"]


def test_calc_endpoint_timeout(client, monkeypatch):
    import asyncio

    def boom(expr, allow_huge):
        raise asyncio.TimeoutError()

    monkeypatch.setattr(ai_tools, "_run_calc", boom)
    r = client.post("/v1/calc", json={"expression": "1+1"})
    assert r.status_code == 400
    assert "超时" in r.json()["detail"]


# ---------------------------------------------------------------------------
# /v1/map：POI 搜索、业务失败、上游异常
# ---------------------------------------------------------------------------
def test_map_poi_search(client, monkeypatch):
    monkeypatch.setattr(ai_tools, "AMAP_KEY", "k")

    class _Fake:
        def get(self, url, params=None, timeout=None):
            return _R(payload={
                "status": "1",
                "pois": [
                    {"name": "咖啡馆", "address": "某路1号", "location": "116,39", "type": "餐饮"},
                    {"name": "书店", "address": "某路2号", "location": "116,40", "type": "购物"},
                ],
            })

    monkeypatch.setattr(ai_tools, "requests", _Fake())
    r = client.post("/v1/map", json={"query": "咖啡馆", "city": "北京"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and len(body["results"]) == 2
    assert body["results"][0]["name"] == "咖啡馆"


def test_map_business_failure(client, monkeypatch):
    monkeypatch.setattr(ai_tools, "AMAP_KEY", "k")
    monkeypatch.setattr(ai_tools, "requests", _FakeRequests(gets=[_R(payload={"status": "0", "info": "INVALID_USER_KEY"})]))
    r = client.post("/v1/map", json={"query": "天气", "city": "北京"})
    assert r.status_code == 200
    assert r.json() == {"ok": False, "message": "INVALID_USER_KEY"}


def test_map_upstream_exception(client, monkeypatch):
    monkeypatch.setattr(ai_tools, "AMAP_KEY", "k")

    class _Boom:
        def get(self, *a, **k):
            raise RuntimeError("amap down")

    monkeypatch.setattr(ai_tools, "requests", _Boom())
    r = client.post("/v1/map", json={"query": "天气", "city": "北京"})
    assert r.status_code == 500
    assert "高德地图调用失败" in r.json()["detail"]


# ---------------------------------------------------------------------------
# /v1/search：上游异常
# ---------------------------------------------------------------------------
def test_search_upstream_exception(client, monkeypatch):
    monkeypatch.setattr(ai_tools, "SEARCH_API_KEY", "k")

    def boom(query, limit):
        raise RuntimeError("search down")

    monkeypatch.setattr(ai_tools, "_web_search", boom)
    r = client.post("/v1/search", json={"query": "python", "limit": 3})
    assert r.status_code == 500
    assert "搜索失败" in r.json()["detail"]


# ---------------------------------------------------------------------------
# /v1/tools/summary：PDF 解析、截断与模型异常
# ---------------------------------------------------------------------------
class _Page:
    def __init__(self, text=None, raises=False):
        self._text = text
        self._raises = raises

    def extract_text(self):
        if self._raises:
            raise RuntimeError("encrypted page")
        return self._text


def test_extract_pdf_text_skips_broken_pages(monkeypatch):
    class _Reader:
        def __init__(self, stream):
            self.pages = [_Page("第一页"), _Page(raises=True), _Page(None)]

    # pypdf 现在是函数内延迟导入（省 340ms 启动），所以要打在真正的模块上
    import pypdf

    monkeypatch.setattr(pypdf, "PdfReader", _Reader)
    assert ai_tools._extract_pdf_text(b"anything") == "第一页"


def test_summary_pdf_parse_failure(client, monkeypatch):
    def boom(raw):
        raise RuntimeError("corrupted")

    monkeypatch.setattr(ai_tools, "_extract_pdf_text", boom)
    r = client.post(
        "/v1/tools/summary",
        files={"file": ("a.pdf", b"%PDF-1.7 broken", "application/pdf")},
    )
    assert r.status_code == 400
    assert "PDF 解析失败" in r.json()["detail"]


def test_summary_from_pdf_success(client, monkeypatch):
    monkeypatch.setattr(ai_tools, "_extract_pdf_text", lambda raw: "PDF 正文")
    monkeypatch.setattr(ai_tools, "deepseek_chat", lambda messages: {"reply": "这是摘要"})
    r = client.post(
        "/v1/tools/summary",
        files={"file": ("a.pdf", b"%PDF-1.7 ok", "application/pdf")},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "pdf" and body["summary"] == "这是摘要"


def test_summary_truncates_long_text(client, monkeypatch):
    seen = {}

    def fake(messages):
        seen["chars"] = len(messages[1]["content"])
        return {"reply": "摘要"}

    monkeypatch.setattr(ai_tools, "deepseek_chat", fake)
    r = client.post(
        "/v1/tools/summary",
        data={"text": "字" * (ai_tools._SUMMARY_MAX_CHARS + 500)},
    )
    assert r.status_code == 200
    assert r.json()["truncated"] is True
    assert seen["chars"] == ai_tools._SUMMARY_MAX_CHARS


def test_summary_model_exception(client, monkeypatch):
    def boom(messages):
        raise RuntimeError("llm down")

    monkeypatch.setattr(ai_tools, "deepseek_chat", boom)
    r = client.post("/v1/tools/summary", data={"text": "一些正文"})
    assert r.status_code == 500
    assert "摘要生成失败" in r.json()["detail"]


def test_summary_empty_reply(client, monkeypatch):
    monkeypatch.setattr(ai_tools, "deepseek_chat", lambda messages: {"reply": "   "})
    r = client.post("/v1/tools/summary", data={"text": "一些正文"})
    assert r.status_code == 500


def test_summary_error_reply(client, monkeypatch):
    monkeypatch.setattr(ai_tools, "deepseek_chat", lambda messages: {"reply": "[错误] 额度不足"})
    r = client.post("/v1/tools/summary", data={"text": "一些正文"})
    assert r.status_code == 500
    assert "额度不足" in r.json()["detail"]


def test_summary_empty_input(client):
    r = client.post("/v1/tools/summary", data={"text": "   "})
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# /v1/tools/translate：模型异常与空译文
# ---------------------------------------------------------------------------
def test_translate_model_exception(client, monkeypatch):
    def boom(messages):
        raise RuntimeError("llm down")

    monkeypatch.setattr(ai_tools, "deepseek_chat", boom)
    r = client.post("/v1/tools/translate", json={"text": "hello"})
    assert r.status_code == 500
    assert "翻译失败" in r.json()["detail"]


def test_translate_empty_reply(client, monkeypatch):
    monkeypatch.setattr(ai_tools, "deepseek_chat", lambda messages: {"reply": ""})
    r = client.post("/v1/tools/translate", json={"text": "hello"})
    assert r.status_code == 500


def test_translate_error_reply(client, monkeypatch):
    monkeypatch.setattr(ai_tools, "deepseek_chat", lambda messages: {"reply": "[错误] timeout"})
    r = client.post("/v1/tools/translate", json={"text": "hello"})
    assert r.status_code == 500
    assert "timeout" in r.json()["detail"]


def test_translate_auto_detects_chinese(client, monkeypatch):
    seen = {}

    def fake(messages):
        seen["system"] = messages[0]["content"]
        return {"reply": "Hello"}

    monkeypatch.setattr(ai_tools, "deepseek_chat", fake)
    r = client.post("/v1/tools/translate", json={"text": "你好世界"})
    assert r.status_code == 200
    body = r.json()
    assert body["source_lang"] == "zh" and body["target_lang"] == "en"
    assert "英文" in seen["system"]


def test_translate_rejects_unknown_target(client):
    r = client.post("/v1/tools/translate", json={"text": "hi", "target_lang": "klingon"})
    assert r.status_code == 400


def test_translate_empty_text(client):
    r = client.post("/v1/tools/translate", json={"text": "  "})
    assert r.status_code == 400


def test_draw_request_schema_defaults():
    req = DrawRequest(prompt="猫")
    assert req.provider in ("auto", None) or isinstance(req.provider, str)
    assert req.width > 0 and req.height > 0
