"""等待微信公众平台测试号扫码登录完成。

用途：改「授权回调页面域名」必须先登录测试号后台，而登录只能由人扫码。
本脚本挂在后台轮询 Edge(CDP 9222) 里的那个页面，扫完后立刻把台账落盘，
主流程被唤醒后即可继续改域名，不需要人再回复任何字。

用法：python scripts/wx_sandbox_wait.py [超时秒数]
退出码：0=已登录，2=超时，3=浏览器连不上
"""
from __future__ import annotations

import json
import pathlib
import sys
import time

STATE = pathlib.Path(".run/wx_login_state.json")
CDP = "http://127.0.0.1:9222"


def _logged_in(page) -> bool:
    url = page.url
    if "qrconnect" in url:
        return False
    return "sandbox" in url or "mp.weixin.qq.com" in url


def main() -> int:
    timeout = int(sys.argv[1]) if len(sys.argv) > 1 else 1200
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # pragma: no cover
        print(f"playwright 不可用: {exc}")
        return 3

    deadline = time.time() + timeout
    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(CDP)
        except Exception as exc:
            print(f"连不上 Edge CDP({CDP}): {exc}")
            return 3
        page = browser.contexts[0].pages[0]
        while time.time() < deadline:
            page = browser.contexts[0].pages[0]
            if _logged_in(page):
                try:
                    text = page.inner_text("body")[:4000]
                except Exception:
                    text = ""
                STATE.write_text(
                    json.dumps(
                        {"url": page.url, "text": text, "at": time.strftime("%F %T")},
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                print(f"LOGGED_IN {page.url}")
                return 0
            time.sleep(3)
    print("TIMEOUT 未等到扫码")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
