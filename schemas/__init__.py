"""工具输入契约包（与 ai-backend/schemas.py 完全独立）。"""

from schemas.tool_inputs import (
    BOOK_ID_PATTERN,
    DATE_PATTERN,
    USER_ID_PATTERN,
    ChangePasswordInput,
    GetHomeworkInput,
    ParseProtocolInput,
    SearchKnowledgeInput,
    StrictToolInput,
    Subject,
)

__all__ = [
    "StrictToolInput",
    "Subject",
    "DATE_PATTERN",
    "BOOK_ID_PATTERN",
    "USER_ID_PATTERN",
    "GetHomeworkInput",
    "SearchKnowledgeInput",
    "ParseProtocolInput",
    "ChangePasswordInput",
]
