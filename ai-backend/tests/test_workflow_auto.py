"""workflow.py 单元测试（仅新增测试，不改动业务代码）。

覆盖：可用模型表结构、思考链解析、_call_model（本地成功/云端成功/云端缺密钥/
请求异常）、单模型与多模型协作编排，以及统一入口 run_workflow 的各类分支
（空输入/默认模型/过滤非法模型/全部非法/单模型 vs 多模型）。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

import workflow as wf


class FakeResp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")
        return None

    def json(self):
        return self._payload


# ---------------------------------------------------------------------------
# 模型表 & 思考链
# ---------------------------------------------------------------------------
def test_available_models_structure():
    assert set(wf.AVAILABLE_MODELS) == {"qwen", "llama", "glm4", "deepseek"}
    for key, cfg in wf.AVAILABLE_MODELS.items():
        assert set(cfg) == {"name", "type", "endpoint", "model_name"}
        assert cfg["type"] in {"local", "cloud"}
    assert wf.AVAILABLE_MODELS["qwen"]["type"] == "local"
    assert wf.AVAILABLE_MODELS["llama"]["type"] == "local"
    assert wf.AVAILABLE_MODELS["glm4"]["type"] == "local"
    assert wf.AVAILABLE_MODELS["deepseek"]["type"] == "cloud"


def test_split_thought_with_marker():
    thought, answer = wf._split_thought("【思考】my thinking【答案】the answer")
    assert thought == "my thinking"
    assert answer == "the answer"


def test_split_thought_without_marker():
    thought, answer = wf._split_thought("plain text only")
    assert thought == ""
    assert answer == "plain text only"


# ---------------------------------------------------------------------------
# _call_model
# ---------------------------------------------------------------------------
def test_call_model_local_success(monkeypatch):
    calls = []

    def fake_post(*args, **kwargs):
        calls.append((args, kwargs))
        return FakeResp({"response": "  hello  "})

    monkeypatch.setattr(wf.requests, "post", fake_post)
    result = wf._call_model("qwen", "a prompt")
    assert result == "hello"
    # 本地调用：指向 OLLAMA_URL，model 为 qwen2.5:7b，stream=False
    _, kwargs = calls[0]
    assert kwargs["json"]["model"] == "qwen2.5:7b"
    assert kwargs["json"]["stream"] is False
    assert kwargs["json"]["prompt"] == "a prompt"


def test_call_model_cloud_success(monkeypatch):
    calls = []

    def fake_post(*args, **kwargs):
        calls.append((args, kwargs))
        return FakeResp({"choices": [{"message": {"content": "  cloud answer  "}}]})

    monkeypatch.setattr(wf.requests, "post", fake_post)
    monkeypatch.setattr(wf.Config, "DEEPSEEK_API_KEY", "sk-test")
    result = wf._call_model("deepseek", "a prompt")
    assert result == "cloud answer"
    _, kwargs = calls[0]
    assert kwargs["headers"]["Authorization"] == "Bearer sk-test"
    assert kwargs["json"]["messages"][0]["content"] == "a prompt"


def test_call_model_cloud_no_key(monkeypatch):
    monkeypatch.setattr(wf.Config, "DEEPSEEK_API_KEY", "")
    result = wf._call_model("deepseek", "a prompt")
    assert result == "[错误] 未配置 DEEPSEEK_API_KEY"


def test_call_model_request_error(monkeypatch):
    def fake_post(*args, **kwargs):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(wf.requests, "post", fake_post)
    result = wf._call_model("qwen", "a prompt")
    assert result == "[错误] connection refused"


# ---------------------------------------------------------------------------
# 单 / 多模型编排
# ---------------------------------------------------------------------------
def test_run_single(monkeypatch):
    def fake_call(model_key, prompt, timeout=180):
        return "【思考】thinking【答案】final"

    monkeypatch.setattr(wf, "_call_model", fake_call)
    res = wf._run_single("q", "qwen")
    assert res["thought"] == "thinking"
    assert res["answer"] == "final"
    assert res["models"] == ["qwen"]
    assert isinstance(res["time"], (int, float))


def test_run_multi(monkeypatch):
    seq = iter(["first reply", "【思考】t【答案】a"])

    def fake_call(model_key, prompt, timeout=180):
        return next(seq)

    monkeypatch.setattr(wf, "_call_model", fake_call)
    res = wf._run_multi("q", ["qwen", "deepseek"])
    assert res["models"] == ["qwen", "deepseek"]
    assert res["answer"] == "a"
    assert res["thought"] == "t"


# ---------------------------------------------------------------------------
# 统一入口 run_workflow
# ---------------------------------------------------------------------------
def _patch_call(monkeypatch, returns="【思考】t【答案】a"):
    monkeypatch.setattr(wf, "_call_model", lambda mk, p, timeout=180: returns)


def test_run_workflow_empty_input():
    res = wf.run_workflow("")
    assert res == {"thought": "", "answer": "请输入有效的问题。", "time": 0, "models": []}


def test_run_workflow_default_models(monkeypatch):
    _patch_call(monkeypatch)
    res = wf.run_workflow("q")
    assert res["models"] == ["qwen", "deepseek"]  # 默认走多模型


def test_run_workflow_filters_invalid_models(monkeypatch):
    _patch_call(monkeypatch)
    res = wf.run_workflow("q", ["nonexistent", "qwen"])
    assert res["models"] == ["qwen"]  # 仅保留有效模型 → 单模型


def test_run_workflow_all_invalid_models():
    res = wf.run_workflow("q", ["bad", "worse"])
    assert res == {"thought": "", "answer": "未选择有效模型。", "time": 0, "models": []}


def test_run_workflow_single_vs_multi(monkeypatch):
    _patch_call(monkeypatch)
    single = wf.run_workflow("q", ["qwen"])
    assert single["models"] == ["qwen"]
    multi = wf.run_workflow("q", ["qwen", "deepseek"])
    assert multi["models"] == ["qwen", "deepseek"]
