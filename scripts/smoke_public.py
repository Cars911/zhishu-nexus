#!/usr/bin/env python
"""对线上部署做一轮只读冒烟：静态资源、契约、限流头、CORS、请求体上限。

用途：每次批量改动后确认「公网还是那个公网」，避免中间件顺序、gzip、
缓存头这类东西被悄悄改坏。全部是只读请求，不消耗模型额度。

用法：
    python scripts/smoke_public.py                 # 默认打 http://zhishu.owo.lat
    python scripts/smoke_public.py http://127.0.0.1:8000
"""
from __future__ import annotations

import gzip
import json
import sys
import urllib.error
import urllib.request

DEFAULT_BASE = "http://zhishu.owo.lat"
FAILURES: list[str] = []


def _request(base: str, path: str, *, method: str = "GET", headers: dict | None = None,
             body: bytes | None = None, timeout: float = 15.0):
    req = urllib.request.Request(base + path, method=method, data=body, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def check(name: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  PASS  {name}")
    else:
        FAILURES.append(f"{name} — {detail}")
        print(f"  FAIL  {name} — {detail}")


def main(base: str) -> int:
    print(f"冒烟目标：{base}")

    print("[1] /health")
    status, headers, body = _request(base, "/health")
    check("/health 200", status == 200, f"status={status}")
    try:
        payload = json.loads(body)
    except Exception:
        payload = {}
    check("/health 是 JSON 且 status=ok", payload.get("status") == "ok", str(body[:120]))

    print("[2] 首页与 gzip")
    status, headers, raw = _request(base, "/", headers={"Accept-Encoding": "gzip"})
    lower = {k.lower(): v for k, v in headers.items()}
    check("首页 200", status == 200, f"status={status}")
    check("首页带 gzip", lower.get("content-encoding") == "gzip", str(lower.get("content-encoding")))
    check("首页 no-cache", "no-cache" in lower.get("cache-control", ""), lower.get("cache-control", ""))
    if lower.get("content-encoding") == "gzip":
        html = gzip.decompress(raw)
        check("首页是真页面", "智枢" in html.decode("utf-8", "ignore"), "内容里没有“智枢”")

    print("[3] 静态资源缓存头")
    status, headers, _ = _request(base, "/app.js", headers={"Accept-Encoding": "gzip"})
    lower = {k.lower(): v for k, v in headers.items()}
    check("/app.js 200", status == 200, f"status={status}")
    check("/app.js 短缓存", "max-age=300" in lower.get("cache-control", ""), lower.get("cache-control", ""))
    status, headers, _ = _request(base, "/vendor/qrcode-generator.js")
    lower = {k.lower(): v for k, v in headers.items()}
    check("/vendor 长缓存 immutable", "immutable" in lower.get("cache-control", ""), lower.get("cache-control", ""))

    print("[4] OpenAPI 契约")
    status, _, body = _request(base, "/openapi.json")
    spec = json.loads(body) if status == 200 else {}
    paths = len(spec.get("paths", {}))
    check("/openapi.json 200", status == 200, f"status={status}")
    check(f"路径数 ≥ 90（实际 {paths}）", paths >= 90, str(paths))
    check("声明了 HTTPBearer", "HTTPBearer" in json.dumps(spec.get("components", {})), "没找到 securityScheme")

    print("[5] 鉴权 + 限流响应头")
    status, headers, _ = _request(base, "/v1/forum/posts")
    lower = {k.lower(): v for k, v in headers.items()}
    check("无 token 访问论坛 401", status == 401, f"status={status}")
    check("带 X-RateLimit-Limit", "x-ratelimit-limit" in lower, str(list(lower)[:6]))
    status, headers, _ = _request(base, "/health")
    lower = {k.lower(): v for k, v in headers.items()}
    check("健康检查不占限流额度", "x-ratelimit-limit" not in lower, "health 上不该有 X-RateLimit-*")

    print("[6] CORS")
    status, headers, _ = _request(base, "/health", headers={"Origin": "http://zhishu.owo.lat"})
    lower = {k.lower(): v for k, v in headers.items()}
    check("已知来源回显 ACAO", lower.get("access-control-allow-origin") == "http://zhishu.owo.lat",
          str(lower.get("access-control-allow-origin")))
    status, headers, _ = _request(base, "/health", headers={"Origin": "http://evil.example"})
    lower = {k.lower(): v for k, v in headers.items()}
    check("陌生来源不回 ACAO", "access-control-allow-origin" not in lower,
          str(lower.get("access-control-allow-origin")))

    print("[7] 请求体上限（300KB 提问体必须 413）")
    big = json.dumps({"message": "汉" * 100_000}).encode("utf-8")
    status, _, body = _request(base, "/v1/chat/stream", method="POST",
                               headers={"Content-Type": "application/json"}, body=big)
    check("超大请求体 413", status == 413, f"status={status} body={body[:80]!r}")

    print("[8] 安全响应头")
    status, headers, _ = _request(base, "/health")
    lower = {k.lower(): v for k, v in headers.items()}
    check("X-Content-Type-Options", lower.get("x-content-type-options") == "nosniff", str(lower.get("x-content-type-options")))
    check("X-Frame-Options 存在", "x-frame-options" in lower, "缺少 X-Frame-Options")

    print()
    if FAILURES:
        print(f"结果：{len(FAILURES)} 项失败")
        for item in FAILURES:
            print(f"  - {item}")
        return 1
    print("结果：全部通过")
    return 0


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_BASE
    raise SystemExit(main(target.rstrip("/")))
