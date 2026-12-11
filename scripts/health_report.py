"""一眼看清「智枢」现在的状态：服务、库、配额、记忆。

只读，不改任何东西；默认不加载 chroma（那要读 254MB 索引），要记忆统计加 --memory。

用法::

    python scripts/health_report.py
    python scripts/health_report.py --memory
    python scripts/health_report.py --json
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "ai-backend"
DATA = BACKEND / "data"

LOCAL = "https://127.0.0.1:8000"  # 8000 现在是 TLS 端点（uvicorn 自带证书）
PUBLIC = "https://zhishu.owo.lat"  # 隧道已切 https，80 端口不再提供页面


def format_bytes(size: int | float) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if abs(value) < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit != "GB" else f"{value:.2f} {unit}"
        value /= 1024
    return f"{value:.2f} GB"


def _ssl_ctx(url: str):
    """本机 127.0.0.1 的证书 CN 是域名，跳过校验；公网域名走系统信任链。"""
    import ssl

    if "127.0.0.1" in url or "localhost" in url:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    return None


def probe(url: str, timeout: float = 5.0) -> dict:
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(url, timeout=timeout, context=_ssl_ctx(url)) as resp:  # noqa: S310 - 本机/自有域名
            body = resp.read(200)
            return {
                "url": url,
                "ok": resp.status == 200,
                "status": resp.status,
                "ms": round((time.perf_counter() - started) * 1000, 1),
                "bytes": len(body),
            }
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {
            "url": url,
            "ok": False,
            "status": None,
            "ms": round((time.perf_counter() - started) * 1000, 1),
            "error": str(exc)[:120],
        }


def openapi_summary(base: str = LOCAL) -> dict:
    try:
        with urllib.request.urlopen(f"{base}/openapi.json", timeout=10, context=_ssl_ctx(base)) as resp:  # noqa: S310
            spec = json.load(resp)
    except Exception as exc:  # noqa: BLE001 - 报告脚本不该因为接口没起就崩
        return {"ok": False, "error": str(exc)[:120]}
    paths = spec.get("paths") or {}
    ops = sum(len([m for m in item if m in ("get", "post", "put", "delete", "patch")]) for item in paths.values())
    return {"ok": True, "paths": len(paths), "ops": ops}


def sqlite_stats(path: Path, tables: int = 5) -> dict:
    if not path.exists():
        return {"path": str(path), "exists": False}
    info = {"path": str(path), "exists": True, "bytes": path.stat().st_size, "tables": []}
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            counted = []
            for name in names:
                try:
                    counted.append((con.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0], name))
                except sqlite3.Error:
                    continue
            info["table_count"] = len(names)
            info["tables"] = sorted(counted, reverse=True)[:tables]
        finally:
            con.close()
    except sqlite3.Error as exc:
        info["error"] = str(exc)[:120]
    return info


def quota_today(path: Path | None = None) -> dict:
    path = path or DATA / "quota.db"
    if not path.exists():
        return {"exists": False}
    today = date.today().isoformat()
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            rows = con.execute(
                "SELECT key, value FROM quota_counters WHERE key LIKE ? ORDER BY value DESC LIMIT 8",
                (f"tokens:{today}:%",),
            ).fetchall()
            calls = con.execute(
                "SELECT key, value FROM quota_counters WHERE key LIKE ? ORDER BY value DESC LIMIT 8",
                (f"%:{today}:%",),
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error as exc:
        return {"exists": True, "error": str(exc)[:120]}
    return {"exists": True, "date": today, "tokens": rows, "calls": calls}


def directory_size(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for dirpath, _dirnames, filenames in os.walk(path):
        for name in filenames:
            try:
                total += os.path.getsize(os.path.join(dirpath, name))
            except OSError:
                continue
    return total


def memory_summary() -> dict:
    import sys

    sys.path.insert(0, str(BACKEND))
    try:
        import knowledge_service as ks  # noqa: PLC0415
        from services import past_memory as pm  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:120]}
    try:
        col = ks._get_collection(pm.COLLECTION, None)
        metas = col.get(include=["metadatas"]).get("metadatas") or []
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:120]}
    kinds: dict[str, int] = {}
    owners: dict[str, int] = {}
    for meta in metas:
        if not meta:
            continue
        kinds[str(meta.get("kind") or "legacy")] = kinds.get(str(meta.get("kind") or "legacy"), 0) + 1
        owner = str(meta.get("owner"))
        owners[owner] = owners.get(owner, 0) + 1
    return {
        "ok": True,
        "chunks": len(metas),
        "kinds": kinds,
        "owners": dict(sorted(owners.items(), key=lambda kv: -kv[1])[:5]),
        "turn_limit": pm.turn_limit(),
    }


def build_report(with_memory: bool = False) -> dict:
    report: dict = {
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "local": probe(f"{LOCAL}/health"),
        "public": probe(f"{PUBLIC}/health"),
        "openapi": openapi_summary(),
        "databases": {
            "gateway": sqlite_stats(DATA / "ai_gateway.db"),
            "users": sqlite_stats(DATA / "users.db"),
            "quota": sqlite_stats(DATA / "quota.db", tables=3),
            "fts": sqlite_stats(DATA / "past_memory_fts.db", tables=3),
        },
        "chroma_bytes": directory_size(DATA / "chroma"),
        "quota_today": quota_today(),
    }
    if with_memory:
        report["memory"] = memory_summary()
    return report


def render(report: dict) -> str:
    lines = [f"智枢状态 @ {report['time']}"]
    for label, key in (("本地", "local"), ("公网", "public")):
        item = report[key]
        if item.get("ok"):
            lines.append(f"  {label} {item['url']}  {item['status']}  {item['ms']} ms")
        else:
            lines.append(f"  {label} {item['url']}  不可用  {item.get('error') or item.get('status')}")
    api = report["openapi"]
    if api.get("ok"):
        lines.append(f"  契约 {api['paths']} 路径 / {api['ops']} 操作")
    else:
        lines.append(f"  契约 读取失败 {api.get('error')}")
    for name, info in report["databases"].items():
        if not info.get("exists"):
            lines.append(f"  {name}: 不存在")
            continue
        top = "、".join(f"{t}={n}" for n, t in info.get("tables", [])[:3])
        lines.append(f"  {name}: {format_bytes(info['bytes'])}  {info.get('table_count', 0)} 表  {top}")
    lines.append(f"  chroma: {format_bytes(report['chroma_bytes'])}")
    quota = report["quota_today"]
    if quota.get("exists"):
        tokens = "、".join(f"{k.split(':')[-1]}={v}" for k, v in quota.get("tokens", [])[:3]) or "今天还没有 Token 用量"
        lines.append(f"  今日 Token: {tokens}")
    memory = report.get("memory")
    if memory:
        if memory.get("ok"):
            lines.append(f"  记忆片段: {memory['chunks']}  {memory['kinds']}  保留上限 {memory['turn_limit']} 条/人")
        else:
            lines.append(f"  记忆片段: 读取失败 {memory.get('error')}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="智枢运行状态一屏报告（只读）")
    parser.add_argument("--memory", action="store_true", help="额外统计历史记忆（会加载 chroma，慢几秒）")
    parser.add_argument("--json", action="store_true", help="输出 JSON 而不是文本")
    args = parser.parse_args(argv)

    report = build_report(with_memory=args.memory)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render(report))
    return 0 if report["local"].get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
