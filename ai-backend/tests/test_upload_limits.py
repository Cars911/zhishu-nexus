"""上传体积硬上限：不许把「一个巨大的请求」直接吃进内存。

背景（真实风险，非假想）：三处上传口子以前都是「先全量读进内存，再判大小」——
- `/v1/tools/summary`：`await file.read()` 把整个 PDF 读进内存才校验 `%PDF-`，
  一个 300MB 的假 PDF 就能把单 worker 打到 OOM；
- `/v1/ocr`：`image_base64` 是无长度上限的 str，几十 MB 的 base64 先被 Pydantic
  解析进内存，之后才判 10MB；
- `/v1/knowledge/upload`：只信客户端声明的 `file.size`，声明为 0 就能绕过，
  然后整体 `read()`。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

import routers.ai_tools as ai_tools
import routers.knowledge as knowledge
import schemas
from dependencies import get_current_user

UID = "u-upload"


def _client(router) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": "tester",
        "uid": UID,
        "role": "user",
    }
    return TestClient(app)


# ---------------- 摘要：PDF 二进制上限 ----------------
def test_summary_rejects_oversized_pdf(monkeypatch):
    monkeypatch.setattr(ai_tools, "_SUMMARY_MAX_PDF_BYTES", 64)
    payload = b"%PDF-1.4\n" + b"0" * 200
    resp = _client(ai_tools.router).post(
        "/v1/tools/summary", files={"file": ("big.pdf", payload, "application/pdf")}
    )
    assert resp.status_code == 413
    assert "过大" in resp.json()["detail"]


def test_summary_small_pdf_still_reaches_parser(monkeypatch):
    # 上限之内不会被拦，接下来因为不是真 PDF 而解析失败 → 400（证明没误伤正常路径）
    payload = b"%PDF-1.4 broken"
    resp = _client(ai_tools.router).post(
        "/v1/tools/summary", files={"file": ("small.pdf", payload, "application/pdf")}
    )
    assert resp.status_code == 400


# ---------------- OCR：base64 字段长度上限 ----------------
def test_ocr_schema_rejects_oversized_base64():
    with pytest.raises(ValidationError):
        schemas.OCRRequest(image_base64="A" * (15_000_000 + 1))


def test_ocr_schema_accepts_ten_megabyte_image():
    # 10MB 图片的 base64 约 13.4MB，必须仍然合法
    schemas.OCRRequest(image_base64="A" * 13_400_000)


# ---------------- 知识库上传：不信客户端声明的大小 ----------------
def test_knowledge_upload_rejects_file_over_limit(monkeypatch):
    monkeypatch.setattr(knowledge.svc, "max_file_bytes", lambda: 32)
    resp = _client(knowledge.router).post(
        "/v1/knowledge/upload",
        files={"file": ("a.txt", b"x" * 200, "text/plain")},
        data={"collection": "default"},
    )
    assert resp.status_code == 400
    assert "大小" in resp.json()["detail"]
