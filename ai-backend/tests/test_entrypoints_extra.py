"""装配层与进程入口的分支补充测试（只加测试，不改生产逻辑）。

覆盖：
* api_gateway 的 asyncio 未处理异常钩子（有 / 无 previous handler 两条路径）；
* ``python api_gateway.py`` 的启动分支（默认 CORS 白名单 / 显式 ``*`` 告警）；
* ai_agents.role_chat 在上游不可用时的异常兜底（返回 [错误] 而不是抛出）。

进程入口用 ``runpy.run_path(..., run_name="__main__")`` 真实执行，
uvicorn.run 被替换为记录器，不会真的监听端口。
"""
import asyncio
import runpy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

import ai_agents
import api_gateway
from config import Config


# ---------------------------------------------------------------------------
# asyncio 异常钩子
# ---------------------------------------------------------------------------
def test_asyncio_handler_reports_without_previous(monkeypatch):
    captured = {}

    def fake_report(exc, source=None, context=None):
        captured.update({"exc": exc, "source": source, "context": context})
        return "err-1"

    monkeypatch.setattr(api_gateway, "_write_error_report", fake_report)

    async def scenario():
        await api_gateway._install_asyncio_exception_handler()
        loop = asyncio.get_running_loop()
        handler = loop.get_exception_handler()
        handler(loop, {"exception": RuntimeError("boom"), "future": "fut-1"})

    asyncio.run(scenario())
    assert captured["source"] == "asyncio"
    assert isinstance(captured["exc"], RuntimeError)
    assert "fut-1" in captured["context"]["task"]


def test_asyncio_handler_delegates_to_previous(monkeypatch):
    monkeypatch.setattr(api_gateway, "_write_error_report", lambda *a, **k: "err-2")
    forwarded = []

    async def scenario():
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda active_loop, context: forwarded.append(context))
        await api_gateway._install_asyncio_exception_handler()
        handler = loop.get_exception_handler()
        handler(loop, {"message": "无 exception 字段"})

    asyncio.run(scenario())
    assert len(forwarded) == 1


def test_asyncio_handler_synthesises_error_from_message(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        api_gateway, "_write_error_report",
        lambda exc, source=None, context=None: captured.update({"exc": exc}),
    )

    async def scenario():
        await api_gateway._install_asyncio_exception_handler()
        loop = asyncio.get_running_loop()
        loop.get_exception_handler()(loop, {"message": "任务异常"})

    asyncio.run(scenario())
    assert isinstance(captured["exc"], RuntimeError)
    assert "任务异常" in str(captured["exc"])


def test_asyncio_handler_ignores_client_disconnect(monkeypatch):
    reports = []
    monkeypatch.setattr(api_gateway, "_write_error_report", lambda *a, **k: reports.append(a))

    async def scenario():
        await api_gateway._install_asyncio_exception_handler()
        loop = asyncio.get_running_loop()
        handler = loop.get_exception_handler()
        handler(loop, {"exception": ConnectionResetError(10054, "远程主机强迫关闭了一个现有的连接")})
        handler(loop, {"exception": BrokenPipeError(32, "Broken pipe")})

    asyncio.run(scenario())
    assert reports == [], "客户端断连不应写入 error_reports"


# ---------------------------------------------------------------------------
# __main__ 启动分支
# ---------------------------------------------------------------------------
def test_main_block_starts_uvicorn_with_config(monkeypatch):
    recorded = {}
    monkeypatch.setattr("uvicorn.run", lambda app, host=None, port=None, **kw: recorded.update(
        {"host": host, "port": port}
    ))
    monkeypatch.delenv("CORS_ORIGINS", raising=False)

    runpy.run_path(str(Path(api_gateway.__file__)), run_name="__main__")

    assert recorded["host"] == (Config.GATEWAY_HOST or "0.0.0.0")
    assert recorded["port"] == int(Config.GATEWAY_PORT or 8000)


def test_main_block_warns_on_wildcard_cors(monkeypatch, capsys):
    monkeypatch.setenv("CORS_ORIGINS", "*")
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: None)

    runpy.run_path(str(Path(api_gateway.__file__)), run_name="__main__")

    out = capsys.readouterr().out
    assert "安全提示" in out
    assert "CORS_ORIGINS=*" in out


def test_main_block_prints_allowed_origins(monkeypatch, capsys):
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: None)

    runpy.run_path(str(Path(api_gateway.__file__)), run_name="__main__")

    assert "CORS 允许来源" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# ai_agents.role_chat 上游异常兜底
# ---------------------------------------------------------------------------
def test_role_chat_returns_error_message_on_upstream_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(Config, "STATE_DIR", tmp_path)
    monkeypatch.setattr(Config, "OLLAMA_URL", "http://127.0.0.1:1/api/generate")

    def boom(*a, **k):
        raise RuntimeError("ollama down")

    monkeypatch.setattr(ai_agents.requests, "post", boom)
    reply = ai_agents.role_chat("今天天气不错", user_id="tester")
    assert reply.startswith("[错误]")
    assert "ollama down" in reply
