"""版本号单一真源守卫。

防止版本串再次散落：OpenAPI、/health、version.py 必须三者一致，
且不得出现历史上的 2.1 / 2.2 / V1.1 口径。
"""
from fastapi.testclient import TestClient

import api_gateway
import version


def test_version_constant_is_semver():
    assert version.APP_VERSION == "1.0.0"
    assert version.APP_VERSION_TAG == "v1.0.0"
    assert version.APP_NAME == "智枢 Nexus AI"


def test_openapi_info_uses_single_source():
    info = api_gateway.app.openapi()["info"]
    assert info["version"] == version.APP_VERSION
    assert info["title"] == version.APP_NAME


def test_health_reports_same_version():
    client = TestClient(api_gateway.app)
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["version"] == version.APP_VERSION
    assert version.APP_VERSION_TAG in body["service"]


def test_no_legacy_version_strings_in_gateway():
    source = open(api_gateway.__file__, encoding="utf-8").read()
    assert 'version="2.1"' not in source
    assert 'version="2.2"' not in source
    assert "智枢 v2.2" not in source
