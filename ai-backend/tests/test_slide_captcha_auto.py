"""slide_captcha.py 单元测试（仅新增测试，不改动业务代码）。

覆盖滑动拼图人机验证：挑战生成（坐标边界、入库）、落点校验
（成功/误差内/超出容差/已用/不存在/过期/非整数 x），以及令牌校验
（有效/篡改签名/格式错误/过期/IP 绑定不匹配/空密钥）。
"""
import base64
import hashlib
import hmac
import json
import sys
import time
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

import slide_captcha as sc


def _make_token(payload: dict) -> str:
    pb = (
        base64.urlsafe_b64encode(
            json.dumps(payload, separators=(",", ":")).encode("utf-8")
        )
        .decode("ascii")
        .rstrip("=")
    )
    sig = hmac.new(
        sc.SLIDE_SECRET.encode("utf-8"), pb.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return f"{pb}.{sig}"


# ---------------------------------------------------------------------------
# 挑战生成
# ---------------------------------------------------------------------------
def test_create_challenge_shape_and_bounds():
    ch = sc.create_challenge()
    assert set(ch) == {
        "challenge_id",
        "target_x",
        "target_y",
        "width",
        "height",
        "piece",
    }
    assert len(ch["challenge_id"]) == 32  # uuid4().hex
    assert ch["width"] == sc.SLIDE_WIDTH
    assert ch["height"] == sc.SLIDE_HEIGHT
    assert ch["piece"] == sc.SLIDE_PIECE
    margin = sc.SLIDE_PIECE
    assert margin <= ch["target_x"] <= sc.SLIDE_WIDTH - sc.SLIDE_PIECE
    assert margin <= ch["target_y"] <= sc.SLIDE_HEIGHT - sc.SLIDE_PIECE
    # 挑战已写入内存存储
    assert ch["challenge_id"] in sc._challenges


def test_create_challenge_cleans_expired():
    expired_cid = "expired0000000000000000000000"
    sc._challenges[expired_cid] = {
        "target_x": 100,
        "target_y": 50,
        "exp": time.time() - 10,
        "used": False,
    }
    sc.create_challenge()
    assert expired_cid not in sc._challenges


# ---------------------------------------------------------------------------
# 落点校验
# ---------------------------------------------------------------------------
def test_verify_attempt_success_issues_valid_token():
    ch = sc.create_challenge()
    cid = ch["challenge_id"]
    target_x = sc._challenges[cid]["target_x"]
    token = sc.verify_attempt(cid, target_x, client_ip="1.2.3.4")
    assert token is not None
    assert sc.verify_slide_token(token, client_ip="1.2.3.4") is True
    # 校验后置为已用
    assert sc._challenges[cid]["used"] is True


def test_verify_attempt_within_tolerance():
    ch = sc.create_challenge()
    cid = ch["challenge_id"]
    target_x = sc._challenges[cid]["target_x"]
    # 误差恰好等于容差应通过
    token = sc.verify_attempt(cid, target_x + sc.SLIDE_TOLERANCE, client_ip="")
    assert token is not None


def test_verify_attempt_beyond_tolerance_fails():
    ch = sc.create_challenge()
    cid = ch["challenge_id"]
    target_x = sc._challenges[cid]["target_x"]
    assert sc.verify_attempt(cid, target_x + sc.SLIDE_TOLERANCE + 1) is None


def test_verify_attempt_used_twice_fails():
    ch = sc.create_challenge()
    cid = ch["challenge_id"]
    target_x = sc._challenges[cid]["target_x"]
    assert sc.verify_attempt(cid, target_x) is not None
    assert sc.verify_attempt(cid, target_x) is None  # 已消费


def test_verify_attempt_not_found():
    assert sc.verify_attempt("doesnotexist1234567890", 100) is None


def test_verify_attempt_non_int_x():
    ch = sc.create_challenge()
    cid = ch["challenge_id"]
    assert sc.verify_attempt(cid, "not-a-number") is None
    assert sc.verify_attempt(cid, None) is None


def test_verify_attempt_expired():
    cid = "expiredcid1234567890abcdef"
    sc._challenges[cid] = {
        "target_x": 100,
        "target_y": 50,
        "exp": time.time() - 5,
        "used": False,
    }
    assert sc.verify_attempt(cid, 100) is None
    # 过期挑战应被清理
    assert cid not in sc._challenges


# ---------------------------------------------------------------------------
# 令牌校验
# ---------------------------------------------------------------------------
def test_verify_slide_token_valid():
    token = _make_token(
        {"cid": "abc", "ip": "", "exp": int(time.time()) + 300, "r": "a" * 16}
    )
    assert sc.verify_slide_token(token) is True


def test_verify_slide_token_tampered_signature():
    token = _make_token(
        {"cid": "abc", "ip": "", "exp": int(time.time()) + 300, "r": "a" * 16}
    )
    payload_b64, _ = token.split(".", 1)
    bad = f"{payload_b64}.deadbeef"
    assert sc.verify_slide_token(bad) is False


def test_verify_slide_token_malformed():
    assert sc.verify_slide_token("") is False
    assert sc.verify_slide_token("no-dot-here") is False


def test_verify_slide_token_expired():
    token = _make_token(
        {"cid": "abc", "ip": "", "exp": int(time.time()) - 100, "r": "a" * 16}
    )
    assert sc.verify_slide_token(token) is False


def test_verify_slide_token_ip_mismatch():
    ip_a = hashlib.sha256("1.1.1.1".encode("utf-8")).hexdigest()[:16]
    token = _make_token(
        {"cid": "abc", "ip": ip_a, "exp": int(time.time()) + 300, "r": uuid4().hex[:16]}
    )
    assert sc.verify_slide_token(token, client_ip="2.2.2.2") is False
    assert sc.verify_slide_token(token, client_ip="1.1.1.1") is True


def test_verify_slide_token_empty_secret(monkeypatch):
    monkeypatch.setattr(sc, "SLIDE_SECRET", "")
    assert sc.verify_slide_token("anything.at.all") is False
