"""应用日志默认可见（此前项目没有任何 logging 配置）。

踩过的坑：服务跑得好好的，日志里却啥也看不到——因为只有 WARNING 以上会
经 logging 的 lastResort 落到 stderr，``logger.info`` 全被丢弃。这个测试锁住
「装一个 stderr handler + 默认 INFO」这两件事，顺便防止重复安装。
"""
from __future__ import annotations

import logging
import sys

import pytest

import logging_setup


@pytest.fixture()
def clean_root():
    """临时摘掉 root 上的 handler 与标记，测完恢复。"""
    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    saved_level = root.level
    had_marker = hasattr(root, logging_setup._MARKER)
    for handler in list(root.handlers):
        root.removeHandler(handler)
    if had_marker:
        delattr(root, logging_setup._MARKER)
    root.setLevel(logging.NOTSET)
    try:
        yield root
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in saved_handlers:
            root.addHandler(handler)
        root.setLevel(saved_level)
        if had_marker:
            setattr(root, logging_setup._MARKER, True)


def test_info_level_logs_are_visible(clean_root, capsys):
    logging_setup.configure_logging()
    logger = logging.getLogger("services.past_memory")
    logger.info("历史记忆向量库预热完成")
    captured = capsys.readouterr()
    assert "预热完成" in captured.err
    assert "services.past_memory" in captured.err


def test_handler_is_installed_exactly_once(clean_root):
    logging_setup.configure_logging()
    first = len(clean_root.handlers)
    logging_setup.configure_logging()
    logging_setup.configure_logging()
    assert len(clean_root.handlers) == first
    assert first >= 1


def test_handler_writes_to_stderr(clean_root):
    logging_setup.configure_logging()
    streams = [h.stream for h in clean_root.handlers if isinstance(h, logging.StreamHandler)]
    assert sys.stderr in streams


@pytest.mark.parametrize(
    "name,expected",
    [("DEBUG", logging.DEBUG), ("INFO", logging.INFO), ("warning", logging.WARNING), ("ERROR", logging.ERROR)],
)
def test_log_level_env_is_respected(clean_root, monkeypatch, name, expected):
    monkeypatch.setenv("LOG_LEVEL", name)
    logging_setup.configure_logging()
    assert clean_root.level == expected


def test_unknown_level_falls_back_to_info(clean_root, monkeypatch):
    monkeypatch.setenv("LOG_LEVEL", "很啰嗦")
    logging_setup.configure_logging()
    assert clean_root.level == logging.INFO


def test_existing_level_is_not_clobbered(clean_root):
    # 有人显式把 root 设成 DEBUG 时，不应该被我们改回 INFO
    clean_root.setLevel(logging.DEBUG)
    logging_setup.configure_logging()
    assert clean_root.level == logging.DEBUG
