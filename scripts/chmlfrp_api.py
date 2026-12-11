"""ChmlFrp v2 API 客户端（控制台已迁 SSO，鉴权用 Bearer <accessToken JWT>，不是文档里的 token 参数）。

用法:
  python scripts/chmlfrp_api.py userinfo
  python scripts/chmlfrp_api.py domains
  python scripts/chmlfrp_api.py tunnels
  python scripts/chmlfrp_api.py nodes
  python scripts/chmlfrp_api.py raw <path> [k=v ...]
  python scripts/chmlfrp_api.py post <path> <json-file>
"""
import json
import pathlib
import sys

import requests
from playwright.sync_api import sync_playwright

BASE = "https://cf-v2.uapis.cn"
JWT_FILE = pathlib.Path(".run/chmlfrp_jwt.txt")
# 本机系统代理是 TLS 中间人，必须绕开
SESSION = requests.Session()
SESSION.trust_env = False


def refresh_jwt() -> str:
    """从已登录的 Edge 里取 accessToken，缓存到 .run/。"""
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        page = b.contexts[0].pages[0]
        if "panel.chmlfrp" not in page.url:
            page.goto("https://panel.chmlfrp.net/home", wait_until="domcontentloaded")
            page.wait_for_timeout(3000)
        tk = page.evaluate("JSON.parse(localStorage.getItem('chmlfrp_auth_tokens')||'{}')")
        jwt = tk.get("accessToken", "")
    jwt = jwt or ""
    JWT_FILE.parent.mkdir(exist_ok=True)
    JWT_FILE.write_text(jwt, encoding="utf-8")
    return jwt


def jwt() -> str:
    if JWT_FILE.exists() and JWT_FILE.read_text(encoding="utf-8").strip():
        return JWT_FILE.read_text(encoding="utf-8").strip()
    return refresh_jwt()


def call(path: str, params: dict | None = None, method: str = "GET") -> dict:
    url = f"{BASE}{path}"
    hdr = {"Authorization": f"Bearer {jwt()}"}
    if method == "POST":
        r = SESSION.post(url, json=params or {}, headers=hdr, timeout=30)
    else:
        r = SESSION.get(url, params=params or {}, headers=hdr, timeout=30)
    if r.status_code == 401:
        hdr = {"Authorization": f"Bearer {refresh_jwt()}"}
        if method == "POST":
            r = SESSION.post(url, json=params or {}, headers=hdr, timeout=30)
        else:
            r = SESSION.get(url, params=params or {}, headers=hdr, timeout=30)
    return r.json()


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    cmd = sys.argv[1]
    if cmd == "userinfo":
        d = call("/userinfo")
        if d.get("state") != "success":
            print(json.dumps(d, ensure_ascii=False))
            return 1
        u = d["data"]
        keep = ("username", "usergroup", "realname", "tunnel", "tunnnelCount",
                "tunnelCount", "bandwidth", "integral", "term")
        print(json.dumps({k: u.get(k) for k in keep}, ensure_ascii=False, indent=2))
    elif cmd == "domains":
        d = call("/list_available_domains")
        for item in d.get("data") or []:
            print(item.get("id"), item.get("domain"), "icp=" + str(item.get("icpFiling")))
    elif cmd == "tunnels":
        d = call("/tunnel")
        print(json.dumps(d, ensure_ascii=False)[:3000])
    elif cmd == "nodes":
        d = call("/node")
        data = d.get("data") or d
        if isinstance(data, list):
            for n in data:
                print(n.get("name"), "|", n.get("area"), "|", n.get("bandwidth"),
                      "|", n.get("group"), "|", n.get("status") if "status" in n else "")
        else:
            print(json.dumps(d, ensure_ascii=False)[:1500])
    elif cmd == "raw":
        print(json.dumps(call(sys.argv[2]), ensure_ascii=False)[:3000])
    elif cmd == "post":
        path = sys.argv[2]
        payload = json.loads(pathlib.Path(sys.argv[3]).read_text(encoding="utf-8-sig"))
        print(json.dumps(call(path, payload, method="POST"), ensure_ascii=False)[:3000])
    else:
        print("unknown cmd", cmd)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
