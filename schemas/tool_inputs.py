"""全站 Agent 工具输入契约（Pydantic v2，严格模式）。

设计红线：
* ``extra="forbid"``   —— 模型多塞字段直接报错，杜绝参数走私；
* ``strict=True``      —— 不做隐式类型转换，"3" 不能当 3，避免 LLM 输出漂移；
* 每个字段带长度/范围/正则/枚举约束，生成的 JSON Schema 能直接喂给
  OpenAI / DeepSeek 的 function calling；
* 日期刻意用 str + pattern + 真实日历校验，而不是 ``datetime.date``：
  工具参数是 JSON 字符串，strict 模式下 date 类型不接受字符串，会让调用必挂。

本模块不依赖 ai-backend 的 ``schemas.py``，可独立移植。
"""
from __future__ import annotations

from datetime import date as _calendar_date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator


class StrictToolInput(BaseModel):
    """所有工具输入的公共基类：冻结、拒绝额外字段、严格类型。"""

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        frozen=True,
        str_strip_whitespace=True,
    )


Subject = Literal[
    "语文", "数学", "英语", "物理", "化学", "生物",
    "历史", "地理", "政治", "信息技术",
]
"""科目白名单。新增科目改这里，生成的 enum 会自动同步到 tools schema。"""

DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"
BOOK_ID_PATTERN = r"^[A-Za-z0-9_-]{1,32}$"
USER_ID_PATTERN = r"^[A-Za-z0-9_.-]{1,64}$"


class GetHomeworkInput(StrictToolInput):
    """查作业：按科目 + 日期检索作业列表。"""

    subject: Subject = Field(description="科目，必须是白名单枚举值")
    date: StrictStr = Field(
        pattern=DATE_PATTERN,
        description="作业日期，格式 YYYY-MM-DD，例如 2026-11-20",
    )

    @field_validator("date")
    @classmethod
    def _must_be_a_real_date(cls, value: str) -> str:
        try:
            _calendar_date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("date 必须是真实存在的 YYYY-MM-DD 日期") from exc
        return value


class SearchKnowledgeInput(StrictToolInput):
    """查知识库：按关键词做语义/向量检索。"""

    query: StrictStr = Field(
        min_length=1,
        max_length=200,
        description="检索关键词，1-200 字符，不能为纯空白",
    )

    @field_validator("query")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("query 不能为空白字符")
        return value.strip()


class ParseProtocolInput(StrictToolInput):
    """查官方答案：按教材编号 + 页码解析协议/答案页。"""

    book_id: StrictStr = Field(
        pattern=BOOK_ID_PATTERN,
        description="教材编号，仅允许字母、数字、下划线、连字符，1-32 位",
    )
    page: StrictInt = Field(
        ge=1,
        le=9999,
        description="页码，1-9999 的整数",
    )

    @field_validator("book_id", mode="before")
    @classmethod
    def _reject_path_and_control_chars(cls, value):
        """纵深防御：正则之外的显式拒绝。

        `BOOK_ID_PATTERN` 已挡住 `/` 与 `\\`，但 Pydantic 的 Rust regex 中
        `$` 允许末尾换行，且 ``str_strip_whitespace=True`` 会静默吃掉它。
        `mode="before"` 在 strip 之前拿到原始值，拒绝任何控制字符，
        避免输入被悄悄改写后流入下游拼路径逻辑。
        """
        if isinstance(value, str):
            if any(ord(c) < 32 or ord(c) == 127 for c in value):
                raise ValueError("book_id 不能包含控制字符或换行")
            if "/" in value or "\\" in value or ".." in value:
                raise ValueError("book_id 不能包含路径穿越字符")
        return value


class ChangePasswordInput(StrictToolInput):
    """高危工具输入（仅用于演示 admin 权限钩子）。

    生产环境禁止把明文密码塞进模型上下文：应改为服务端生成临时凭证或
    一次性重置链接。此处是 Mock，不要照抄到真实业务。
    """

    user_id: StrictStr = Field(
        pattern=USER_ID_PATTERN,
        description="目标用户 ID",
    )
    new_password: StrictStr = Field(
        min_length=8,
        max_length=128,
        description="新密码（Mock 演示用），至少 8 位",
    )
