"""轮询证书状态，签发后下载证书到 .run/。"""
import pathlib
import sys
import time

import requests

BASE = "https://cf-v2.uapis.cn"
JWT = pathlib.Path(".run/chmlfrp_jwt.txt").read_text(encoding="utf-8").strip()
HEADERS = {"Authorization": f"Bearer {JWT}"}
session = requests.Session()
session.trust_env = False

cert_id = sys.argv[1]
deadline = time.time() + 240
status = ""

while time.time() < deadline:
    data = session.get(f"{BASE}/ssl/detail/{cert_id}", headers=HEADERS, timeout=30).json().get("data") or {}
    status = data.get("status", "")
    print(time.strftime("%H:%M:%S"), "status =", status, "| issuedAt =", data.get("issuedAt"))
    if status in ("issued", "success", "active"):
        break
    if status == "failed":
        print("FAILED detail:", data)
        sys.exit(2)
    time.sleep(10)

if status not in ("issued", "success", "active"):
    sys.exit("timeout, last status: " + status)

out_dir = pathlib.Path(".run")
for kind in ("full", "cert", "key"):
    resp = session.get(
        f"{BASE}/ssl/download/{cert_id}", headers=HEADERS, params={"type": kind}, timeout=60
    )
    print("download", kind, "->", resp.status_code, len(resp.text), "bytes")
    if resp.status_code == 200 and resp.text.strip():
        (out_dir / f"cert_{cert_id}.{kind}.txt").write_text(resp.text, encoding="utf-8")
        print("  saved .run/cert_%s.%s.txt" % (cert_id, kind))
