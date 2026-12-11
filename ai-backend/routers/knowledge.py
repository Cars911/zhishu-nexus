"""RAG 文档知识库 · 底层 API（暂不接入前端 UI）。

- POST /v1/knowledge/upload : txt/md → 切片 → 向量化 → 本地 chromadb
- POST /v1/knowledge/chat   : 检索 → 拼接 Prompt → 复用既有大模型链路作答

本模块在 import 阶段只依赖 FastAPI / 标准库；chromadb、langchain 由
knowledge_service 延迟导入，因此未安装这些可选依赖时其余接口完全不受影响。
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

import knowledge_service as svc
from ai_service import deepseek_chat as _deepseek_chat
from services import call_quota, llm_billing
from services import upstream_gate
from config import Config
from dependencies import get_current_user
from path_safety import PathTraversalError, safe_filename
from services.security_advanced import sanitize_rag_text

router = APIRouter(tags=["knowledge"])


class KnowledgeChatRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=4000)
    collection: str = Field("default", max_length=48)
    top_k: int = Field(4, ge=1, le=20)
    include_prompt: bool = False


def _raise_for(exc: Exception) -> None:
    """把服务层异常映射为 HTTP 状态码；5xx 统一使用项目既定文案。"""
    if isinstance(exc, svc.KnowledgeDependencyError):
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if isinstance(exc, svc.KnowledgeValidationError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, svc.KnowledgeEmbeddingError):
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if isinstance(exc, svc.KnowledgeStoreError):
        # 向量库写失败是「暂时不可用」，不是用户请求有错：给 503 + 可重试语义，
        # 别让前端看到「项目有错误，请联系管理员」这种没法处理的话。
        raise HTTPException(status_code=503, detail="知识库暂时不可用，请稍后重试") from exc
    raise HTTPException(status_code=500, detail="项目有错误，请联系管理员") from exc


async def _call_llm(messages, deep_thinking=False):
    """统一走全站上游闸门，避免这些接口绕过并发上限把线程池吃光。"""
    if deep_thinking:
        return await upstream_gate.call_upstream(_deepseek_chat, messages, True)
    # 保持与原 to_thread(fn, messages) 一致的调用形状
    return await upstream_gate.call_upstream(_deepseek_chat, messages)


@router.post("/v1/knowledge/upload")
async def upload_document(
    file: UploadFile = File(...),
    collection: str = Form("default"),
    chunk_size: int = Form(0, ge=0, le=4000),
    chunk_overlap: int = Form(-1, ge=-1, le=1000),
    current_user: dict = Depends(get_current_user),
):
    """接收单个 .txt / .md 文件，切片并写入本地向量库（同一文档重复上传幂等）。"""
    filename = file.filename or ""
    # P0：用户传入的 filename 绝不能被当成路径。含 ../、..\\、NUL、盘符等
    # 一律 403，不能让后缀白名单把它降格成普通的 400 参数错误。
    if filename:
        try:
            safe_filename(filename)
        except PathTraversalError:
            raise HTTPException(status_code=403, detail="文件名包含路径穿越字符")
    try:
        svc.normalize_collection(collection)
        limit = svc.max_file_bytes()
        size = getattr(file, "size", 0) or 0
        if size and size > limit:
            raise svc.KnowledgeValidationError("文件大小超出限制")
        # file.size 是客户端声明值，不能作为唯一防线：这里按上限多读 1 字节，
        # 真的超了就停，避免一个声称很小的文件被整体读进内存。
        data = await file.read(limit + 1)
        if len(data) > limit:
            raise svc.KnowledgeValidationError("文件大小超出限制")
        text = svc.decode_document(filename, data)
        # P0：RAG 投毒防护 —— 上传文档不得把越狱/指令覆盖文本写进向量库。
        # 按行剔除命中规则的内容，保留正常知识正文；全被剔除则直接 400。
        text, poison_hits = sanitize_rag_text(text)
        if poison_hits:
            from services import security_audit

            security_audit.record_event(
                "rag", "upload_poison_stripped",
                detail=f"剔除 {len(poison_hits)} 类可疑指令",
                username=current_user.get("username"), severity="warning",
            )
        if not text.strip():
            raise HTTPException(status_code=400, detail="文档清洗后无可用内容")
        # 切片 + 嵌入是 CPU 成本：先按「每日次数」预扣，超额 429，别让 1KB 文
        # 件被反复上传来打满 CPU。
        call_quota.charge(current_user.get("uid"), "index")
        try:
            result = await asyncio.to_thread(
                svc.index_document,
                current_user["username"],
                filename,
                text,
                collection,
                chunk_size or None,
                None if chunk_overlap < 0 else chunk_overlap,
            )
        except Exception:
            # 嵌入/写库失败时这次上传没有任何产出，额度要退回去。
            call_quota.refund(current_user.get("uid"), "index")
            raise
        return result
    except HTTPException:
        raise
    except Exception as exc:
        _raise_for(exc)
    finally:
        await file.close()


@router.post("/v1/knowledge/chat")
async def knowledge_chat(
    req: KnowledgeChatRequest,
    current_user: dict = Depends(get_current_user),
):
    """先从本地知识库检索，再把片段拼进 Prompt 交给大模型回答。"""
    question = req.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="问题不能为空")

    try:
        name = svc.normalize_collection(req.collection)
        sources = await asyncio.to_thread(
            svc.retrieve,
            current_user["username"],
            question,
            name,
            req.top_k,
        )
        messages = svc.build_messages(question, sources)
        result = await _call_llm(messages)
        await asyncio.to_thread(
            llm_billing.bill_llm_call,
            current_user.get("uid"), question, result.get("reply") or "", result.get("usage"),
        )
    except HTTPException:
        raise
    except Exception as exc:
        _raise_for(exc)

    reply = (result.get("reply") or "").strip()
    if not reply or reply.startswith("[错误]"):
        raise HTTPException(status_code=502, detail=reply or "AI 暂时没有返回内容")

    payload = {
        "ok": True,
        "answer": reply,
        "reply": reply,  # 与 /v1/chat 的字段命名保持一致
        "question": question,
        "collection": name,
        "model_used": Config.DEEPSEEK_MODEL,
        "top_k": req.top_k,
        "retrieved": len(sources),
        "sources": [
            {
                "index": i + 1,
                "filename": src["filename"],
                "doc_id": src["doc_id"],
                "chunk_index": src["chunk_index"],
                "score": src["score"],
                "distance": src["distance"],
                "excerpt": src["text"][:300],
            }
            for i, src in enumerate(sources)
        ],
    }
    if req.include_prompt:
        payload["prompt_messages"] = messages
    return payload
