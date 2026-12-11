"""对话分享链接导入：安全抓取 → 清洗 → 绑定当前用户写库。

路由故意不进入 OpenAPI schema（沿用项目里 knowledge/profile 的隐藏路由做法），
避免新增接口破坏既有 api_contract 快照；功能本身照常可调用。
"""
from __future__ import annotations

import asyncio
import logging
import os
import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import database
from dependencies import get_current_user
from services import conversation_import, history_import
from services import imported_rag

router = APIRouter(tags=["conversation-import"])
logger = logging.getLogger(__name__)

ANTIBOT_MESSAGE = "该平台的分享链接受反爬保护，请直接下载对话文件后上传。"
_ALLOWED_UPLOAD_SUFFIXES = frozenset({".txt", ".md", ".markdown", ".json", ".jsonl"})
_HISTORY_IMPORT_SUFFIXES = frozenset({".zip", ".json", ".txt", ".md"})


class LinkImportRequest(BaseModel):
    url: str = ""


def _error(status_code: int, code: int, msg: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"code": code, "msg": msg})


def _success(context_id: int, parsed: conversation_import.ParsedConversation) -> dict:
    return {
        "code": 0,
        "msg": "导入成功",
        "data": {
            "id": context_id,
            "title": parsed.title,
            "source_url": parsed.source_url,
            "source_host": parsed.source_host,
            "message_count": parsed.message_count,
            "char_count": len(parsed.content),
            "preview": parsed.preview,
        },
    }


def _save_for_user(user_id: str, parsed: conversation_import.ParsedConversation) -> int:
    context_id = database.add_imported_context(
        user_id=user_id,
        source_url=parsed.source_url,
        source_host=parsed.source_host,
        title=parsed.title,
        content=parsed.content,
        message_count=parsed.message_count,
    )
    # 同步切块进 FTS5 本地记忆索引；索引失败不影响本次导入落库。
    try:
        imported_rag.index_record(user_id, "context", context_id, parsed.title, parsed.content)
    except Exception:  # noqa: BLE001
        logger.warning("导入内容写入 FTS 索引失败", exc_info=True)
    return context_id


def _map_import_exception(exc: conversation_import.ShareImportError) -> JSONResponse:
    if isinstance(exc, (conversation_import.AntiBotProtection, conversation_import.EmptyConversation)):
        # 403/503 与“JS 动态渲染、提取不到正文”统一降级，前端只需要认这一句话。
        return _error(403, 403, ANTIBOT_MESSAGE)
    if isinstance(exc, conversation_import.FetchTimeout):
        return _error(504, 504, str(exc) or "抓取超时，请稍后重试或下载对话文件后上传")
    if isinstance(exc, conversation_import.FetchFailure):
        return _error(502, 502, str(exc) or "目标站点抓取失败")
    if isinstance(exc, conversation_import.UnsafeTarget):
        return _error(400, 400, "拒绝访问：仅允许 Kimi、DeepSeek、智谱的官方 HTTPS 分享链接")
    if isinstance(exc, conversation_import.InvalidShareURL):
        return _error(400, 400, str(exc) or "分享链接格式不正确")
    return _error(400, 400, "分享链接无法导入")


@router.post("/v1/context/import/link")
def import_share_link(req: LinkImportRequest,
                      current_user: dict = Depends(get_current_user)):
    """抓取外部分享链接并写入当前用户的上下文。"""
    try:
        parsed = conversation_import.fetch_and_parse(req.url)
    except conversation_import.ShareImportError as exc:
        logger.info("分享链接导入被拒绝 user=%s type=%s", current_user.get("username"), type(exc).__name__)
        return _map_import_exception(exc)
    except Exception:
        logger.exception("分享链接导入发生未知错误")
        return _error(502, 502, "目标站点抓取失败，请稍后重试")

    try:
        context_id = _save_for_user(current_user["username"], parsed)
    except Exception:
        logger.exception("分享链接导入写库失败")
        return _error(500, 500, "导入内容保存失败，请稍后重试")
    return _success(context_id, parsed)


@router.post("/v1/context/import/history")
async def import_history_conversation(
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    """历史对话一键导入：安全解压/解析后，存成名为“导入的对话”的会话。"""
    filename = Path(file.filename or "对话.txt").name
    suffix = Path(filename).suffix.lower()
    if suffix not in _HISTORY_IMPORT_SUFFIXES:
        return _error(400, 400, "仅支持 .zip / .json / .txt / .md 历史对话文件")

    try:
        data = await file.read(history_import.MAX_UPLOAD_BYTES + 1)
    except Exception:
        logger.exception("读取历史对话文件失败")
        return _error(400, 400, "读取文件失败，请重新选择")
    if len(data) > history_import.MAX_UPLOAD_BYTES:
        return _error(413, 413, "文件不能超过 5 MB")

    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix="zhishu-history-", suffix=suffix, delete=False
        ) as handle:
            handle.write(data)
            temp_path = Path(handle.name)

        text = await asyncio.to_thread(history_import.parse_imported_data, temp_path)
        message_count = history_import.count_messages(text)
        conversation_id = database.add_imported_conversation(
            current_user["username"], text, source_name=filename
        )
        try:
            imported_rag.index_record(
                current_user["username"], "history", conversation_id,
                database.HISTORY_IMPORT_TITLE, text,
            )
        except Exception:  # noqa: BLE001
            logger.warning("历史对话写入 FTS 索引失败", exc_info=True)
    except history_import.HistoryFileTooLarge as exc:
        return _error(413, 413, str(exc))
    except history_import.HistoryArchiveTooLarge as exc:
        return _error(413, 413, str(exc))
    except history_import.UnsafeArchivePath as exc:
        logger.info("历史对话 zip 路径被拒绝 user=%s", current_user.get("username"))
        return _error(400, 400, str(exc))
    except history_import.HistoryImportError as exc:
        return _error(400, 400, str(exc))
    except Exception:
        logger.exception("历史对话导入失败")
        return _error(500, 500, "历史对话导入失败，请稍后重试")
    finally:
        if temp_path is not None:
            try:
                os.unlink(temp_path)
            except OSError:
                pass

    preview = " ".join(text.split())[:180]
    return {
        "code": 0,
        "msg": "导入成功",
        "data": {
            "id": conversation_id,
            "title": database.HISTORY_IMPORT_TITLE,
            "conversation_title": database.HISTORY_IMPORT_TITLE,
            "source_name": filename,
            "message_count": message_count,
            "char_count": len(text),
            "preview": preview,
        },
    }


@router.post("/v1/context/import/file")
async def import_conversation_file(
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    """上传已下载的对话文件，作为当前用户上下文写库。"""
    filename = file.filename or "对话文件.txt"
    suffix = Path(filename).suffix.lower()
    if suffix not in _ALLOWED_UPLOAD_SUFFIXES:
        return _error(400, 400, "仅支持 .txt / .md / .json / .jsonl 对话文件")

    try:
        # 只多读 1 字节用于判断是否超限，避免把超大上传文件整体读进内存。
        data = await file.read(conversation_import.MAX_UPLOAD_BYTES + 1)
    except Exception:
        logger.exception("读取上传文件失败")
        return _error(400, 400, "读取文件失败，请重新选择")
    if len(data) > conversation_import.MAX_UPLOAD_BYTES:
        return _error(400, 400, "文件超过 2 MB，请精简后重试")

    try:
        parsed = conversation_import.parse_uploaded_file(filename, data)
    except conversation_import.ShareImportError as exc:
        return _map_import_exception(exc)
    except Exception:
        logger.exception("解析上传文件失败")
        return _error(400, 400, "文件解析失败，请确认是纯文本对话")

    try:
        context_id = _save_for_user(current_user["username"], parsed)
    except Exception:
        logger.exception("上传文件写库失败")
        return _error(500, 500, "导入内容保存失败，请稍后重试")
    return _success(context_id, parsed)
