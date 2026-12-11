"""探测 chmlfrp 各节点的 443 是否接受 SNI=zhishu.owo.lat。
伦敦节点回 TLSV1_UNRECOGNIZED_NAME，说明它没为这个域名准备证书；
如果别的节点能握手成功，就把隧道换过去（顺带改 A 记录）。
"""
from __future__ import annotations

import pathlib
import socket
import ssl

import requests

JWT = pathlib.Path(".run/chmlfrp_jwt.txt").read_text(encoding="utf-8").strip()
SNI = "zhishu.owo.lat"

s = requests.Session()
s.trust_env = False
nodes = s.get("https://cf-v2.uapis.cn/node", headers={"Authorization": f"Bearer {JWT}"}, timeout=30).json().get("data") or []

ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE

for n in nodes:
    ip = n.get("ip") or n.get("node_ip") or ""
    if not ip:
        continue
    name = str(n.get("name") or "")[:12]
    area = str(n.get("area") or "")[:6]
    try:
        raw = socket.create_connection((ip, 443), timeout=6)
        sock = ctx.wrap_socket(raw, server_hostname=SNI)
        print(f"{name:12} {area:6} {ip:16} TLS=OK")
        sock.close()
    except Exception as exc:  # noqa: BLE001
        print(f"{name:12} {area:6} {ip:16} {type(exc).__name__}: {str(exc)[:60]}")
