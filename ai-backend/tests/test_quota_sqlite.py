"""``SqliteBackend``（配额持久化后端）的契约测试。

关注三件事：

1. 与内存后端**语义等价**——滑动窗口、TTL 计数器、clear()；
2. **重启不清零**——同一文件上新建 backend 能读到上次的用量（这是本后端存在的理由）；
3. **并发不丢计数**——多线程累加必须等于总量（``BEGIN IMMEDIATE`` 事务的底线）。
"""
import sqlite3
import threading

import pytest

from services.quota_service import QuotaService, SqliteBackend


class FakeClock:
    def __init__(self, now: float = 1_700_000_000.0) -> None:
        self.now = float(now)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)


@pytest.fixture()
def db_path(tmp_path):
    return str(tmp_path / "quota.db")


@pytest.fixture()
def clock():
    return FakeClock()


@pytest.fixture()
def backend(db_path, clock):
    instance = SqliteBackend(db_path, clock=clock)
    yield instance
    instance.close()


def test_window_allows_up_to_limit_then_rejects(backend, clock):
    for _ in range(3):
        allowed, count, _ = backend.record_window_hit("ip:1.2.3.4", clock(), 60.0, 3, "m")
        assert allowed is True
    assert count == 3

    allowed, count, retry_after = backend.record_window_hit("ip:1.2.3.4", clock(), 60.0, 3, "m")
    assert allowed is False
    assert count == 3
    assert 0.0 < retry_after <= 60.0


def test_window_slides_forward_when_time_passes(backend, clock):
    for _ in range(2):
        backend.record_window_hit("ip:a", clock(), 60.0, 2, "m")
    assert backend.record_window_hit("ip:a", clock(), 60.0, 2, "m")[0] is False

    clock.advance(61.0)
    allowed, count, _ = backend.record_window_hit("ip:a", clock(), 60.0, 2, "m")
    assert allowed is True
    assert count == 1


def test_window_keys_are_isolated(backend, clock):
    backend.record_window_hit("ip:a", clock(), 60.0, 1, "m")
    assert backend.record_window_hit("ip:a", clock(), 60.0, 1, "m")[0] is False
    assert backend.record_window_hit("ip:b", clock(), 60.0, 1, "m")[0] is True


def test_counter_increments_and_reads(backend):
    assert backend.get_counter("tokens:x") == 0
    assert backend.incr_counter("tokens:x", 100, 3600) == 100
    assert backend.incr_counter("tokens:x", 50, 3600) == 150
    assert backend.get_counter("tokens:x") == 150


def test_counter_survives_restart(db_path, clock):
    first = SqliteBackend(db_path, clock=clock)
    first.incr_counter("tokens:u1", 1234, 3600)
    first.close()

    second = SqliteBackend(db_path, clock=clock)
    try:
        assert second.get_counter("tokens:u1") == 1234
        assert second.incr_counter("tokens:u1", 1, 3600) == 1235
    finally:
        second.close()


def test_counter_expires_after_ttl(backend, clock):
    backend.incr_counter("tokens:u2", 500, 60)
    assert backend.get_counter("tokens:u2") == 500

    clock.advance(61)
    assert backend.get_counter("tokens:u2") == 0
    # 过期后重新开始计数，不延续旧值
    assert backend.incr_counter("tokens:u2", 7, 60) == 7


def test_clear_wipes_windows_and_counters(backend, clock):
    backend.record_window_hit("ip:c", clock(), 60.0, 5, "m")
    backend.incr_counter("tokens:c", 42, 3600)
    backend.clear()

    assert backend.get_counter("tokens:c") == 0
    allowed, count, _ = backend.record_window_hit("ip:c", clock(), 60.0, 5, "m")
    assert allowed is True
    assert count == 1


def test_concurrent_increments_do_not_lose_updates(backend):
    threads, per_thread = 8, 50
    errors = []

    def worker():
        try:
            for _ in range(per_thread):
                backend.incr_counter("tokens:hot", 1, 3600)
        except Exception as exc:  # pragma: no cover - 只在并发实现出错时命中
            errors.append(exc)

    pool = [threading.Thread(target=worker) for _ in range(threads)]
    for thread in pool:
        thread.start()
    for thread in pool:
        thread.join()

    assert errors == []
    assert backend.get_counter("tokens:hot") == threads * per_thread


def test_window_records_are_pruned_by_retention(backend, clock, db_path):
    backend.PRUNE_EVERY = 1
    backend.HIT_RETENTION_SECONDS = 10.0
    backend.record_window_hit("ip:old", clock(), 60.0, 5, "m")

    clock.advance(100)
    backend.record_window_hit("ip:new", clock(), 60.0, 5, "m")

    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            f"SELECT key FROM {backend.HITS_TABLE} ORDER BY key"
        ).fetchall()
    finally:
        conn.close()
    assert [row[0] for row in rows] == ["ip:new"]


def test_quota_service_uses_sqlite_backend(db_path, clock):
    service = QuotaService(
        backend=SqliteBackend(db_path, clock=clock),
        ip_limit=2,
        ip_window=60.0,
        daily_token_limit=100,
        clock=clock,
    )

    assert service.hit_ip("1.1.1.1").allowed is True
    assert service.hit_ip("1.1.1.1").allowed is True
    assert service.hit_ip("1.1.1.1").allowed is False
    assert service.backend_name == "SqliteBackend"

    assert service.check_token_quota("u1").allowed is True
    assert service.record_token_usage("u1", 60) == 60
    assert service.check_token_quota("u1", pending=50).allowed is False
    assert service.consume_token_quota("u1", 45).allowed is False
    assert service.get_token_usage("u1") == 105


def test_token_usage_resets_on_next_day(db_path, clock):
    service = QuotaService(
        backend=SqliteBackend(db_path, clock=clock), daily_token_limit=100, clock=clock
    )
    service.record_token_usage("u2", 90)
    assert service.get_token_usage("u2") == 90

    clock.advance(86400 + 60)
    assert service.get_token_usage("u2") == 0
    assert service.check_token_quota("u2").allowed is True


def test_from_env_recognizes_sqlite(monkeypatch, tmp_path):
    path = tmp_path / "env-quota.db"
    monkeypatch.setenv("QUOTA_BACKEND", "sqlite")
    monkeypatch.setenv("QUOTA_SQLITE_PATH", str(path))

    service = QuotaService.from_env()
    try:
        assert service.backend_name == "SqliteBackend"
        service.record_token_usage("u3", 11)
        assert path.exists()
    finally:
        service.backend.close()


def test_unknown_backend_still_rejected(monkeypatch):
    monkeypatch.setenv("QUOTA_BACKEND", "memcached")
    with pytest.raises(ValueError, match="memory / redis / sqlite"):
        QuotaService.from_env()
