# ============================================================
#  tests/test_ai_tools_auto.py — AI 实用工具箱（摘要 / 翻译）接口测试
#  覆盖 routers/ai_tools.py 的 /v1/tools/summary 与 /v1/tools/translate。
#  大模型调用通过 monkeypatch(ai_tools.deepseek_chat) 替换为确定性桩，
#  保证离线、无需真实 API Key 即可全绿。
# ============================================================
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from routers import ai_tools
from dependencies import get_current_user


def _make_pdf(text: str) -> bytes:
    """构造一个最小但结构正确的单页 PDF（含 ASCII 文本），用于解析测试。"""
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    stream = f"BT /F1 12 Tf 50 150 Td ({text}) Tj ET".encode()
    objs.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_pos = len(out)
    n = len(objs) + 1
    out += f"xref\n0 {n}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += b"trailer\n<< /Size " + str(n).encode() + b" /Root 1 0 R >>\n"
    out += b"startxref\n" + str(xref_pos).encode() + b"\n%%EOF"
    return bytes(out)


@pytest.fixture
def ctx(monkeypatch):
    app = FastAPI()
    app.include_router(ai_tools.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": "tester", "role": "user"}

    captured = []

    def fake_llm(messages):
        captured.append(messages)
        sys_prompt = messages[0]["content"]
        user_text = messages[-1]["content"]
        if "摘要" in sys_prompt:
            return {"reply": "摘要：" + user_text[:60], "thought": ""}
        if "翻译" in sys_prompt:
            if "翻译成英文" in sys_prompt:
                return {"reply": "[EN] " + user_text, "thought": ""}
            return {"reply": "[ZH] " + user_text, "thought": ""}
        return {"reply": user_text, "thought": ""}

    monkeypatch.setattr(ai_tools, "deepseek_chat", fake_llm)
    return TestClient(app), captured


# ---------------- 单元测试：PDF 文本提取 ----------------
def test_extract_pdf_text_unit():
    pdf = _make_pdf("Hello World from PDF")
    text = ai_tools._extract_pdf_text(pdf)
    assert "Hello World from PDF" in text


def test_extract_pdf_text_invalid():
    with pytest.raises(Exception):
        ai_tools._extract_pdf_text(b"not a pdf at all")


# ---------------- POST /v1/tools/summary ----------------
def test_summary_with_text(ctx):
    client, captured = ctx
    r = client.post(
        "/v1/tools/summary",
        data={"text": "这是一段需要摘要的长文本。" * 20},
        files={"file": ("", b"")},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["source"] == "text"
    assert body["summary"].startswith("摘要：")
    # 模型确实拿到了用户输入文本
    assert "这是一段需要摘要的长文本。" in captured[0][-1]["content"]


def test_summary_empty(ctx):
    client, captured = ctx
    r = client.post("/v1/tools/summary", data={"text": ""}, files={"file": ("", b"")})
    assert r.status_code == 400


def test_summary_with_pdf(ctx):
    client, captured = ctx
    pdf = _make_pdf("Hello World from PDF")
    r = client.post(
        "/v1/tools/summary",
        files={"file": ("doc.pdf", pdf, "application/pdf")},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["source"] == "pdf"
    assert "Hello World from PDF" in captured[0][-1]["content"]


def test_summary_non_pdf_file(ctx):
    client, captured = ctx
    r = client.post(
        "/v1/tools/summary",
        files={"file": ("note.txt", b"plain text not pdf", "text/plain")},
    )
    assert r.status_code == 400


# ---------------- POST /v1/tools/translate ----------------
def test_translate_zh_to_en(ctx):
    client, captured = ctx
    r = client.post("/v1/tools/translate", json={"text": "你好世界", "target_lang": "en"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["source_lang"] == "zh"
    assert body["target_lang"] == "en"
    assert body["translated"] == "[EN] 你好世界"


def test_translate_en_to_zh(ctx):
    client, captured = ctx
    r = client.post("/v1/tools/translate", json={"text": "Hello world", "target_lang": "zh"})
    assert r.status_code == 200
    body = r.json()
    assert body["source_lang"] == "en"
    assert body["target_lang"] == "zh"
    assert body["translated"] == "[ZH] Hello world"


def test_translate_auto_detect_cjk(ctx):
    client, captured = ctx
    r = client.post("/v1/tools/translate", json={"text": "这是中文", "target_lang": "auto"})
    assert r.status_code == 200
    body = r.json()
    assert body["source_lang"] == "zh"
    assert body["target_lang"] == "en"


def test_translate_auto_detect_english(ctx):
    client, captured = ctx
    r = client.post("/v1/tools/translate", json={"text": "This is English", "target_lang": "auto"})
    assert r.status_code == 200
    body = r.json()
    assert body["source_lang"] == "en"
    assert body["target_lang"] == "zh"


def test_translate_empty(ctx):
    client, captured = ctx
    r = client.post("/v1/tools/translate", json={"text": "", "target_lang": "en"})
    assert r.status_code == 400


def test_translate_unsupported_lang(ctx):
    client, captured = ctx
    r = client.post("/v1/tools/translate", json={"text": "hi", "target_lang": "fr"})
    assert r.status_code == 400


# ---------------- 鉴权 ----------------
def test_summary_requires_auth():
    app = FastAPI()
    app.include_router(ai_tools.router)
    client = TestClient(app)
    r = client.post("/v1/tools/summary", data={"text": "x"}, files={"file": ("", b"")})
    assert r.status_code == 401


def test_translate_requires_auth():
    app = FastAPI()
    app.include_router(ai_tools.router)
    client = TestClient(app)
    r = client.post("/v1/tools/translate", json={"text": "hi", "target_lang": "en"})
    assert r.status_code == 401
