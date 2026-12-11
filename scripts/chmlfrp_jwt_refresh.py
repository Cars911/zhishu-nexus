"""从面板 localStorage 取最新 accessToken，写入 .run/chmlfrp_jwt.txt。"""
import json
import pathlib

from playwright.sync_api import sync_playwright

OUT = pathlib.Path(".run/chmlfrp_jwt.txt")
OUT.parent.mkdir(exist_ok=True)

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
    page = browser.contexts[0].pages[0]
    page.goto("https://panel.chmlfrp.net/home", wait_until="domcontentloaded")
    page.wait_for_timeout(2500)
    raw = page.evaluate('localStorage.getItem("chmlfrp_auth_tokens")')
    data = json.loads(raw) if raw else {}
    token = data.get("accessToken") or data.get("access_token") or ""
    print("accessToken len:", len(token))
    if token:
        OUT.write_text(token, encoding="utf-8")
        print("saved:", OUT)
