"""NX_ 业务 ID 生成（对外唯一标识，替代自增 ID / 手机号 / OpenID 直出）。

格式：``NX_`` + 16 位 Base62（A-Z a-z 0-9）。
空间 62^16 ≈ 4.77e28，熵约 95 bit；`String(20)` 可完整容纳 19 个字符。

安全约定：
* 必须使用 ``secrets``（操作系统 CSPRNG）。``random`` 是梅森旋转算法，
  观测到足够输出后可被逆向预测，绝不可用于凭证类 ID；
* 生成后必须做存在性校验，碰撞则重试；连续失败抛错，而不是返回可疑值；
* 本模块不直接依赖存储层：默认校验器惰性导入 ``auth.uid_exists``，
  单元测试或迁移脚本可注入自己的 checker。
"""
from __future__ import annotations

import secrets
import string
from typing import Callable

NX_PREFIX = "NX_"
NX_BODY_LENGTH = 16
NX_TOTAL_LENGTH = len(NX_PREFIX) + NX_BODY_LENGTH  # 19
MAX_GENERATE_ATTEMPTS = 8

# Base62：大小写字母 + 数字
_ALPHABET = string.ascii_letters + string.digits


def _default_exists(uid: str) -> bool:
    """默认存在性校验：查用户表。

    惰性导入，避免 ``core.nexus_uid`` → ``auth`` → ``core.nexus_uid`` 的循环依赖。
    """
    from auth import uid_exists

    return uid_exists(uid)


def generate_nexus_uid(exists: Callable[[str], bool] | None = None) -> str:
    """生成全局唯一的 ``NX_`` 业务 ID。

    :param exists: 存在性校验器，返回 True 表示该 uid 已被占用；
                   省略时使用 ``auth.uid_exists``（真实存储校验）。
    :raises RuntimeError: 连续 ``MAX_GENERATE_ATTEMPTS`` 次碰撞。
        16 位 Base62 下这是概率约 (n/62^16)^8 的极端情况，抛错便于尽早暴露
        随机源异常或校验器实现错误。
    """
    checker = exists or _default_exists
    for _ in range(MAX_GENERATE_ATTEMPTS):
        uid = NX_PREFIX + "".join(
            secrets.choice(_ALPHABET) for _ in range(NX_BODY_LENGTH)
        )
        if not checker(uid):
            return uid
    raise RuntimeError("生成 NX_UID 连续碰撞，请检查存在性校验器或随机源")
