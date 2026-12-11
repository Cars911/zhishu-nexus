"""自动生成的单元测试：config.py

仅做单元测试，不修改任何业务代码。
验证 Config 的配置项存在性、默认值类型，以及 ensure_dirs 能正确创建状态/历史目录。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from config import Config


def test_config_has_expected_attributes():
    # 关键配置项应存在
    for attr in (
        "DEEPSEEK_API_KEY", "DEEPSEEK_ENDPOINT", "DEEPSEEK_MODEL",
        "OLLAMA_URL", "ROLE_MODEL", "GATEWAY_HOST", "GATEWAY_PORT",
        "STATE_DIR", "HISTORY_DIR", "DATA_DIR", "OCR_PROVIDER_PRIORITY",
    ):
        assert hasattr(Config, attr), f"缺少配置项: {attr}"


def test_config_default_types():
    assert isinstance(Config.GATEWAY_PORT, int)
    assert isinstance(Config.OCR_PROVIDER_PRIORITY, list)
    assert len(Config.OCR_PROVIDER_PRIORITY) > 0


def test_ensure_dirs_creates_state_and_history(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setattr(Config, "DATA_DIR", data_dir)
    monkeypatch.setattr(Config, "STATE_DIR", data_dir / "states")
    monkeypatch.setattr(Config, "HISTORY_DIR", data_dir / "histories")

    Config.ensure_dirs()

    assert (data_dir / "states").is_dir()
    assert (data_dir / "histories").is_dir()


def test_ensure_dirs_idempotent(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setattr(Config, "DATA_DIR", data_dir)
    monkeypatch.setattr(Config, "STATE_DIR", data_dir / "states")
    monkeypatch.setattr(Config, "HISTORY_DIR", data_dir / "histories")

    Config.ensure_dirs()
    # 第二次调用不应报错
    Config.ensure_dirs()
    assert (data_dir / "states").is_dir()
