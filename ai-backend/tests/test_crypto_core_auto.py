"""自动生成的单元测试：crypto_core.py

仅做单元测试，不修改任何业务代码。
覆盖密钥派生、AES-GCM 加解密往返、HMAC 头部/尾部校验、完整 pack/unpack 往返，
以及 ECDH 握手、密钥编解码、文件哈希工具函数。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import crypto_core


def test_derive_keys_deterministic():
    key = os.urandom(32)
    e1, m1 = crypto_core.derive_keys(key)
    e2, m2 = crypto_core.derive_keys(key)
    assert e1 == e2
    assert m1 == m2
    assert e1 != m1  # 加密与签名密钥应不同


def test_derive_keys_rejects_short_key():
    with pytest.raises(ValueError):
        crypto_core.derive_keys(b"short")


def test_encrypt_decrypt_roundtrip():
    enc_key, _ = crypto_core.derive_keys(os.urandom(32))
    pt = b"secret message with \xff bytes"
    blob = crypto_core.encrypt_chunk(enc_key, pt)
    assert crypto_core.decrypt_chunk(enc_key, blob) == pt


def test_decrypt_with_explicit_nonce():
    enc_key, _ = crypto_core.derive_keys(os.urandom(32))
    nonce = os.urandom(12)
    # encrypt_chunk 总是返回 nonce+ct；显式 nonce 场景下 caller 自行剥离前缀
    full = crypto_core.encrypt_chunk(enc_key, b"payload", nonce=nonce)
    ct = full[12:]
    assert crypto_core.decrypt_chunk(enc_key, ct, nonce=nonce) == b"payload"


def test_decrypt_wrong_key_fails():
    e1, _ = crypto_core.derive_keys(os.urandom(32))
    e2, _ = crypto_core.derive_keys(os.urandom(32))
    blob = crypto_core.encrypt_chunk(e1, b"data")
    with pytest.raises(Exception):
        crypto_core.decrypt_chunk(e2, blob)


def test_hmac_and_header_tail():
    _, mac_key = crypto_core.derive_keys(os.urandom(32))
    header = crypto_core.build_header(3, mac_key)
    ok, total, ts = crypto_core.verify_header(header, mac_key)
    assert ok is True
    assert total == 3
    assert ts > 0

    chunks = [b"a", b"b", b"c"]
    hmacs = [crypto_core.hmac_sha256(mac_key, c) for c in chunks]
    tail = crypto_core.build_tail(hmacs, mac_key)
    assert crypto_core.verify_tail(tail, hmacs, mac_key) is True

    # 篡改任一 HMAC 应使尾部校验失败
    bad = list(hmacs)
    bad[0] = b"\x00" * 32
    assert crypto_core.verify_tail(tail, bad, mac_key) is False


def test_verify_header_rejects_tampered():
    _, mac_key = crypto_core.derive_keys(os.urandom(32))
    header = bytearray(crypto_core.build_header(2, mac_key))
    header[0] ^= 0xFF  # 破坏 magic
    ok, _, _ = crypto_core.verify_header(bytes(header), mac_key)
    assert ok is False


def test_pack_unpack_roundtrip():
    master = os.urandom(32)
    plaintext = b'{"conversations": [], "memories": [], "user_state": {}}'
    packed = crypto_core.pack_archive(plaintext, master)
    # 模拟分片以密文列表形式传输
    chunks_data = [c["data"] for c in packed["chunks"]]
    recovered = crypto_core.unpack_archive(
        header=packed["header"],
        chunks_data=chunks_data,
        tail=packed["tail"],
        master_key=master,
    )
    assert recovered == plaintext


def test_unpack_rejects_wrong_key():
    master = os.urandom(32)
    other = os.urandom(32)
    plaintext = b"hello archive"
    packed = crypto_core.pack_archive(plaintext, master)
    chunks_data = [c["data"] for c in packed["chunks"]]
    with pytest.raises(ValueError):
        crypto_core.unpack_archive(
            header=packed["header"],
            chunks_data=chunks_data,
            tail=packed["tail"],
            master_key=other,
        )


def test_unpack_rejects_tampered_chunk():
    master = os.urandom(32)
    plaintext = b"integrity check"
    packed = crypto_core.pack_archive(plaintext, master)
    chunks_data = [c["data"] for c in packed["chunks"]]
    # 篡改第一个分片
    chunks_data[0] = bytes(chunks_data[0][:-1]) + bytes([chunks_data[0][-1] ^ 0xFF])
    with pytest.raises(ValueError):
        crypto_core.unpack_archive(
            header=packed["header"],
            chunks_data=chunks_data,
            tail=packed["tail"],
            master_key=master,
        )


def test_ecdh_handshake():
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    client_priv = ec.generate_private_key(ec.SECP256R1())
    client_pub = client_priv.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)

    server_pub, shared = crypto_core.ecdh_server_handshake(client_pub)
    server_public_key = crypto_core.load_der_public_key(server_pub)
    client_shared = client_priv.exchange(ec.ECDH(), server_public_key)

    # 双方应得到相同的共享密钥
    assert shared == client_shared
    e1, m1 = crypto_core.derive_keys_from_ecdh(shared)
    e2, m2 = crypto_core.derive_keys_from_ecdh(client_shared)
    assert e1 == e2 and m1 == m2


def test_master_key_hex_roundtrip():
    key = crypto_core.generate_master_key()
    assert len(key) == 32
    hexed = crypto_core.key_to_hex(key)
    assert crypto_core.hex_to_key(hexed) == key


def test_compute_file_hash():
    h = crypto_core.compute_file_hash(b"abc")
    import hashlib
    assert h == hashlib.sha256(b"abc").hexdigest()
