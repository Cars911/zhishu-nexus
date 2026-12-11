"""用 lego 自己签 zhishu.owo.lat 的证书（HTTP-01，webroot 走 uvicorn 静态目录），
然后把证书装进本地 nginx（8443 TLS 终结），最后本地验证 https。

为什么不用 chmlfrp 的免费 SSL：它的 /ssl/detail 返回的 privateKey 与 certificate
公钥指纹不一致（key 084f0bc9… vs cert e18b5c78…），nginx 直接报
`SSL_CTX_use_PrivateKey(...) failed ... key values mismatch`。自己持有私钥最稳。

用法：python scripts/https_local.py
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import requests
from cryptography import x509
from cryptography.hazmat.primitives import serialization

ROOT = Path(__file__).resolve().parents[1]
# lego 是续期用的本机工具，不属于运行时代码；统一放 down/tools（不入库），
# 也可用 NEXUS_LEGO_BIN 指向自己的副本。
LEGO = Path(os.environ.get("NEXUS_LEGO_BIN") or (ROOT / "down" / "tools" / "lego.exe"))
LEGO_DATA = ROOT / ".lego"
WEBROOT = ROOT / "ai-backend" / "frontend"
NGINX_DIR = ROOT / ".nginx"
NGINX_EXE = NGINX_DIR / "nginx.exe"
CERTS = NGINX_DIR / "certs"
DOMAIN = "zhishu.owo.lat"
EMAIL = "admin@6i.auxx.cn"


def log(msg: str) -> None:
    print(f"[https] {msg}", flush=True)


def fp(pub) -> str:
    return hashlib.sha256(
        pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    ).hexdigest()[:16]


def check_backend() -> None:
    try:
        r = requests.get("http://127.0.0.1:8000/health", timeout=5, proxies={"http": None, "https": None})
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"后端 8000 没起来：{exc}")
    if r.status_code != 200:
        raise SystemExit(f"后端 /health = {r.status_code}")
    log("后端 8000 在线")


def check_http_tunnel() -> None:
    """HTTP-01 需要公网 80 能取到 .well-known 文件。"""
    url = f"http://{DOMAIN}/health"
    try:
        r = requests.get(url, timeout=15, proxies={"http": None, "https": None})
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"http 隧道不通（{url}）：{exc}\n先把 NEXUSWEB 改回 http 隧道或重启 frpc")
    log(f"HTTP 隧道在线：{url} -> {r.status_code}")


def issue_cert() -> tuple[Path, Path]:
    if not LEGO.exists():
        raise SystemExit(
            f"lego 不存在：{LEGO}\n"
            "从 https://github.com/go-acme/lego/releases 下载 windows_amd64 包，"
            "解压到该路径，或用 NEXUS_LEGO_BIN 指定。"
        )

    cert_dir = LEGO_DATA / "certificates"
    crt = cert_dir / f"{DOMAIN}.crt"
    key = cert_dir / f"{DOMAIN}.key"
    if crt.exists() and key.exists():
        try:
            c = x509.load_pem_x509_certificate(crt.read_text(encoding="utf-8").encode())
            k = serialization.load_pem_private_key(key.read_text(encoding="utf-8").encode(), password=None)
            days = (c.not_valid_after_utc - __import__("datetime").datetime.now(__import__("datetime").timezone.utc)).days
            if fp(k.public_key()) == fp(c.public_key()) and days > 30:
                log(f"复用已有证书（剩 {days} 天），跳过签发")
                return crt, key
        except Exception as exc:  # noqa: BLE001
            log(f"已有证书不可用（{exc}），重新签发")

    cmd = [
        str(LEGO),
        "run",
        "--email", EMAIL,
        "--accept-tos",
        "--server", "https://acme-v02.api.letsencrypt.org/directory",
        "--domains", DOMAIN,
        "--http",
        "--http.webroot", str(WEBROOT),
    ]
    log("调用 lego 签发（HTTP-01）…")
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    tail = "\n".join((proc.stdout or "").splitlines()[-12:])
    log(tail or "(lego 无输出)")
    if proc.returncode != 0:
        raise SystemExit(f"lego 失败 rc={proc.returncode}\n{(proc.stderr or '')[-1200:]}")

    cert_dir = LEGO_DATA / "certificates"
    crt = cert_dir / f"{DOMAIN}.crt"
    key = cert_dir / f"{DOMAIN}.key"
    if not crt.exists() or not key.exists():
        raise SystemExit(f"没找到证书文件：{crt} / {key}")
    return crt, key


def install(crt: Path, key: Path) -> None:
    CERTS.mkdir(parents=True, exist_ok=True)
    cert_pem = crt.read_text(encoding="utf-8")
    issuer = crt.with_suffix(".issuer.crt")
    if issuer.exists():
        cert_pem += "\n" + issuer.read_text(encoding="utf-8")
    key_pem = key.read_text(encoding="utf-8")

    k = serialization.load_pem_private_key(key_pem.encode(), password=None)
    c = x509.load_pem_x509_certificate(cert_pem.encode())
    if fp(k.public_key()) != fp(c.public_key()):
        raise SystemExit("私钥与证书不匹配，拒绝安装")
    log(f"证书校验通过：CN={c.subject.rfc4514_string()} 到期 {c.not_valid_after_utc:%Y-%m-%d}")

    (CERTS / "zhishu.fullchain.pem").write_text(cert_pem, encoding="utf-8")
    (CERTS / "zhishu.key").write_text(key_pem, encoding="utf-8")
    shutil.copy2(crt, CERTS / "zhishu.leaf.pem")


def reload_nginx() -> None:
    conf = ["-p", str(NGINX_DIR), "-c", "conf/nexus.conf"]
    test = subprocess.run([str(NGINX_EXE), *conf, "-t"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if test.returncode != 0:
        raise SystemExit(f"nginx -t 失败：\n{(test.stderr or '')[-1500:]}")
    running = subprocess.run(["tasklist", "/FI", "IMAGENAME eq nginx.exe"], capture_output=True, text=True).stdout
    if "nginx.exe" in running:
        subprocess.run([str(NGINX_EXE), *conf, "-s", "reload"], check=True)
        log("nginx 已 reload")
    else:
        # nginx 在 Windows 上不会自行后台化，subprocess.run 会一直等它退出（曾把父进程挂死 6 分钟）
        subprocess.Popen(
            [str(NGINX_EXE), *conf],
            creationflags=0x00000008 | 0x00000200,  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            close_fds=True,
        )
        time.sleep(2)
        log("nginx 已启动（分离进程）")


def verify_local() -> None:
    for _ in range(10):
        try:
            r = requests.get(
                "https://127.0.0.1:8443/health", timeout=5, verify=False,
                proxies={"http": None, "https": None},
            )
            if r.status_code == 200:
                log(f"本地 https 8443 -> 200（{len(r.content)}B）")
                return
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1)
    raise SystemExit("本地 https://127.0.0.1:8443/health 不通")


def main() -> int:
    check_backend()
    check_http_tunnel()
    crt, key = issue_cert()
    install(crt, key)
    reload_nginx()
    verify_local()
    log("完成：本地 TLS 终结就绪，下一步把 NEXUSWEB 隧道切成 https 并让 frpc 透传 8443")
    return 0


if __name__ == "__main__":
    sys.exit(main())
