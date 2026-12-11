#!/usr/bin/env python3
"""发布前高危文件体检（只读，不修改任何文件）。

用法（仓库根目录）::

    py -3.12 scripts/release_check.py

检查三件事：
1. git 已跟踪的文件里有没有 .env / 数据库 / 私钥 / 证书 / 本地运维产物；
2. 暂存区（即将提交）里有没有同类文件；
3. 已跟踪源码里有没有形似真实密钥的字面量。

退出码：0=干净，1=发现必须处理的问题。命中内容特征但无法判定时给 WARN，不阻断。
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 允许提交的模板文件
ALLOWLIST = {
    "ai-backend/.env.example",
    ".env.example",
    ".env.template",
    ".env.sample",
}

# 文件名即高危：命中直接 FAIL
SENSITIVE_NAME = re.compile(
    r"(?ix)"
    r"(^|/)\.env($|\.)"            # 任意层级 .env / .env.local
    r"|\.db(-wal|-shm)?$"          # SQLite 主库与 WAL
    r"|\.(key|pem|p12|pfx|crt)$"   # 私钥 / 证书
    r"|jwt_secret"                 # JWT 密钥落盘文件
    r"|(^|/)(users|captchas|test_accounts)\.json$"
    r"|frpc\.toml$"                # FRP 隧道 token
    r"|(^|/)\.(lego|nginx)/"       # 本机 TLS / 反代产物
    r"|(^|/)docker-compose\.override\.yml$"
)

# 内容即高危：命中给 WARN（测试夹具可能故意放样例）
SECRET_VALUE = re.compile(
    r"sk-[A-Za-z0-9]{20,}"
    r"|ghp_[A-Za-z0-9]{30,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----"
)

CONTENT_SCAN_EXT = {".py", ".ps1", ".cmd", ".sh", ".json", ".yml", ".yaml", ".toml", ".js", ".ts"}
CONTENT_SKIP_DIR = ("node_modules", "frontend/vendor", "/tests/", "tests/", "docs/")


def git(*args: str) -> list[str]:
    result = subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if result.returncode != 0:
        print(f"git {' '.join(args)} 失败：{result.stderr.strip()}", file=sys.stderr)
        return []
    return [line for line in result.stdout.splitlines() if line.strip()]


def scan_names(paths: list[str], label: str, failures: list[str]) -> None:
    hits = [p for p in paths if SENSITIVE_NAME.search(p) and p not in ALLOWLIST]
    if hits:
        failures.append(f"{label}发现 {len(hits)} 个高危文件：")
        failures.extend(f"  - {p}" for p in hits)
    else:
        print(f"[PASS] {label}无高危文件名")


def scan_contents(paths: list[str], warnings: list[str]) -> None:
    hits = []
    for rel in paths:
        if any(part in f"/{rel.lower()}" for part in CONTENT_SKIP_DIR):
            continue
        if Path(rel).suffix.lower() not in CONTENT_SCAN_EXT:
            continue
        target = ROOT / rel
        if not target.is_file():
            continue
        try:
            text = target.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if SECRET_VALUE.search(text):
            hits.append(rel)
    if hits:
        warnings.append(f"源码中检测到形似真实密钥的字面量（请人工确认）：{', '.join(hits[:10])}")
    else:
        print("[PASS] 源码无硬编码密钥特征")


def main() -> int:
    tracked = git("ls-files")
    staged = git("diff", "--cached", "--name-only", "--diff-filter=ACMR")
    failures: list[str] = []
    warnings: list[str] = []

    print(f"仓库：{ROOT}")
    print(f"已跟踪文件 {len(tracked)} 个，暂存 {len(staged)} 个\n")

    scan_names(tracked, "已跟踪文件", failures)
    scan_names(staged, "暂存区", failures)
    scan_contents(tracked, warnings)

    # .dockerignore 必须挡住 .env 与 data/，否则密钥会被烤进镜像
    dockerignore = ROOT / ".dockerignore"
    if dockerignore.is_file():
        text = dockerignore.read_text(encoding="utf-8", errors="ignore")
        missing = [rule for rule in ("**/.env", "data/", "__pycache__") if rule not in text]
        if missing:
            failures.append(f".dockerignore 缺少规则：{', '.join(missing)}")
        else:
            print("[PASS] .dockerignore 已排除 .env / data/ / __pycache__")
    else:
        failures.append("缺少 .dockerignore")

    print()
    for warning in warnings:
        print(f"[WARN] {warning}")
    if failures:
        for line in failures:
            print(f"[FAIL] {line}")
        print("\n结论：存在必须处理的问题，禁止发布。")
        return 1
    print("结论：干净，可以提交与打 tag。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
