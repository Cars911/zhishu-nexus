#!/usr/bin/env python3
# ============================================================
#  crypto.py - 安卓 Termux 客户端（ECDH 密钥交换版）
#  功能：ECDH 协商密钥 → 本地记忆收集 → 压缩 → 分片 → AES-GCM → HMAC → 上传
#  依赖：pip install cryptography requests
# ============================================================
import os
import sys
import json
import gzip
import hmac
import hashlib
import base64
import struct
import time
import uuid
from pathlib import Path

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import (
        Encoding, PublicFormat, load_der_public_key,
    )
except ImportError:
    print("请先安装依赖: pip install cryptography requests")
    sys.exit(1)

try:
    import requests
except ImportError:
    print("请先安装依赖: pip install requests")
    sys.exit(1)

# ============================================================
#  配置
# ============================================================
SERVER_URL = os.getenv("AI_SERVER_URL", "").strip()
if not SERVER_URL:
    try:
        SERVER_URL = Path(__file__).with_name("server_url.txt").read_text(encoding="utf-8").strip()
    except OSError:
        SERVER_URL = ""
SERVER_URL = SERVER_URL.rstrip("/")
CHUNK_SIZE = 256 * 1024  # 256KB
KEY_FILE = Path.home() / ".ai_gateway_key"          # 兼容旧版（可选）
LOCAL_DATA = Path.home() / ".ai_gateway_data.json"
DEVICE_ID_FILE = Path.home() / ".ai_device_id"

# ============================================================
#  常量（与服务端 crypto_core.py 一致）
# ============================================================
MAGIC = b"AIGW"
VERSION = 1
NONCE_SIZE = 12
TAG_SIZE = 16
HMAC_SIZE = 32
KEY_SIZE = 32
HEADER_SIZE = 4 + 1 + 4 + 8 + HMAC_SIZE


# ============================================================
#  ECDH 密钥交换（P-256 / secp256r1）
# ============================================================
def ecdh_client_handshake(token: str) -> tuple[bytes, str]:
    """
    客户端 ECDH 握手：
    1. 生成客户端 P-256 密钥对
    2. POST /v1/context/key-exchange 发送公钥
    3. 接收服务端公钥 + session_id
    4. 计算共享密钥
    返回 (shared_secret, session_id)
    """
    client_privkey = ec.generate_private_key(ec.SECP256R1())
    client_pubkey = client_privkey.public_key().public_bytes(
        Encoding.DER, PublicFormat.SubjectPublicKeyInfo
    )

    headers = {"Authorization": f"Bearer {token}"}
    resp = requests.post(
        f"{SERVER_URL}/v1/context/key-exchange",
        json={"client_pubkey": base64.b64encode(client_pubkey).decode()},
        headers=headers,
        timeout=15,
    )
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"密钥交换失败: {data.get('message')}")

    server_pubkey = load_der_public_key(base64.b64decode(data["server_pubkey"]))
    shared_secret = client_privkey.exchange(ec.ECDH(), server_pubkey)
    return shared_secret, data["session_id"]


# ============================================================
#  密钥派生（HKDF-SHA256，与服务端一致）
# ============================================================
def derive_keys(master_key: bytes):
    enc_key = HKDF(
        algorithm=hashes.SHA256(), length=KEY_SIZE,
        salt=b"aigw-encryption-v1", info=b"archive-encryption-key",
    ).derive(master_key)
    mac_key = HKDF(
        algorithm=hashes.SHA256(), length=KEY_SIZE,
        salt=b"aigw-mac-v1", info=b"archive-mac-key",
    ).derive(master_key)
    return enc_key, mac_key


def encrypt_chunk(enc_key: bytes, plaintext: bytes) -> bytes:
    nonce = os.urandom(NONCE_SIZE)
    aesgcm = AESGCM(enc_key)
    ct = aesgcm.encrypt(nonce, plaintext, None)
    return nonce + ct


def decrypt_chunk(enc_key: bytes, blob: bytes) -> bytes:
    nonce = blob[:NONCE_SIZE]
    ct = blob[NONCE_SIZE:]
    aesgcm = AESGCM(enc_key)
    return aesgcm.decrypt(nonce, ct, None)


def hmac_sha256(mac_key: bytes, data: bytes) -> bytes:
    return hmac.new(mac_key, data, hashlib.sha256).digest()


def build_header(total_chunks: int, mac_key: bytes) -> bytes:
    ts = int(time.time())
    core = MAGIC + bytes([VERSION]) + struct.pack(">I", total_chunks) + struct.pack(">Q", ts)
    return core + hmac_sha256(mac_key, core)


def build_tail(chunk_hmacs: list, mac_key: bytes) -> bytes:
    return hmac_sha256(mac_key, b"".join(chunk_hmacs))


# ============================================================
#  本地数据管理
# ============================================================
def load_local_data() -> dict:
    if LOCAL_DATA.exists():
        return json.loads(LOCAL_DATA.read_text(encoding="utf-8"))
    return {"conversations": [], "memories": [], "user_state": {}}


def save_local_data(data: dict):
    tmp = LOCAL_DATA.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, LOCAL_DATA)


def add_conversation(role: str, content: str, model_used: str = ""):
    data = load_local_data()
    data["conversations"].append({
        "role": role, "content": content, "model_used": model_used,
        "synced": False, "timestamp": int(time.time()),
    })
    save_local_data(data)


def get_pending_items() -> dict:
    data = load_local_data()
    return {
        "conversations": [c for c in data["conversations"] if not c.get("synced")],
        "memories": data.get("memories", []),
        "user_state": data.get("user_state", {}),
    }


def mark_all_synced():
    data = load_local_data()
    for c in data["conversations"]:
        c["synced"] = True
    save_local_data(data)


def get_device_id() -> str:
    if DEVICE_ID_FILE.exists():
        return DEVICE_ID_FILE.read_text().strip()
    dev_id = str(uuid.uuid4())
    DEVICE_ID_FILE.write_text(dev_id)
    return dev_id


# ============================================================
#  电量保护（Termux）
# ============================================================
def get_battery_level() -> int:
    try:
        result = os.popen("termux-battery-status 2>/dev/null").read()
        info = json.loads(result)
        return int(info.get("percentage", 100))
    except Exception:
        return 100


# ============================================================
#  上传（ECDH + /v1/context/save/*）
# ============================================================
def pack_and_upload(token: str, context_name: str = "default") -> dict:
    """
    完整上传流程（ECDH 版）：
    1. ECDH 密钥交换 → shared_secret + session_id
    2. 收集待同步数据 → JSON → gzip → 分片 → AES-GCM → HMAC
    3. POST /v1/context/save/init
    4. 逐片 POST /v1/context/save/chunk
    5. POST /v1/context/save/complete → 补包
    """
    pending = get_pending_items()
    if not pending["conversations"] and not pending["memories"]:
        return {"ok": False, "message": "没有待同步的数据"}

    # 1. ECDH 密钥交换
    shared_secret, session_id = ecdh_client_handshake(token)
    enc_key, mac_key = derive_keys(shared_secret)

    # 2. 序列化 + 压缩 + 分片 + 加密 + HMAC
    plaintext = json.dumps(pending, ensure_ascii=False).encode("utf-8")
    file_hash = hashlib.sha256(plaintext).hexdigest()
    compressed = gzip.compress(plaintext)
    chunks_raw = [compressed[i:i + CHUNK_SIZE] for i in range(0, len(compressed), CHUNK_SIZE)]
    if not chunks_raw:
        chunks_raw = [b""]

    total_chunks = len(chunks_raw)
    chunks = []
    chunk_hmacs = []
    for idx, raw in enumerate(chunks_raw):
        encrypted = encrypt_chunk(enc_key, raw)
        chmac = hmac_sha256(mac_key, encrypted)
        chunks.append({"index": idx, "data": encrypted})
        chunk_hmacs.append(chmac)

    header = build_header(total_chunks, mac_key)
    tail = build_tail(chunk_hmacs, mac_key)
    archive_id = f"arch_{int(time.time())}_{uuid.uuid4().hex[:8]}"

    headers = {"Authorization": f"Bearer {token}"}

    # 3. init
    init_resp = requests.post(
        f"{SERVER_URL}/v1/context/save/init",
        json={
            "session_id": session_id,
            "archive_id": archive_id,
            "total_chunks": total_chunks,
            "chunk_hmacs": [h.hex() for h in chunk_hmacs],
            "file_hash": file_hash,
            "header": base64.b64encode(header).decode(),
            "tail": base64.b64encode(tail).decode(),
        },
        headers=headers, timeout=15,
    )
    init_data = init_resp.json()
    if not init_data.get("ok"):
        return {"ok": False, "message": init_data.get("message", "init 失败")}

    print(f"[OK] ECDH 会话已建立: {session_id[:16]}...  共 {total_chunks} 片")

    # 4. 上传分片
    for chunk in chunks:
        requests.post(
            f"{SERVER_URL}/v1/context/save/chunk",
            json={
                "session_id": session_id,
                "archive_id": archive_id,
                "chunk_index": chunk["index"],
                "data": base64.b64encode(chunk["data"]).decode(),
            },
            headers=headers, timeout=30,
        )

    # 5. complete + 补包
    for attempt in range(6):
        resp = requests.post(
            f"{SERVER_URL}/v1/context/save/complete",
            json={"session_id": session_id, "archive_id": archive_id, "context_name": context_name},
            headers=headers, timeout=15,
        )
        result = resp.json()
        if result.get("ok"):
            mark_all_synced()
            return {"ok": True, "message": "上传成功，数据已同步"}
        if result.get("retry"):
            missing = result.get("missing_chunks", [])
            print(f"[重试 {attempt+1}/5] 补传分片: {missing}")
            for idx in missing:
                requests.post(
                    f"{SERVER_URL}/v1/context/save/chunk",
                    json={
                        "session_id": session_id,
                        "archive_id": archive_id,
                        "chunk_index": idx,
                        "data": base64.b64encode(chunks[idx]["data"]).decode(),
                    },
                    headers=headers, timeout=30,
                )
            continue
        return {"ok": False, "message": result.get("message", "上传失败")}

    return {"ok": False, "message": "超过最大重试次数"}


# ============================================================
#  下载（ECDH + /v1/context/load）
# ============================================================
def download_and_decrypt(token: str, context_name: str = "default") -> dict:
    """
    完整下载流程（ECDH 版）：
    1. ECDH 密钥交换 → shared_secret + session_id
    2. POST /v1/context/load → 获取加密分片
    3. 校验 HMAC → 解密 → gzip 解压 → JSON
    返回明文数据 dict
    """
    # 1. ECDH
    shared_secret, session_id = ecdh_client_handshake(token)
    enc_key, mac_key = derive_keys(shared_secret)

    # 2. 请求加载
    headers = {"Authorization": f"Bearer {token}"}
    resp = requests.post(
        f"{SERVER_URL}/v1/context/load",
        json={"session_id": session_id, "context_name": context_name},
        headers=headers, timeout=30,
    )
    data = resp.json()
    if not data.get("ok"):
        return {"ok": False, "message": data.get("message", "加载失败")}

    # 3. 解码分片
    header = base64.b64decode(data["header"])
    chunks_data = [base64.b64decode(c) for c in data["chunks"]]
    tail = base64.b64decode(data["tail"])

    # 4. 校验尾部 HMAC
    chunk_hmacs = [hmac_sha256(mac_key, ct) for ct in chunks_data]
    expected_tail = build_tail(chunk_hmacs, mac_key)
    if tail != expected_tail:
        return {"ok": False, "message": "尾部 HMAC 校验失败"}

    # 5. 解密 + 解压
    decrypted = b"".join(decrypt_chunk(enc_key, ct) for ct in chunks_data)
    plaintext = gzip.decompress(decrypted)
    return {"ok": True, "data": json.loads(plaintext)}


# ============================================================
#  登录
# ============================================================
def login() -> tuple[str, str]:
    started = requests.post(
        f"{SERVER_URL}/v1/sso/device/start",
        json={"client_id": "android"},
        timeout=15,
    )
    started.raise_for_status()
    device = started.json()
    if not device.get("ok"):
        raise RuntimeError(device.get("detail") or "无法启动统一登录")

    verification_url = (
        f"{device['verification_uri']}?client_id=android"
        f"&user_code={device['user_code']}"
    )
    print(f"请在浏览器完成统一登录：\n{verification_url}")
    print(f"设备代码：{device['user_code']}（10 分钟内有效）")
    try:
        import subprocess

        subprocess.run(["termux-open-url", verification_url], check=False)
    except FileNotFoundError:
        pass

    interval = int(device.get("interval", 5))
    expires_at = time.time() + int(device.get("expires_in", 600))
    while time.time() < expires_at:
        time.sleep(interval)
        response = requests.post(
            f"{SERVER_URL}/v1/sso/device/token",
            json={"client_id": "android", "device_code": device["device_code"]},
            timeout=15,
        )
        response.raise_for_status()
        result = response.json()
        if result.get("status") == "approved" and result.get("token"):
            print(f"[OK] 登录成功: {result['username']}")
            return result["token"], result["username"]
        if result.get("status") == "expired_token":
            raise RuntimeError("设备登录已过期，请重新运行 python crypto.py login")
        if result.get("status") == "slow_down":
            interval = max(interval, int(result.get("interval", 5)))
        print("等待浏览器授权…")
    raise RuntimeError("设备登录已过期，请重新运行 python crypto.py login")


# ============================================================
#  主入口
# ============================================================
def main():
    if not SERVER_URL:
        raise SystemExit("服务器地址未配置，请重新运行 Android 设置脚本。")
    if len(sys.argv) < 2:
        print("用法:")
        print("  python crypto.py login              # 登录获取 token")
        print("  python crypto.py sync <token>       # ECDH 加密同步本地数据")
        print("  python crypto.py load <token>       # ECDH 下载并解密存档")
        print("  python crypto.py add <role> <text>  # 添加本地对话")
        print("  python crypto.py status             # 查看待同步数量")
        sys.exit(0)

    cmd = sys.argv[1]

    if cmd == "login":
        token, username = login()
        print(f"用户: {username}")
        print(f"Token: {token}")

    elif cmd == "sync":
        if len(sys.argv) < 3:
            print("请提供 token"); sys.exit(1)
        result = pack_and_upload(sys.argv[2])
        print(f"结果: {result}")

    elif cmd == "load":
        if len(sys.argv) < 3:
            print("请提供 token"); sys.exit(1)
        result = download_and_decrypt(sys.argv[2])
        if result["ok"]:
            print(json.dumps(result["data"], ensure_ascii=False, indent=2))
        else:
            print(f"失败: {result['message']}")

    elif cmd == "add":
        if len(sys.argv) < 4:
            print("用法: python crypto.py add <role> <text>"); sys.exit(1)
        add_conversation(sys.argv[2], sys.argv[3])
        print("[OK] 对话已添加到本地")

    elif cmd == "status":
        pending = get_pending_items()
        print(f"待同步对话: {len(pending['conversations'])}")
        print(f"待同步记忆: {len(pending['memories'])}")


if __name__ == "__main__":
    main()
