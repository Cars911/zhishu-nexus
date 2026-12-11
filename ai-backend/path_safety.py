"""统一路径安全基线：LFI / Path Traversal 防线（P0 审计，2026-11-20）。

红线
----
1. **绝不把用户可控字符串直接拼进磁盘路径**。拼接一律走
   :func:`resolve_within`，先逐段校验、再 ``Path.resolve()``、最后判定
   目标是否仍在 Base Directory 内。越界抛 :class:`PathTraversalError`（403 语义）。
2. **绝不信任上传的 filename**。:func:`safe_filename` 拒绝路径分隔符、
   ``..``、NUL / 控制字符、绝对路径与盘符；需要落盘时用
   :func:`uuid_storage_name` 强制 UUID 重命名。
3. 不用 ``os.path.normpath`` / ``Path(...).name`` 单独当防线：前者不处理
   Windows 反斜杠与符号链接，后者在 ``".."`` 上返回 ``".."``。

Windows 注意：``Path(r"..\\..\\x").name`` 在 Windows 上会得到 ``x``，
但在 POSIX 上整串会被当成一个文件名，因此统一用 ``PureWindowsPath``
先规范化反斜杠，保证跨平台判定一致。
"""
from __future__ import annotations

import re
import uuid
from pathlib import Path, PureWindowsPath

__all__ = [
    "PathTraversalError",
    "resolve_within",
    "safe_filename",
    "sanitize_filename",
    "uuid_storage_name",
]

_SAFE_SUFFIX_RE = re.compile(r"\.[A-Za-z0-9]{1,10}$")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]|^[A-Za-z]:$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


class PathTraversalError(ValueError):
    """目标路径越出允许基目录，或用户可控名称含路径穿越字符。

    HTTP 层应映射为 **403**（不是 404/500，也不降格成普通参数校验 400）。
    """

    status_code = 403

    def __init__(self, message: str = "路径越界：访问被拒绝") -> None:
        super().__init__(message)


def safe_filename(name: str, *, max_length: int = 255) -> str:
    """校验并返回一个**纯文件名**，越界/含路径字符直接抛 403 语义异常。

    允许中文、空格、单个点；拒绝 ``/`` ``\\`` ``..``、NUL、控制字符、
    绝对路径、Windows 盘符与首尾空白。用于任何即将参与路径拼接的值。
    """
    if not isinstance(name, str) or not name or not name.strip():
        raise PathTraversalError("文件名不能为空")
    if name != name.strip():
        raise PathTraversalError("文件名不能含首尾空白")
    if len(name) > max_length:
        raise PathTraversalError("文件名过长")
    if _CONTROL_RE.search(name):
        raise PathTraversalError("文件名含 NUL 或控制字符")

    # 统一 Windows 反斜杠后再判定，避免 POSIX/Windows 行为差异
    normalized = PureWindowsPath(name).as_posix()
    if (
        "/" in normalized
        or "\\" in name
        or ".." in normalized
        or normalized.startswith("/")
        or _WINDOWS_DRIVE_RE.match(name)
        or Path(name).is_absolute()
    ):
        raise PathTraversalError("文件名包含路径穿越或非法字符")
    return name


def sanitize_filename(name: str, *, default: str = "untitled.txt") -> str:
    """宽松净化：只取 basename 用于**元数据展示**，绝不用于落盘路径。

    ``index_document`` 之类只把文件名写进向量库 metadata（不碰文件系统），
    用这个避免过度拒绝；真正拼路径必须用 :func:`safe_filename`。
    """
    raw = name or ""
    base = PureWindowsPath(raw).name if raw else ""
    if not base or base in (".", ".."):
        return default
    try:
        return safe_filename(base)
    except PathTraversalError:
        return default


def resolve_within(base_dir: str | Path, *parts: str | Path) -> Path:
    """把若干**单段名称**拼到 base_dir 下，并保证结果没有越界。

    * 每段先过 :func:`safe_filename`（逐段，禁止 ``a/b`` 这种夹带分隔符）；
    * ``Path.resolve()`` 展开 ``..`` 与符号链接；
    * ``target.relative_to(base)`` 判定仍在基目录内，否则抛 403 语义异常。

    注意：``Path.joinpath("/etc/passwd")`` 会直接丢弃 base_dir，
    逐段校验正是为了挡住这个经典陷阱。
    """
    base = Path(base_dir).resolve()
    segments = [safe_filename(str(p)) for p in parts]
    target = base.joinpath(*segments).resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise PathTraversalError(
            f"路径越界：{target} 不在允许的基目录 {base} 内"
        ) from exc
    return target


def uuid_storage_name(original_name: str) -> str:
    """落盘专用：强制 UUID 重命名，原始 filename 只用来取后缀。

    返回 ``<32位hex><安全后缀>``；后缀不合法时退化为 ``.bin``。
    **调用方不得再把原始 filename 拼回路径**。
    """
    raw = original_name or ""
    suffix = PureWindowsPath(raw).suffix.lower()
    if not _SAFE_SUFFIX_RE.fullmatch(suffix or ""):
        suffix = ".bin"
    return f"{uuid.uuid4().hex}{suffix}"
