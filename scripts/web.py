"""通过 CDP 连接已启动的 Edge，执行一次性动作：截图 / 取文本 / 取 localStorage。

用法:
  python scripts/web.py shot <url> <out.png>
  python scripts/web.py text <url>
  python scripts/web.py eval <url> "<js>"
  python scripts/web.py tabs
"""
import sys, json, base64, pathlib
from playwright.sync_api import sync_playwright

CDP = "http://127.0.0.1:9222"


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    cmd = sys.argv[1]
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp(CDP)
        ctx = b.contexts[0]
        if cmd == "tabs":
            for pg in ctx.pages:
                print(pg.url, "|", pg.title())
            return 0
        url = sys.argv[2]
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(3000)
        if cmd == "shot":
            out = pathlib.Path(sys.argv[3])
            out.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(out), full_page=False)
            print("saved", out, "size", out.stat().st_size)
        elif cmd == "text":
            txt = page.inner_text("body")
            print(txt[:4000])
        elif cmd == "eval":
            js = sys.argv[3]
            print(json.dumps(page.evaluate(js), ensure_ascii=False)[:4000])
        else:
            print("unknown cmd", cmd)
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
