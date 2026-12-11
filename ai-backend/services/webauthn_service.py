"""WebAuthn（Passkey）最小可用实现：注册 + 断言校验，不依赖第三方库。

为什么自己写：
* 项目不能装新包（PyPI 不通），`cbor2` / `webauthn` 都没装；
* 只需要 ES256 + `none` attestation 这一条最常见路径，够覆盖 Windows Hello / Touch ID / 安卓指纹；
* 解析 CBOR 的那几十行比引一个大依赖更容易审计。

安全边界（写明，不假装更安全）：
* **不做 attestation 校验**：自托管、无白名单需求，只验证「签名能对上公钥」。
* 只支持 ES256（P-256 + SHA-256），这是所有主流平台认证器的默认算法。
* signCount 只做「不回退」检查（部分平台恒为 0，不能强求递增）。
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

CHALLENGE_TTL_SECONDS = 300
CHALLENGE_MAX_ENTRIES = 4096

ALG_ES256 = -7


# --------------------------------------------------------------------------- 编码


def b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def b64url_decode(text: str) -> bytes:
    if not isinstance(text, str):
        raise ValueError("需要 base64url 字符串")
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


# --------------------------------------------------------------------------- CBOR


class CborError(ValueError):
    pass


def _read_uint(data: bytes, pos: int, extra: int) -> tuple[int, int]:
    # CBOR 的「附加信息」0..23 是直接内联的小整数，24/25/26/27 才是「后面还有 N 个字节」
    if extra < 24:
        return extra, pos
    if extra not in (24, 25, 26, 27):
        raise CborError(f"非法附加信息 extra={extra}")
    width = {24: 1, 25: 2, 26: 4, 27: 8}[extra]
    chunk = data[pos:pos + width]
    if len(chunk) != width:
        raise CborError("CBOR 长度不足")
    return int.from_bytes(chunk, "big"), pos + width


def cbor_decode(data: bytes, pos: int = 0) -> tuple[object, int]:
    """最小 CBOR 解码器：只实现 WebAuthn 里会出现的类型。"""
    if pos >= len(data):
        raise CborError("CBOR 数据为空")
    initial = data[pos]
    major, extra = initial >> 5, initial & 0x1F
    pos += 1

    if major == 0:  # 无符号整数
        return _read_uint(data, pos, extra)
    if major == 1:  # 负整数
        value, pos = _read_uint(data, pos, extra)
        return -1 - value, pos
    if major == 2:  # 字节串
        length, pos = _read_uint(data, pos, extra)
        return data[pos:pos + length], pos + length
    if major == 3:  # 文本串
        length, pos = _read_uint(data, pos, extra)
        return data[pos:pos + length].decode("utf-8"), pos + length
    if major == 4:  # 数组
        length, pos = _read_uint(data, pos, extra)
        items = []
        for _ in range(length):
            item, pos = cbor_decode(data, pos)
            items.append(item)
        return items, pos
    if major == 5:  # map
        length, pos = _read_uint(data, pos, extra)
        result = {}
        for _ in range(length):
            key, pos = cbor_decode(data, pos)
            value, pos = cbor_decode(data, pos)
            result[key] = value
        return result, pos
    if major == 7:  # simple / float
        if extra == 20:
            return False, pos
        if extra == 21:
            return True, pos
        if extra == 22:
            return None, pos
        if extra == 26:
            import struct

            return struct.unpack(">f", data[pos:pos + 4])[0], pos + 4
        if extra == 27:
            import struct

            return struct.unpack(">d", data[pos:pos + 8])[0], pos + 8
    raise CborError(f"暂不支持的 CBOR 类型 major={major} extra={extra}")


def parse_cose_key(cose) -> tuple[bytes, bytes]:
    """从 COSE_Key（已解码的 map，或原始 CBOR 字节）里取出 P-256 的 x / y。"""
    key = cose if isinstance(cose, dict) else cbor_decode(cose)[0]
    if not isinstance(key, dict):
        raise CborError("COSE 公钥不是 map")
    if key.get(1) != 2:  # kty: EC2
        raise ValueError("只支持 EC2 公钥")
    if key.get(3) != ALG_ES256:  # alg: ES256
        raise ValueError("只支持 ES256")
    if key.get(-1) != 1:  # crv: P-256
        raise ValueError("只支持 P-256 曲线")
    x, y = key.get(-2), key.get(-3)
    if not isinstance(x, bytes) or not isinstance(y, bytes) or len(x) != 32 or len(y) != 32:
        raise ValueError("公钥坐标非法")
    return x, y


@dataclass(frozen=True)
class AuthData:
    rp_id_hash: bytes
    flags: int
    sign_count: int
    aaguid: bytes
    credential_id: bytes
    cose_key: object | None  # 已解码的 COSE_Key（dict），不是原始字节

    @property
    def user_present(self) -> bool:
        return bool(self.flags & 0x01)

    @property
    def user_verified(self) -> bool:
        return bool(self.flags & 0x04)

    @property
    def has_attested_credential(self) -> bool:
        return bool(self.flags & 0x40)


def parse_auth_data(raw: bytes) -> AuthData:
    if len(raw) < 37:
        raise ValueError("authenticatorData 太短")
    rp_id_hash = raw[:32]
    flags = raw[32]
    sign_count = int.from_bytes(raw[33:37], "big")
    if not flags & 0x40:  # AT
        return AuthData(rp_id_hash, flags, sign_count, b"", b"", None)
    pos = 37
    aaguid = raw[pos:pos + 16]
    pos += 16
    cred_len = int.from_bytes(raw[pos:pos + 2], "big")
    pos += 2
    credential_id = raw[pos:pos + cred_len]
    pos += cred_len
    cose, _ = cbor_decode(raw, pos)
    return AuthData(rp_id_hash, flags, sign_count, aaguid, credential_id, cose)


# --------------------------------------------------------------------------- 挑战


_challenges: dict[str, tuple[str, float]] = {}
_challenge_lock = threading.Lock()


def _prune(now: float) -> None:
    expired = [k for k, (_, exp) in _challenges.items() if exp <= now]
    for key in expired:
        _challenges.pop(key, None)
    while len(_challenges) > CHALLENGE_MAX_ENTRIES:
        _challenges.pop(next(iter(_challenges)), None)


def issue_challenge(scope: str) -> str:
    """scope 形如 `reg:alice` / `auth:alice`，同账号同一时刻只保留最新一个。"""
    challenge = b64url_encode(secrets.token_bytes(32))
    now = time.time()
    with _challenge_lock:
        _prune(now)
        _challenges[scope] = (challenge, now + CHALLENGE_TTL_SECONDS)
    return challenge


def consume_challenge(scope: str, expected: str) -> bool:
    now = time.time()
    with _challenge_lock:
        _prune(now)
        entry = _challenges.pop(scope, None)
        if not entry:
            return False
        value, expires_at = entry
        return expires_at > now and value == expected


def clear_challenges() -> None:
    with _challenge_lock:
        _challenges.clear()


# --------------------------------------------------------------------------- 选项


def registration_options(username: str, uid: str, rp_id: str, *, rp_name: str = "智枢",
                         exclude_ids: list[str] | None = None) -> dict:
    challenge = issue_challenge(f"reg:{username}")
    options = {
        "challenge": challenge,
        "rp": {"id": rp_id, "name": rp_name},
        "user": {"id": b64url_encode(f"{uid}:{username}".encode("utf-8")),
                 "name": username, "displayName": username},
        "pubKeyCredParams": [{"type": "public-key", "alg": ALG_ES256}],
        "timeout": 60000,
        "attestation": "none",
        "authenticatorSelection": {
            "authenticatorAttachment": "platform",
            # 必须可发现：登录页要在「不知道用户名」时让认证器自己选出账号。
            # preferred 可能生成不可发现的凭据，之后无法做无用户名登录。
            "residentKey": "required",
            "userVerification": "required",
        },
    }
    if exclude_ids:
        options["excludeCredentials"] = [{"type": "public-key", "id": cid} for cid in exclude_ids]
    return options


def authentication_options(username: str, allow_ids: list[str]) -> dict:
    challenge = issue_challenge(f"auth:{username}")
    return {
        "challenge": challenge,
        "timeout": 60000,
        "rpId": None,  # 由路由按请求 host 填
        "allowCredentials": [{"type": "public-key", "id": cid} for cid in allow_ids],
        "userVerification": "preferred",
    }


def discoverable_authentication_options(rp_id: str) -> dict:
    """不指定用户名的认证选项：让平台认证器从本机可发现凭据中选一个。

    挑战按 challenge 本身做 scope（而不是用户名），这样多个设备/账号同时登录
    也不会互相覆盖；验证时凭据 ID 再反查数据库里的账号。
    """
    challenge = b64url_encode(secrets.token_bytes(32))
    now = time.time()
    with _challenge_lock:
        _prune(now)
        _challenges[f"auth:discover:{challenge}"] = (challenge, now + CHALLENGE_TTL_SECONDS)
    return {
        "challenge": challenge,
        "timeout": 60000,
        "rpId": rp_id,
        "allowCredentials": [],
        "userVerification": "required",
    }


# --------------------------------------------------------------------------- 校验


def _check_client_data(client_data_json: bytes, expected_type: str, expected_challenge: str,
                       expected_origin: str) -> None:
    try:
        data = json.loads(client_data_json)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("clientDataJSON 不是合法 JSON") from exc
    if data.get("type") != expected_type:
        raise ValueError("clientData.type 不匹配")
    if data.get("challenge") != expected_challenge:
        raise ValueError("challenge 不匹配或已过期")
    origin = str(data.get("origin") or "")
    if origin.rstrip("/") != expected_origin.rstrip("/"):
        raise ValueError("origin 不匹配")


def verify_registration(*, username: str, rp_id: str, origin: str, challenge: str,
                        client_data_json: bytes, attestation_object: bytes) -> dict:
    _check_client_data(client_data_json, "webauthn.create", challenge, origin)
    att, _ = cbor_decode(attestation_object)
    if not isinstance(att, dict) or "authData" not in att:
        raise ValueError("attestationObject 结构非法")
    auth = parse_auth_data(att["authData"])
    if auth.rp_id_hash != hashlib.sha256(rp_id.encode("utf-8")).digest():
        raise ValueError("rpId 与注册时的域名不一致")
    if not auth.user_present:
        raise ValueError("认证器没有确认用户在场")
    if not auth.has_attested_credential or not auth.cose_key:
        raise ValueError("缺少公钥凭据")
    x, y = parse_cose_key(auth.cose_key)
    return {
        "credential_id": b64url_encode(auth.credential_id),
        "x": x.hex(),
        "y": y.hex(),
        "sign_count": auth.sign_count,
        "rp_id": rp_id,
        "aaguid": auth.aaguid.hex(),
    }


def verify_authentication(*, rp_id: str, origin: str, challenge: str, client_data_json: bytes,
                          authenticator_data: bytes, signature: bytes, x_hex: str, y_hex: str,
                          stored_sign_count: int, require_user_verification: bool = False) -> int:
    _check_client_data(client_data_json, "webauthn.get", challenge, origin)
    auth = parse_auth_data(authenticator_data)
    if auth.rp_id_hash != hashlib.sha256(rp_id.encode("utf-8")).digest():
        raise ValueError("rpId 不匹配")
    if not auth.user_present:
        raise ValueError("认证器没有确认用户在场")
    if require_user_verification and not auth.user_verified:
        raise ValueError("认证器没有完成指纹/面容验证")

    public_key = ec.EllipticCurvePublicNumbers(
        int(x_hex, 16), int(y_hex, 16), ec.SECP256R1()
    ).public_key()
    signed = authenticator_data + hashlib.sha256(client_data_json).digest()
    try:
        public_key.verify(signature, signed, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature as exc:
        raise ValueError("签名校验失败") from exc

    if stored_sign_count and auth.sign_count and auth.sign_count <= stored_sign_count:
        raise ValueError("签名计数器回退，可能是克隆的认证器")
    return auth.sign_count
