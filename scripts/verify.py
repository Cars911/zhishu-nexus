#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
智枢 Nexus AI · 基线校验（只读，不修改任何运行代码）

用法:
    py -3.12 scripts/verify.py            # Windows（推荐，项目依赖装在 3.12）
    powershell -File scripts/verify.ps1   # Windows 封装
    bash scripts/verify.sh                # bash 封装

检查项:
    [硬] 后端全量测试    python -m pytest -q        （期望 0 failed）
    [硬] 管理端构建      npm run build              （期望 0 TypeScript 错误）
    [硬] 前端资源引用    主站 / 门户引用的本地 css/js 是否齐全
    [软] 运行态路由      /health /landing/ /app/     （服务未启动 → WARN，不计失败）

退出码: 0 = 硬性检查全过；1 = 至少一项硬性检查失败。
注意: 当前 PATH 里的 python 可能是无依赖的 3.13，务必用 py -3.12 调起本脚本。
"""
import io
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.request import urlopen
from urllib.error import HTTPError

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "ai-backend"
ADMIN = ROOT / "admin-console"
FRONTEND = BACKEND / "frontend"

HARD = []


def hard(name, fn):
    print("\n=== [硬] %s ===" % name, flush=True)
    try:
        ok = bool(fn())
    except Exception as exc:  # noqa: BLE001 - 校验脚本需吞掉所有异常并给出结论
        print("  异常: %s" % exc)
        ok = False
    HARD.append((name, ok))
    print("%s %s" % ("[OK]  " if ok else "[FAIL]", name), flush=True)
    return ok


def run_pytest():
    # 用调起本脚本的解释器，避免误用无依赖的 Python
    r = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=str(BACKEND))
    return r.returncode == 0


def run_build():
    cmd = "npm run build" if os.name == "nt" else ["npm", "run", "build"]
    r = subprocess.run(cmd, cwd=str(ADMIN), shell=(os.name == "nt"))
    return r.returncode == 0


def check_assets():
    """校验主站与门户页引用的本地静态资源存在（防止拆文件/换路径后静默 404）。"""
    pages = [FRONTEND / "index.html", FRONTEND / "landing" / "index.html"]
    missing = []
    checked = 0
    for html in pages:
        if not html.exists():
            missing.append("缺少页面: %s" % html.relative_to(ROOT))
            continue
        text = io.open(html, encoding="utf-8-sig").read()
        for ref in re.findall(r'(?:href|src)="([^"]+)"', text):
            # 外链 / 根绝对路径 / 锚点 / data URI 不由本项检查
            if ref.startswith(("http://", "https://", "//", "/", "#", "data:")):
                continue
            # 内联 JS 里拼 HTML 的模板占位符（如 href="${escapeHtml(url)}"）不是静态引用
            if "${" in ref or "}" in ref:
                continue
            ref = ref.split("?")[0].split("#")[0]
            # 只校验静态资源扩展名，跳过 id / 动态值 / 页面锚点
            if not re.search(r"\.(?:css|js|mjs|svg|png|jpe?g|webp|ico|json|woff2?)$", ref, re.I):
                continue
            checked += 1
            if not (html.parent / ref).resolve().exists():
                missing.append("%s -> %s" % (html.relative_to(ROOT), ref))
    # 按需加载 chunk 不在 HTML 的 src 里（由 JS 动态注入），需单独确认存在
    for chunk in ("geek-widget.js",):
        if not (FRONTEND / chunk).exists():
            missing.append("缺少按需加载 chunk: %s" % chunk)
    # Web-only 架构约束：主站不得再暴露 Electron 桌面端入口
    main = FRONTEND / "index.html"
    if main.exists() and 'id="electronLink"' in io.open(main, encoding="utf-8-sig").read():
        missing.append("主站仍含桌面端入口 #electronLink（Web-only 约束）")
    for m in missing:
        print("  缺失/违规: %s" % m)
    print("  已核对本地引用 %d 处" % checked)
    return not missing


def probe_routes():
    """软检查：服务未启动不算失败；/app/ 未生效时提示需重启 AIChatBackend。"""
    base = os.environ.get("NEXUS_BASE_URL", "http://127.0.0.1:8000")
    print("\n=== [软] 运行态路由 (%s) ===" % base, flush=True)
    down = False
    for path in ("/health", "/landing/", "/app/"):
        try:
            with urlopen(base + path, timeout=3) as resp:
                code = resp.status
        except HTTPError as exc:
            # 有响应但非 2xx（例如新挂载未重启导致 /app/ 404）
            code = exc.code
        except Exception:  # noqa: BLE001 - 连接失败 / 超时
            code = None
        if code == 200:
            print("  [OK]   %s -> 200" % path)
        elif code is None:
            down = True
            print("  [WARN] %s -> 服务未启动或不可达（跳过）" % path)
        else:
            print("  [WARN] %s -> %s；若为 /app/，需重启 AIChatBackend 使新挂载生效" % (path, code))
    if down:
        print("  提示: 启动后端后可复跑本脚本，或设置 NEXUS_BASE_URL 指向实际地址。")
    return True


def main():
    hard("后端全量测试 (pytest -q)", run_pytest)
    hard("管理端构建 (npm run build)", run_build)
    hard("前端本地资源引用完整性", check_assets)
    probe_routes()

    failed = [n for n, ok in HARD if not ok]
    print("\n" + "=" * 52)
    if failed:
        print("校验未通过，失败项: %s" % ", ".join(failed))
        return 1
    print("全部硬性校验通过（基线: 后端全绿 / 管理端 0 TS 错误）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
