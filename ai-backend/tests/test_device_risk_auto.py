# ============================================================
#  tests/test_device_risk_auto.py — 自动生成的 device_risk.py 单元测试
#  仅覆盖，绝不修改业务代码。
# ============================================================
import sys
import time
import requests
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import database
import device_risk
import pytest


@pytest.fixture(autouse=True)
def _tmp_db(tmp_path, monkeypatch):
    db_file = tmp_path / "test_risk.db"
    monkeypatch.setattr(database, "DB_PATH", db_file)
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    yield
    for suffix in ("", "-wal", "-shm", "-journal"):
        p = Path(str(db_file) + suffix)
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass


# ----------------------------- ip_to_city -----------------------------

def test_ip_to_city_local_private():
    assert device_risk.ip_to_city("127.0.0.1") == "本地"
    assert device_risk.ip_to_city("192.168.1.10") == "本地"
    assert device_risk.ip_to_city("10.0.0.5") == "本地"
    assert device_risk.ip_to_city("172.16.0.1") == "本地"


def test_ip_to_city_special():
    assert device_risk.ip_to_city("") == "本地"
    assert device_risk.ip_to_city("localhost") == "本地"
    assert device_risk.ip_to_city("::1") == "本地"


def test_ip_to_city_public_from_api(monkeypatch):
    class _Resp:
        def json(self):
            return {"status": "success", "city": "上海"}

    monkeypatch.setattr(requests, "get", lambda url, timeout: _Resp())
    assert device_risk.ip_to_city("8.8.8.8") == "上海"


def test_ip_to_city_api_failure_falls_back(monkeypatch):
    def _boom(url, timeout):
        raise RuntimeError("network down")

    monkeypatch.setattr(requests, "get", _boom)
    assert device_risk.ip_to_city("8.8.8.8") == "未知"


# ----------------------------- haversine / parse_gps -----------------------------

def test_haversine_same_point_is_zero():
    assert device_risk.haversine_km(39.9, 116.4, 39.9, 116.4) == 0.0


def test_haversine_different_points_positive():
    d = device_risk.haversine_km(39.9, 116.4, 31.2, 121.5)  # 北京 -> 上海
    assert d > 1000


def test_parse_gps_valid():
    assert device_risk.parse_gps("39.9,116.4") == (39.9, 116.4)


def test_parse_gps_invalid():
    assert device_risk.parse_gps("") is None
    assert device_risk.parse_gps("not,a,float") is None
    assert device_risk.parse_gps("abc") is None


# ----------------------------- assess_risk -----------------------------

def test_assess_risk_unauthorized_device(monkeypatch):
    monkeypatch.setattr(database, "is_device_authorized", lambda d: False)
    res = device_risk.assess_risk("devX", "u1", "127.0.0.1", "", int(time.time()))
    assert res["level"] == device_risk.RISK_RED
    assert res["action"] == "quarantine"
    assert "设备未授权" in res["reason"]
    # 未授权分支直接返回，不写入风险日志（与业务一致）


def test_assess_risk_green(monkeypatch):
    monkeypatch.setattr(database, "is_device_authorized", lambda d: True)
    monkeypatch.setattr(database, "get_device", lambda d: {"last_city": "", "last_gps": ""})
    res = device_risk.assess_risk("dev1", "u1", "127.0.0.1", "", int(time.time()))
    assert res["level"] == device_risk.RISK_GREEN
    assert res["action"] == "allow"
    assert res["reason"] == "正常"
    assert res["city"] == "本地"


def test_assess_risk_city_change_to_orange(monkeypatch):
    monkeypatch.setattr(database, "is_device_authorized", lambda d: True)
    monkeypatch.setattr(database, "get_device",
                        lambda d: {"last_city": "北京", "last_gps": ""})
    res = device_risk.assess_risk("dev1", "u1", "127.0.0.1", "", int(time.time()))
    assert res["level"] == device_risk.RISK_ORANGE
    assert res["action"] == "review"


def test_assess_risk_gps_jump_to_orange(monkeypatch):
    monkeypatch.setattr(database, "is_device_authorized", lambda d: True)
    monkeypatch.setattr(database, "get_device",
                        lambda d: {"last_city": "", "last_gps": "39.9,116.4"})
    # 上海坐标，与北京相差 > 200km
    res = device_risk.assess_risk("dev1", "u1", "127.0.0.1", "31.2,121.5", int(time.time()))
    assert res["level"] == device_risk.RISK_ORANGE
    assert any("GPS" in r for r in res["reason"].split("; "))


def test_assess_risk_time_anomaly_to_yellow(monkeypatch):
    monkeypatch.setattr(database, "is_device_authorized", lambda d: True)
    monkeypatch.setattr(database, "get_device", lambda d: {"last_city": "", "last_gps": ""})
    past = int(time.time()) - 100 * 3600  # 偏差 > 24h
    res = device_risk.assess_risk("dev1", "u1", "127.0.0.1", "", past)
    assert res["level"] == device_risk.RISK_YELLOW
    assert res["action"] == "allow"


# ----------------------------- 标签映射 -----------------------------

def test_risk_labels_complete():
    assert set(device_risk.RISK_LABELS.keys()) == {
        device_risk.RISK_GREEN, device_risk.RISK_YELLOW,
        device_risk.RISK_ORANGE, device_risk.RISK_RED, device_risk.RISK_BLACK,
    }
    assert device_risk.ACTION_LABELS["allow"] == "正常入库"
    assert device_risk.ACTION_LABELS["reject"] == "拒绝 + 锁定"
