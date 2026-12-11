"""Tool Registry 单元测试（独立运行，不依赖 ai-backend 任何模块）。

运行：在项目根目录执行  pytest tests/test_tool_registry.py -q
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from pydantic import ValidationError

from schemas.tool_inputs import (
    ChangePasswordInput,
    GetHomeworkInput,
    ParseProtocolInput,
    SearchKnowledgeInput,
)
from tools.registry import (
    ToolRegistry,
    UserContext,
    build_default_registry,
)

ADMIN = UserContext(username="root", role="admin")
USER = UserContext(username="alice", role="user")
GUEST = UserContext(username="anon", role="guest")


@pytest.fixture()
def registry():
    return build_default_registry()


# ---------------------------------------------------------------------------
#  注册与元数据
# ---------------------------------------------------------------------------

def test_registers_three_core_tools_plus_admin_tool(registry):
    names = registry.list_tools()
    assert {"get_homework", "search_knowledge", "parse_protocol"} <= set(names)
    assert "change_password" in names
    assert len(names) == 4
    assert registry.get("get_homework").required_role is None
    assert registry.get("change_password").required_role == "admin"


def test_duplicate_registration_is_rejected(registry):
    with pytest.raises(ValueError):
        registry.register(
            name="get_homework",
            description="重复",
            input_model=GetHomeworkInput,
            handler=lambda payload: {},
        )


def test_unknown_tool_lookup_raises(registry):
    with pytest.raises(KeyError):
        registry.get("not_exist")


# ---------------------------------------------------------------------------
#  OpenAI / DeepSeek tools schema
# ---------------------------------------------------------------------------

def test_openai_tools_schema_structure(registry):
    tools = registry.get_openai_tools_schema()
    assert isinstance(tools, list) and len(tools) == 4
    for item in tools:
        assert item["type"] == "function"
        fn = item["function"]
        assert isinstance(fn["name"], str) and fn["name"]
        assert isinstance(fn["description"], str) and fn["description"]
        params = fn["parameters"]
        assert params["type"] == "object"
        assert params["additionalProperties"] is False
        assert isinstance(params.get("properties"), dict) and params["properties"]
        assert isinstance(params.get("required"), list)

    homework = next(t["function"] for t in tools if t["function"]["name"] == "get_homework")
    assert homework["parameters"]["required"] == ["subject", "date"]
    assert json.loads(json.dumps(tools, ensure_ascii=False)) == tools  # 必须可 JSON 序列化


def test_openai_schema_field_constraints(registry):
    by_name = {t["function"]["name"]: t["function"]["parameters"] for t in registry.get_openai_tools_schema()}
    hw = by_name["get_homework"]["properties"]
    assert "数学" in hw["subject"]["enum"]
    assert hw["date"]["type"] == "string" and "pattern" in hw["date"]

    proto = by_name["parse_protocol"]["properties"]
    assert proto["page"]["type"] == "integer"
    assert proto["page"]["minimum"] == 1 and proto["page"]["maximum"] == 9999
    assert "pattern" in proto["book_id"]

    kb = by_name["search_knowledge"]["properties"]["query"]
    assert kb["type"] == "string" and kb["minLength"] >= 1


def test_openai_schema_strict_mode(registry):
    tools = registry.get_openai_tools_schema(strict=True)
    for item in tools:
        fn = item["function"]
        assert fn["strict"] is True
        params = fn["parameters"]
        assert params["additionalProperties"] is False
        assert set(params["required"]) == set(params["properties"])


def test_openai_schema_can_filter_by_names(registry):
    tools = registry.get_openai_tools_schema(names=["search_knowledge"])
    assert len(tools) == 1
    assert tools[0]["function"]["name"] == "search_knowledge"


# ---------------------------------------------------------------------------
#  Pydantic 严格校验
# ---------------------------------------------------------------------------

def test_models_reject_extra_fields_and_bad_values():
    with pytest.raises(ValidationError):  # extra=forbid
        GetHomeworkInput(subject="数学", date="2026-11-20", unexpected=1)
    with pytest.raises(ValidationError):  # 非法日历日期
        GetHomeworkInput(subject="数学", date="2026-13-45")
    with pytest.raises(ValidationError):  # 不在枚举内
        GetHomeworkInput(subject="美术", date="2026-11-20")
    with pytest.raises(ValidationError):  # 严格类型：字符串不能当 int
        ParseProtocolInput(book_id="bk-1", page="2")
    with pytest.raises(ValidationError):  # 越界
        ParseProtocolInput(book_id="bk-1", page=0)
    with pytest.raises(ValidationError):  # 路径穿越字符
        ParseProtocolInput(book_id="../etc/passwd", page=1)
    with pytest.raises(ValidationError):  # 空白关键词
        SearchKnowledgeInput(query="   ")
    with pytest.raises(ValidationError):  # 密码过短
        ChangePasswordInput(user_id="alice", new_password="123")


def test_models_accept_valid_values():
    assert GetHomeworkInput(subject="数学", date="2026-11-20").date == "2026-11-20"
    assert ParseProtocolInput(book_id="BOOK_001", page=12).page == 12
    assert SearchKnowledgeInput(query="向量检索").query == "向量检索"


# ---------------------------------------------------------------------------
#  执行 + 权限钩子
# ---------------------------------------------------------------------------

def test_invoke_core_tools_with_mock_handlers(registry):
    r1 = registry.invoke("get_homework", json.dumps({"subject": "数学", "date": "2026-11-20"}), USER)
    assert r1["ok"] is True and r1["tool"] == "get_homework"
    assert r1["data"]["subject"] == "数学"

    r2 = registry.invoke("search_knowledge", {"query": "RAG"}, USER)
    assert r2["ok"] is True and r2["data"]["query"] == "RAG"

    r3 = registry.invoke("parse_protocol", {"book_id": "BOOK_001", "page": 8}, USER)
    assert r3["ok"] is True and r3["data"]["page"] == 8


def test_admin_only_tool_denied_for_non_admin(registry):
    args = {"user_id": "alice", "new_password": "Str0ngPass!"}
    for user in (USER, GUEST):
        result = registry.invoke("change_password", args, user)
        assert result["ok"] is False
        assert result["code"] == "permission_denied"


def test_admin_only_tool_allowed_for_admin(registry):
    result = registry.invoke(
        "change_password",
        {"user_id": "alice", "new_password": "Str0ngPass!"},
        ADMIN,
    )
    assert result["ok"] is True
    assert result["data"]["user_id"] == "alice"


def test_permission_denied_never_executes_handler():
    called = []

    def spy(payload):
        called.append(payload)
        return {"ok": True}

    registry = ToolRegistry()
    registry.register(
        name="danger",
        description="高危操作",
        input_model=ChangePasswordInput,
        handler=spy,
        required_role="admin",
    )
    result = registry.invoke("danger", {"user_id": "alice", "new_password": "Str0ngPass!"}, USER)
    assert result["code"] == "permission_denied"
    assert called == []


def test_custom_permission_hook_overrides_default():
    registry = build_default_registry(permission_hook=lambda spec, user: user.username == "whitelisted")
    denied = registry.invoke("search_knowledge", {"query": "RAG"}, USER)
    allowed = registry.invoke("search_knowledge", {"query": "RAG"},
                              UserContext(username="whitelisted", role="user"))
    assert denied["code"] == "permission_denied"
    assert allowed["ok"] is True


def test_inactive_user_is_denied(registry):
    inactive = UserContext(username="bob", role="admin", is_active=False)
    result = registry.invoke("get_homework", {"subject": "数学", "date": "2026-11-20"}, inactive)
    assert result["code"] == "permission_denied"


def test_unknown_tool_and_invalid_arguments_return_structured_errors(registry):
    unknown = registry.invoke("nope", {}, USER)
    assert unknown["ok"] is False and unknown["code"] == "unknown_tool"

    bad = registry.invoke("get_homework", {"subject": "美术", "date": "2026-11-20"}, USER)
    assert bad["ok"] is False and bad["code"] == "invalid_arguments"
    assert "美术" not in bad["error"]  # 错误信息不回灌原始参数

    malformed = registry.invoke("get_homework", "not-json", USER)
    assert malformed["code"] == "invalid_arguments"


def test_handler_exception_is_contained():
    def boom(payload):
        raise RuntimeError("secret detail should not leak")

    registry = ToolRegistry()
    registry.register("boom", "会失败的工具", SearchKnowledgeInput, boom)
    result = registry.invoke("boom", {"query": "x"}, USER)
    assert result["ok"] is False
    assert result["code"] == "tool_error"
    assert "secret detail" not in result["error"]
