"""历史对话一键导入：安全解压、格式归一化与统一上下文文本。

这个模块只负责“文件 -> 文本”，不碰数据库和 HTTP：
- 上传文件硬上限 5 MB；
- zip 压缩包最多 10 个文件，解压后总量另有 20 MB 熔断；
- 逐条校验 zip 成员路径，拒绝绝对路径、盘符和 ``..``；
- 只读取成员字节，不调用 ``extract``，从根源上避免路径穿越落盘；
- Markdown 支持 ``**User:** ...`` / ``**AI:** ...``，OpenAI JSON 支持
  ``[{"role": "user", "content": "..."}]`` 以及 ``{"messages": [...]}``。
"""
from __future__ import annotations

import codecs
import json
import os
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_ZIP_FILES = 10
MAX_ENTRY_BYTES = 5 * 1024 * 1024
MAX_TOTAL_EXTRACTED_BYTES = 20 * 1024 * 1024
MAX_CONTENT_CHARS = 100_000
MIN_CONTENT_CHARS = 2

SUPPORTED_EXTENSIONS = frozenset({".zip", ".json", ".txt", ".md", ".markdown"})

_ROLE_RE = re.compile(
    r"^\s*(?:>\s*)?(?:\*\*|__)?\s*"
    r"(User|Human|AI|Assistant|System|用户|助手|系统)\s*"
    r"(?:\*\*|__)?\s*[:：]\s*(?:\*\*|__)?\s*(.*)$",
    re.IGNORECASE,
)
_UNIFIED_ROLE_RE = re.compile(r"^(用户|助手|系统|工具)：\s*", re.MULTILINE)


class HistoryImportError(ValueError):
    """可安全展示给用户的导入错误。"""


class HistoryFileTooLarge(HistoryImportError):
    """单文件或解压总量超过上限。"""


class HistoryArchiveTooLarge(HistoryImportError):
    """压缩包内文件数量超过上限。"""


class UnsafeArchivePath(HistoryImportError):
    """压缩包成员包含路径穿越或绝对路径。"""


@dataclass
class _Message:
    role: str
    content: str


def _decode_text(data: bytes, label: str) -> str:
    """按常见中文文本编码解码；明确拒绝明显二进制内容。"""
    # UTF-16 的 BOM 只有两种；先按 BOM 解码，避免被 GB18030 误解成乱码。
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        try:
            return data.decode("utf-16").replace("\r\n", "\n").replace("\r", "\n")
        except UnicodeDecodeError as exc:
            raise HistoryImportError(f"{label} 不是可读取的 UTF-16 文本") from exc

    for encoding in ("utf-8-sig", "gb18030"):
        try:
            text = data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
        if "\x00" not in text:
            return text.replace("\r\n", "\n").replace("\r", "\n")

    if b"\x00" in data:
        raise HistoryImportError(f"{label} 不是可读取的文本文件")
    raise HistoryImportError(f"{label} 无法按 UTF-8 / GB18030 / UTF-16 解码")


def _role_label(raw_role: str) -> str:
    role = str(raw_role or "").strip().lower()
    if role in {"user", "human", "用户"}:
        return "用户"
    if role in {"assistant", "ai", "bot", "助手"}:
        return "助手"
    if role in {"system", "developer", "系统"}:
        return "系统"
    if role in {"tool", "function", "工具"}:
        return "工具"
    return "系统"


def _clean_message_content(content: str) -> str:
    content = str(content or "").replace("\r\n", "\n").replace("\r", "\n")
    content = "\n".join(line.rstrip() for line in content.split("\n")).strip()
    content = re.sub(r"\n{3,}", "\n\n", content)
    return content


def _format_messages(messages: Iterable[_Message]) -> str:
    lines: list[str] = []
    for message in messages:
        content = _clean_message_content(message.content)
        if content:
            lines.append(f"{message.role}：{content}")
    return "\n\n".join(lines).strip()


def _parse_markdown(text: str) -> Optional[str]:
    """解析 ``**User:**`` / ``**AI:**`` 对话；没有角色行时返回 None。"""
    messages: list[_Message] = []
    current_role: Optional[str] = None
    current_lines: list[str] = []

    def flush() -> None:
        nonlocal current_role, current_lines
        if current_role and current_lines:
            content = "\n".join(current_lines).strip()
            if content:
                messages.append(_Message(current_role, content))
        current_role = None
        current_lines = []

    for raw_line in text.splitlines():
        match = _ROLE_RE.match(raw_line)
        if match:
            flush()
            current_role = _role_label(match.group(1))
            first = match.group(2).strip()
            if first:
                current_lines.append(first)
            continue
        if current_role is not None:
            line = raw_line.rstrip()
            if line.strip():
                current_lines.append(line.strip())
            elif current_lines:
                current_lines.append("")
    flush()

    if not messages:
        return None
    return _format_messages(messages)


def _plain_text(text: str) -> str:
    text = "\n".join(line.rstrip() for line in text.splitlines()).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    if len(text) < MIN_CONTENT_CHARS:
        raise HistoryImportError("文件里没有足够的对话文本")
    return text


def _json_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
                continue
            if not isinstance(part, dict):
                continue
            text = part.get("text", part.get("content"))
            if isinstance(text, str) and text.strip():
                parts.append(text)
            elif part.get("type") in {"image_url", "input_image", "image"}:
                parts.append("[图片]")
            elif part.get("type") in {"input_audio", "audio"}:
                parts.append("[音频]")
        return "\n".join(parts)
    if isinstance(content, dict):
        text = content.get("text", content.get("content"))
        return text if isinstance(text, str) else ""
    return ""


def _json_messages(obj: Any) -> list[_Message]:
    """支持 OpenAI 数组，以及常见的 messages/conversation/data 包装。"""
    if isinstance(obj, dict):
        for key in ("messages", "conversation", "conversations", "data"):
            value = obj.get(key)
            if isinstance(value, list):
                return _json_messages(value)
        return []
    if not isinstance(obj, list):
        return []

    messages: list[_Message] = []
    for item in obj:
        if not isinstance(item, dict):
            continue
        role = item.get("role", item.get("from", item.get("sender", "system")))
        content = _json_content_text(item.get("content", item.get("text", item.get("message"))))
        if content.strip():
            messages.append(_Message(_role_label(str(role)), content))
    return messages


def _parse_json(data: bytes, label: str) -> str:
    text = _decode_text(data, label)
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise HistoryImportError(f"{label} 不是有效的 JSON：{exc.msg}") from exc

    messages = _json_messages(obj)
    if not messages:
        raise HistoryImportError(f"{label} 中没有找到 role/content 对话消息")
    content = _format_messages(messages)
    if len(content) < MIN_CONTENT_CHARS:
        raise HistoryImportError(f"{label} 中没有足够的对话文本")
    return content


def _parse_text_file(data: bytes, label: str) -> str:
    text = _decode_text(data, label)
    markdown = _parse_markdown(text)
    if markdown:
        return markdown
    return _plain_text(text)


def _assert_safe_member_name(name: str) -> None:
    """zip 成员路径必须相对、无盘符、无 ``..``。"""
    raw = str(name or "").replace("\\", "/")
    if not raw or "\x00" in raw:
        raise UnsafeArchivePath("压缩包内含非法文件名")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise UnsafeArchivePath("压缩包内不允许绝对路径")
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise UnsafeArchivePath("压缩包内不允许路径穿越（..）")


def _read_zip_parts(path: Path) -> list[str]:
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise HistoryImportError("不是有效的 zip 压缩包") from exc

    contents: list[str] = []
    with archive:
        all_members = archive.infolist()
        # 目录成员也要先过路径检查；虽然本模块从不落盘，仍保持“任何成员都不接受穿越路径”。
        for info in all_members:
            _assert_safe_member_name(info.filename)
        members = [info for info in all_members if not info.is_dir()]
        if len(members) > MAX_ZIP_FILES:
            raise HistoryArchiveTooLarge(f"压缩包内文件不能超过 {MAX_ZIP_FILES} 个")
        if not members:
            raise HistoryImportError("压缩包是空的")

        total_uncompressed = 0
        for info in members:
            if info.flag_bits & 0x1:
                raise HistoryImportError("不支持加密的 zip 压缩包")
            if info.file_size > MAX_ENTRY_BYTES:
                raise HistoryFileTooLarge(f"压缩包内单个文件不能超过 {MAX_ENTRY_BYTES // (1024 * 1024)} MB")
            try:
                with archive.open(info) as handle:
                    data = handle.read(MAX_ENTRY_BYTES + 1)
            except (RuntimeError, zipfile.BadZipFile, OSError) as exc:
                raise HistoryImportError("读取压缩包内容失败") from exc
            if len(data) > MAX_ENTRY_BYTES:
                raise HistoryFileTooLarge("压缩包内单个文件解压后超过 5 MB")
            total_uncompressed += len(data)
            if total_uncompressed > MAX_TOTAL_EXTRACTED_BYTES:
                raise HistoryFileTooLarge("压缩包解压后总大小超过 20 MB")

            suffix = Path(info.filename).suffix.lower()
            if suffix not in SUPPORTED_EXTENSIONS or suffix == ".zip":
                continue
            if suffix == ".json":
                contents.append(_parse_json(data, info.filename))
            else:
                contents.append(_parse_text_file(data, info.filename))

    if not contents:
        raise HistoryImportError("压缩包内没有可解析的 .json / .txt / .md 对话文件")
    return contents


def parse_imported_data(file_path: str | os.PathLike[str]) -> str:
    """解析 .zip / .json / .txt / .md 历史对话，返回统一上下文文本。

    返回格式固定为 ``用户：...`` / ``助手：...``，消息之间空一行。
    """
    path = Path(file_path)
    if not path.is_file():
        raise HistoryImportError("文件不存在或不是普通文件")
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise HistoryImportError("无法读取文件大小") from exc
    if size > MAX_UPLOAD_BYTES:
        raise HistoryFileTooLarge("文件不能超过 5 MB")

    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise HistoryImportError("仅支持 .zip / .json / .txt / .md 文件")

    if suffix == ".zip":
        parts = _read_zip_parts(path)
        text = "\n\n".join(parts).strip()
    else:
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise HistoryImportError("无法读取文件") from exc
        if len(data) > MAX_UPLOAD_BYTES:
            raise HistoryFileTooLarge("文件不能超过 5 MB")
        text = _parse_json(data, path.name) if suffix == ".json" else _parse_text_file(data, path.name)

    text = _clean_message_content(text)
    if len(text) < MIN_CONTENT_CHARS:
        raise HistoryImportError("文件里没有足够的对话文本")
    if len(text) > MAX_CONTENT_CHARS:
        text = text[:MAX_CONTENT_CHARS].rstrip() + "\n\n（内容过长，已截断）"
    return text


def count_messages(text: str) -> int:
    """统计统一文本里的消息条数；纯文本按一条对话处理。"""
    count = len(_UNIFIED_ROLE_RE.findall(str(text or "")))
    return max(count, 1) if str(text or "").strip() else 0
