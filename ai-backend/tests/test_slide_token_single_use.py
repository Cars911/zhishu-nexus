"""slide_token 一次性语义：解一次滑块只能提交一次，防 300 秒内无限重放。"""
import base64
import hashlib
import hmac
import json
import sys
import time
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import slide_captcha as sc


def _make_token(payload: dict) -> str:
    pb = (
        base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        .decode("ascii")
        .rstrip("=")
    )
    sig = hmac.new(sc.SLIDE_SECRET.encode("utf-8"), pb.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{pb}.{sig}"


def _fresh_token() -> str:
    return _make_token(
        {"cid": "abc", "ip": "", "exp": int(time.time()) + 300, "r": uuid4().hex[:16]}
    )


def test_token_is_single_use():
    token = _fresh_token()
    assert sc.verify_slide_token(token) is True
    assert sc.verify_slide_token(token) is False
    assert sc.verify_slide_token(token) is False


def test_different_tokens_do_not_interfere():
    first, second = _fresh_token(), _fresh_token()
    assert sc.verify_slide_token(first) is True
    assert sc.verify_slide_token(second) is True


def test_used_token_registry_is_bounded(monkeypatch):
    monkeypatch.setattr(sc, "_USED_TOKENS_MAX", 3)
    sc._used_tokens.clear()
    for _ in range(5):
        assert sc.verify_slide_token(_fresh_token()) is True
    assert len(sc._used_tokens) <= 3


def test_tampered_token_does_not_consume_registry():
    token = _fresh_token()
    assert sc.verify_slide_token(token[:-4] + "dead") is False
    assert sc.verify_slide_token(token) is True
