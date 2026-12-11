"""ai_service.py 与 services/security_audit.py 的分支补充测试。

补齐：
* DeepSeek 非流式调用的 5xx 重试、二次传输异常上抛、【思考】/【答案】解析；
* 流式调用的 thinking 指令注入、空行/坏 JSON/空 delta 跳过、
  Ollama message 结构、<think> 标签状态机、异常回错误事件；
* 联网搜索主源异常静默降级；
* 审计日志的级别归一化、超限裁剪、写失败兜底、读取/清空的异常返回与过滤。

只加测试，不改生产逻辑。
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
import requests

import ai_service
from config import Config
from services import security_audit as audit


# ---------------------------------------------------------------------------
# 假响应
# ---------------------------------------------------------------------------
class _Resp:
    def __init__(self, status=200, payload=None, lines=None):
        self.status_code = status
        self._payload = payload
        self._lines = lines or []
        self.encoding = ""

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload

    def iter_lines(self, decode_unicode=False):
        return iter(self._lines)


@pytest.fixture
def deepseek(monkeypatch):
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setattr(Config, "DEEPSEEK_ENDPOINT", "https://llm.test/chat")
    monkeypatch.setattr(ai_service.time, "sleep", lambda seconds: None)
    return monkeypatch


# ---------------------------------------------------------------------------
# 非流式：重试与解析
# ---------------------------------------------------------------------------
def test_deepseek_retries_after_500(deepseek):
    responses = [
        _Resp(status=500),
        _Resp(payload={"choices": [{"message": {"content": "重试成功"}}]}),
    ]
    calls = []

    def fake_post(*a, **k):
        calls.append(1)
        return responses.pop(0)

    deepseek.setattr(ai_service.requests, "post", fake_post)
    out = ai_service.deepseek_chat([{"role": "user", "content": "hi"}])
    assert out["reply"] == "重试成功"
    assert len(calls) == 2


def test_deepseek_raises_after_second_transport_error(deepseek):
    def boom(*a, **k):
        raise requests.Timeout("slow")

    deepseek.setattr(ai_service.requests, "post", boom)
    out = ai_service.deepseek_chat([{"role": "user", "content": "hi"}])
    assert out["reply"].startswith("[错误]")
    assert "slow" in out["reply"]


def test_deepseek_parses_chinese_thought_markers(deepseek):
    content = "【思考】先算加法\n再取模【答案】最终是 42"
    deepseek.setattr(
        ai_service.requests, "post",
        lambda *a, **k: _Resp(payload={"choices": [{"message": {"content": content}}]}),
    )
    out = ai_service.deepseek_chat([{"role": "user", "content": "问题"}], deep_thinking=True)
    assert out["thought"].startswith("先算加法")
    assert out["reply"] == "最终是 42"


# ---------------------------------------------------------------------------
# 流式
# ---------------------------------------------------------------------------
def _lines(*chunks):
    return [json.dumps(c).encode("utf-8") for c in chunks]


def test_stream_injects_thinking_instruction(deepseek):
    captured = {}

    def fake_post(url, headers=None, json=None, stream=False, timeout=None, **kwargs):
        captured["messages"] = json["messages"]
        return _Resp(lines=_lines({"choices": [{"delta": {"content": "答"}}]}))

    deepseek.setattr(ai_service.requests, "post", fake_post)
    events = list(ai_service._deepseek_chat_stream([{"role": "user", "content": "问"}], True))
    assert captured["messages"][0]["role"] == "system"
    assert "深入思考" in captured["messages"][0]["content"]
    assert events[-1]["type"] == "reply"


def test_stream_skips_blank_bad_json_and_empty_delta(deepseek):
    deepseek.setattr(
        ai_service.requests, "post",
        lambda *a, **k: _Resp(lines=[
            b"",                                                    # 空行
            b"not-json",                                            # 坏 JSON
            b'{"choices":[{"delta":{}}]}',                          # 空 delta
            json.dumps({"choices": [{"delta": {"content": "好"}}]}).encode(),
        ]),
    )
    events = list(ai_service._deepseek_chat_stream([{"role": "user", "content": "问"}]))
    assert [e for e in events if e["type"] == "reply"] == [{"type": "reply", "content": "好"}]


def test_stream_supports_ollama_message_shape(deepseek):
    deepseek.setattr(
        ai_service.requests, "post",
        lambda *a, **k: _Resp(lines=[json.dumps({"message": {"content": "奥拉玛"}}).encode()]),
    )
    events = list(ai_service._deepseek_chat_stream([{"role": "user", "content": "问"}]))
    assert {"type": "reply", "content": "奥拉玛"} in events


def test_stream_tracks_think_tags(deepseek):
    chunks = [
        {"choices": [{"delta": {"content": "<think>思考一"}}]},
        {"choices": [{"delta": {"content": "思考二</think>答案"}}]},
    ]
    deepseek.setattr(
        ai_service.requests, "post",
        lambda *a, **k: _Resp(lines=_lines(*chunks)),
    )
    events = list(ai_service._deepseek_chat_stream([{"role": "user", "content": "问"}], True))
    thoughts = "".join(e["content"] for e in events if e["type"] == "thought")
    replies = "".join(e["content"] for e in events if e["type"] == "reply")
    # 该实现按「块内是否仍处于 think 状态」分流：闭合标签所在的整块归到 reply
    assert thoughts == "思考一"
    assert replies == "思考二答案"


def test_stream_emits_error_event_on_exception(deepseek):
    def boom(*a, **k):
        raise RuntimeError("socket closed")

    deepseek.setattr(ai_service.requests, "post", boom)
    events = list(ai_service._deepseek_chat_stream([{"role": "user", "content": "问"}]))
    assert events[-1]["type"] == "error"
    assert "socket closed" in events[-1]["content"]


# ---------------------------------------------------------------------------
# 联网搜索：主源异常静默降级
# ---------------------------------------------------------------------------
def test_web_search_degrades_when_primary_source_fails(monkeypatch):
    monkeypatch.setattr(ai_service, "SEARCH_API_KEY", "key")
    monkeypatch.setattr(
        ai_service.requests, "post",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("search down")),
    )
    aggregated = []
    monkeypatch.setattr(ai_service, "_aggregate_search", lambda q, l: aggregated.append(q) or [])
    assert ai_service.web_search("python", 3) == []
    assert aggregated == ["python"]


def test_web_search_returns_empty_without_key(monkeypatch):
    monkeypatch.setattr(ai_service, "SEARCH_API_KEY", "")
    assert ai_service.web_search("python") == []


# ---------------------------------------------------------------------------
# security_audit
# ---------------------------------------------------------------------------
@pytest.fixture
def audit_log(tmp_path, monkeypatch):
    path = tmp_path / "audit.log"
    monkeypatch.setattr(audit, "AUDIT_LOG_PATH", path)
    return path


def test_record_event_normalizes_unknown_severity(audit_log):
    audit.record_event("auth", "login", severity="不存在的级别")
    entry = json.loads(audit_log.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert entry["severity"] == "info"


def test_record_event_trims_when_oversized(audit_log, monkeypatch):
    monkeypatch.setattr(audit, "_MAX_BYTES", 10)
    monkeypatch.setattr(audit, "_TRIM_KEEP", 2)
    audit_log.write_text(
        "\n".join(json.dumps({"action": f"a{i}"}) for i in range(10)) + "\n",
        encoding="utf-8",
    )
    audit.record_event("auth", "login")
    lines = audit_log.read_text(encoding="utf-8").strip().splitlines()
    # 裁剪到最近 2 条 + 新写入 1 条
    assert len(lines) == 3


def test_record_event_survives_unwritable_path(tmp_path, monkeypatch):
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(audit, "AUDIT_LOG_PATH", blocker / "audit.log")
    audit.record_event("auth", "login")   # 不应抛异常


def test_get_events_missing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "AUDIT_LOG_PATH", tmp_path / "absent.log")
    assert audit.get_events() == {"ok": True, "total": 0, "events": []}


def test_get_events_handles_read_failure(tmp_path, monkeypatch):
    as_dir = tmp_path / "as-dir"
    as_dir.mkdir()
    monkeypatch.setattr(audit, "AUDIT_LOG_PATH", as_dir)
    assert audit.get_events() == {"ok": True, "total": 0, "events": []}


def test_get_events_skips_blank_and_corrupt_lines(audit_log):
    audit_log.write_text(
        "\n"
        + "{not-json}\n"
        + json.dumps({"category": "auth", "severity": "info", "action": "ok"}) + "\n",
        encoding="utf-8",
    )
    result = audit.get_events()
    assert result["total"] == 1
    assert result["events"][0]["action"] == "ok"


def test_get_events_filters_category(audit_log):
    audit.record_event("auth", "a1")
    audit.record_event("rate_limit", "r1")
    result = audit.get_events(category="rate_limit")
    assert result["total"] == 1
    assert result["events"][0]["action"] == "r1"


def test_record_event_survives_trim_failure(tmp_path, monkeypatch):
    """超限裁剪时读写失败必须被吞掉，随后仍能追加写入。"""

    class _FlakyLog:
        def __init__(self, real):
            self._real = real

        def exists(self):
            return True

        def stat(self):
            return SimpleNamespace(st_size=10 ** 9)

        def read_text(self, encoding="utf-8"):
            raise OSError("unreadable")

        def write_text(self, *a, **k):
            raise OSError("unwritable")

        def open(self, mode, encoding=None):
            return self._real.open(mode, encoding=encoding)

    real = tmp_path / "audit.log"
    monkeypatch.setattr(audit, "AUDIT_LOG_PATH", _FlakyLog(real))
    audit.record_event("auth", "login_after_trim_failure")
    assert "login_after_trim_failure" in real.read_text(encoding="utf-8")


def test_get_events_filters_severity(audit_log):
    audit.record_event("auth", "a1", severity="info")
    audit.record_event("auth", "a2", severity="error")
    result = audit.get_events(severity="error")
    assert result["total"] == 1
    assert result["events"][0]["action"] == "a2"


def test_clear_events_missing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "AUDIT_LOG_PATH", tmp_path / "absent.log")
    assert audit.clear_events() == 0


def test_clear_events_handles_failure(tmp_path, monkeypatch):
    as_dir = tmp_path / "as-dir"
    as_dir.mkdir()
    monkeypatch.setattr(audit, "AUDIT_LOG_PATH", as_dir)
    assert audit.clear_events() == 0
