"""把微信公众平台「测试号」的授权回调页面域名改成指定域名。

背景：微信网页授权只允许回调到测试号后台登记的那一个域名。
本机隧道域名换成 zhishu.owo.lat 之后，若后台仍是 6i.auxx.cn，
微信会直接拒绝回跳（后端日志里只有 authorize 没有 callback），
用户侧看到的就是原生弹窗「微信登录失败」。

前置：已经人工扫码登录（scripts/wx_sandbox_wait.py 已返回 0）。
用法：
    python scripts/wx_set_callback_domain.py            # 改成 zhishu.owo.lat
    python scripts/wx_set_callback_domain.py --dump      # 只打印当前后台状态
"""
from __future__ import annotations

import pathlib
import sys

CDP = "http://127.0.0.1:9222"
SANDBOX = "https://mp.weixin.qq.com/debug/cgi-bin/sandbox?t=sandbox/login"
TARGET = "zhishu.owo.lat"
TITLE = "网页授权获取用户基本信息"


def _row_text(page) -> str:
    for sel in ("#oauth_area", "table"):
        try:
            el = page.query_selector(sel)
            if el and TITLE in (el.inner_text() or ""):
                return el.inner_text()
        except Exception:
            continue
    body = page.inner_text("body")
    idx = body.find(TITLE)
    return body[idx : idx + 400] if idx >= 0 else ""


def main() -> int:
    dump_only = "--dump" in sys.argv
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(CDP)
        page = browser.contexts[0].pages[0]
        if "sandbox" not in page.url:
            page.goto(SANDBOX, wait_until="domcontentloaded")
            page.wait_for_timeout(2500)

        before = _row_text(page)
        print("=== BEFORE ===")
        print(before[:500] or "(未找到授权区块)")
        if dump_only:
            pathlib.Path(".run/wx_sandbox.html").write_text(page.content(), encoding="utf-8")
            return 0
        if TARGET in before:
            print(f"已经是 {TARGET}，无需修改")
            return 0
        if not before:
            pathlib.Path(".run/wx_sandbox.html").write_text(page.content(), encoding="utf-8")
            print("未定位到授权区块，已 dump .run/wx_sandbox.html")
            return 2
        if "未授权" in before or "未设置" in before:
            pass  # 没配置过也照样往下改

        # 点该区块里的「修改」
        clicked = False
        for link in page.query_selector_all("a"):
            try:
                href = link.get_attribute("href") or ""
            except Exception:
                href = ""
            if "javascript:modifyDomain" in href or "modifyDomain" in href:
                link.click()
                clicked = True
                break
        if not clicked:
            try:
                page.click(f"text=修改", timeout=3000)
                clicked = True
            except Exception:
                clicked = False
        if not clicked:
            pathlib.Path(".run/wx_sandbox.html").write_text(page.content(), encoding="utf-8")
            print("没找到「修改」入口，已 dump .run/wx_sandbox.html")
            return 2

        box = None
        for sel in ("#oauth_domain", "input[name=oauth_domain]", "input#domain", "input[type=text]"):
            try:
                cand = page.wait_for_selector(sel, timeout=3000, state="visible")
            except Exception:
                continue
            if cand:
                box = cand
                break
        if box is None:
            pathlib.Path(".run/wx_sandbox.html").write_text(page.content(), encoding="utf-8")
            print("没找到域名输入框，已 dump .run/wx_sandbox.html")
            return 2

        box.fill("")
        box.type(TARGET, delay=30)
        page.wait_for_timeout(300)

        saved = False
        for sel in ("text=确定", "text=确认", "input[type=button]", "button"):
            try:
                page.click(sel, timeout=2500)
                saved = True
                break
            except Exception:
                continue
        page.wait_for_timeout(1500)

        after = _row_text(page)
        print("=== AFTER ===")
        print(after[:500])
        if TARGET in after:
            print(f"OK 授权回调域名已改为 {TARGET}")
            return 0
        pathlib.Path(".run/wx_sandbox.html").write_text(page.content(), encoding="utf-8")
        print("改动未见生效（saved=%s），已 dump .run/wx_sandbox.html" % saved)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
