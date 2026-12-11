# ============================================================
#  crypto_core.py - 加密传输核心
#  AES-256-GCM 加密 + HKDF 密钥派生 + HMAC-SHA256 三重校验
# ============================================================
import os
import hmac
import hashlib
import struct
import time
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (
    Encoding, PublicFormat, load_der_public_key
)

# ============================================================
#  常量
# ============================================================
MAGIC = b"AIGW"          # 魔数标识
VERSION = 1              # 协议版本
CHUNK_SIZE = 256 * 1024  # 256KB 分片
NONCE_SIZE = 12          # GCM nonce
TAG_SIZE = 16            # GCM tag
HMAC_SIZE = 32           # HMAC-SHA256
KEY_SIZE = 32            # AES-256

# 头部结构：magic(4) + version(1) + total_chunks(4) + timestamp(8) + hmac(32) = 49
HEADER_SIZE = 4 + 1 + 4 + 8 + HMAC_SIZE
# 尾部：整体 HMAC(32)
TAIL_SIZE = HMAC_SIZE


# ============================================================
#  密钥派生（HKDF-SHA256）
# ============================================================
def derive_keys(master_key: bytes) -> tuple[bytes, bytes]:
    """
    从主密钥派生两个子密钥：
    - enc_key: AES-256-GCM 加密密钥
    - mac_key: HMAC-SHA256 签名密钥
    """
    if len(master_key) < 32:
        raise ValueError("主密钥长度不足，至少需要 32 字节")

    # 派生加密密钥
    enc_key = HKDF(
        algorithm=hashes.SHA256(),
        length=KEY_SIZE,
        salt=b"aigw-encryption-v1",
        info=b"archive-encryption-key",
    ).derive(master_key)

    # 派生签名密钥
    mac_key = HKDF(
        algorithm=hashes.SHA256(),
        length=KEY_SIZE,
        salt=b"aigw-mac-v1",
        info=b"archive-mac-key",
    ).derive(master_key)

    return enc_key, mac_key


# ============================================================
#  ECDH 密钥交换（P-256 / secp256r1）
#  客户端和服务端各自生成临时密钥对，交换公钥后计算共享密钥
#  共享密钥经 HKDF 派生为 enc_key + mac_key
# ============================================================
def ecdh_server_handshake(client_pubkey_der: bytes) -> tuple[bytes, bytes]:
    """
    服务端 ECDH 握手：
    - 生成服务端临时 P-256 密钥对
    - 加载客户端公钥
    - 计算 ECDH 共享密钥
    返回 (server_pubkey_der, shared_secret)
    """
    server_privkey = ec.generate_private_key(ec.SECP256R1())
    server_pubkey = server_privkey.public_key().public_bytes(
        Encoding.DER, PublicFormat.SubjectPublicKeyInfo
    )

    client_pubkey = load_der_public_key(client_pubkey_der)
    shared_secret = server_privkey.exchange(ec.ECDH(), client_pubkey)

    return server_pubkey, shared_secret


def derive_keys_from_ecdh(shared_secret: bytes) -> tuple[bytes, bytes]:
    """从 ECDH 共享密钥派生 enc_key + mac_key（与 derive_keys 相同的 HKDF 参数）"""
    return derive_keys(shared_secret)


# ============================================================
#  AES-GCM 加解密
# ============================================================
def encrypt_chunk(enc_key: bytes, plaintext: bytes, nonce: bytes = None) -> bytes:
    """加密单个分片，返回 nonce + ciphertext + tag。
    若指定 nonce（存储加密场景），则使用该 nonce。"""
    if nonce is None:
        nonce = os.urandom(NONCE_SIZE)
    aesgcm = AESGCM(enc_key)
    ct = aesgcm.encrypt(nonce, plaintext, None)
    return nonce + ct  # ct 已包含 tag


def decrypt_chunk(enc_key: bytes, blob: bytes, nonce: bytes = None) -> bytes:
    """解密单个分片。
    若指定 nonce（存储加密场景，nonce 已单独存储），则 blob 不含 nonce 前缀。"""
    if nonce is None:
        if len(blob) < NONCE_SIZE + TAG_SIZE:
            raise ValueError("密文过短")
        nonce = blob[:NONCE_SIZE]
        ct = blob[NONCE_SIZE:]
    else:
        ct = blob
    aesgcm = AESGCM(enc_key)
    return aesgcm.decrypt(nonce, ct, None)


# ============================================================
#  HMAC 三重校验
# ============================================================
def hmac_sha256(mac_key: bytes, data: bytes) -> bytes:
    """计算 HMAC-SHA256"""
    return hmac.new(mac_key, data, hashlib.sha256).digest()


def build_header(total_chunks: int, mac_key: bytes) -> bytes:
    """
    构建头部：magic + version + total_chunks + timestamp + hmac
    HMAC 覆盖前 17 字节（magic+version+total_chunks+timestamp）
    """
    ts = int(time.time())
    header_core = MAGIC + bytes([VERSION]) + struct.pack(">I", total_chunks) + struct.pack(">Q", ts)
    header_hmac = hmac_sha256(mac_key, header_core)
    return header_core + header_hmac


def verify_header(header: bytes, mac_key: bytes) -> tuple[bool, int, int]:
    """
    校验头部，返回 (是否有效, total_chunks, timestamp)
    """
    if len(header) != HEADER_SIZE:
        return False, 0, 0
    if header[:4] != MAGIC:
        return False, 0, 0
    if header[4] != VERSION:
        return False, 0, 0

    header_core = header[:17]
    expected_hmac = hmac_sha256(mac_key, header_core)
    actual_hmac = header[17:17 + HMAC_SIZE]

    if not hmac.compare_digest(expected_hmac, actual_hmac):
        return False, 0, 0

    total_chunks = struct.unpack(">I", header[5:9])[0]
    timestamp = struct.unpack(">Q", header[9:17])[0]
    return True, total_chunks, timestamp


def build_tail(chunk_hmacs: list[bytes], mac_key: bytes) -> bytes:
    """
    构建尾部：对所有分片 HMAC 拼接后再计算整体 HMAC
    """
    concatenated = b"".join(chunk_hmacs)
    return hmac_sha256(mac_key, concatenated)


def verify_tail(tail: bytes, chunk_hmacs: list[bytes], mac_key: bytes) -> bool:
    """校验尾部 HMAC"""
    expected = build_tail(chunk_hmacs, mac_key)
    return hmac.compare_digest(expected, tail)


# ============================================================
#  分片打包 / 解包
# ============================================================
def pack_archive(plaintext: bytes, master_key: bytes) -> dict:
    """
    客户端打包完整流程：
    1. 压缩（gzip）
    2. 按 256KB 切片
    3. 每片 AES-GCM 加密
    4. 每片计算 HMAC（中部校验）
    5. 构建头部和尾部
    返回 { header, chunks: [{index, data, hmac}], tail, total_chunks }
    """
    import gzip

    enc_key, mac_key = derive_keys(master_key)

    # 1. gzip 压缩
    compressed = gzip.compress(plaintext)

    # 2. 分片
    chunks_raw = [
        compressed[i:i + CHUNK_SIZE]
        for i in range(0, len(compressed), CHUNK_SIZE)
    ]
    if not chunks_raw:
        chunks_raw = [b""]

    total_chunks = len(chunks_raw)

    # 3 & 4. 加密 + HMAC
    chunks = []
    chunk_hmacs = []
    for idx, raw in enumerate(chunks_raw):
        encrypted = encrypt_chunk(enc_key, raw)
        chunk_hmac = hmac_sha256(mac_key, encrypted)
        chunks.append({
            "index": idx,
            "data": encrypted,
            "hmac": chunk_hmac,
        })
        chunk_hmacs.append(chunk_hmac)

    # 5. 头部 + 尾部
    header = build_header(total_chunks, mac_key)
    tail = build_tail(chunk_hmacs, mac_key)

    return {
        "header": header,
        "chunks": chunks,
        "tail": tail,
        "total_chunks": total_chunks,
    }


def unpack_archive(
    header: bytes,
    chunks_data: list[bytes],  # 按 index 排序的密文列表
    tail: bytes,
    master_key: bytes,
) -> bytes:
    """
    服务端解包完整流程：
    1. 校验头部 HMAC
    2. 校验每片 HMAC（中部）
    3. 校验尾部 HMAC
    4. 解密每片
    5. 拼接 + gzip 解压
    """
    import gzip

    enc_key, mac_key = derive_keys(master_key)

    # 1. 头部校验
    ok, total_chunks, ts = verify_header(header, mac_key)
    if not ok:
        raise ValueError("头部校验失败：HMAC 不匹配或协议版本错误")

    if len(chunks_data) != total_chunks:
        raise ValueError(f"分片数量不匹配：期望 {total_chunks}，实际 {len(chunks_data)}")

    # 2. 每片 HMAC 校验
    chunk_hmacs = []
    for idx, ct in enumerate(chunks_data):
        expected_hmac = hmac_sha256(mac_key, ct)
        chunk_hmacs.append(expected_hmac)

    # 3. 尾部校验
    if not verify_tail(tail, chunk_hmacs, mac_key):
        raise ValueError("尾部校验失败：整体 HMAC 不匹配")

    # 4. 解密
    decrypted_parts = []
    for idx, ct in enumerate(chunks_data):
        try:
            plain = decrypt_chunk(enc_key, ct)
            decrypted_parts.append(plain)
        except Exception:
            raise ValueError(f"第 {idx} 片解密失败：认证标签不匹配")

    # 5. 拼接 + 解压
    compressed = b"".join(decrypted_parts)
    try:
        return gzip.decompress(compressed)
    except Exception:
        raise ValueError("gzip 解压失败：数据可能已损坏")


# ============================================================
#  工具函数
# ============================================================
def generate_master_key() -> bytes:
    """生成 32 字节随机主密钥"""
    return os.urandom(32)


def key_to_hex(key: bytes) -> str:
    return key.hex()


def hex_to_key(hex_str: str) -> bytes:
    return bytes.fromhex(hex_str)


def compute_file_hash(data: bytes) -> str:
    """计算文件整体 SHA-256（用于 init 阶段声明）"""
    return hashlib.sha256(data).hexdigest()
