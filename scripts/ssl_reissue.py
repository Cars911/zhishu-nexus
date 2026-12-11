"""在 chmlfrp 面板新建一张免费 SSL 证书订单（HTTP-01），用于验证「签发出来的
私钥与证书是否配对」这件事是不是每单都坏。

用法：python scripts/ssl_reissue.py [domain]
输出：新订单 id（下一步交给 scripts/acme_http01.py）
"""
from __future__ import annotations

import pathlib
import sys

import requests

API = "https://cf-v2.uapis.cn"
JWT = pathlib.Path(".run/chmlfrp_jwt.txt").read_text(encoding="utf-8").strip()


def main() -> int:
    domain = sys.argv[1] if len(sys.argv) > 1 else "zhishu.owo.lat"
    s = requests.Session()
    s.trust_env = False
    h = {"Authorization": f"Bearer {JWT}", "Content-Type": "application/json"}

    r = s.post(
        f"{API}/ssl/request",
        headers=h,
        json={"domain": domain, "provider": "letsencrypt", "method": "http-01"},
        timeout=60,
    )
    print("request:", r.status_code, r.text[:400])

    lst = s.get(f"{API}/ssl/list", headers=h, timeout=30).json()
    certs = (lst.get("data") or {}).get("certificates") or []
    print("orders:", [(c["id"], c["status"], c["createdAt"]) for c in certs])
    return 0


if __name__ == "__main__":
    sys.exit(main())
