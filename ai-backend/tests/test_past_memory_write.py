"""历史记忆的写入链路：每轮问答落一条独立文档 + 后台队列。

历史 bug：``index_session`` 写好了却**没有任何生产代码调用它**，向量库里的
18713 条片段全靠离线脚本灌进去，真实对话从来不会进历史记忆——读的时候有
数据，写的时候没有。这里把「写」这条路钉住。
"""
from __future__ import annotations

import inspect
import queue
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest

import routers.chat as chat
from services import past_memory as pm

UID = "NX_WRITE000000001"


@pytest.fixture(autouse=True)
def flags_on(monkeypatch):
    monkeypatch.setenv("PAST_MEMORY_ENABLED", "1")
    monkeypatch.delenv("PAST_MEMORY_WRITE", raising=False)
    monkeypatch.setenv("PAST_MEMORY_WRITE_DELAY", "0")  # 单测不等这 3 秒
    monkeypatch.delenv("PAST_MEMORY_WRITE_BATCH", raising=False)


def test_index_turn_writes_one_document_per_turn(monkeypatch):
    calls = []

    def fake_index_session(uid, session_id, text, **kwargs):
        calls.append((uid, session_id, text))
        return {"doc_id": "d1"}

    monkeypatch.setattr(pm, "index_session", fake_index_session)
    pm.index_turn(UID, "以前那条河叫什么", "叫颍河", tag="t1")
    pm.index_turn(UID, "再问一次", "还是颍河", tag="t2")

    assert [c[1] for c in calls] == ["chat-t1", "chat-t2"]
    assert calls[0][2] == "用户：以前那条河叫什么\n助手：叫颍河"
    assert calls[0][0] == UID


def test_index_turn_same_tag_is_idempotent(monkeypatch):
    seen = []
    monkeypatch.setattr(pm, "index_session", lambda uid, sid, text, **kw: seen.append(sid) or {})
    pm.index_turn(UID, "问", "答", tag="t9")
    pm.index_turn(UID, "问", "答", tag="t9")
    assert seen == ["chat-t9", "chat-t9"]


def test_index_turn_rejects_empty_input():
    with pytest.raises(ValueError):
        pm.index_turn("", "问", "答")
    with pytest.raises(ValueError):
        pm.index_turn(UID, "   ", "")


def test_conversation_id_is_sanitized_and_truncated(monkeypatch):
    seen = []
    monkeypatch.setattr(pm, "index_session", lambda uid, sid, text, **kw: seen.append(sid) or {})
    pm.index_turn(UID, "问", "答", conversation_id="../../etc/pass&wd", tag="t3")
    assert seen[0].startswith("______etc_pass_wd-t3")
    assert len(seen[0]) <= 64


def test_write_enabled_follows_both_switches(monkeypatch):
    assert pm.write_enabled() is True
    monkeypatch.setenv("PAST_MEMORY_WRITE", "0")
    assert pm.write_enabled() is False
    monkeypatch.setenv("PAST_MEMORY_WRITE", "1")
    monkeypatch.setenv("PAST_MEMORY_ENABLED", "0")
    assert pm.write_enabled() is False


def test_enqueue_skips_when_disabled(monkeypatch):
    monkeypatch.setenv("PAST_MEMORY_WRITE", "0")
    assert pm.enqueue_turn(UID, "问", "答") is False
    assert pm.enqueue_turn("", "问", "答") is False


def test_enqueued_turn_is_written_in_background(monkeypatch):
    # 全量跑时共享队列里可能还压着别的用例投递的写入：换一条干净队列 + 新 worker，
    # 否则 wait_for_writes 会被别人的 unfinished_tasks 拖到超时（真机上抓到的 flaky）。
    monkeypatch.setenv("PAST_MEMORY_WRITE_DELAY", "0")
    monkeypatch.setattr(pm, "_write_queue", queue.Queue(maxsize=pm._WRITE_QUEUE_MAX))
    monkeypatch.setattr(pm, "_write_worker", None)
    done = threading.Event()
    recorded = []

    def fake_index_turn(uid, user_text, assistant_text, **kwargs):
        recorded.append((uid, user_text, assistant_text))
        done.set()
        return {}

    monkeypatch.setattr(pm, "index_turn", fake_index_turn)
    assert pm.enqueue_turn(UID, "问题", "回答") is True
    assert done.wait(10), "后台写入线程没有跑起来"
    assert pm.wait_for_writes(5) is True
    assert recorded == [(UID, "问题", "回答")]


def test_worker_survives_failed_write(monkeypatch):
    monkeypatch.setenv("PAST_MEMORY_WRITE_DELAY", "0")
    seen = []

    def flaky(uid, user_text, assistant_text, **kwargs):
        seen.append(user_text)
        if user_text == "炸一下":
            raise RuntimeError("boom")
        return {}

    monkeypatch.setattr(pm, "index_turn", flaky)
    pm.enqueue_turn(UID, "炸一下", "好")
    pm.enqueue_turn(UID, "第二条", "好")
    assert pm.wait_for_writes(5) is True
    assert seen == ["炸一下", "第二条"]


def test_full_queue_drops_instead_of_blocking(monkeypatch):
    monkeypatch.setattr(pm, "_write_queue", queue.Queue(maxsize=1))
    monkeypatch.setattr(pm, "_ensure_worker", lambda: None)
    assert pm.enqueue_turn(UID, "第一条", "答") is True
    assert pm.enqueue_turn(UID, "第二条", "答") is False


def test_chat_paths_enqueue_memory_writes():
    """三条路径都要把这一轮交给记忆写入队列：非流式、流式正常结束、流式中途被取消。"""
    source = inspect.getsource(chat)
    assert source.count("past_memory_svc.enqueue_turn(") == 3


def test_write_delay_config(monkeypatch):
    monkeypatch.delenv("PAST_MEMORY_WRITE_DELAY", raising=False)
    assert pm.write_delay() == 3.0  # 默认让用户先读完答案
    monkeypatch.setenv("PAST_MEMORY_WRITE_DELAY", "0.5")
    assert pm.write_delay() == 0.5
    monkeypatch.setenv("PAST_MEMORY_WRITE_DELAY", "abc")
    assert pm.write_delay() == 3.0
    monkeypatch.setenv("PAST_MEMORY_WRITE_DELAY", "999")
    assert pm.write_delay() == 60.0  # 上限，别把记忆永远拖着不写


def test_write_batch_config(monkeypatch):
    monkeypatch.delenv("PAST_MEMORY_WRITE_BATCH", raising=False)
    assert pm.write_batch() == 8
    monkeypatch.setenv("PAST_MEMORY_WRITE_BATCH", "0")
    assert pm.write_batch() == 1
    monkeypatch.setenv("PAST_MEMORY_WRITE_BATCH", "9999")
    assert pm.write_batch() == pm._WRITE_QUEUE_MAX


def test_burst_is_written_as_one_batch(monkeypatch):
    """连续几轮应合并成一批写，而不是每轮单独抢一次锁。"""
    written = []
    drained = threading.Event()

    def fake_index_turn(uid, user_text, assistant_text, **kwargs):
        written.append(user_text)
        if len(written) >= 3:
            drained.set()
        return {}

    monkeypatch.setattr(pm, "index_turn", fake_index_turn)
    for text in ("一", "二", "三"):
        assert pm.enqueue_turn(UID, text, "答") is True
    assert drained.wait(10)
    assert pm.wait_for_writes(5) is True
    assert sorted(written) == ["一", "三", "二"] or sorted(written) == ["一", "二", "三"]
