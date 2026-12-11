"""指纹/面容通过后的短时二次验证票据。

设计目标：
* WebAuthn 只负责回答「这台设备上是谁」；票据本身不是登录凭证，不能换 JWT；
* 票据 5 分钟有效、用后即焚，并且只绑定 username；
* 真正建立会话必须由 SSO 生物识别授权接口继续校验 PIN 或账号密码。
"""

from __future__ import annotations

from services.security_advanced import OneTimeTokenStore

_TICKETS = OneTimeTokenStore(ttl_seconds=300)


def issue(username: str) -> str:
    return _TICKETS.issue(str(username))


def consume(ticket: str) -> str | None:
    return _TICKETS.consume(ticket)
