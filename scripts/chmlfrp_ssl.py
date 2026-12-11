"""SSL 证书接口客户端：list / detail / request / verify / download。

用法：
    python scripts/chmlfrp_ssl.py list
    python scripts/chmlfrp_ssl.py detail 8108
    python scripts/chmlfrp_ssl.py request <domain> <provider> <method>
    python scripts/chmlfrp_ssl.py verify <id>
"""
import json
import pathlib
import sys

import requests

BASE = "https://cf-v2.uapis.cn"
JWT_FILE = pathlib.Path(".run/chmlfrp_jwt.txt")

session = requests.Session()
session.trust_env = False
jwt = JWT_FILE.read_text(encoding="utf-8").strip()
HEADERS = {"Authorization": f"Bearer {jwt}"}


def call(method: str, path: str, **kwargs):
    url = BASE + path
    resp = session.request(method, url, headers=HEADERS, timeout=30, **kwargs)
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, resp.text[:500]


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    if cmd == "list":
        code, data = call("GET", "/ssl/list")
    elif cmd == "detail":
        code, data = call("GET", f"/ssl/detail/{sys.argv[2]}")
    elif cmd == "verify":
        code, data = call("POST", f"/ssl/verify/{sys.argv[2]}", json={})
    elif cmd == "request":
        payload = {
            "domain": sys.argv[2],
            "provider": sys.argv[3] if len(sys.argv) > 3 else "letsencrypt",
            "method": sys.argv[4] if len(sys.argv) > 4 else "dns",
        }
        code, data = call("POST", "/ssl/request", json=payload)
    elif cmd == "download":
        resp = session.get(
            f"{BASE}/ssl/download/{sys.argv[2]}",
            headers=HEADERS,
            params={"type": sys.argv[3] if len(sys.argv) > 3 else "full"},
            timeout=30,
        )
        print("status", resp.status_code, "len", len(resp.text))
        out = pathlib.Path(".run") / f"cert_{sys.argv[2]}.txt"
        out.write_text(resp.text, encoding="utf-8")
        print("saved", out)
        sys.exit(0)
    else:
        print("unknown command")
        sys.exit(1)

    print("HTTP", code)
    print(json.dumps(data, ensure_ascii=False, indent=2)[:1500])
