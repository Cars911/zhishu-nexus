# auth.py - 用户认证与凭证校验
import json
import hashlib
import hmac
import base64
import time
import os
import re
import secrets
from pathlib import Path
from typing import Optional

# auth 可能在 config 之前被导入：这里显式加载 .env，保证 ADMIN_VERIFY_CODE /
# JWT_SECRET 等环境变量在模块级读取时已经就绪。
from dotenv import load_dotenv

from core.nexus_uid import generate_nexus_uid
import user_store

load_dotenv(Path(__file__).parent / ".env")

# ============================================================
#  配置
# ============================================================
BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
USERS_FILE = DATA_DIR / "users.json"
DATA_DIR.mkdir(exist_ok=True)

# 用户数据的真实来源已迁到 SQLite（user_store / models.py 的 User 表）。
# 原子写工具只保留同名别名：存量测试仍可访问 auth._atomic_write_json，
# 实现收敛在数据库层，且仅用于测试态的 JSON 镜像输出。
_atomic_write_json = user_store.atomic_write_json

# Keep the signing key stable across restarts without shipping a known default.
JWT_SECRET_FILE = DATA_DIR / "jwt_secret.key"


def _load_or_create_jwt_secret() -> str:
    configured = os.getenv("JWT_SECRET", "").strip()
    if configured:
        return configured
    try:
        with JWT_SECRET_FILE.open("x", encoding="utf-8") as secret_file:
            secret_file.write(secrets.token_hex(48))
    except FileExistsError:
        pass
    return JWT_SECRET_FILE.read_text(encoding="utf-8").strip()


JWT_SECRET = _load_or_create_jwt_secret()
JWT_EXPIRE_HOURS = 12

# 管理员 16 位验证码只从环境变量读取（.env: ADMIN_VERIFY_CODE）。
# 缺失时管理员登录会被拒绝，避免“硬编码默认验证码”这种弱口令。
ADMIN_VERIFICATION_CODE = os.getenv("ADMIN_VERIFY_CODE", "").strip()

# ============================================================
#  密码哈希
# ============================================================
def hash_password(password: str, salt: Optional[str] = None) -> str:
    """使用 PBKDF2 哈希密码"""
    if salt is None:
        salt = os.urandom(16).hex()
    pwd_hash = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 100000
    ).hex()
    return f"{salt}${pwd_hash}"


def verify_password(password: str, stored: str) -> bool:
    """验证密码"""
    try:
        salt, pwd_hash = stored.split("$", 1)
        check = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), 100000
        ).hex()
        return hmac.compare_digest(check, pwd_hash)
    except Exception:
        return False


# ============================================================
#  JWT Token
# ============================================================
def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("utf-8")


def _b64decode(data: str) -> bytes:
    padding = 4 - len(data) % 4
    if padding != 4:
        data += "=" * padding
    return base64.urlsafe_b64decode(data.encode("utf-8"))


def credential_version(record: dict) -> str:
    """凭证纪元（credential epoch）。

    默认空串，兼容全部历史用户与历史 token。任何「改密码 / 封禁 / 改角色」
    入口都必须调用 :func:`rotate_credential_epoch` 轮换它，旧 JWT 随之失效。
    单独只改 password 字段而不轮换纪元，**不会**让已签发 token 失效。
    """
    return str((record or {}).get("credential_epoch") or "")


def rotate_credential_epoch(username: str) -> str:
    """改密码 / 封禁 / 改角色的唯一收口：轮换纪元 + 撤销该用户全部旧 token。

    双保险：``credential_epoch`` 让后续签发的 token 与旧的不一致（持久化，
    跨进程/重启有效）；``default_blocklist()`` 让当前进程内旧 token 立即 401。
    未来新增任何改密码、封禁、改角色接口，都必须调用本函数。
    """
    from services.security_advanced import default_blocklist

    with user_store.WRITE_LOCK:
        users = _load_users()
        record = users.get(username)
        if not isinstance(record, dict):
            return ""
        epoch = secrets.token_hex(16)
        record["credential_epoch"] = epoch
        _save_users(users)
        default_blocklist().revoke_user(username)
        if record.get("uid"):
            default_blocklist().revoke_user(record["uid"])
        return epoch


def change_password(username: str, old_password: str, new_password: str) -> dict:
    """改密码：验旧密码 → 验新密码强度 → 落库 → 轮换凭证纪元。

    轮换后**所有已签发的旧 token 立即失效**（跨进程有效，靠 credential_epoch；
    当前进程内还叠加 blocklist 撤销）。这条路径是「密码泄漏后用户自救」的唯一
    入口，任何未来的改密码/重置密码实现都必须走它，不要只写 password 字段。
    """
    with user_store.WRITE_LOCK:
        users = _load_users()
        record = users.get(username)
        if not isinstance(record, dict):
            return {"ok": False, "message": "用户不存在"}
        if not verify_password(old_password, str(record.get("password") or "")):
            return {"ok": False, "message": "原密码不正确"}
        if new_password == old_password:
            return {"ok": False, "message": "新密码不能与原密码相同"}
        if (
            len(new_password) < 10
            or not re.search(r"[A-Za-z]", new_password)
            or not re.search(r"\d", new_password)
        ):
            return {"ok": False, "message": "密码至少需要 10 位，并同时包含字母和数字"}

        record["password"] = hash_password(new_password)
        _save_users(users)

    # 锁在这儿才轮换：上面若是校验失败，绝不能让旧 token 掉线。
    epoch = rotate_credential_epoch(username)
    return {"ok": True, "message": "密码已更新，请重新登录", "rotated": bool(epoch)}



def create_token(username: str) -> str:
    """生成 JWT token。

    payload 中必须携带业务主键 ``uid``：后续鉴权优先用 uid 定位用户，
    username 仅作为兼容字段保留（历史 token 无 uid 时才会用到）。
    ``cv`` 为凭证纪元，用于改密码 / 封禁后自动作废旧 token。
    """
    header = {"alg": "HS256", "typ": "JWT"}
    record = _load_users().get(username) or {}
    uid = record.get("uid", "")
    payload = {
        "username": username,
        "exp": int(time.time()) + JWT_EXPIRE_HOURS * 3600,
        "iat": int(time.time()),
        # 毫秒级签发时间：改密码/封禁时用来区分「撤销前签发的旧 token」与
        # 「撤销后重新登录拿到的新 token」，秒级精度做不到这件事。
        "iatms": int(time.time() * 1000),
        "cv": credential_version(record),
    }
    if uid:
        payload["uid"] = uid

    header_b64 = _b64encode(json.dumps(header, separators=(",", ":")).encode())
    payload_b64 = _b64encode(json.dumps(payload, separators=(",", ":")).encode())

    signing_input = f"{header_b64}.{payload_b64}"
    signature = hmac.new(
        JWT_SECRET.encode(), signing_input.encode(), hashlib.sha256
    ).digest()
    signature_b64 = _b64encode(signature)

    return f"{signing_input}.{signature_b64}"


def verify_token(token: str) -> Optional[dict]:
    """验证 JWT token，返回 payload 或 None"""
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None

        header_b64, payload_b64, signature_b64 = parts
        signing_input = f"{header_b64}.{payload_b64}"

        expected_sig = hmac.new(
            JWT_SECRET.encode(), signing_input.encode(), hashlib.sha256
        ).digest()
        actual_sig = _b64decode(signature_b64)

        if not hmac.compare_digest(expected_sig, actual_sig):
            return None

        payload = json.loads(_b64decode(payload_b64))
        if payload.get("exp", 0) < time.time():
            return None

        return payload
    except Exception:
        return None


# ============================================================
#  用户管理
# ============================================================
def _load_users() -> dict:
    """读取用户：改由 SQLAlchemy Session 查询 users 表。

    返回结构与原先 JSON 完全一致（``{username: {...}}``，密码键仍为
    ``password``），上层业务与 API 签名不变。
    """
    users = user_store.load_users(USERS_FILE)
    # 历史用户没有 NX_UID：读取时一次性补发并落盘（幂等，只在缺失时触发）。
    # 双检 + 写锁：并发回填时后到的线程会重新查库，避免覆盖先写入的 uid。
    if _backfill_uids(users):
        with user_store.WRITE_LOCK:
            fresh = user_store.load_users(USERS_FILE)
            if _backfill_uids(fresh):
                _save_users(fresh)
            users = fresh
    return users


def _backfill_uids(users: dict) -> bool:
    """为缺少 uid 的历史用户补发 NX_UID，返回是否发生了变更。

    在内存里维护 ``taken`` 集合做唯一性校验，避免再次调用 ``_load_users``
    造成递归读取；整批补完只落盘一次。
    """
    taken = {
        record["uid"]
        for record in users.values()
        if isinstance(record, dict) and isinstance(record.get("uid"), str) and record["uid"]
    }
    changed = False
    for record in users.values():
        if not isinstance(record, dict) or record.get("uid"):
            continue
        uid = generate_nexus_uid(taken.__contains__)
        record["uid"] = uid
        taken.add(uid)
        changed = True
    return changed


def uid_exists(uid: str) -> bool:
    """uid 是否已被占用（生成器做防碰撞校验用）。"""
    if not uid:
        return False
    return any(
        record.get("uid") == uid
        for record in _load_users().values()
        if isinstance(record, dict)
    )


def get_user_by_uid(uid: str) -> Optional[dict]:
    """按业务 uid 查用户，返回含 ``username`` 的记录；找不到返回 None。

    这条在**每个带 token 的请求**上都会走（鉴权优先用 uid），所以必须是索引单行查询，
    不能是「把全表读出来遍历一遍」——后者实测 3000 用户时 36 ms/次。
    """
    if not uid:
        return None
    return user_store.find_by_uid(uid, USERS_FILE)


def _new_uid() -> str:
    """生成一个未被占用的 NX_UID（存在性校验在生成器内部完成）。"""
    return generate_nexus_uid(uid_exists)


def _save_users(users: dict):
    """写入用户：单事务 upsert，唯一约束由 SQLite 保证。"""
    user_store.save_users(users, USERS_FILE)


def register_user(username: str, password: str, email: str = "") -> dict:
    """注册用户"""
    username = username.strip()
    # 并发保护：load -> 校验 -> save 整体串行，避免两个请求读到同一份快照后
    # 互相覆盖；数据库层另有 username / uid 唯一约束兜底。
    with user_store.WRITE_LOCK:
        users = _load_users()

        if username in users:
            return {"ok": False, "message": "用户名已被注册"}

        if not re.fullmatch(r"[\w.-]{3,24}", username, flags=re.UNICODE):
            return {"ok": False, "message": "用户名需为 3 至 24 位字母、数字、下划线、点或短横线"}

        if len(password) < 10 or not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
            return {"ok": False, "message": "密码至少需要 10 位，并同时包含字母和数字"}

        users[username] = {
            "uid": _new_uid(),
            "password": hash_password(password),
            "email": email,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            # 权限只由服务端决定：注册入口永远写死 user，蓝V 另由 is_verified 控制。
            "role": "user",
            "is_verified": False,
        }
        try:
            _save_users(users)
        except user_store.DuplicateUserError:
            return {"ok": False, "message": "用户名已被注册"}

        return {
            "ok": True,
            "message": "注册成功",
            "username": username,
            "uid": users[username]["uid"],
        }


def create_admin_user(username: str, password: str, email: str = "") -> dict:
    """创建管理员账号（最高权限，绕过普通注册流程）"""
    with user_store.WRITE_LOCK:
        users = _load_users()

        if username in users:
            return {"ok": False, "message": "用户名已被注册"}

        if len(username) < 3:
            return {"ok": False, "message": "用户名至少需要 3 个字符"}

        if len(password) < 12 or not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
            return {"ok": False, "message": "管理员密码至少需要 12 位，并同时包含字母和数字"}

        users[username] = {
            "uid": _new_uid(),
            "password": hash_password(password),
            "email": email,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "role": "admin",
            "privileges": ["all"],
        }
        try:
            _save_users(users)
        except user_store.DuplicateUserError:
            return {"ok": False, "message": "用户名已被注册"}

        return {
            "ok": True,
            "message": "管理员账号创建成功",
            "username": username,
            "uid": users[username]["uid"],
            "role": "admin",
        }


def is_admin(username: str) -> bool:
    """检查用户是否为管理员"""
    user = get_user(username)
    return user is not None and user.get("role") == "admin"


def login_user(username: str, password: str, admin_code: str = "") -> dict:
    """用户登录（管理员需额外提供 16 位验证码）"""
    users = _load_users()

    if username not in users:
        return {"ok": False, "message": "用户名或密码错误"}

    if not verify_password(password, users[username]["password"]):
        return {"ok": False, "message": "用户名或密码错误"}

    # 管理员需校验 16 位验证码（只从 .env 读取，缺失则禁止管理员登录）
    if users[username].get("role") == "admin":
        if not ADMIN_VERIFICATION_CODE:
            return {"ok": False, "message": "管理员验证码未配置，请联系维护者（.env: ADMIN_VERIFY_CODE）"}
        if not admin_code or not hmac.compare_digest(admin_code.strip(), ADMIN_VERIFICATION_CODE):
            return {"ok": False, "message": "管理员验证码错误"}

    token = create_token(username)
    return {
        "ok": True,
        "message": "登录成功",
        "token": token,
        "username": username,
        "uid": users[username].get("uid", ""),
    }


def get_user(username: str) -> Optional[dict]:
    """按 username 单行查询。

    原来是 `_load_users().get(username)`：每个需要鉴权的请求都会把**整张用户表**
    读出来建成 dict（含所有密码哈希）。实测 3000 个用户时单次 36 ms，
    而单行索引查询 1.3 ms —— 27 倍差距，而且与用户数成正比。
    """
    if not username:
        return None
    return user_store.find_by_username(username, USERS_FILE)


# 人机验证已统一收敛到 slide_captcha.verify_slide_token（见 routers/auth.py、
# routers/sso.py）；论坛写操作只要求登录态，不再逐次验证。此处不再保留
# Cloudflare Turnstile 实现。
