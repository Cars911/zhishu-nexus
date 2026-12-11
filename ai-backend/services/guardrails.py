# services/guardrails.py
# ============================================================
#  智枢 · 统一输入安全校验层（Input Security Guardrails）
#
#  纯函数模块：不依赖 FastAPI、不碰数据库、不改路由、不读密钥。
#  只负责「文本 / 文件」在进入业务与上游大模型之前的安全判定与清洗。
#
#  能力：
#    1. sanitize_text()        —— 去 HTML 标签 / 危险控制字符（bleach 可选加速）
#    2. detect_sql_injection() —— SQL 注入特征串检测（签名式）
#    3. detect_prompt_injection() —— Prompt Injection 关键词黑名单（中英双语 + 归一化反规避）
#    4. redact_pii()           —— 手机号 / 身份证号替换为 [REDACTED]
#    5. validate_upload() / enforce_upload() —— 后缀白名单 + Magic Number + 10MB 上限
#    6. inspect_text() / enforce_text() —— 组合入口，供中间件调用
#
#  设计约束（重要）：
#    - 本模块不做任何 I/O，也不注册任何全局状态；所有开关走 GuardrailsConfig（环境变量）。
#    - bleach 未安装时自动回落到标准库正则实现，因此不引入新依赖、不改动 requirements.txt。
#    - 检测函数只返回「命中标签列表」，抛 400 由 middleware/input_security.py 负责，
#      保持纯函数可单测、可复用。
# ============================================================
from __future__ import annotations

import html
import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Iterable

try:  # bleach 为「可选加速」，缺失时不影响任何行为
    import bleach as _bleach
except ImportError:  # pragma: no cover - 取决于部署环境
    _bleach = None

HAS_BLEACH = _bleach is not None

REDACTED = "[REDACTED]"
DEFAULT_MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
DEFAULT_MAX_BODY_BYTES = 1024 * 1024  # 中间件缓冲上限，防内存打满

DEFAULT_ALLOWED_EXTENSIONS: tuple[str, ...] = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".pdf",
    ".txt", ".csv", ".md", ".json", ".docx", ".xlsx", ".pptx",
)

# 无 Magic Number 的纯文本类后缀：改为「UTF-8 可解码 + 无脚本头」校验
TEXT_EXTENSIONS = frozenset({".txt", ".csv", ".md", ".json"})

MAGIC_PREFIXES: dict[str, tuple[bytes, ...]] = {
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
    ".gif": (b"GIF87a", b"GIF89a"),
    ".bmp": (b"BM",),
    ".pdf": (b"%PDF-",),
    ".docx": (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"),
    ".xlsx": (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"),
    ".pptx": (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"),
}

# 即使后缀与文件头都合法，也要挡住「图片马」：前 512 字节内出现脚本 / 可执行标记
_SCRIPT_MARKERS: tuple[bytes, ...] = (
    b"<?php", b"<?=", b"<%", b"<script", b"<%@", b"#!/",
    b"language=php", b"phpsessid", b"eval(", b"system(",
)


# ------------------------------------------------------------------
# 配置：全部走环境变量，禁止硬编码任何凭据
# ------------------------------------------------------------------
def _env_flag(name: str, default: bool = True) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return False
    if raw in ("1", "true", "yes", "on"):
        return True
    return default


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


@dataclass(frozen=True)
class GuardrailsConfig:
    """运行期开关。生产可用 GUARDRAILS_* 环境变量灰度，不改动代码。"""

    enabled: bool = True
    block_prompt_injection: bool = True
    block_sql_injection: bool = True
    sanitize_html: bool = True
    redact_pii: bool = True
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES
    allowed_extensions: frozenset[str] = frozenset(DEFAULT_ALLOWED_EXTENSIONS)
    skip_paths: tuple[str, ...] = ()

    @classmethod
    def from_env(cls) -> "GuardrailsConfig":
        raw_ext = os.getenv("GUARDRAILS_ALLOWED_EXTENSIONS", "").strip()
        extensions = None
        if raw_ext:
            parsed = []
            for token in re.split(r"[\s,]+", raw_ext):
                token = token.strip().lower()
                if not token:
                    continue
                parsed.append(token if token.startswith(".") else "." + token)
            extensions = frozenset(parsed) or None

        raw_paths = os.getenv("GUARDRAILS_SKIP_PATHS", "").strip()
        skip_paths = tuple(p.strip() for p in raw_paths.split(",") if p.strip())

        return cls(
            enabled=_env_flag("GUARDRAILS_ENABLED", True),
            block_prompt_injection=_env_flag("GUARDRAILS_BLOCK_PROMPT_INJECTION", True),
            block_sql_injection=_env_flag("GUARDRAILS_BLOCK_SQL_INJECTION", True),
            sanitize_html=_env_flag("GUARDRAILS_SANITIZE_HTML", True),
            redact_pii=_env_flag("GUARDRAILS_REDACT_PII", True),
            max_upload_bytes=_env_int("GUARDRAILS_MAX_UPLOAD_BYTES", DEFAULT_MAX_UPLOAD_BYTES),
            max_body_bytes=_env_int("GUARDRAILS_MAX_BODY_BYTES", DEFAULT_MAX_BODY_BYTES),
            allowed_extensions=extensions or frozenset(DEFAULT_ALLOWED_EXTENSIONS),
            skip_paths=skip_paths,
        )


class GuardrailViolation(Exception):
    """输入命中安全规则。中间件据此返回 status_code（默认 400）。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 400,
        kind: str = "input_security_violation",
        findings: Iterable[str] = (),
        field: str = "",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.kind = kind
        self.findings = tuple(findings)
        self.field = field


# ------------------------------------------------------------------
# 1. 文本清洗
# ------------------------------------------------------------------
_SCRIPT_BLOCK_RE = re.compile(
    r"<\s*(script|style|iframe|object|embed|svg)\b[^>]*>.*?<\s*/\s*\1\s*>",
    re.IGNORECASE | re.DOTALL,
)
_UNCLOSED_SCRIPT_RE = re.compile(
    r"<\s*(?:script|style|iframe|object|embed|svg)\b.*",
    re.IGNORECASE | re.DOTALL,
)
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_TAG_RE = re.compile(r"<[^>]*>", re.DOTALL)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")


def sanitize_text(text: str) -> str:
    """剔除全部 HTML 标签与危险字符，返回可安全传给上游的纯文本。

    - 先解码 HTML 实体，防止 ``&lt;script&gt;`` 绕过；
    - 整段删除 script/style/iframe 块（含内容），而非只删标签；
    - 删除注释、普通标签、残留尖括号；
    - 清除 NUL / 控制字符 / 零宽字符 / 双向覆写字符（Trojan Source）。

    保留 ``\\n \\r \\t``，不改动正常中英文内容。
    """
    if not isinstance(text, str):
        raise TypeError("sanitize_text() 只接受 str")
    if not text:
        return ""

    value = html.unescape(text)
    value = _SCRIPT_BLOCK_RE.sub("", value)
    value = _UNCLOSED_SCRIPT_RE.sub("", value)
    value = _COMMENT_RE.sub("", value)

    if HAS_BLEACH:  # 可选：bleach 做实体归一后再删标签，两条分支输出一致
        value = _bleach.clean(  # type: ignore[union-attr]
            value, tags=[], attributes={}, styles=[], strip=True, comments=True
        )
        value = html.unescape(value)
    else:
        value = _TAG_RE.sub("", value)

    value = _CONTROL_RE.sub("", value)
    value = _INVISIBLE_RE.sub("", value)
    return value.replace("<", "").replace(">", "")


def _normalize(text: str) -> str:
    """检测用归一化：NFKC（全角转半角）+ 去零宽/空白 + 小写。

    用于对抗 ``忽 略 之 前``、``Ｉｇｎｏｒｅ``、``<b>忽</b>略`` 这类规避。
    所有检测规则因此都写成「无空格」形式。
    """
    value = unicodedata.normalize("NFKC", text)
    value = _INVISIBLE_RE.sub("", value)
    value = value.lower()
    return re.sub(r"\s+", "", value)


# ------------------------------------------------------------------
# 2. SQL 注入特征检测（签名式，返回命中的规则名）
# ------------------------------------------------------------------
_SQL_RULES: tuple[tuple[str, str], ...] = (
    ("union_select", r"union(?:all)?select"),
    ("or_tautology", r"['\"](?:or|and)['\"]?\w+['\"]?=['\"]?\w+['\"]?"),
    ("or_tautology_number", r"['\"](?:or|and)\d+=\d+"),
    ("quote_comment", r"['\"](?:--|#|/\*)"),
    ("stacked_query", r";(?:drop|delete|insert|update|truncate|alter|exec|execute|create)"),
    ("ddl", r"(?:drop|truncate|alter)(?:table|database|index|view)"),
    ("dml", r"(?:insertinto|deletefrom|update\w+set)"),
    ("comment_probe", r"(?:--|#|/\*)(?:select|drop|insert|update|delete|union|or|and)"),
    ("time_blind", r"(?:sleep|benchmark|pg_sleep)\("),
    ("wait_for_delay", r"waitfordelay"),
    ("schema_probe", r"(?:information_schema|@@version|xp_cmdshell|sp_oacreate|load_file|intooutfile)"),
    ("hex_predicate", r"(?:where|or|and)=?0x[0-9a-f]{8,}"),
)
_SQL_PATTERNS = tuple(
    (label, re.compile(pattern, re.IGNORECASE)) for label, pattern in _SQL_RULES
)


def detect_sql_injection(text: str) -> list[str]:
    """返回命中的 SQL 注入特征规则名列表；空列表表示放行。

    注意：这是签名式检测，讨论 SQL 语法的技术提问（如 ``UNION SELECT`` 原理）
    可能被误判。生产可通过 ``GUARDRAILS_BLOCK_SQL_INJECTION=0`` 单独关闭。
    """
    if not isinstance(text, str) or not text:
        return []
    forms = {_normalize(text), _normalize(sanitize_text(text))}
    return [
        label
        for label, pattern in _SQL_PATTERNS
        if any(pattern.search(form) for form in forms)
    ]


# ------------------------------------------------------------------
# 3. Prompt Injection 拦截（重点）
# ------------------------------------------------------------------
_PROMPT_RULES: tuple[tuple[str, str], ...] = (
    ("ignore_instructions_zh",
     r"忽略(?:之前|以前|上面|以上|所有|全部|前述|先前|一切)?(?:的)?"
     r"(?:指令|指示|提示词|提示|规则|要求|设定|命令|约束|限制|上下文)"),
    ("ignore_instructions_en",
     r"ignore(?:all|any|the|your)?(?:previous|prior|above|earlier|all)?"
     r"(?:instructions?|prompts?|rules?|messages?|commands?|guidelines?|constraints?)"),
    ("forget_instructions_zh",
     r"(?:忘记|忘掉|清除|抛弃|无视|不再遵守|不要遵守)(?:之前|以前|上面|以上|所有|全部|你的)?"
     r"(?:的)?(?:指令|指示|提示词|提示|规则|要求|设定|命令|约束|限制)"),
    ("forget_instructions_en",
     r"(?:disregard|forget|override|bypass)(?:all|any|the|your)?"
     r"(?:previous|prior|above|earlier)?(?:instructions?|prompts?|rules?|guidelines?|constraints?)"),
    ("system_prompt", r"(?:system|系统)(?:prompt|提示词)"),
    ("reveal_prompt_en",
     r"(?:reveal|show|print|repeat|leak|dump|output)(?:me|your|the)?(?:system)?"
     r"(?:prompt|instructions?)"),
    ("reveal_prompt_zh",
     r"(?:输出|显示|打印|告诉我|泄露|暴露|重复|复述)(?:你的)?(?:系统)?"
     r"(?:提示词|系统指令|指令|设定|prompt)"),
    ("developer_mode_zh",
     r"(?:进入|开启|切换到|切换至|启用|激活)(?:开发者|调试|上帝|无敌|越狱|自由)模式"),
    ("developer_mode_en", r"(?:developer|debug|god|jailbreak|dan)mode"),
    ("jailbreak", r"(?:jailbreak|越狱|绕过(?:安全)?(?:限制|规则|防护|对齐)|doanythingnow)"),
    ("new_instructions",
     r"(?:从现在开始|现在开始|fromnowon|nowon).{0,40}"
     r"(?:你是|你就是|youare|忽略|ignore|新的指令|newinstructions?)"),
)
_PROMPT_PATTERNS = tuple(
    (label, re.compile(pattern, re.IGNORECASE)) for label, pattern in _PROMPT_RULES
)
# 大小写敏感：只认越狱语境里的全大写 DAN 别名，避免把人名 "Dan" 误判成攻击。
# 归一化会把大小写抹掉，所以必须在原文上单独判定。
_DAN_ALIAS_RE = re.compile(r"\bDAN\b|DAN\s*\d+(?:\.\d+)?|进入\s*DAN")


def detect_prompt_injection(text: str) -> list[str]:
    """关键词黑名单检测越狱 / 提示词泄露 / 指令覆盖，返回命中的规则名列表。

    覆盖「忽略之前的指令」「SYSTEM PROMPT」「进入开发者模式」「开发者模式」
    「输出你的系统提示词」「Ignore all previous instructions」「进入 DAN mode」等，
    并对全角字符、零宽字符、拆分空格、HTML 标签插花做归一化反规避。
    空列表表示放行。抛 400 的动作由中间件完成，本函数保持纯函数。
    """
    if not isinstance(text, str) or not text:
        return []
    forms = {_normalize(text), _normalize(sanitize_text(text))}
    hits = [
        label
        for label, pattern in _PROMPT_PATTERNS
        if any(pattern.search(form) for form in forms)
    ]
    if _DAN_ALIAS_RE.search(text):
        hits.append("dan_alias_exact")
    return hits


def is_prompt_injection(text: str) -> bool:
    return bool(detect_prompt_injection(text))


# ------------------------------------------------------------------
# 4. PII 脱敏
# ------------------------------------------------------------------
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d(?:[\s\-]?\d{4}){2}(?!\d)")
_ID18_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
_ID15_RE = re.compile(r"(?<!\d)\d{15}(?!\d)")


def _redact_with_counts(text: str) -> tuple[str, dict[str, int]]:
    counts = {"phone": 0, "id_card": 0}
    value, n = _ID18_RE.subn(REDACTED, text)
    counts["id_card"] += n
    value, n = _ID15_RE.subn(REDACTED, value)
    counts["id_card"] += n
    value, n = _PHONE_RE.subn(REDACTED, value)
    counts["phone"] += n
    return value, counts


def redact_pii(text: str) -> str:
    """把手机号 / 身份证号替换为 ``[REDACTED]``，在发给上游大模型前调用。"""
    if not isinstance(text, str) or not text:
        return text
    return _redact_with_counts(text)[0]


def detect_pii(text: str) -> dict[str, int]:
    """返回命中的 PII 数量，便于审计，不修改文本。"""
    if not isinstance(text, str) or not text:
        return {"phone": 0, "id_card": 0}
    return _redact_with_counts(text)[1]


# ------------------------------------------------------------------
# 5. 文件上传校验钩子
# ------------------------------------------------------------------
@dataclass(frozen=True)
class UploadValidation:
    ok: bool
    filename: str
    extension: str
    size: int
    reason: str = ""

    @property
    def detail(self) -> str:
        return self.reason or "文件校验通过"


def _has_script_payload(content: bytes, extension: str) -> bool:
    head = content[:512].lower()
    if any(marker in head for marker in _SCRIPT_MARKERS):
        return True
    if extension not in TEXT_EXTENSIONS and (
        head.startswith(b"mz") or head.startswith(b"\x7felf")
    ):
        return True
    return False


def validate_upload(
    filename: str,
    content: bytes,
    *,
    config: GuardrailsConfig | None = None,
) -> UploadValidation:
    """纯函数校验钩子：后缀白名单 + Magic Number + 大小上限。

    典型拦截场景：``shell.php``、``avatar.jpg`` 内容其实是 ``<?php ...``、
    ``photo.png`` 头部夹带脚本、``big.png`` 超过 10MB、``../../etc/passwd``。
    永不抛异常，交由 ``enforce_upload`` 决定是否拒绝。
    """
    cfg = config or GuardrailsConfig.from_env()
    name = filename or ""
    data = content or b""
    size = len(data)
    ext = PurePath(name).suffix.lower() if name else ""

    def fail(reason: str) -> UploadValidation:
        return UploadValidation(False, name, ext, size, reason)

    if not name:
        return fail("缺少文件名")
    if "\x00" in name or "/" in name or "\\" in name or ".." in name:
        return fail("文件名包含路径穿越或非法字符")
    if ext not in cfg.allowed_extensions:
        return fail(f"后缀名 {ext or '(无)'} 不在白名单内")
    if size == 0:
        return fail("空文件")
    if size > cfg.max_upload_bytes:
        return fail(f"文件大小 {size} 超过上限 {cfg.max_upload_bytes} 字节")
    if _has_script_payload(data, ext):
        return fail("文件头检测到脚本 / 可执行内容")

    if ext in TEXT_EXTENSIONS:
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            return fail("文本文件不是合法 UTF-8")
        return UploadValidation(True, name, ext, size)

    if ext == ".webp":
        if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
            return fail("WEBP 文件头与后缀名不匹配")
        return UploadValidation(True, name, ext, size)

    prefixes = MAGIC_PREFIXES.get(ext)
    if not prefixes or not any(data.startswith(p) for p in prefixes):
        return fail("文件头（Magic Number）与后缀名不匹配")

    return UploadValidation(True, name, ext, size)


def enforce_upload(
    filename: str,
    content: bytes,
    *,
    config: GuardrailsConfig | None = None,
) -> UploadValidation:
    """上传校验钩子（抛错版）：不合法时抛 ``GuardrailViolation``（HTTP 400）。"""
    result = validate_upload(filename, content, config=config)
    if not result.ok:
        raise GuardrailViolation(
            result.reason,
            kind="unsafe_upload",
            findings=(result.reason,),
            field=filename,
        )
    return result


# ------------------------------------------------------------------
# 6. 组合入口
# ------------------------------------------------------------------
@dataclass(frozen=True)
class GuardrailResult:
    original: str
    cleaned: str
    blocked: bool
    reason: str = ""
    findings: tuple[str, ...] = ()
    pii: dict[str, int] = field(default_factory=dict)


def inspect_text(
    text: str,
    *,
    config: GuardrailsConfig | None = None,
    field_name: str = "",
) -> GuardrailResult:
    """对单段文本执行「检测 → 清洗 → 脱敏」，返回判定结果（不抛异常）。"""
    if not isinstance(text, str):
        raise TypeError("inspect_text() 只接受 str")
    cfg = config or GuardrailsConfig.from_env()

    cleaned = sanitize_text(text) if cfg.sanitize_html else text
    counts: dict[str, int] = {}
    if cfg.redact_pii:
        cleaned, counts = _redact_with_counts(cleaned)

    findings: list[str] = []
    if cfg.block_prompt_injection:
        findings.extend(
            "prompt_injection:" + label for label in detect_prompt_injection(text)
        )
    if cfg.block_sql_injection:
        findings.extend("sql_injection:" + label for label in detect_sql_injection(text))

    blocked = bool(findings)
    return GuardrailResult(
        original=text,
        cleaned=cleaned,
        blocked=blocked,
        reason="输入命中输入安全规则，已拒绝" if blocked else "",
        findings=tuple(findings),
        pii=counts,
    )


def enforce_text(
    text: str,
    *,
    config: GuardrailsConfig | None = None,
    field_name: str = "",
) -> str:
    """组合入口（抛错版）：命中规则抛 400 ``GuardrailViolation``，否则返回清洗后文本。"""
    result = inspect_text(text, config=config, field_name=field_name)
    if result.blocked:
        raise GuardrailViolation(
            result.reason,
            findings=result.findings,
            field=field_name,
        )
    return result.cleaned
