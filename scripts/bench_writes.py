"""论坛 / 树洞的写入压力基线（可复跑）。

目的：改完之后能立刻知道「写入有没有变慢、有没有开始 5xx」。
之前的并发探针只是看看，没留下可比对的数字。

用法（在 ai-backend 目录下跑，服务需已在 8000 监听）::

    python ..\\scripts\\bench_writes.py --rounds 10 --concurrency 4
    python ..\\scripts\\bench_writes.py --json ..\\.run\\write_baseline.json

注意：
* 会真的往库里写数据，跑完默认按本次创建的 id 删掉（`--no-cleanup` 可保留看效果）；
* 滑块令牌在进程内铸造（`create_challenge` + `verify_attempt`），因为这是压测，
  不是要验证人机校验本身——线上仍然要过滑块。
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Iterable

import httpx

AI_BACKEND = Path(__file__).resolve().parent.parent / "ai-backend"
if str(AI_BACKEND) not in sys.path:
    sys.path.insert(0, str(AI_BACKEND))

USERNAME = "admin123"


def percentile(values: Iterable[float], p: float) -> float:
    """线性插值分位数（p 取 0~100）。空列表返回 0。"""
    data = sorted(values)
    if not data:
        return 0.0
    if len(data) == 1:
        return float(data[0])
    k = (len(data) - 1) * (p / 100.0)
    low = int(k)
    high = min(low + 1, len(data) - 1)
    return float(data[low] + (data[high] - data[low]) * (k - low))


def summarize(samples: list[dict]) -> dict:
    """把「每次请求的状态码 + 耗时」压成一份可比的基线。"""
    latencies = [s["ms"] for s in samples if s.get("ms") is not None]
    statuses: dict[str, int] = {}
    for s in samples:
        key = str(s.get("status", "error"))
        statuses[key] = statuses.get(key, 0) + 1
    ok = sum(1 for s in samples if s.get("status") == 200)
    return {
        "requests": len(samples),
        "ok": ok,
        "ok_rate": round(ok / len(samples), 4) if samples else 0.0,
        "statuses": statuses,
        "p50_ms": round(percentile(latencies, 50), 1),
        "p95_ms": round(percentile(latencies, 95), 1),
        "max_ms": round(max(latencies), 1) if latencies else 0.0,
        "mean_ms": round(statistics.fmean(latencies), 1) if latencies else 0.0,
    }


def mint_slide_token() -> str:
    import slide_captcha

    challenge = slide_captcha.create_challenge()
    token = slide_captcha.verify_attempt(
        challenge["challenge_id"], challenge["target_x"], "127.0.0.1"
    )
    if not token:
        raise RuntimeError("滑块令牌铸造失败（IP 绑定与请求来源不一致？）")
    return token


def _post(client: httpx.Client, path: str, payload: dict) -> dict:
    started = time.perf_counter()
    try:
        resp = client.post(path, json=payload)
        status = resp.status_code
        body = resp.text[:200]
        new_id = None
        if status == 200:
            try:
                new_id = resp.json().get("id") or (resp.json().get("post") or {}).get("id")
            except Exception:  # noqa: BLE001
                new_id = None
    except Exception as exc:  # noqa: BLE001
        status, body, new_id = None, f"{type(exc).__name__}: {exc}", None
    return {
        "ms": round((time.perf_counter() - started) * 1000, 1),
        "status": status,
        "body": body,
        "id": new_id,
        "path": path,
    }


def run_round(base: str, token: str, concurrency: int, tag: str) -> list[dict]:
    headers = {"Authorization": f"Bearer {token}"}
    payloads = []
    for i in range(concurrency):
        payloads.append(("/v1/forum/posts", {
            "title": f"写入基线 {tag}-{i}",
            "content": f"自动压测生成的内容 {tag}-{i}",
            "tags": ["压测"],
            "is_anonymous": True,
            "slide_token": mint_slide_token(),
        }))
        payloads.append(("/v1/forum/treeholes", {
            "content": f"树洞写入基线 {tag}-{i}",
            "is_anonymous": True,
            "allow_reply": False,
            "slide_token": mint_slide_token(),
        }))

    # 客户端必须在 with 里跑完整个并发批次：出了 with 就是关闭状态，
    # 线程里再用只会拿到 "client has been closed"（第一版就是这么全 None 的）。
    with httpx.Client(base_url=base, headers=headers, timeout=30.0, trust_env=False) as client:
        with ThreadPoolExecutor(max_workers=len(payloads)) as pool:
            return list(pool.map(lambda job: _post(client, job[0], job[1]), payloads))


def cleanup(ids: list[tuple[str, int]]) -> int:
    """按本次创建的 id 删掉压测数据（直接走库，避免再消耗接口额度和滑块）。"""
    import database

    removed = 0
    conn = database.get_conn()
    try:
        for table, row_id in ids:
            cur = conn.execute(f"DELETE FROM {table} WHERE id = ?", (row_id,))
            removed += cur.rowcount or 0
        conn.commit()
    finally:
        conn.close()
    return removed


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--json", default=".run/write_baseline.json")
    parser.add_argument("--no-cleanup", action="store_true")
    args = parser.parse_args()

    import auth

    token = auth.create_token(USERNAME)
    samples: list[dict] = []
    started = time.perf_counter()
    for r in range(args.rounds):
        batch = run_round(args.base, token, args.concurrency, tag=f"r{r}")
        samples.extend(batch)
        print(f"round {r + 1}/{args.rounds}: " + ", ".join(str(s["status"]) for s in batch))
        for s in batch:
            if s["status"] != 200:
                print("   !", s["path"], s["status"], s["body"][:160])
    wall = round(time.perf_counter() - started, 2)

    summary = summarize(samples)
    summary["wall_s"] = wall
    summary["rounds"] = args.rounds
    summary["concurrency"] = args.concurrency
    summary["base"] = args.base
    summary["at"] = time.strftime("%Y-%m-%d %H:%M:%S")

    if not args.no_cleanup:
        pairs = []
        for s in samples:
            if s.get("id"):
                table = "forum_posts" if s["path"].endswith("/posts") else "forum_treeholes"
                pairs.append((table, int(s["id"])))
        removed = cleanup(pairs)
        print(f"清理压测数据：{removed} 行")

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    out = Path(args.json)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"基线已写入 {out}")
    return 0 if summary["ok_rate"] == 1.0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
