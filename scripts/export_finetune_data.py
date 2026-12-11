#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DeepSeek 历史对话导出 -> Alpaca 风格微调数据集（JSONL）。

用法
----
    python scripts/export_finetune_data.py
    python scripts/export_finetune_data.py --limit 20 --dry-run
    python scripts/export_finetune_data.py --source "<导出目录>" --output "<train.jsonl>"

设计红线
--------
1. 只读 ``chat_sessions/*.json``。``user.json`` / ``manifest.json`` /
   ``chat_session_index.json`` 含账号 PII，``*_files/`` 是 1000 张 webp 图片，
   全部不进入语料。
2. 只取 ``USER.REQUEST -> ASSISTANT.RESPONSE`` 且 ``parent_id`` 严格配对的轮次；
   THINK / TOOL_* / CONTENT_RISK / FILE / READ_LINK 等片段一律丢弃，
   避免把思维链、搜索结果、免责声明学进模型。
3. 报错过滤按「消息 status + 整段错误模板」判定，**绝不按「服务器 / 网络 /
   失败」等单词做子串匹配**——真实语料里这些词大量出现在正常回答中
   （如 Roblox 服务器架构、微信登录错误码解析），子串过滤会误杀大量好样本。
4. 敏感信息分两级：硬凭据（私钥 / API Key / JWT / 云厂商 AK）整条丢弃；
   软 PII（邮箱 / 手机号 / 身份证 / 令牌 / 社交账号）打码后再入库。
5. 输出严格三键 ``{"instruction","input","output"}``，``input`` 恒为空串。

本脚本只依赖 Python 标准库，可脱离后端独立运行。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Iterator

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SOURCE = ROOT / "文档" / "deepseek_data-2026-11-21" / "chat_sessions"
# 输出固定落在后端数据目录，--output 也只允许在此目录内，防路径穿越。
DEFAULT_OUTPUT = ROOT / "ai-backend" / "data" / "finetune" / "train.jsonl"
OUTPUT_BASE = (ROOT / "ai-backend" / "data").resolve()

SKIP_FILENAMES = frozenset(
    {"chat_session_index.json", "user.json", "manifest.json", "index.json"}
)
GOOD_STATUS = frozenset({"FINISHED"})
REQUEST_FRAGMENTS = frozenset({"REQUEST"})
RESPONSE_FRAGMENTS = frozenset({"RESPONSE", "TEMPLATE_RESPONSE"})

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\ufeff]")
_BOILERPLATE_RE = re.compile(
    r"(?im)^\s*This response is AI-generated,? for reference only\.?\s*$"
)
_FILTERED_RE = re.compile(r"(?im)^\s*\[(?:content filtered|已过滤|内容已过滤)\]\s*$")

# 只在「整段输出的开头」匹配，且要求是明确的故障/拒绝模板。
_ERROR_TEMPLATES = tuple(
    re.compile(pattern, re.IGNORECASE | re.DOTALL)
    for pattern in (
        r"^\[(?:错误|ERROR|失败|异常)\]",
        r"^(?:抱歉[，,]?\s*)?(?:系统|服务|服务器|网络|请求|模型|接口|上游)"
        r"(?:繁忙|异常|出错|错误|超时|失败|不可用|断开)",
        r"^(?:请求|调用|生成|加载|连接|读取)(?:超时|失败|异常|被中断)",
        r"^Traceback \(most recent call last\)",
        r"^(?:Error|Exception|HTTPError|TimeoutError|ConnectionError|JSONDecodeError)\b",
        r'^\s*\{\s*["\'](?:error|code|message)["\']\s*:',
        r"^(?:很抱歉|不好意思)[，,].{0,40}(?:无法(?:回答|处理|生成)|不能(?:回答|提供)|出了点问题)",
        r"^(?:服务暂时不可用|请稍后再试|请稍后重试|网络异常|系统繁忙)[\s。！!.]*$",
        r"^An error occurred",
    )
)

# 命中即整条丢弃：这类字符串一旦进训练集，等于把凭据写进模型权重。
_HARD_SECRET_PATTERNS = tuple(
    re.compile(pattern)
    for pattern in (
        r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----",
        r"\b(?:sk|rk|pk)-[A-Za-z0-9_\-]{20,}\b",
        r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b",
        r"\b(?:ghp|gho|github_pat)_[A-Za-z0-9_]{20,}\b",
        r"\bAKIA[0-9A-Z]{16}\b",
    )
)

# 命中则替换为占位符，样本保留。
_SOFT_PII_RULES = (
    (re.compile(r"[A-Za-z0-9._%+\-\u4e00-\u9fff]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[邮箱]"),
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[手机号]"),
    (re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"), "[身份证号]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{12,}"), "[访问令牌]"),
    (
        re.compile(
            r"(?i)(?:api[_-]?key|access[_-]?token|app[_-]?secret|password|passwd|密码|密钥|令牌)"
            r"\s*[:：=]\s*[\"']?[^\s\"'，,；;]{6,}"
        ),
        "[凭证]",
    ),
    (re.compile(r"(?:微信号|QQ号|wxid)\s*[:：=]?\s*[A-Za-z0-9_-]{5,15}\b"), "[社交账号]"),
    (re.compile(r"https?://[^\s/@:]+:[^\s/@]+@"), "[含凭证链接]"),
)

_INJECTION_RE = re.compile(
    r"(?i)(?:ignore (?:all )?previous instructions|忽略(?:以上|之前|全部)(?:所有)?指令|"
    r"disregard (?:all )?previous|\[\[system\]\]|<\|im_start\|>)"
)


# ---------------------------------------------------------------------------
# 语料发现 / 读取
# ---------------------------------------------------------------------------
def resolve_source_dir(raw: str | os.PathLike) -> Path:
    """既接受导出根目录，也接受其中的 chat_sessions 目录。"""
    path = Path(raw)
    nested = path / "chat_sessions"
    return nested if nested.is_dir() else path


def iter_session_files(source_dir: str | os.PathLike, limit: int | None = None) -> list[Path]:
    """只列顶层 *.json；``*_files`` 是目录，天然被排除。"""
    base = resolve_source_dir(source_dir)
    if not base.is_dir():
        raise FileNotFoundError(f"历史对话目录不存在: {base}")
    files = sorted(
        p for p in base.glob("*.json")
        if p.is_file() and p.name not in SKIP_FILENAMES and not p.name.startswith(".")
    )
    return files[:limit] if limit else files


def load_session(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _fragment_text(message: dict, allowed: frozenset[str]) -> str:
    fragments = message.get("fragments")
    if not isinstance(fragments, list):
        return ""
    parts = []
    for fragment in fragments:
        if not isinstance(fragment, dict) or fragment.get("type") not in allowed:
            continue
        content = fragment.get("content")
        if isinstance(content, str):
            parts.append(content)
    return "\n".join(parts)


def extract_pairs(session: dict) -> Iterator[tuple[dict, dict]]:
    """按 parent_id 把 USER 与紧随其后的 ASSISTANT 严格配对。"""
    messages = session.get("messages")
    if not isinstance(messages, list):
        return
    by_id = {
        m["id"]: m
        for m in messages
        if isinstance(m, dict) and isinstance(m.get("id"), int)
    }
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "ASSISTANT":
            continue
        parent = by_id.get(message.get("parent_id"))
        if not parent or parent.get("role") != "USER":
            continue
        yield parent, message


# ---------------------------------------------------------------------------
# 清洗
# ---------------------------------------------------------------------------
def scrub_text(text: str) -> tuple[str | None, int]:
    """返回 (清洗后文本或 None, 打码次数)。None = 含硬凭据，整条必须丢弃。"""
    if not isinstance(text, str):
        return None, 0
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL_RE.sub("", text)
    text = _BOILERPLATE_RE.sub("", text)
    text = _FILTERED_RE.sub("", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        return None, 0
    if any(pattern.search(text) for pattern in _HARD_SECRET_PATTERNS):
        return None, 0
    redactions = 0
    for pattern, replacement in _SOFT_PII_RULES:
        text, count = pattern.subn(replacement, text)
        redactions += count
    return text.strip(), redactions


def is_error_output(text: str) -> bool:
    head = text.strip()[:200]
    return any(pattern.search(head) for pattern in _ERROR_TEMPLATES)


def is_low_quality(instruction: str, output: str) -> bool:
    if _INJECTION_RE.search(instruction) or _INJECTION_RE.search(output):
        return True
    if instruction.strip() == output.strip():
        return True
    # 去掉标点与空白后几乎没有实质内容
    meaningful = re.sub(r"[\s\W_]+", "", output, flags=re.UNICODE)
    return len(meaningful) < 8


def iter_clean_pairs(
    source_dir: str | os.PathLike = DEFAULT_SOURCE,
    *,
    limit: int | None = None,
    min_output_chars: int = 20,
    max_output_chars: int = 12000,
    stats: Counter | None = None,
) -> Iterator[tuple[str, dict]]:
    """产出 ``(session_id, {"instruction","input","output"})``。

    ``stats`` 可选，传入的 Counter 会被就地累计，便于导出时输出审计报告。
    """
    st = stats if stats is not None else Counter()
    seen: set[str] = set()
    for path in iter_session_files(source_dir, limit):
        st["files"] += 1
        session = load_session(path)
        if session is None:
            st["bad_json"] += 1
            continue
        for parent, assistant in extract_pairs(session):
            st["candidates"] += 1
            if (
                parent.get("status") not in GOOD_STATUS
                or assistant.get("status") not in GOOD_STATUS
            ):
                st["dropped_status"] += 1
                continue

            instruction = _fragment_text(parent, REQUEST_FRAGMENTS)
            output = _fragment_text(assistant, RESPONSE_FRAGMENTS)
            if not instruction.strip() or not output.strip():
                st["dropped_fragment"] += 1
                continue

            instruction, instr_hits = scrub_text(instruction)
            output, output_hits = scrub_text(output)
            if instruction is None or output is None:
                st["dropped_secret"] += 1
                continue
            st["redactions"] += instr_hits + output_hits
            if is_error_output(output):
                st["dropped_error"] += 1
                continue
            if (
                len(output) < min_output_chars
                or len(output) > max_output_chars
                or len(instruction) < 2
                or len(instruction) > 4000
                or is_low_quality(instruction, output)
            ):
                st["dropped_quality"] += 1
                continue

            digest = hashlib.sha256(
                (instruction + "\0" + output).encode("utf-8")
            ).hexdigest()
            if digest in seen:
                st["dropped_duplicate"] += 1
                continue
            seen.add(digest)
            yield str(session.get("id") or path.stem), {
                "instruction": instruction,
                "input": "",
                "output": output,
            }


def iter_clean_records(
    source_dir: str | os.PathLike = DEFAULT_SOURCE, **kwargs
) -> Iterator[dict]:
    """只产出三键记录（供 RAG 建索引脚本复用同一套清洗规则）。"""
    for _session_id, record in iter_clean_pairs(source_dir, **kwargs):
        yield record


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------
def _safe_output_path(raw: str | os.PathLike) -> Path:
    target = Path(raw).resolve()
    try:
        target.relative_to(OUTPUT_BASE)
    except ValueError as exc:
        raise ValueError(
            f"输出路径必须位于 {OUTPUT_BASE} 内，拒绝越界路径: {target}"
        ) from exc
    return target


def export(
    source_dir: str | os.PathLike = DEFAULT_SOURCE,
    output_path: str | os.PathLike = DEFAULT_OUTPUT,
    *,
    limit: int | None = None,
    min_output_chars: int = 20,
    max_output_chars: int = 12000,
    dry_run: bool = False,
) -> dict:
    """清洗全量会话并原子写入 JSONL，返回统计字典。"""
    st: Counter = Counter()
    target = _safe_output_path(output_path)
    tmp = target.with_name(target.name + ".tmp")
    if not dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)

    handle = tmp.open("w", encoding="utf-8", newline="\n") if not dry_run else None
    try:
        for _session_id, record in iter_clean_pairs(
            source_dir,
            limit=limit,
            min_output_chars=min_output_chars,
            max_output_chars=max_output_chars,
            stats=st,
        ):
            if handle is not None:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            st["written"] += 1
    finally:
        if handle is not None:
            handle.close()

    if dry_run:
        st["bytes"] = 0
    else:
        os.replace(tmp, target)
        st["bytes"] = target.stat().st_size
    return dict(st)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导出个人风格微调数据集 (JSONL)")
    parser.add_argument("--source", default=str(DEFAULT_SOURCE), help="历史对话导出目录")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="输出 JSONL 路径")
    parser.add_argument("--limit", type=int, default=0, help="只处理前 N 个会话（0=全量）")
    parser.add_argument("--min-output-chars", type=int, default=20)
    parser.add_argument("--max-output-chars", type=int, default=12000)
    parser.add_argument("--dry-run", action="store_true", help="只统计不落盘")
    args = parser.parse_args(argv)

    try:
        result = export(
            args.source,
            args.output,
            limit=args.limit or None,
            min_output_chars=args.min_output_chars,
            max_output_chars=args.max_output_chars,
            dry_run=args.dry_run,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"导出失败: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"output": args.output, **result}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
