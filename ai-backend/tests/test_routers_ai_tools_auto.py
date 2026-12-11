# ============================================================
#  tests/test_routers_ai_tools_auto.py — 自动生成的 routers/ai_tools.py 单元测试
#  仅覆盖，绝不修改业务代码。
#  calc 校验/求值直接测；画图/地图/搜索端点用 TestClient + 依赖覆盖 + mock 网络。
# ============================================================
import sys
import ast
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import database
import pytest
from routers import ai_tools
from dependencies import get_current_user
from schemas import DrawRequest, MapRequest, SearchRequest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    db = tmp_path / "db.sqlite"
    monkeypatch.setattr(database, "DB_PATH", db)
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    app = FastAPI()
    app.include_router(ai_tools.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": "tester", "role": "user"}
    return TestClient(app)


# ----------------------------- _validate_calc_ast -----------------------------

def test_validate_calc_valid_expressions():
    for expr in ["1+2*3", "math.sin(math.pi/4)", "pow(2,10)", "factorial(5)", "abs(-7)"]:
        # 不应抛出
        ai_tools._validate_calc_ast(ast.parse(expr, mode="eval"))


def test_validate_calc_disallowed_name():
    import pytest
    with pytest.raises(ValueError):
        ai_tools._validate_calc_ast(ast.parse("os.system('x')", mode="eval"))


def test_validate_calc_rejects_lazy_iterators():
    import pytest
    with pytest.raises(ValueError):
        ai_tools._validate_calc_ast(ast.parse("sum(range(10))", mode="eval"))


def test_validate_calc_rejects_factorial_too_large():
    import pytest
    with pytest.raises(ValueError):
        ai_tools._validate_calc_ast(ast.parse("factorial(6000)", mode="eval"))


def test_validate_calc_rejects_pow_too_large():
    import pytest
    with pytest.raises(ValueError):
        ai_tools._validate_calc_ast(ast.parse("2**200000", mode="eval"))


def test_validate_calc_rejects_listcomp():
    import pytest
    with pytest.raises(ValueError):
        ai_tools._validate_calc_ast(ast.parse("[i for i in range(5)]", mode="eval"))


def test_validate_calc_rejects_lambda():
    import pytest
    with pytest.raises(ValueError):
        ai_tools._validate_calc_ast(ast.parse("lambda x: x", mode="eval"))


def test_validate_calc_rejects_unsafe_attribute():
    import pytest
    with pytest.raises(ValueError):
        ai_tools._validate_calc_ast(ast.parse("(1).bit_length()", mode="eval"))


def test_validate_calc_warn_huge_factorial():
    # factorial(100) 应返回非空 warning 但不抛错
    warn = ai_tools._validate_calc_ast(ast.parse("factorial(100)", mode="eval"))
    assert warn


# ----------------------------- _run_calc -----------------------------

def test_run_calc_basic():
    out = ai_tools._run_calc("1+2*3", False)
    assert out["value"] == "7"
    assert out["kind"] == "int"


def test_run_calc_math_func():
    out = ai_tools._run_calc("math.sqrt(16)", False)
    assert out["value"] == "4.0"
    assert out["kind"] == "float"


def test_run_calc_power():
    out = ai_tools._run_calc("2**10", False)
    assert out["value"] == "1024"


# ----------------------------- /v1/calc 端点 -----------------------------

def test_calc_endpoint_valid(client):
    r = client.post("/v1/calc", json={"expression": "2+3*4"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["result"] == "14"


def test_calc_endpoint_empty_expr(client):
    r = client.post("/v1/calc", json={"expression": ""})
    assert r.status_code == 400


def test_calc_endpoint_rejects_range(client):
    r = client.post("/v1/calc", json={"expression": "sum(range(10))"})
    assert r.status_code == 400


def test_calc_endpoint_huge_needs_confirm(client):
    r = client.post("/v1/calc", json={"expression": "factorial(100)"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["need_confirm"] is True


def test_calc_endpoint_huge_confirmed(client):
    r = client.post("/v1/calc", json={"expression": "factorial(100)", "confirm_big": True})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["huge"] is True


# ----------------------------- /v1/draw/url 端点 -----------------------------

def test_draw_url_endpoint(client):
    r = client.get("/v1/draw/url", params={"prompt": "一只猫"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert "%" in body["url"]  # prompt 被 URL 编码


# ----------------------------- /v1/draw 端点（mock 网络） -----------------------------

class _FakeResp:
    def __init__(self, content=b"\xff\xd8\xff\xe0img", status_code=200):
        self.content = content
        self.status_code = status_code

    def json(self):
        return {}


def test_draw_endpoint_success(client, monkeypatch):
    class _FakeRequests:
        def get(self, url, timeout=None, stream=False, params=None):
            return _FakeResp()

    monkeypatch.setattr(ai_tools, "requests", _FakeRequests())
    r = client.post("/v1/draw", json={"prompt": "风景", "provider": "pollinations",
                                      "width": 512, "height": 512, "model": "flux"})
    assert r.status_code == 200
    assert len(r.content) > 0


# ----------------------------- /v1/map 端点 -----------------------------

def test_map_endpoint_no_key(client, monkeypatch):
    monkeypatch.setattr(ai_tools, "AMAP_KEY", "")
    r = client.post("/v1/map", json={"query": "天气", "city": "北京"})
    assert r.status_code == 500


def test_map_endpoint_weather_success(client, monkeypatch):
    monkeypatch.setattr(ai_tools, "AMAP_KEY", "test-key")

    class _FakeRequests:
        def get(self, url, params=None, timeout=None):
            return _FakeResp(json_data={
                "status": "1",
                "lives": [{"city": "北京", "weather": "晴", "temperature": "25",
                           "winddirection": "北", "windpower": "3级"}],
            })

    # 让 _FakeResp 支持 .json() 返回给定数据
    class _Resp:
        def __init__(self, data):
            self._data = data

        def json(self):
            return self._data

    class _FakeRequests2:
        def get(self, url, params=None, timeout=None):
            return _Resp({
                "status": "1",
                "lives": [{"city": "北京", "weather": "晴", "temperature": "25",
                           "winddirection": "北", "windpower": "3级"}],
            })

    monkeypatch.setattr(ai_tools, "requests", _FakeRequests2())
    r = client.post("/v1/map", json={"query": "天气", "city": "北京"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["results"][0]["weather"] == "晴"


# ----------------------------- /v1/search 端点 -----------------------------

def test_search_endpoint_no_key(client, monkeypatch):
    monkeypatch.setattr(ai_tools, "SEARCH_API_KEY", "")
    r = client.post("/v1/search", json={"query": "Python", "limit": 5})
    assert r.status_code == 500


def test_search_endpoint_success(client, monkeypatch):
    monkeypatch.setattr(ai_tools, "SEARCH_API_KEY", "test-key")
    monkeypatch.setattr(ai_tools, "_web_search", lambda q, limit: [{"title": "结果1"}])
    r = client.post("/v1/search", json={"query": "Python", "limit": 5})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["results"][0]["title"] == "结果1"
