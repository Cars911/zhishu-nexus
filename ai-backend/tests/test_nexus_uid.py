"""core/nexus_uid.py 的生成规则与防碰撞测试。"""
import inspect
import re

import pytest

import auth
from core import nexus_uid

UID_RE = re.compile(r"^NX_[A-Za-z0-9]{16}$")


def test_format_and_total_length():
    uid = nexus_uid.generate_nexus_uid(exists=lambda candidate: False)
    assert UID_RE.match(uid)
    assert len(uid) == nexus_uid.NX_TOTAL_LENGTH == 19
    # 前缀之外全是 Base62，不含 - / _ 等易混淆或需转义的符号
    assert set(uid[3:]) <= set(nexus_uid._ALPHABET)
    assert len(set(nexus_uid._ALPHABET)) == 62


def test_uses_secrets_not_random_module(monkeypatch):
    calls = []
    monkeypatch.setattr(
        nexus_uid.secrets, "choice",
        lambda alphabet: calls.append(alphabet) or "A",
    )
    uid = nexus_uid.generate_nexus_uid(exists=lambda candidate: False)

    assert uid == "NX_" + "A" * nexus_uid.NX_BODY_LENGTH
    assert len(calls) == nexus_uid.NX_BODY_LENGTH, "每个字符都必须经过 secrets.choice"

    source = inspect.getsource(nexus_uid)
    assert "import random" not in source
    assert "random." not in source, "禁止使用可预测的 random 模块"


def test_retries_until_free(monkeypatch):
    # 前两个候选被占用，第三个可用；每个 uid 消耗 16 次 choice
    sequence = iter("A" * 16 + "B" * 16 + "C" * 16)
    monkeypatch.setattr(nexus_uid.secrets, "choice", lambda alphabet: next(sequence))
    occupied = {"NX_" + "A" * 16, "NX_" + "B" * 16}

    uid = nexus_uid.generate_nexus_uid(exists=occupied.__contains__)

    assert uid == "NX_" + "C" * 16


def test_raises_after_max_attempts(monkeypatch):
    monkeypatch.setattr(nexus_uid.secrets, "choice", lambda alphabet: "Z")
    with pytest.raises(RuntimeError, match="连续碰撞"):
        nexus_uid.generate_nexus_uid(exists=lambda candidate: True)


def test_default_checker_queries_auth(monkeypatch):
    seen = []

    def fake_exists(uid):
        seen.append(uid)
        return False

    monkeypatch.setattr(auth, "uid_exists", fake_exists)
    uid = nexus_uid.generate_nexus_uid()
    assert seen == [uid]


def test_generated_ids_are_unique_in_bulk():
    uids = {nexus_uid.generate_nexus_uid(exists=lambda candidate: False) for _ in range(300)}
    assert len(uids) == 300
