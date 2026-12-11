"""用户表的 SQLAlchemy ORM 模型（数据库层，独立模块）。

设计约束：
* 唯一约束落在数据库层，不再靠 ``dict`` 的键去「碰巧」保证唯一；
* ``uid`` 允许为 NULL：SQLite 的 UNIQUE 允许多个 NULL，历史/测试数据里
  尚未补发 NX_UID 的用户可以共存，回填后再写入真实 uid；
* ``extra_json`` 无损保存 JSON 中的非核心字段（如 ``privileges`` / ``salt``），
  避免迁移丢数据；
* ``password_hash`` 是列名，但对外的 dict 仍用历史键 ``password``，
  保证 auth.py / routers 的返回签名不变。

本文件不改动既有 ``database.py``（原生 sqlite3 数据层），两者使用不同的
SQLite 文件，互不干扰。
"""
from __future__ import annotations

import json
from typing import Any, Mapping, Optional

from sqlalchemy import Float, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """用户库 declarative base。"""


# 这些键有专用列，其余字段原样存进 extra_json。
_RESERVED_KEYS = frozenset(
    {"uid", "username", "password", "password_hash", "email", "role", "created_at",
     "nickname", "avatar_url"}
)


class UserPin(Base):
    """二级密码（6 位 PIN）。

    单独一张表的原因：
    1. PIN 只是「已经完整登录过的这台设备」上的快速解锁，和账号本体是两个东西；
    2. 不往 users 表塞哈希，避免这些敏感字段被 to_record() / 资料接口顺手带出去；
    3. create_all 会自动建这张表，老库不需要手写迁移。
    """

    __tablename__ = "user_pins"

    username: Mapped[str] = mapped_column(String(64), primary_key=True)
    # PBKDF2-HMAC-SHA256，格式 "pbkdf2_sha256$<迭代次数>$<hex>"，salt 单独存
    pin_hash: Mapped[str] = mapped_column(Text, nullable=False, default="")
    pin_salt: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 绑定设备：只有同一台设备（localStorage 里的随机 id）才能用 PIN 解锁
    device_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    fail_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_until: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    updated_at: Mapped[str] = mapped_column(String(64), nullable=False, default="")


class WebAuthnCredential(Base):
    """平台认证器（Windows Hello / Touch ID / 安卓指纹）注册下来的公钥。

    只存公钥与签名计数器；私钥永远留在用户设备的 TPM / Secure Enclave 里。
    `rp_id` 必须一起存：同一账号可能在 zhishu.owo.lat 与 127.0.0.1 各注册一把，
    凭据只对注册时的 rpId 有效。
    """

    __tablename__ = "webauthn_credentials"

    credential_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    x_hex: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    y_hex: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    sign_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rp_id: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    label: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    last_used_at: Mapped[str] = mapped_column(String(64), nullable=False, default="")


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("username", name="uq_users_username"),
        UniqueConstraint("uid", name="uq_users_uid"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # NX_ + 16 位 Base62 = 19 字符；20 留一个余量。
    uid: Mapped[Optional[str]] = mapped_column(
        String(20), unique=True, nullable=True, index=True
    )
    username: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, index=True
    )
    password_hash: Mapped[str] = mapped_column(Text, nullable=False, default="")
    email: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="user")
    created_at: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 个人资料：老用户没有这两个字段时一律回落 username / 空头像（向后兼容）
    nickname: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 头像存成 data: URI（Base64），云托管重启不会丢文件；空串表示没有头像
    avatar_url: Mapped[str] = mapped_column(Text, nullable=False, default="")
    extra_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")

    @classmethod
    def from_record(cls, username: str, record: Mapping[str, Any]) -> "User":
        """把 users.json 的一条记录转成 ORM 对象。"""
        data = dict(record) if isinstance(record, Mapping) else {}
        return cls(
            uid=(str(data["uid"]) if data.get("uid") else None),
            username=str(username),
            password_hash=str(data.get("password") or data.get("password_hash") or ""),
            email=str(data.get("email") or ""),
            role=str(data.get("role") or "user"),
            created_at=str(data.get("created_at") or ""),
            nickname=str(data.get("nickname") or ""),
            avatar_url=str(data.get("avatar_url") or ""),
            extra_json=json.dumps(
                {k: v for k, v in data.items() if k not in _RESERVED_KEYS},
                ensure_ascii=False,
                sort_keys=True,
            ),
        )

    def apply_record(self, record: Mapping[str, Any]) -> None:
        """原地更新一条记录（保留主键 id，供幂等 upsert 使用）。"""
        fresh = type(self).from_record(self.username, record)
        self.uid = fresh.uid
        self.password_hash = fresh.password_hash
        self.email = fresh.email
        self.role = fresh.role
        self.created_at = fresh.created_at
        self.nickname = fresh.nickname
        self.avatar_url = fresh.avatar_url
        self.extra_json = fresh.extra_json

    def to_record(self) -> dict:
        """还原成 auth.py 历史返回结构（键名 ``password`` 保持兼容）。"""
        result: dict = {
            "uid": self.uid or "",
            "password": self.password_hash,
            "email": self.email,
            "created_at": self.created_at,
            "role": self.role,
        }
        # 老用户没有资料字段：空值时干脆不出现这两个键，保持与历史记录结构完全一致，
        # 避免「读一次就多出两个空字段」这种隐形迁移（调用方一律用 .get 取值）。
        if self.nickname:
            result["nickname"] = self.nickname
        if self.avatar_url:
            result["avatar_url"] = self.avatar_url
        try:
            extra = json.loads(self.extra_json or "{}")
        except (TypeError, ValueError):
            extra = {}
        if isinstance(extra, dict):
            result.update(extra)
        return result

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"<User id={self.id} username={self.username!r} uid={self.uid!r}>"
