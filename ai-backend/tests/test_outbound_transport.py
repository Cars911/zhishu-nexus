"""P0 回归防线：所有出站 HTTP 请求必须绕开 Windows 注册表 MITM 代理。

事故背景（2026-11-20）：后端长驻进程无显式 proxy 环境变量，``requests`` 经
``urllib.request.getproxies()`` 采信注册表 WinINET 代理 ``127.0.0.1:26561``；
该代理是自签 CA 的 TLS 中间人，certifi 不信任 → 聊天主链路全部
``CERTIFICATE_VERIFY_FAILED``。tool_service 修了 8 处，ai_service / chat 漏了 3 处，
1551 个测试全绿却没发现。

本文件锁死三件事：
1. 全局兜底：强制 MITM 代理环境下，任何外部 URL 都不采信系统代理；
2. 主链路显式：聊天 3 处 + tool_service 全部出站点带传输层参数；
3. 安全红线：任何生产代码不得出现 ``verify=False``。
"""
import ast
import importlib
import os
import sys
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _transport():
    """运行时导入，模块缺失时表现为用例 failed 而不是 collection error。"""
    return importlib.import_module("upstream_transport")


def _forced_mitm(monkeypatch):
    """模拟注册表/环境里的 TLS 中间人代理。"""
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
                "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(key, "http://127.0.0.1:26561")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)


# ---------------------------------------------------------------------------
# 1. 全局兜底：覆盖所有未显式注入的 requests / httpx / 第三方库调用点
# ---------------------------------------------------------------------------
def test_global_bypass_disables_system_proxy_even_when_forced(monkeypatch):
    _forced_mitm(monkeypatch)
    before = requests.utils.get_environ_proxies(
        "https://api.scnet.cn/api/llm/v1/chat/completions", no_proxy=None
    )
    assert before, "前置条件：未兜底时确实采信了系统代理"

    _transport().apply_global_proxy_bypass()

    after = requests.utils.get_environ_proxies(
        "https://api.scnet.cn/api/llm/v1/chat/completions", no_proxy=None
    )
    assert after == {}, "兜底后任何外部 URL 都不能再采信 MITM 代理"
    assert os.environ.get("NO_PROXY") == "*"


def test_global_bypass_respects_explicit_no_proxy(monkeypatch):
    _forced_mitm(monkeypatch)
    monkeypatch.setenv("NO_PROXY", "internal.example.com")
    _transport().apply_global_proxy_bypass()
    assert os.environ["NO_PROXY"] == "internal.example.com", "不得覆盖运维显式配置"


def test_global_bypass_disabled_by_switch(monkeypatch):
    _forced_mitm(monkeypatch)
    monkeypatch.setenv("TOOLS_BYPASS_SYSTEM_PROXY", "0")
    _transport().apply_global_proxy_bypass()
    assert os.environ.get("NO_PROXY") is None, "开关关闭时必须尊重环境/系统代理"


# ---------------------------------------------------------------------------
# 2. 主链路显式注入：即便有人删掉全局兜底，聊天也不会全挂
# ---------------------------------------------------------------------------
def test_ai_service_calls_carry_explicit_proxies(monkeypatch):
    import ai_service
    from config import Config

    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setattr(Config, "DEEPSEEK_ENDPOINT", "https://example.test/chat")
    seen = []

    class Resp:
        status_code = 200
        encoding = "utf-8"

        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": "ok"}}]}

        def iter_lines(self):
            return iter([b'data: {"choices":[{"delta":{"content":"ok"}}]}',
                         b"data: [DONE]"])

    def fake_post(url, **kwargs):
        seen.append(kwargs)
        return Resp()

    monkeypatch.setattr(ai_service.requests, "post", fake_post)
    ai_service._deepseek_chat([{"role": "user", "content": "hi"}])
    list(ai_service._deepseek_chat_stream([{"role": "user", "content": "hi"}]))

    assert len(seen) == 2, "非流式 + 流式两处都要覆盖"
    for kwargs in seen:
        assert kwargs.get("proxies", {}).get("https", "MISSING") is None
        assert kwargs.get("verify", True) is not False


def test_chat_sse_carries_explicit_proxies(monkeypatch):
    from routers import chat
    from config import Config

    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "test-key")
    seen = {}

    def fake_post(url, **kwargs):
        seen.update(kwargs)
        return object()

    monkeypatch.setattr(chat.requests, "post", fake_post)
    chat._open_upstream([{"role": "user", "content": "hi"}], None)
    assert seen.get("proxies", {}).get("https", "MISSING") is None
    assert seen.get("verify", True) is not False


def test_tool_service_helper_delegates_to_shared_module(monkeypatch):
    """单一真源：tool_service 不得再维护第二份传输层实现。"""
    from services import tool_service as ts
    from config import Config

    monkeypatch.setattr(Config, "TOOLS_BYPASS_SYSTEM_PROXY", True)
    monkeypatch.setattr(Config, "TOOLS_UPSTREAM_PROXY", "http://127.0.0.1:8080")
    monkeypatch.setattr(Config, "TOOLS_CA_BUNDLE", "")
    assert ts._upstream_transport_kwargs() == _transport().requests_transport_kwargs()


# ---------------------------------------------------------------------------
# 3. httpx 客户端：trust_env=False，不采信环境代理 / netrc / SSL_CERT_FILE
# ---------------------------------------------------------------------------
def test_httpx_transport_kwargs_disable_trust_env():
    kw = _transport().httpx_transport_kwargs()
    assert kw["trust_env"] is False
    assert kw.get("verify", True) is not False


def test_robust_adapter_default_client_disables_trust_env(monkeypatch):
    import httpx
    from services import robust_ai_adapter as mod

    seen = {}

    class FakeClient:
        def __init__(self, **kwargs):
            seen.update(kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    mod.RobustAIAdapter("https://a.test", "https://b.test")
    assert seen.get("trust_env") is False


# ---------------------------------------------------------------------------
# 4. 静态扫描：新增主链路出站点若漏注入，立刻红灯
# ---------------------------------------------------------------------------
def _request_calls(tree):
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if (isinstance(f, ast.Attribute)
                and isinstance(f.value, ast.Name)
                and f.value.id == "requests"
                and f.attr in ("get", "post", "put", "patch", "delete", "request")):
            yield node


def test_main_chain_outbound_callsites_are_explicit(monkeypatch):
    """主链路三处 + tool_service 全部出站点必须显式传传输层参数。"""
    targets = [
        ROOT / "ai_service.py",
        ROOT / "routers" / "chat.py",
        ROOT / "services" / "tool_service.py",
    ]
    allowed = ("requests_transport_kwargs", "_upstream_transport_kwargs")
    missing = []
    passthrough = 0
    for path in targets:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for call in _request_calls(tree):
            # 透传垫片（tool_service._CompatSession 的测试逃生口）只是把调用方
            # 给来的 kwargs 原样转发，传输层参数由真正的调用点负责，这里豁免。
            if any(
                kw.arg is None
                and isinstance(kw.value, ast.Name)
                and kw.value.id == "kwargs"
                for kw in call.keywords
            ):
                passthrough += 1
                continue
            has = any(
                isinstance(kw.value, ast.Call)
                and isinstance(kw.value.func, ast.Name)
                and kw.value.func.id in allowed
                for kw in call.keywords if kw.arg is None
            )
            if not has:
                missing.append(f"{path.name}:{call.lineno}")
    assert missing == [], f"出站请求漏了传输层参数: {missing}"
    # 透传豁免已经集中到 services/http_session.py 的 CompatSession，
    # 原三个目标文件里不该再有豁免点（有就说明又冒出个绕过传输层配置的调用）。
    assert passthrough == 0, f"出站文件里还有透传豁免点: {passthrough}"

    # CompatSession 是唯一允许直接摸 requests 的地方：必须正好两处（post/get）
    seam = ROOT / "services" / "http_session.py"
    seam_tree = ast.parse(seam.read_text(encoding="utf-8"), filename=str(seam))
    seam_calls = list(_request_calls(seam_tree))
    assert len(seam_calls) == 2, f"CompatSession 里的原始调用数异常: {len(seam_calls)}"


def test_httpx_clientsites_are_explicit():
    """所有服务端 httpx 客户端构造都必须带 trust_env=False。"""
    targets = [
        ROOT / "ocr_provider.py",
        ROOT / "services" / "robust_ai_adapter.py",
        ROOT / "routers" / "health.py",
    ]
    missing = []
    for path in targets:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            is_client = (
                isinstance(f, ast.Attribute)
                and f.attr in ("AsyncClient", "Client")
                and isinstance(f.value, ast.Name)
                and f.value.id == "httpx"
            )
            if not is_client:
                continue
            has = any(
                kw.arg == "trust_env"
                or (kw.arg is None and isinstance(kw.value, ast.Call)
                    and getattr(kw.value.func, "id", "") == "httpx_transport_kwargs")
                for kw in node.keywords
            )
            if not has:
                missing.append(f"{path.name}:{node.lineno}")
    assert missing == [], f"httpx 客户端未关 trust_env: {missing}"


def test_no_verify_false_in_production():
    """安全红线：绝不靠关 TLS 校验绕过 MITM 证书错误。"""
    offenders = []
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT)
        if rel.parts[0] in ("tests", "__pycache__", ".venv", "venv", "pair_package"):
            continue
        if path.name.startswith("test_"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "verify":
                if isinstance(node.value, ast.Constant) and node.value.value is False:
                    offenders.append(f"{rel}:{node.lineno}")
    assert offenders == [], f"禁止 verify=False: {offenders}"


# ---------------------------------------------------------------------------
# 5. 工程债：新环境装完依赖必须能跑测试；.env 必须显式声明开关
# ---------------------------------------------------------------------------
def test_requirements_declares_pytest():
    text = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    names = {
        line.split("#")[0].strip().split(">=")[0].split("==")[0].lower()
        for line in text.splitlines() if line.strip() and not line.strip().startswith("#")
    }
    assert "pytest" in names


def test_env_declares_proxy_switches():
    path = ROOT / ".env"
    if not path.exists():
        pytest.skip("本机无 .env（CI 环境），跳过")
    text = path.read_text(encoding="utf-8")
    keys = {
        line.split("=", 1)[0].strip()
        for line in text.splitlines()
        if "=" in line and not line.strip().startswith("#")
    }
    for key in ("TOOLS_BYPASS_SYSTEM_PROXY", "TOOLS_UPSTREAM_PROXY", "TOOLS_CA_BUNDLE"):
        assert key in keys, f".env 未显式声明 {key}"
