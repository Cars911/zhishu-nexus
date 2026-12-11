"""为 chmlfrp 免费 SSL 的 HTTP-01 挑战放置验证文件，然后触发签发。

用法：
    python scripts/acme_http01.py <cert_id>
"""
import pathlib
import sys

import requests

BASE = "https://cf-v2.uapis.cn"
JWT = pathlib.Path(".run/chmlfrp_jwt.txt").read_text(encoding="utf-8").strip()
HEADERS = {"Authorization": f"Bearer {JWT}"}
CHALLENGE_DIR = pathlib.Path("ai-backend/frontend/.well-known/acme-challenge")

session = requests.Session()
session.trust_env = False

cert_id = sys.argv[1]

detail = session.get(f"{BASE}/ssl/detail/{cert_id}", headers=HEADERS, timeout=30).json()
data = detail.get("data") or {}
token = data.get("challengeToken", "")
key_auth = data.get("challengeKeyAuthorization", "")
domain = data.get("domains", "").split(",")[0]
print("cert", cert_id, "| domain", domain, "| status", data.get("status"), "| type", data.get("challengeType"))
if not token or not key_auth:
    sys.exit("缺少 challenge 信息，无法放置验证文件")

CHALLENGE_DIR.mkdir(parents=True, exist_ok=True)
target = CHALLENGE_DIR / token
target.write_text(key_auth, encoding="utf-8")
print("written:", target)

url = f"http://{domain}/.well-known/acme-challenge/{token}"
print("check:", url)
try:
    resp = session.get(url, timeout=20)
    print("  ->", resp.status_code, repr(resp.text[:80]))
except Exception as exc:  # noqa: BLE001
    print("  -> fetch failed:", exc)

verify = session.post(f"{BASE}/ssl/verify/{cert_id}", headers=HEADERS, json={}, timeout=60).json()
print("verify:", verify.get("msg"), verify.get("code"))
