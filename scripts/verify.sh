#!/usr/bin/env bash
# 智枢 Nexus AI · 基线校验（bash 封装，只读）
# 用法: bash scripts/verify.sh
# 退出码 0 = 硬性校验全过；1 = 至少一项硬性检查失败。
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1

# Windows Git Bash 优先用 py -3.12（项目依赖所在解释器），其余平台用 python3
if command -v py >/dev/null 2>&1; then
    PY=(py -3.12)
else
    PY=(python3)
fi

"${PY[@]}" scripts/verify.py
exit $?
