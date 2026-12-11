"""routers/homework.py 单元测试（仅新增测试，不改动业务代码）。

覆盖：
- /v1/homework/recognize 已下线（404）；/v1/homework/solve 的防幻觉 System Prompt 与 summary 分支不变
- /v1/homework/solve（空文本 400 / 超长 413 / 成功 / `[错误]`→502 / 空回复 502）
- /v1/essay/generate（空题目 400 / length 钳制 / 成功 / `[错误]`→502）
- /v1/python/onboard（默认语言 / deep_thinking / 空回复走兜底引导）
- Python 项目 CRUD（list / create / detail(404) / save(404) / 成功）
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database
import routers.homework as hw
from dependencies import get_current_user


@pytest.fixture(autouse=True)
def _setup(tmp_path, monkeypatch):
    db = tmp_path / "homework.sqlite"
    monkeypatch.setattr(database, "DB_PATH", db)
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    monkeypatch.setattr(hw, "_deepseek_chat",
                        lambda messages, deep_thinking=False: {"reply": "AI 回答内容", "thought": ""})
    monkeypatch.setattr(database, "add_conversation", lambda *a, **k: None)
    yield


def _client():
    app = FastAPI()
    app.include_router(hw.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": "tester", "role": "user"}
    return TestClient(app)


# ---------------------------------------------------------------------------
# 后端 OCR 已下线：识别改由浏览器端 Puter.js 完成，后端只接收校对后的纯文本
# ---------------------------------------------------------------------------
def test_recognize_endpoint_removed():
    c = _client()
    r = c.post("/v1/homework/recognize",
               files={"file": ("a.png", b"imgdata", "image/png")})
    assert r.status_code == 404


def _capture_prompt(monkeypatch):
    captured = {}

    def _spy(messages, deep_thinking=False):
        captured["messages"] = messages
        return {"reply": "AI 回答内容", "thought": ""}

    monkeypatch.setattr(hw, "_deepseek_chat", _spy)
    return captured


def test_solve_system_prompt_has_antihallucination_guard(monkeypatch):
    captured = _capture_prompt(monkeypatch)
    c = _client()
    r = c.post("/v1/homework/solve", json={"text": "1+1 等于几", "action": "solve"})
    assert r.status_code == 200
    system = captured["messages"][0]["content"]
    assert "严格只依据用户提供的文本进行解答" in system
    assert "题目信息不全，请提供完整题目" in system
    assert "绝对禁止自行编造、猜测或补充题目信息" in system


def test_solve_summary_prompt_stays_unchanged(monkeypatch):
    captured = _capture_prompt(monkeypatch)
    c = _client()
    r = c.post("/v1/homework/solve", json={"text": "总结一下", "action": "summary"})
    assert r.status_code == 200
    assert captured["messages"][0]["content"] == (
        "你是学习笔记整理助手。请用简洁、清晰的要点总结给定的题目解析和结论，不要添加材料中没有的信息。"
    )


# ---------------------------------------------------------------------------
# 解题
# ---------------------------------------------------------------------------
def test_solve_empty_text_400():
    c = _client()
    r = c.post("/v1/homework/solve", json={"text": "   "})
    assert r.status_code == 400


def test_solve_too_long_413():
    c = _client()
    r = c.post("/v1/homework/solve", json={"text": "x" * 30001})
    assert r.status_code == 413


def test_solve_success():
    c = _client()
    r = c.post("/v1/homework/solve", json={"text": "1+1 等于几", "action": "solve"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["reply"] == "AI 回答内容"
    assert body["action"] == "solve"


def test_solve_summary_action():
    c = _client()
    r = c.post("/v1/homework/solve", json={"text": "总结一下", "action": "summary"})
    assert r.status_code == 200
    assert r.json()["action"] == "summary"


def test_solve_deepseek_error_502(monkeypatch):
    monkeypatch.setattr(hw, "_deepseek_chat",
                        lambda messages, deep_thinking=False: {"reply": "[错误] 模型挂了", "thought": ""})
    c = _client()
    r = c.post("/v1/homework/solve", json={"text": "题目"})
    assert r.status_code == 502


def test_solve_empty_reply_502(monkeypatch):
    monkeypatch.setattr(hw, "_deepseek_chat",
                        lambda messages, deep_thinking=False: {"reply": "", "thought": ""})
    c = _client()
    r = c.post("/v1/homework/solve", json={"text": "题目"})
    assert r.status_code == 502


# ---------------------------------------------------------------------------
# 作文
# ---------------------------------------------------------------------------
def test_essay_empty_topic_400():
    c = _client()
    r = c.post("/v1/essay/generate", json={"topic": "   "})
    assert r.status_code == 400


def test_essay_valid_length_succeeds():
    c = _client()
    r = c.post("/v1/essay/generate", json={"topic": "我的梦想", "length": 800})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["length"] == len(r.json()["content"])


def test_essay_success():
    c = _client()
    r = c.post("/v1/essay/generate", json={"topic": "春天", "style": "记叙文"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["style"] == "记叙文"
    assert body["title"]


def test_essay_deepseek_error_502(monkeypatch):
    monkeypatch.setattr(hw, "_deepseek_chat",
                        lambda messages, deep_thinking=False: {"reply": "[错误] 失败", "thought": ""})
    c = _client()
    r = c.post("/v1/essay/generate", json={"topic": "题目"})
    assert r.status_code == 502


# ---------------------------------------------------------------------------
# Python 引导
# ---------------------------------------------------------------------------
def test_python_onboard_default():
    c = _client()
    r = c.post("/v1/python/onboard", json={})
    assert r.status_code == 200
    assert r.json()["language"] == "python"
    assert r.json()["guide"] == "AI 回答内容"


def test_python_onboard_fallback_when_empty(monkeypatch):
    monkeypatch.setattr(hw, "_deepseek_chat",
                        lambda messages, deep_thinking=False: {"reply": "", "thought": ""})
    c = _client()
    r = c.post("/v1/python/onboard", json={"language": "python"})
    assert r.status_code == 200
    guide = r.json()["guide"]
    assert "第一步" in guide  # 兜底引导


# ---------------------------------------------------------------------------
# Python 项目 CRUD
# ---------------------------------------------------------------------------
def test_python_projects_list_empty():
    c = _client()
    r = c.get("/v1/python/projects")
    assert r.status_code == 200
    assert r.json()["projects"] == []


def test_python_project_create_and_get():
    c = _client()
    rc = c.post("/v1/python/projects", json={
        "name": "my_first_project", "language": "python",
        "code": "print(1)", "description": "demo",
    })
    assert rc.status_code == 200
    pid = rc.json()["project_id"]
    rg = c.get(f"/v1/python/projects/{pid}")
    assert rg.status_code == 200
    assert rg.json()["code"] == "print(1)"


def test_python_project_detail_404():
    c = _client()
    assert c.get("/v1/python/projects/99999").status_code == 404


def test_python_project_save_404():
    c = _client()
    r = c.post("/v1/python/projects/99999/save", json={
        "name": "x", "language": "python", "code": "y", "description": "z",
    })
    assert r.status_code == 404


def test_python_project_save_success():
    c = _client()
    pid = c.post("/v1/python/projects", json={
        "name": "p", "language": "python", "code": "a=1", "description": "d",
    }).json()["project_id"]
    r = c.post(f"/v1/python/projects/{pid}/save", json={
        "name": "p", "language": "python", "code": "a=2", "description": "updated",
    })
    assert r.status_code == 200
    assert r.json()["code"] == "a=2"
