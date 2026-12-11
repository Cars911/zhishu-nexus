"""改 chmlfrp 隧道类型（http / https / tcp）。

为什么要改：HTTP-01 证书校验必须走 80 端口，对应 `porttype=http` 隧道；
而要让节点把 TLS 透传到本地 nginx(8443) 终结，必须是 `porttype=https` 隧道。
两者互斥，所以签发前后要来回切。

关键点（踩过的坑）：
- 接口 `POST /update_tunnel` 的字段名是 **`porttype`**，不是 `type`/`port_type`，
  少字段会报 `{"msg":"端口类型缺失","code":400}`。
- 主键字段名是 **`tunnelid`**，不是 `id`（传 id 报 `tunnelid 缺失`）。
- 必须带上原有 tunnelname/node/localip/localport，否则会把名字改空。

用法：python scripts/tunnel_type.py <tunnelid> <http|https|tcp>
"""
from __future__ import annotations

import json
import pathlib
import sys

import requests

ROOT = pathlib.Path(__file__).resolve().parents[1]
JWT_FILE = ROOT / ".run" / "chmlfrp_jwt.txt"
API = "https://cf-v2.uapis.cn"


def jwt() -> str:
    token = JWT_FILE.read_text(encoding="utf-8").strip()
    if not token:
        raise SystemExit("JWT 为空，先跑 scripts/chmlfrp_jwt_refresh.py")
    return token


def fetch_tunnels(s: requests.Session) -> list[dict]:
    r = s.get(f"{API}/tunnel", headers={"Authorization": f"Bearer {jwt()}"}, timeout=30)
    r.raise_for_status()
    return r.json().get("data") or []


def main() -> int:
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    tunnel_id, kind = sys.argv[1], sys.argv[2]
    if kind not in ("http", "https", "tcp"):
        raise SystemExit("类型只能是 http / https / tcp")

    s = requests.Session()
    s.trust_env = False
    header = {"Authorization": f"Bearer {jwt()}", "Content-Type": "application/json"}

    current = next((t for t in fetch_tunnels(s) if str(t.get("id")) == str(tunnel_id)), None)
    if current is None:
        raise SystemExit(f"隧道 {tunnel_id} 不存在")

    web = kind in ("http", "https")
    payload = {
        "tunnelid": int(tunnel_id),
        "tunnelname": current["name"],
        "node": current["node"],
        "localip": current["localip"],
        "porttype": kind,
        "localport": int(current["nport"]),
        "encryption": str(current.get("encryption", "false")),
        "compression": str(current.get("compression", "false")),
        "extraparams": current.get("ap") or "",
        "banddomain": current["dorp"] if web else None,
        "remoteport": None if web else int(current["dorp"]),
        "ipRuleMode": current.get("ipRuleMode") or "none",
        "ipRules": current.get("ipRules") or [],
        "regionRuleMode": current.get("regionRuleMode") or "none",
        "regionRules": current.get("regionRules") or [],
    }
    if kind == "https":
        payload["forceHttps"] = current.get("forceHttps", "false")

    r = s.post(f"{API}/update_tunnel", headers=header, json=payload, timeout=30)
    print("update:", r.status_code, r.text[:300])
    if '"code":200' not in r.text.replace(" ", ""):
        return 1

    for t in fetch_tunnels(s):
        if str(t.get("id")) == str(tunnel_id):
            print("now:", json.dumps({k: t.get(k) for k in ("id", "name", "type", "nport", "dorp", "state")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

