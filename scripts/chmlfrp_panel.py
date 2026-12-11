"""从已登录的 ChmlFrp 面板会话里取出用户令牌，存到 .run/chmlfrp_token.txt。

面板地址：https://panel.chmlfrp.net  （账号体系已迁到 account.qzhua.net）
依赖：Edge 以 --remote-debugging-port=9222 启动并已登录。
"""
import json
import pathlib
import sys

from playwright.sync_api import sync_playwright

CDP = "http://127.0.0.1:9222"
TOKEN_FILE = pathlib.Path(".run/chmlfrp_token.txt")


def main() -> int:
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(CDP)
        page = browser.contexts[0].pages[0]
        if "panel.chmlfrp" not in page.url:
            page.goto("https://panel.chmlfrp.net/home", wait_until="domcontentloaded")
            page.wait_for_timeout(3000)

        info = page.evaluate("JSON.parse(localStorage.getItem('userInfo') || '{}')")
        print("URL:", page.url)
        print("userInfo keys:", list(info.keys()))
        print("user:", info.get("username"), "id:", info.get("id"))

        token = info.get("usertoken") or info.get("token") or ""
        if not token:
            # 面板自己的接口：/api/user/info 之类，交给调用方探测
            print("userInfo 里没有 usertoken 字段")
            return 3

        TOKEN_FILE.parent.mkdir(exist_ok=True)
        TOKEN_FILE.write_text(token, encoding="utf-8")
        print("usertoken 已保存，长度:", len(token), "前缀:", token[:4] + "***")
        return 0


if __name__ == "__main__":
    sys.exit(main())
