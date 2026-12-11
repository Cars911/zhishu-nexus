# ============================================================
#  archive_handler.py - 存档上传处理
#  流程：init → chunk(并发) → complete → 补包(≤5次) → 合并入库
#  安全：HMAC 三重校验（头部/中部/尾部）+ AES-GCM 解密
# ============================================================
import base64
import hashlib
import hmac
import json
import os
import re
import time
from pathlib import Path
from typing import Optional

import crypto_core
import database
from path_safety import PathTraversalError, resolve_within

ARCHIVE_TMP = Path(__file__).parent / "archive_tmp"
ARCHIVE_TMP.mkdir(exist_ok=True)

MAX_RETRY = 5  # 补包熔断上限

# 内存中的会话状态（重启丢失，客户端可通过 status 接口恢复）
_sessions: dict[str, dict] = {}

# archive_id 白名单：只允许安全字符，杜绝路径穿越/任意目录写入
_ARCHIVE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
_SESSION_TTL_SECONDS = 2 * 60 * 60  # 会话最长保留 2 小时


def _validate_archive_id(archive_id: str) -> None:
    if not isinstance(archive_id, str) or not _ARCHIVE_ID_PATTERN.fullmatch(archive_id):
        raise ArchiveError("archive_id 不合法（只允许 6-64 位字母、数字、下划线、短横线）")


def _prune_sessions() -> None:
    """清理过期会话，避免内存与临时目录无限增长。"""
    now = int(time.time())
    expired = [aid for aid, sess in _sessions.items() if now - sess.get("created_at", now) > _SESSION_TTL_SECONDS]
    for aid in expired:
        _cleanup_session(aid)


class ArchiveError(Exception):
    pass


# ============================================================
#  会话管理
# ============================================================
def init_session(archive_id: str, total_chunks: int,
                 chunk_hmacs: list[str], file_hash: str,
                 header_b64: str, tail_b64: str,
                 user_id: str, device_id: str) -> dict:
    """
    初始化存档会话。
    chunk_hmacs: 每片密文的 HMAC（hex）列表
    header_b64: 头部 base64
    tail_b64: 尾部 base64
    """
    # 基本校验
    if total_chunks <= 0 or total_chunks > 10000:
        raise ArchiveError("分片数量不合法")
    if len(chunk_hmacs) != total_chunks:
        raise ArchiveError("HMAC 列表与分片数量不匹配")
    if not archive_id:
        raise ArchiveError("archive_id 不合法")
    _validate_archive_id(archive_id)

    # 解码头部和尾部
    try:
        header = base64.b64decode(header_b64)
        tail = base64.b64decode(tail_b64)
    except Exception:
        raise ArchiveError("头部或尾部 base64 解码失败")

    # 创建临时目录：白名单 + 统一路径基线（resolve + Base Directory 边界判定）
    _prune_sessions()
    try:
        session_dir = resolve_within(ARCHIVE_TMP, archive_id)
    except PathTraversalError as exc:
        raise ArchiveError("archive_id 不合法") from exc
    session_dir.mkdir(parents=True, exist_ok=True)

    # 存入数据库
    if not database.create_archive(archive_id, user_id, device_id, total_chunks, file_hash):
        raise ArchiveError("archive_id 已存在，请使用新的归档 ID")

    _sessions[archive_id] = {
        "total_chunks": total_chunks,
        "chunk_hmacs": chunk_hmacs,   # hex 字符串列表
        "file_hash": file_hash,
        "header": header,
        "tail": tail,
        "received": set(),
        "retry_count": 0,
        "dir": session_dir,
        "user_id": user_id,
        "device_id": device_id,
        "created_at": int(time.time()),
    }

    return {
        "ok": True,
        "archive_id": archive_id,
        "total_chunks": total_chunks,
        "message": "存档会话已创建，请上传分片",
    }


# ============================================================
#  分片接收
# ============================================================
def receive_chunk(archive_id: str, chunk_index: int,
                  data_b64: str, master_key: bytes,
                  user_id: Optional[str] = None) -> dict:
    """
    接收单个分片，校验 HMAC（中部校验）后落盘。
    user_id 非空时校验存档归属，防止越权写入他人存档。
    """
    if archive_id not in _sessions:
        raise ArchiveError("存档会话不存在")

    session = _sessions[archive_id]
    if user_id is not None and session.get("user_id") != user_id:
        raise ArchiveError("无权操作该存档")

    if chunk_index < 0 or chunk_index >= session["total_chunks"]:
        raise ArchiveError(f"分片索引越界: {chunk_index}")

    if chunk_index in session["received"]:
        return {"ok": True, "duplicated": True, "message": "该分片已接收"}

    # 解码
    try:
        raw = base64.b64decode(data_b64)
    except Exception:
        raise ArchiveError("base64 解码失败")

    # HMAC 校验（中部校验）
    _, mac_key = crypto_core.derive_keys(master_key)
    actual_hmac = crypto_core.hmac_sha256(mac_key, raw).hex()
    expected_hmac = session["chunk_hmacs"][chunk_index]

    if not hmac.compare_digest(actual_hmac, expected_hmac):
        raise ArchiveError(f"第 {chunk_index} 片 HMAC 校验失败")

    # 落盘（原子写）
    chunk_file = session["dir"] / f"chunk_{chunk_index:04d}.bin"
    tmp_file = chunk_file.with_suffix(".tmp")
    tmp_file.write_bytes(raw)
    os.replace(tmp_file, chunk_file)

    session["received"].add(chunk_index)

    return {
        "ok": True,
        "received": len(session["received"]),
        "total": session["total_chunks"],
        "message": f"分片 {chunk_index} 接收成功",
    }


# ============================================================
#  完成校验 + 补包
# ============================================================
def complete_archive(archive_id: str, master_key: bytes,
                     user_id: Optional[str] = None) -> dict:
    """
    客户端声明上传完成。
    - 检查所有片是否齐全
    - 齐全 → 合并、三重校验、解密解压、入库
    - 缺失 → 返回缺失列表，重试计数 +1（>5 次熔断）
    """
    if archive_id not in _sessions:
        raise ArchiveError("存档会话不存在")

    session = _sessions[archive_id]
    if user_id is not None and session.get("user_id") != user_id:
        raise ArchiveError("无权操作该存档")
    total = session["total_chunks"]
    received = session["received"]

    missing = [i for i in range(total) if i not in received]

    if missing:
        session["retry_count"] += 1

        if session["retry_count"] > MAX_RETRY:
            # 熔断：人工介入
            database.update_archive_status(archive_id, "failed")
            _cleanup_session(archive_id)
            return {
                "ok": False,
                "status": "failed",
                "reason": "超过最大重试次数",
                "archive_id": archive_id,
                "missing": missing,
                "retry_count": session["retry_count"],
                "message": "上传失败，请联系管理员",
            }

        return {
            "ok": False,
            "status": "need_retry",
            "archive_id": archive_id,
            "missing": missing,
            "retry_count": session["retry_count"],
            "message": f"缺少 {len(missing)} 个分片，请补传后重试",
        }

    # 所有片齐全 → 合并校验
    try:
        plaintext = _merge_and_verify(session, master_key)
    except ArchiveError as e:
        database.update_archive_status(archive_id, "failed")
        _cleanup_session(archive_id)
        return {
            "ok": False,
            "status": "failed",
            "reason": str(e),
            "archive_id": archive_id,
            "message": "校验失败",
        }

    # 整体文件哈希校验
    actual_hash = hashlib.sha256(plaintext).hexdigest()
    if actual_hash != session["file_hash"]:
        database.update_archive_status(archive_id, "failed")
        _cleanup_session(archive_id)
        return {
            "ok": False,
            "status": "failed",
            "reason": "文件整体哈希不匹配",
            "archive_id": archive_id,
            "message": "数据校验失败",
        }

    # 入库
    _store_archive_data(archive_id, session["user_id"], plaintext)
    database.update_archive_status(archive_id, "complete")

    # 清理临时文件
    _cleanup_session(archive_id)

    return {
        "ok": True,
        "status": "success",
        "archive_id": archive_id,
        "total_chunks": total,
        "file_size": len(plaintext),
        "message": "存档接收完成，数据已入库",
    }


def _merge_and_verify(session: dict, master_key: bytes) -> bytes:
    """
    合并所有分片并执行三重校验：
    1. 头部 HMAC 校验
    2. 每片 HMAC 校验（已在接收时做，这里再确认一次）
    3. 尾部 HMAC 校验
    然后解密 + gzip 解压
    """
    # 读取所有分片（按 index 排序）
    chunks_data = []
    for i in range(session["total_chunks"]):
        chunk_file = session["dir"] / f"chunk_{i:04d}.bin"
        if not chunk_file.exists():
            raise ArchiveError(f"分片文件缺失: {i}")
        chunks_data.append(chunk_file.read_bytes())

    # 解包（内部完成三重校验 + 解密 + 解压）
    return crypto_core.unpack_archive(
        header=session["header"],
        chunks_data=chunks_data,
        tail=session["tail"],
        master_key=master_key,
    )


def _store_archive_data(archive_id: str, user_id: str, plaintext: bytes):
    """
    将解密后的存档数据解析并入库存档。
    存档数据格式（JSON）：
    {
      "conversations": [...],
      "memories": [...],
      "user_state": {...},
      "meta": {...}
    }
    """
    try:
        data = json.loads(plaintext.decode("utf-8"))
    except Exception:
        raise ArchiveError("存档数据解析失败：非有效 JSON")

    # 导入对话
    for conv in data.get("conversations", []):
        database.add_conversation(
            user_id=user_id,
            role=conv.get("role", "user"),
            content=conv.get("content", ""),
            model_used=conv.get("model_used", ""),
        )

    # 导入记忆
    for mem in data.get("memories", []):
        database.add_memory(
            user_id=user_id,
            content=mem.get("content", ""),
            importance=float(mem.get("importance", 0.5)),
            source=mem.get("source", "archive"),
        )

    # 导入用户状态
    state = data.get("user_state")
    if state:
        database.save_user_state(
            user_id=user_id,
            persona=state.get("persona"),
            settings=state.get("settings"),
        )


# ============================================================
#  状态查询（断点续传）
# ============================================================
def get_status(archive_id: str, user_id: Optional[str] = None) -> dict:
    """客户端查询会话状态，用于断点续传"""
    if archive_id not in _sessions:
        return {"ok": False, "exists": False, "message": "存档会话不存在"}

    session = _sessions[archive_id]
    if user_id is not None and session.get("user_id") != user_id:
        return {"ok": False, "exists": False, "message": "存档会话不存在"}
    return {
        "ok": True,
        "exists": True,
        "received": sorted(list(session["received"])),
        "total_chunks": session["total_chunks"],
        "retry_count": session["retry_count"],
        "message": "查询成功",
    }


def _cleanup_session(archive_id: str):
    """清理临时文件和内存会话"""
    if archive_id in _sessions:
        session = _sessions.pop(archive_id)
        try:
            import shutil
            shutil.rmtree(session["dir"], ignore_errors=True)
        except Exception:
            pass


# ============================================================
#  对话上下文保存（解密后用存储密钥再加密入库）
# ============================================================
def complete_context_save(archive_id: str, master_key: bytes, storage_key: bytes,
                          user_id: str, context_name: str = "default") -> dict:
    """
    对话上下文保存完成流程：
    1. 检查所有分片是否接收完毕
    2. 合并并三重校验（头部/分片HMAC/尾部）
    3. 用 master_key（网络密钥）解密 → 得到明文 JSON
    4. 用 storage_key（存储密钥）重新加密 → 存入 encrypted_contexts 表
    """
    if archive_id not in _sessions:
        raise ArchiveError("存档会话不存在")

    session = _sessions[archive_id]
    if session.get("user_id") != user_id:
        raise ArchiveError("无权操作该存档")
    total = session["total_chunks"]

    if len(session["received"]) != total:
        missing = sorted(set(range(total)) - session["received"])
        return {
            "ok": False,
            "message": "分片缺失，请补传",
            "missing_chunks": missing,
            "retry": True,
        }

    # 合并分片 + 三重校验 + 解密 + 解压（返回明文）
    plaintext = _merge_and_verify(session, master_key)

    # 明文哈希校验
    file_hash = hashlib.sha256(plaintext).hexdigest()
    if file_hash != session["file_hash"]:
        raise ArchiveError("文件哈希不匹配，数据可能被篡改")

    # 用存储密钥重新加密（静态加密入库）
    from crypto_core import derive_keys as _derive, encrypt_chunk as storage_encrypt
    storage_enc_key, _ = _derive(storage_key)
    # encrypt_chunk 返回 nonce(12) + ciphertext+tag，nonce 一并存入 blob
    encrypted_blob = storage_encrypt(storage_enc_key, plaintext)
    iv = encrypted_blob[:12]  # 单独记录 nonce 便于审计

    # 存入数据库
    import database
    ctx_id = database.save_encrypted_context(
        user_id=user_id,
        context_name=context_name,
        encrypted_blob=encrypted_blob,
        iv=iv,
        file_hash=file_hash,
        chunk_count=total,
    )

    _cleanup_session(archive_id)

    return {
        "ok": True,
        "archive_id": archive_id,
        "context_id": ctx_id,
        "message": "上下文保存成功（已静态加密入库）",
        "file_hash": file_hash,
    }


# ============================================================
#  对话上下文读取（出库解密后用网络密钥再加密下发）
# ============================================================
def load_context(user_id: str, master_key: bytes, storage_key: bytes,
                 context_name: str = "default") -> dict:
    """
    对话上下文读取流程：
    1. 从 encrypted_contexts 读取加密 blob
    2. 用 storage_key 解密 → 明文 JSON
    3. 用 master_key（网络密钥）重新打包（gzip + 分片 + AES-GCM + HMAC）
    4. 返回给客户端（header + 分片 + tail）
    """
    import database
    ctx = database.get_encrypted_context(user_id, context_name)
    if not ctx:
        raise ArchiveError("未找到上下文存档")

    # 用存储密钥解密（blob 含 nonce 前缀，自动提取）
    from crypto_core import derive_keys, decrypt_chunk
    storage_enc_key, _ = derive_keys(storage_key)
    plaintext = decrypt_chunk(storage_enc_key, ctx["encrypted_blob"])

    # 用网络密钥重新打包
    enc_key, mac_key = derive_keys(master_key)

    import gzip
    compressed = gzip.compress(plaintext)

    # 分片
    chunk_size = 256 * 1024
    chunks_raw = [compressed[i:i + chunk_size]
                  for i in range(0, len(compressed), chunk_size)]
    if not chunks_raw:
        chunks_raw = [b""]

    total = len(chunks_raw)

    # 加密 + HMAC
    chunks_data = []
    chunk_hmacs_hex = []
    chunk_hmacs_bytes = []
    for raw in chunks_raw:
        enc = crypto_core.encrypt_chunk(enc_key, raw)
        ch = hmac.new(mac_key, enc, hashlib.sha256).digest()
        chunks_data.append(base64.b64encode(enc).decode())
        chunk_hmacs_hex.append(ch.hex())
        chunk_hmacs_bytes.append(ch)

    # 头部
    header = crypto_core.build_header(total, mac_key)
    # 尾部（用 bytes 版本）
    tail = crypto_core.build_tail(chunk_hmacs_bytes, mac_key)

    return {
        "ok": True,
        "context_name": context_name,
        "total_chunks": total,
        "header": base64.b64encode(header).decode(),
        "chunks": chunks_data,
        "chunk_hmacs": chunk_hmacs_hex,
        "tail": base64.b64encode(tail).decode(),
        "file_hash": ctx["file_hash"],
    }


def cancel_archive(archive_id: str, user_id: Optional[str] = None) -> dict:
    """客户端取消上传"""
    if archive_id in _sessions:
        if user_id is not None and _sessions[archive_id].get("user_id") != user_id:
            raise ArchiveError("无权操作该存档")
        database.update_archive_status(archive_id, "failed")
        _cleanup_session(archive_id)
    return {"ok": True, "message": "存档已取消"}
