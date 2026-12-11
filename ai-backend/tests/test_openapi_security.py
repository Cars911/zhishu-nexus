"""OpenAPI 契约：需要登录的接口必须声明 Bearer 安全方案。

历史 bug：``get_current_user`` 用裸 ``Header(None)`` 读 Authorization，
运行时没令牌就 401，但文档里这些接口**看起来是公开的**——前端照文档接，
写完才发现全部 401。改成 ``HTTPBearer`` 之后这里钉住，防止回退。
"""
from __future__ import annotations

import pytest

import api_gateway
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def schema() -> dict:
    return api_gateway.app.openapi()


def test_bearer_scheme_is_declared(schema: dict) -> None:
    schemes = schema.get("components", {}).get("securitySchemes", {})
    assert "HTTPBearer" in schemes
    assert schemes["HTTPBearer"]["scheme"] == "bearer"


def test_authenticated_endpoint_declares_security(schema: dict) -> None:
    operations = schema["paths"]["/v1/forum/posts"]
    assert operations["get"]["security"] == [{"HTTPBearer": []}]
    assert operations["post"]["security"] == [{"HTTPBearer": []}]


def test_public_endpoint_has_no_security(schema: dict) -> None:
    health = schema["paths"]["/health"]
    assert all("security" not in op for op in health.values())


def test_missing_token_still_401_at_runtime() -> None:
    client = TestClient(api_gateway.app)
    response = client.get("/v1/forum/posts")
    assert response.status_code == 401
    assert response.json()["detail"] == "未提供认证令牌"


def test_malformed_token_still_401_at_runtime() -> None:
    client = TestClient(api_gateway.app)
    response = client.get("/v1/forum/posts", headers={"Authorization": "Token abc"})
    assert response.status_code == 401
    assert response.json()["detail"] == "认证令牌格式错误"
