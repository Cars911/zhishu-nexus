"""settings.py 单元测试（仅新增测试，不改动业务代码）。

覆盖 `_require_hex_key` 的四种路径（缺失 / 非法 hex / 长度非 32 字节 / 正确）
以及模块级从环境变量派生的常量（密钥、第三方 API、路径、重试次数等）。

注意：模块在导入时即要求 ARCHIVE_MASTER_KEY / STORAGE_MASTER_KEY 存在，
且可能被其他模块提前导入并缓存。因此本测试用 autouse fixture 在每用例前注入
测试用环境变量并重载 settings，用例结束后还原真实环境，避免污染全局状态。
"""
import importlib
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

import settings

_TEST_MASTER = "00" * 32   # 64 位 hex = 32 字节
_TEST_STORAGE = "11" * 32

_ENV_KEYS = [
    "ARCHIVE_MASTER_KEY",
    "STORAGE_MASTER_KEY",
    "AMAP_KEY",
    "SEARCH_API_URL",
    "SEARCH_API_KEY",
    "POLLINATIONS_TIMEOUT",
    "DASHSCOPE_API_KEY",
    "DASHSCOPE_IMAGE_URL",
    "AGNES_API_KEY",
    "AGNES_BASE_URL",
    "AGNES_IMAGE_MODEL",
    "HF_TOKEN",
    "HF_IMAGE_MODEL",
]

_TEST_ENV = {
    "ARCHIVE_MASTER_KEY": _TEST_MASTER,
    "STORAGE_MASTER_KEY": _TEST_STORAGE,
    "AMAP_KEY": "amap_test_key",
    "SEARCH_API_URL": "https://example.com/search",
    "SEARCH_API_KEY": "search_key",
    "POLLINATIONS_TIMEOUT": "45",
    "DASHSCOPE_API_KEY": "dash_key",
    "DASHSCOPE_IMAGE_URL": "https://dash.example/v1/images",
    "AGNES_API_KEY": "agnes_key",
    "AGNES_BASE_URL": "https://agnes.example",
    "AGNES_IMAGE_MODEL": "agnes-model-x",
    "HF_TOKEN": "hf_token",
    "HF_IMAGE_MODEL": "hf/model",
}


@pytest.fixture(autouse=True)
def _reload_with_test_env():
    saved = {k: os.environ.get(k) for k in _ENV_KEYS}
    os.environ.update(_TEST_ENV)
    importlib.reload(settings)
    yield
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    importlib.reload(settings)


# ---------------------------------------------------------------------------
# _require_hex_key
# ---------------------------------------------------------------------------
def test_require_hex_key_valid():
    key = settings._require_hex_key("ARCHIVE_MASTER_KEY")
    assert isinstance(key, bytes)
    assert key == bytes.fromhex(_TEST_MASTER)
    assert len(key) == 32


def test_require_hex_key_missing():
    with pytest.raises(RuntimeError, match="缺少环境变量"):
        settings._require_hex_key("SETTINGS_TEST_MISSING_KEY")


def test_require_hex_key_invalid_hex():
    os.environ["SETTINGS_TEST_BAD_HEX"] = "not a hex string !!!"
    try:
        with pytest.raises(RuntimeError, match="必须是 hex 字符串"):
            settings._require_hex_key("SETTINGS_TEST_BAD_HEX")
    finally:
        del os.environ["SETTINGS_TEST_BAD_HEX"]


def test_require_hex_key_wrong_length():
    os.environ["SETTINGS_TEST_SHORT"] = "abcd"  # 2 字节，非 32
    try:
        with pytest.raises(RuntimeError, match="长度必须为 32 字节"):
            settings._require_hex_key("SETTINGS_TEST_SHORT")
    finally:
        del os.environ["SETTINGS_TEST_SHORT"]


def test_master_and_storage_keys():
    assert settings.MASTER_KEY == bytes.fromhex(_TEST_MASTER)
    assert settings.STORAGE_KEY == bytes.fromhex(_TEST_STORAGE)


def test_third_party_api_constants():
    assert settings.AMAP_KEY == "amap_test_key"
    assert settings.SEARCH_API_URL == "https://example.com/search"
    assert settings.SEARCH_API_KEY == "search_key"
    assert settings.DASHSCOPE_API_KEY == "dash_key"
    assert settings.DASHSCOPE_IMAGE_URL == "https://dash.example/v1/images"
    assert settings.AGNES_API_KEY == "agnes_key"
    assert settings.AGNES_BASE_URL == "https://agnes.example"
    assert settings.AGNES_IMAGE_MODEL == "agnes-model-x"
    assert settings.HF_TOKEN == "hf_token"
    assert settings.HF_IMAGE_MODEL == "hf/model"


def test_pollinations_timeout_is_int():
    # POLLINATIONS_TIMEOUT 在 fixture 中设为 "45"，应被转换为 int
    assert settings.POLLINATIONS_TIMEOUT == 45
    assert isinstance(settings.POLLINATIONS_TIMEOUT, int)


def test_fixed_constants_and_paths():
    assert settings.POLLINATIONS_BASE == "https://image.pollinations.ai/prompt"
    assert settings.MAX_RETRY == 5
    assert isinstance(settings.PAIR_DIR, Path)
    assert settings.PAIR_DIR.exists()
    assert isinstance(settings.ARCHIVE_TMP, Path)
    assert settings.ARCHIVE_TMP.exists()
    # BASE_DIR 应为 settings.py 所在目录
    assert settings.BASE_DIR == Path(__file__).resolve().parent.parent


def test_pollinations_timeout_default(monkeypatch):
    monkeypatch.delenv("POLLINATIONS_TIMEOUT", raising=False)
    importlib.reload(settings)
    assert settings.POLLINATIONS_TIMEOUT == 30


def test_search_api_url_default(monkeypatch):
    monkeypatch.delenv("SEARCH_API_URL", raising=False)
    importlib.reload(settings)
    assert settings.SEARCH_API_URL == "https://api.tavily.com/search"
