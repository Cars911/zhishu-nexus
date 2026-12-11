"""自动生成的单元测试：ai_agents.py

仅做单元测试，不修改任何业务代码。
通过 monkeypatch 将状态/历史目录指向临时目录，并对外部 HTTP 调用做 mock，保证离线、确定性。
"""
import os
import sys
import json
from pathlib import Path
from unittest.mock import patch

import pytest

# 让 tests/ 能导入 ai-backend 根目录下的模块
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import ai_agents
from config import Config


@pytest.fixture(autouse=True)
def _tmp_state_dirs(tmp_path, monkeypatch):
    """将状态/历史目录指向临时目录，并预先创建，避免写入时目录不存在。"""
    state = tmp_path / "states"
    hist = tmp_path / "histories"
    state.mkdir(parents=True, exist_ok=True)
    hist.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(Config, "STATE_DIR", state)
    monkeypatch.setattr(Config, "HISTORY_DIR", hist)


def test_get_user_state_default(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "STATE_DIR", tmp_path / "states")
    # 目录不存在时默认返回 glasses_on
    assert ai_agents.get_user_state("nobody") == "glasses_on"


def test_set_and_get_user_state(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "STATE_DIR", tmp_path / "states")
    ai_agents.set_user_state("u1", "glasses_off")
    assert ai_agents.get_user_state("u1") == "glasses_off"
    # 非法状态会被忽略，回退默认
    ai_agents.set_user_state("u1", "bogus")
    assert ai_agents.get_user_state("u1") == "glasses_on"


def test_history_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "HISTORY_DIR", tmp_path / "histories")
    assert ai_agents.get_history("u2") == []
    data = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "yo"}]
    ai_agents.save_history("u2", data)
    loaded = ai_agents.get_history("u2")
    assert loaded == data


def test_history_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "HISTORY_DIR", tmp_path / "histories")
    full = [{"role": "user", "content": str(i)} for i in range(10)]
    ai_agents.save_history("u3", full)
    assert ai_agents.get_history("u3", limit=3) == full[-3:]


def test_history_truncates_to_500(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "HISTORY_DIR", tmp_path / "histories")
    big = [{"role": "user", "content": str(i)} for i in range(600)]
    ai_agents.save_history("u4", big)
    loaded = ai_agents.get_history("u4")
    assert len(loaded) == 500
    assert loaded[0]["content"] == "100"  # 保留最近 500 条


def test_history_corrupted_file_returns_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "HISTORY_DIR", tmp_path / "histories")
    bad = tmp_path / "histories" / "u5.json"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text("not valid json{", encoding="utf-8")
    assert ai_agents.get_history("u5") == []


def test_role_chat_glasses_off_command(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "STATE_DIR", tmp_path / "states")
    reply = ai_agents.role_chat("帮我摘下眼镜", user_id="g1")
    assert "摘下" in reply
    assert ai_agents.get_user_state("g1") == "glasses_off"


def test_role_chat_glasses_on_command(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "STATE_DIR", tmp_path / "states")
    reply = ai_agents.role_chat("戴上眼镜", user_id="g2")
    assert "戴" in reply
    assert ai_agents.get_user_state("g2") == "glasses_on"


def test_role_chat_model_path_mocked(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "STATE_DIR", tmp_path / "states")
    monkeypatch.setattr(Config, "HISTORY_DIR", tmp_path / "histories")

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"response": "你好，我是林清音。"}

    with patch.object(ai_agents.requests, "post", return_value=FakeResp()) as mocked:
        reply = ai_agents.role_chat("今天天气怎么样", user_id="g3")
        assert reply == "你好，我是林清音。"
        assert mocked.called
        # 历史应被保存
        assert len(ai_agents.get_history("g3")) == 2


def test_complex_task_mocked():
    # complex_task 内部 `from workflow import run_workflow`，需 mock 模块级函数
    import workflow

    with patch.object(workflow, "run_workflow", return_value="workflow-result"):
        result = ai_agents.complex_task("做点复杂的事")
    assert result == "workflow-result"
