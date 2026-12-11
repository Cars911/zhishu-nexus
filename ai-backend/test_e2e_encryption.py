# ============================================================
#  端到端加密流程测试（模拟客户端 + 服务端）
#  验证：ECDH 密钥交换 → 打包 → 上传 → 服务端解密 → 存储密钥再加密 → 出库解密 → 网络密钥再加密 → 客户端解包
# ============================================================
import sys
import os
import json
import gzip
import hashlib

sys.path.insert(0, os.path.dirname(__file__))
import crypto_core
import archive_handler

# 模拟数据：对话上下文 JSON
test_context = {
    "conversations": [
        {"role": "user", "content": "你好，介绍一下你自己"},
        {"role": "assistant", "content": "我是AI助手，可以帮你回答问题"},
    ],
    "memories": [{"content": "用户喜欢技术话题", "importance": 0.8}],
    "user_state": {"persona": "友好助手", "settings": {"temperature": 0.7}},
}

print("=" * 60)
print("【步骤1】ECDH 密钥交换（模拟）")
print("=" * 60)

# 客户端生成 ECDH 密钥对
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (
    Encoding, PublicFormat, load_der_public_key
)

client_priv = ec.generate_private_key(ec.SECP256R1())
client_pub_der = client_priv.public_key().public_bytes(
    Encoding.DER, PublicFormat.SubjectPublicKeyInfo
)

# 服务端处理：生成临时密钥对，计算共享密钥
server_pub_der, server_shared = crypto_core.ecdh_server_handshake(client_pub_der)

# 客户端计算共享密钥
server_pub = load_der_public_key(server_pub_der)
client_shared = client_priv.exchange(ec.ECDH(), server_pub)

assert client_shared == server_shared, "共享密钥不一致！"
print(f"✓ 客户端共享密钥 == 服务端共享密钥 ({len(client_shared)} 字节)")

# 双方派生密钥
client_enc, client_mac = crypto_core.derive_keys(client_shared)
server_enc, server_mac = crypto_core.derive_keys(server_shared)
assert client_enc == server_enc and client_mac == server_mac
print("✓ 双方派生的 enc_key / mac_key 一致")

print()
print("=" * 60)
print("【步骤2】客户端打包（gzip + 分片 + AES-GCM + HMAC）")
print("=" * 60)

plaintext = json.dumps(test_context, ensure_ascii=False).encode("utf-8")
print(f"明文大小: {len(plaintext)} 字节")

# 模拟客户端 pack
compressed = gzip.compress(plaintext)
chunk_size = 256 * 1024
chunks_raw = [compressed[i:i+chunk_size] for i in range(0, len(compressed), chunk_size)]
if not chunks_raw:
    chunks_raw = [b""]

total = len(chunks_raw)
chunk_data = []
chunk_hmacs = []
for raw in chunks_raw:
    enc = crypto_core.encrypt_chunk(client_enc, raw)
    ch = crypto_core.hmac_sha256(client_mac, enc)
    chunk_data.append(enc)
    chunk_hmacs.append(ch.hex())

header = crypto_core.build_header(total, client_mac)
tail = crypto_core.build_tail([bytes.fromhex(h) for h in chunk_hmacs], client_mac)
file_hash = hashlib.sha256(plaintext).hexdigest()

print(f"压缩后: {len(compressed)} 字节, 分片数: {total}")
print(f"头部: {len(header)} 字节, 尾部: {len(tail)} 字节")
print(f"file_hash: {file_hash[:16]}...")

print()
print("=" * 60)
print("【步骤3】服务端：校验 → 用网络密钥解密 → 用存储密钥再加密入库")
print("=" * 60)

STORAGE_KEY = os.urandom(32)

# 服务端用网络密钥解密
decrypted_parts = []
for enc in chunk_data:
    decrypted_parts.append(crypto_core.decrypt_chunk(server_enc, enc))
decompressed = gzip.decompress(b"".join(decrypted_parts))
assert decompressed == plaintext
print("✓ 服务端解密 + 解压后与原始明文一致")

# 服务端用存储密钥重新加密（模拟入库）
storage_enc, _ = crypto_core.derive_keys(STORAGE_KEY)
# encrypt_chunk 返回 nonce + ct，nonce 包含在 blob 中
stored_blob = crypto_core.encrypt_chunk(storage_enc, plaintext)
iv = stored_blob[:12]
print(f"✓ 已用存储密钥加密入库 (blob={len(stored_blob)} 字节)")

print()
print("=" * 60)
print("【步骤4】服务端：出库解密 → 用网络密钥再加密 → 分片下发")
print("=" * 60)

# 出库：用存储密钥解密（从 blob 中提取 nonce）
retrieved = crypto_core.decrypt_chunk(storage_enc, stored_blob)
assert retrieved == plaintext
print("✓ 出库解密成功")

# 用网络密钥重新打包下发
re_compressed = gzip.compress(retrieved)
re_chunks_raw = [re_compressed[i:i+chunk_size] for i in range(0, len(re_compressed), chunk_size)]
if not re_chunks_raw:
    re_chunks_raw = [b""]

re_chunks = []
re_hmacs = []
for raw in re_chunks_raw:
    enc = crypto_core.encrypt_chunk(server_enc, raw)
    re_chunks.append(enc)
    re_hmacs.append(crypto_core.hmac_sha256(server_mac, enc).hex())

re_header = crypto_core.build_header(len(re_chunks), server_mac)
re_tail = crypto_core.build_tail([bytes.fromhex(h) for h in re_hmacs], server_mac)

print(f"✓ 重新打包: {len(re_chunks)} 片")

print()
print("=" * 60)
print("【步骤5】客户端：接收 → 校验 → 解密 → 解压 → 还原 JSON")
print("=" * 60)

# 客户端解包
hv_ok, hv_total, _ = crypto_core.verify_header(re_header, client_mac)
assert hv_ok, "头部校验失败"
assert hv_total == len(re_chunks)

# 每片 HMAC + 尾部校验
client_hmacs = [crypto_core.hmac_sha256(client_mac, c) for c in re_chunks]
client_hmacs_hex = [h.hex() for h in client_hmacs]
assert client_hmacs_hex == re_hmacs, "分片 HMAC 不匹配"

expected_tail = crypto_core.build_tail(client_hmacs, client_mac)
assert expected_tail == re_tail, "尾部 HMAC 不匹配"
print("✓ 三重校验通过（头部 + 分片 + 尾部）")

# 解密
dec_parts = [crypto_core.decrypt_chunk(client_enc, c) for c in re_chunks]
final_plaintext = gzip.decompress(b"".join(dec_parts))
assert final_plaintext == plaintext

# 解析 JSON
restored = json.loads(final_plaintext.decode("utf-8"))
print(f"✓ 还原对话上下文成功！包含 {len(restored['conversations'])} 条对话")
print(f"  - 用户: {restored['conversations'][0]['content']}")
print(f"  - AI: {restored['conversations'][1]['content']}")

print()
print("=" * 60)
print("🎉 端到端加密流程全部通过！")
print("=" * 60)
