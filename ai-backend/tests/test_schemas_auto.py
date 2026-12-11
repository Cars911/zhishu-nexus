"""schemas.py 单元测试（仅新增测试，不改动业务代码）。

覆盖各 Pydantic 请求/响应模型的默认值、必填项与约束校验
（min/max_length、ge/le、gt、Literal 枚举、regex pattern）。
通过直接构造实例与断言 ValidationError 验证。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from pydantic import ValidationError

import schemas as s


def _ok(model, **kw):
    return model(**kw)


# ---------------------------------------------------------------------------
# Chat
# ---------------------------------------------------------------------------
def test_chat_request_defaults():
    m = _ok(s.ChatRequest, message="你好")
    assert m.mode == "role"
    assert m.model == "auto"
    assert m.deep_thinking is False
    assert m.web_search is False
    assert m.persona is None


def test_chat_request_message_too_long():
    import pytest
    with pytest.raises(ValidationError):
        s.ChatRequest(message="x" * 20001)


def test_chat_request_invalid_mode():
    import pytest
    with pytest.raises(ValidationError):
        s.ChatRequest(message="hi", mode="bogus")


# ---------------------------------------------------------------------------
# Forum
# ---------------------------------------------------------------------------
def test_forum_post_request_valid_and_defaults():
    m = _ok(s.ForumPostRequest, title="有效标题", content="内容")
    assert m.is_anonymous is True
    assert m.tags == []


def test_forum_post_title_too_short():
    import pytest
    with pytest.raises(ValidationError):
        s.ForumPostRequest(title="短", content="内容")


def test_forum_post_tags_too_many():
    import pytest
    with pytest.raises(ValidationError):
        s.ForumPostRequest(
            title="有效标题", content="内容",
            tags=["a", "b", "c", "d"],
        )


def test_forum_comment_request():
    m = _ok(s.ForumCommentRequest, content="评论")
    assert m.is_anonymous is True


def test_forum_treehole_request():
    m = _ok(s.ForumTreeholeRequest, content="树洞内容", allow_reply=True)
    assert m.allow_reply is True


def test_forum_report_request_constraints():
    import pytest
    # target_id 必须 > 0
    with pytest.raises(ValidationError):
        s.ForumReportRequest(target_type="post", target_id=0, reason="理由足够长")
    # reason 至少 3 字符
    with pytest.raises(ValidationError):
        s.ForumReportRequest(target_type="post", target_id=1, reason="x")
    # 非法 target_type
    with pytest.raises(ValidationError):
        s.ForumReportRequest(target_type="bogus", target_id=1, reason="理由足够长")
    m = _ok(s.ForumReportRequest, target_type="comment", target_id=5, reason="理由足够长")
    assert m.target_type == "comment"


# ---------------------------------------------------------------------------
# Draw / Map / Search / Intent / Homework / Essay
# ---------------------------------------------------------------------------
def test_draw_request_dimensions():
    m = _ok(s.DrawRequest, prompt="一只猫")
    assert m.width == 1024 and m.height == 1024
    with pytest.raises(ValidationError):
        s.DrawRequest(prompt="x", width=10)  # 小于 ge=64
    with pytest.raises(ValidationError):
        s.DrawRequest(prompt="x", height=9999)  # 大于 le=2048
    with pytest.raises(ValidationError):
        s.DrawRequest(prompt="x" * 1001)  # 超长


def test_map_and_search_request():
    assert _ok(s.MapRequest, query="北京").city == ""
    assert _ok(s.SearchRequest, query="新闻").limit == 5
    with pytest.raises(ValidationError):
        s.SearchRequest(query="x", limit=0)  # < ge=1
    with pytest.raises(ValidationError):
        s.SearchRequest(query="x", limit=11)  # > le=10


def test_intent_request():
    assert _ok(s.IntentRequest, message="hi").message == "hi"


def test_homework_solve_request():
    assert _ok(s.HomeworkSolveRequest, text="1+1").action == "solve"
    with pytest.raises(ValidationError):
        s.HomeworkSolveRequest(text="x", action="bogus")


def test_essay_request_constraints():
    m = _ok(s.EssayGenerateRequest, topic="我的梦想")
    assert m.length == 600 and m.style == "议论文"
    with pytest.raises(ValidationError):
        s.EssayGenerateRequest(topic="x", length=100)  # < ge=200
    with pytest.raises(ValidationError):
        s.EssayGenerateRequest(topic="x", length=3000)  # > le=2000
    with pytest.raises(ValidationError):
        s.EssayGenerateRequest(topic="x", style="诗歌")


# ---------------------------------------------------------------------------
# Python 项目
# ---------------------------------------------------------------------------
def test_python_project_request():
    m = _ok(s.PythonProjectRequest, name="demo")
    assert m.language == "python" and m.code == ""
    with pytest.raises(ValidationError):
        s.PythonProjectRequest(name="")  # min_length=1
    with pytest.raises(ValidationError):
        s.PythonProjectRequest(name="x", language="go")  # Literal


def test_python_onboard_request():
    assert _ok(s.PythonOnboardRequest).language == "python"


# ---------------------------------------------------------------------------
# Client 上报
# ---------------------------------------------------------------------------
def test_client_error_report_defaults():
    m = _ok(s.ClientErrorReport, message="崩了")
    assert m.source == "frontend" and m.stack == ""
    with pytest.raises(ValidationError):
        s.ClientErrorReport(message="x" * 3001)


def test_client_log_request_level():
    assert _ok(s.ClientLogRequest).level == "info"
    with pytest.raises(ValidationError):
        s.ClientLogRequest(level="debug")


# ---------------------------------------------------------------------------
# 存档 / 上下文
# ---------------------------------------------------------------------------
def test_archive_init_required():
    m = _ok(s.ArchiveInit, archive_id="a1", total_chunks=1,
            chunk_hmacs=["h"], file_hash="f", header="hd", tail="tl",
            device_id="d")
    assert m.encrypted_gps == ""
    with pytest.raises(ValidationError):
        s.ArchiveInit(archive_id="a1")  # 缺必填


def test_archive_chunk_and_complete():
    assert _ok(s.ArchiveChunk, archive_id="a1", chunk_index=0, data="d").chunk_index == 0
    assert _ok(s.ArchiveComplete, archive_id="a1").archive_id == "a1"


def test_ecdh_key_exchange_required():
    assert _ok(s.EcdhKeyExchange, client_pubkey="abc").client_pubkey == "abc"
    with pytest.raises(ValidationError):
        s.EcdhKeyExchange()


def test_context_save_init_default_and_required():
    m = _ok(s.ContextSaveInit, archive_id="a", session_id="s",
            total_chunks=1, chunk_hmacs=["h"], file_hash="f", header="h", tail="t")
    assert m.context_name == "default"
    with pytest.raises(ValidationError):
        s.ContextSaveInit(archive_id="a", session_id="s")


def test_context_save_chunk_and_complete_and_load():
    assert _ok(s.ContextSaveChunk, archive_id="a", session_id="s",
              chunk_index=0, data="d").data == "d"
    assert _ok(s.ContextSaveComplete, archive_id="a", session_id="s").context_name == "default"
    assert _ok(s.ContextLoad, session_id="s").context_name == "default"


def test_device_register_required():
    with pytest.raises(ValidationError):
        s.DeviceRegister(device_id="d")  # 缺 user_id


# ---------------------------------------------------------------------------
# 认证
# ---------------------------------------------------------------------------
def test_register_request_defaults():
    m = _ok(s.RegisterRequest, username="u", password="p")
    assert m.email == "" and m.slide_token == ""


def test_login_request_token_required():
    m = _ok(s.LoginRequest, username="u", password="p", slide_token="t")
    assert m.admin_code == ""
    with pytest.raises(ValidationError):
        s.LoginRequest(username="u", password="p")  # 缺 slide_token


def test_admin_console_login_request():
    assert _ok(s.AdminConsoleLoginRequest, username="a", password="p").admin_code == ""


# ---------------------------------------------------------------------------
# SSO
# ---------------------------------------------------------------------------
def test_sso_authorize_request_constraints():
    valid_challenge = "a" * 43
    m = _ok(s.SsoAuthorizeRequest, client_id="main-web",
            client_origin="http://localhost:8000", state="x" * 16,
            code_challenge=valid_challenge)
    assert m.client_id == "main-web"
    # state 至少 16
    with pytest.raises(ValidationError):
        s.SsoAuthorizeRequest(client_id="main-web",
                              client_origin="http://localhost:8000",
                              state="short", code_challenge=valid_challenge)
    # code_challenge 必须是 43 位 [A-Za-z0-9_-]
    with pytest.raises(ValidationError):
        s.SsoAuthorizeRequest(client_id="main-web",
                              client_origin="http://localhost:8000",
                              state="x" * 16, code_challenge="tooshort")


def test_sso_token_request_constraints():
    m = _ok(s.SsoTokenRequest, code="x" * 32, client_id="main-web",
            client_origin="http://localhost:8000", code_verifier="a" * 43)
    assert m.code_verifier == "a" * 43
    with pytest.raises(ValidationError):
        s.SsoTokenRequest(code="x", client_id="main-web",
                          client_origin="http://localhost:8000",
                          code_verifier="a" * 43)  # code 太短


def test_sso_device_requests():
    assert _ok(s.SsoDeviceStartRequest, client_id="electron").client_id == "electron"
    with pytest.raises(ValidationError):
        s.SsoDeviceStartRequest(client_id="web")
    m = _ok(s.SsoDeviceApproveRequest, client_id="android", user_code="ABCD12")
    assert m.user_code == "ABCD12"
    assert _ok(s.SsoDeviceTokenRequest, client_id="ios", device_code="x" * 32).device_code == "x" * 32
