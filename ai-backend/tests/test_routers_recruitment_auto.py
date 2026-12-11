"""routers/recruitment.py 单元测试（仅新增测试，不改动业务代码）。

覆盖：
- _allow_submission 限流（计数至上限拒绝 / 新 IP 独立 / 窗口过期重置）
- 提交报名（空姓名 422 / 无效部门 422 / 限流 429 / 成功 201 落库）
- 管理员列表（非管理员 403 / 成功 / limit·offset 钳制）
- 更新状态（不存在 404 / 成功）
"""
import sys
import time as _time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database
import routers.recruitment as rec
from dependencies import require_admin


@pytest.fixture(autouse=True)
def _setup(tmp_path, monkeypatch):
    db = tmp_path / "recruit.sqlite"
    monkeypatch.setattr(database, "DB_PATH", db)
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    monkeypatch.setattr(rec, "_client_ip", lambda req: "1.1.1.1")
    rec._submission_attempts.clear()
    yield
    rec._submission_attempts.clear()


def _client():
    app = FastAPI()
    app.include_router(rec.router)
    return TestClient(app)


# ---------------------------------------------------------------------------
# 限流
# ---------------------------------------------------------------------------
class _Clock:
    def __init__(self, t=2000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt


def test_allow_submission_counts_to_max(monkeypatch):
    clock = _Clock(2000.0)
    monkeypatch.setattr(rec.time, "monotonic", clock)
    ip = "1.2.3.4"
    for _ in range(rec._SUBMISSION_MAX_ATTEMPTS):
        assert rec._allow_submission(ip) is True
    assert rec._allow_submission(ip) is False


def test_allow_submission_separate_buckets(monkeypatch):
    clock = _Clock(2000.0)
    monkeypatch.setattr(rec.time, "monotonic", clock)
    for _ in range(rec._SUBMISSION_MAX_ATTEMPTS):
        assert rec._allow_submission("a.a.a.a") is True
    # 不同 IP 仍可被放行
    assert rec._allow_submission("b.b.b.b") is True


def test_allow_submission_window_expiry(monkeypatch):
    clock = _Clock(2000.0)
    monkeypatch.setattr(rec.time, "monotonic", clock)
    ip = "c.c.c.c"
    assert rec._allow_submission(ip) is True
    clock.advance(rec._SUBMISSION_WINDOW_SECONDS + 1)
    assert rec._allow_submission(ip) is True


# ---------------------------------------------------------------------------
# 提交报名
# ---------------------------------------------------------------------------
def test_submit_empty_name_422():
    c = _client()
    r = c.post("/v1/recruitment/applications", json={"name": "   ", "department": "财务部"})
    assert r.status_code == 422


def test_submit_invalid_department_422():
    c = _client()
    r = c.post("/v1/recruitment/applications", json={"name": "张三", "department": "火星部"})
    assert r.status_code == 422


def test_submit_success_201():
    c = _client()
    r = c.post("/v1/recruitment/applications", json={"name": "张三", "department": "财务部"})
    assert r.status_code == 201
    assert r.json()["ok"] is True
    assert r.json()["id"] >= 1


def test_submit_rate_limited_429(monkeypatch):
    clock = _Clock(2000.0)
    monkeypatch.setattr(rec.time, "monotonic", clock)
    c = _client()
    last = None
    for _ in range(rec._SUBMISSION_MAX_ATTEMPTS + 1):
        last = c.post("/v1/recruitment/applications",
                      json={"name": "李四", "department": "财务部"})
    assert last.status_code == 429
    assert last.headers.get("Retry-After") == str(rec._SUBMISSION_WINDOW_SECONDS)


# ---------------------------------------------------------------------------
# 管理员列表
# ---------------------------------------------------------------------------
def test_list_requires_admin_403():
    c = _client()
    # 未覆盖 require_admin -> 真实依赖无 token -> 401/403 拒绝
    r = c.get("/v1/admin/recruitment/applications")
    assert r.status_code in (401, 403)


def test_list_applications_success():
    c = _client()
    c.app.dependency_overrides[require_admin] = lambda: {"username": "admin", "role": "admin"}
    # 先插入一条
    database.create_recruitment_application("王五", "信息部")
    r = c.get("/v1/admin/recruitment/applications?limit=50&offset=0")
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert len(r.json()["applications"]) >= 1


def test_list_applications_clamps_limit_and_offset():
    c = _client()
    c.app.dependency_overrides[require_admin] = lambda: {"username": "admin", "role": "admin"}
    # limit=0 -> 1；offset=-1 -> 0；不应报错
    r = c.get("/v1/admin/recruitment/applications?limit=0&offset=-5")
    assert r.status_code == 200
    assert r.json()["ok"] is True


# ---------------------------------------------------------------------------
# 更新状态
# ---------------------------------------------------------------------------
def test_update_status_not_found_404():
    c = _client()
    c.app.dependency_overrides[require_admin] = lambda: {"username": "admin", "role": "admin"}
    r = c.patch("/v1/admin/recruitment/applications/99999", json={"status": "reviewed"})
    assert r.status_code == 404


def test_update_status_success():
    c = _client()
    c.app.dependency_overrides[require_admin] = lambda: {"username": "admin", "role": "admin"}
    aid = database.create_recruitment_application("赵六", "美术设计部")
    r = c.patch(f"/v1/admin/recruitment/applications/{aid}", json={"status": "reviewed"})
    assert r.status_code == 200
    assert r.json()["status"] == "reviewed"
