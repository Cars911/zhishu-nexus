from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    message: str = Field(..., max_length=20000)
    user_id: Optional[str] = "default"
    mode: Literal["role", "workflow", "direct", "auto", "work"] = "role"
    model: Optional[str] = "auto"
    deep_thinking: bool = False
    web_search: bool = False
    enable_tools: bool = False  # 允许模型调用服务端工具（web_search / get_weather）
    persona: Optional[str] = Field(None, max_length=4000)


class ChatResponse(BaseModel):
    reply: str
    mode: str
    model_used: Optional[str] = None
    thought: Optional[str] = None
    web_results: Optional[list] = None


class PersonaRequest(BaseModel):
    description: str
    name: Optional[str] = ""


class ForumPostRequest(BaseModel):
    title: str = Field(min_length=3, max_length=80)
    content: str = Field(min_length=1, max_length=5000)
    tags: List[str] = Field(default_factory=list, max_length=3)
    is_anonymous: bool = True


class ForumCommentRequest(BaseModel):
    content: str = Field(min_length=1, max_length=500)
    is_anonymous: bool = True


class ForumTreeholeRequest(BaseModel):
    content: str = Field(min_length=1, max_length=280)
    is_anonymous: bool = True
    allow_reply: bool = False


class ForumTreeholeReplyRequest(BaseModel):
    content: str = Field(min_length=1, max_length=200)
    is_anonymous: bool = True


class ForumReportRequest(BaseModel):
    target_type: Literal["post", "comment", "treehole", "treehole_reply"]
    target_id: int = Field(gt=0)
    reason: str = Field(min_length=3, max_length=500)


# ---------- 从 api_gateway.py 迁移的请求模型（保持字段与校验不变）----------
class DrawRequest(BaseModel):
    prompt: str = Field(..., max_length=1000)
    width: int = Field(1024, ge=64, le=2048)
    height: int = Field(1024, ge=64, le=2048)
    model: str = "agnes-image-2.1-flash"
    provider: str = "auto"  # auto / agnes / qwen / pollinations

class MapRequest(BaseModel):
    query: str = Field(..., max_length=500)
    city: Optional[str] = ""

class SearchRequest(BaseModel):
    query: str = Field(..., max_length=500)
    limit: int = Field(5, ge=1, le=10)

class IntentRequest(BaseModel):
    message: str

class HomeworkSolveRequest(BaseModel):
    text: str
    action: Literal["solve", "summary"] = "solve"


class OCRRequest(BaseModel):
    # 10MB 图片编码成 base64 约 13.4MB；上限放到 15MB 留余量，
    # 超了在 schema 层直接 422，不用先把几十 MB 字符串吃掉再报错。
    image_base64: str = Field(..., max_length=15_000_000)
    mime_type: str = "image/jpeg"


class EssayGenerateRequest(BaseModel):
    topic: str = Field(..., max_length=1000)
    style: Literal["议论文", "记叙文", "说明文", "散文", "应用文"] = "议论文"
    length: int = Field(600, ge=200, le=2000)
    title: Optional[str] = ""


class PythonProjectRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    language: Literal["python"] = "python"
    code: str = ""
    description: str = ""


class PythonOnboardRequest(BaseModel):
    language: Literal["python"] = "python"


class ClientErrorReport(BaseModel):
    message: str = Field(..., max_length=3000)
    source: str = Field(default="frontend", max_length=120)
    stack: str = Field(default="", max_length=20000)


class ClientLogRequest(BaseModel):
    action: str = Field(default="client", max_length=64)
    detail: str = Field(default="", max_length=4000)
    level: Literal["info", "warning", "error"] = "info"

# 存档相关（升级：HMAC 三重校验）
class ArchiveInit(BaseModel):
    archive_id: str
    total_chunks: int
    chunk_hmacs: List[str]    # 每片密文的 HMAC（hex）
    file_hash: str            # 整体文件 SHA-256
    header: str               # 头部 base64（含头部 HMAC）
    tail: str                 # 尾部 base64（含整体 HMAC）
    device_id: str            # 加密的设备 ID
    encrypted_gps: str = ""   # 加密的客户端 GPS（可选）
    client_timestamp: int = 0

class ArchiveChunk(BaseModel):
    archive_id: str
    chunk_index: int
    data: str                 # base64 编码的密文（含 nonce + tag）

class ArchiveComplete(BaseModel):
    archive_id: str

# ============================================================
#  ECDH 密钥交换 + 对话上下文
# ============================================================
class EcdhKeyExchange(BaseModel):
    client_pubkey: str  # base64 DER 编码的客户端 P-256 公钥

class ContextSaveInit(BaseModel):
    archive_id: str
    session_id: str
    total_chunks: int
    chunk_hmacs: List[str]
    file_hash: str
    header: str
    tail: str
    context_name: str = "default"

class ContextSaveChunk(BaseModel):
    archive_id: str
    session_id: str
    chunk_index: int
    data: str

class ContextSaveComplete(BaseModel):
    archive_id: str
    session_id: str
    context_name: str = "default"

class ContextLoad(BaseModel):
    session_id: str
    context_name: str = "default"

class DeviceRegister(BaseModel):
    device_id: str
    user_id: str

# 认证相关
class RegisterRequest(BaseModel):
    username: str
    password: str
    email: Optional[str] = ""
    slide_token: str = Field("", max_length=2048)

class LoginRequest(BaseModel):
    username: str
    password: str
    slide_token: str = Field(..., min_length=1, max_length=2048)
    admin_code: Optional[str] = ""


class AdminConsoleLoginRequest(BaseModel):
    username: str
    password: str
    admin_code: Optional[str] = ""


class SsoAuthorizeRequest(BaseModel):
    username: Optional[str] = Field(None, max_length=80)
    password: Optional[str] = Field(None, max_length=1024)
    admin_code: Optional[str] = ""
    slide_token: str = Field("", max_length=2048)
    client_id: str = Field(..., min_length=3, max_length=40)
    client_origin: str = Field(..., min_length=4, max_length=300)
    state: str = Field(..., min_length=16, max_length=256)
    code_challenge: str = Field(..., pattern=r"^[A-Za-z0-9_-]{43}$")


class SsoBiometricAuthorizeRequest(BaseModel):
    """WebAuthn 识别账号后的第二因子授权请求。"""
    ticket: str = Field(..., min_length=20, max_length=200)
    second_factor: Literal["pin", "password"]
    pin: Optional[str] = Field(None, max_length=12)
    password: Optional[str] = Field(None, max_length=1024)
    admin_code: Optional[str] = Field("", max_length=32)
    device_id: str = Field("", max_length=64)
    client_id: str = Field(..., min_length=3, max_length=40)
    client_origin: str = Field(..., min_length=4, max_length=300)
    state: str = Field(..., min_length=16, max_length=256)
    code_challenge: str = Field(..., pattern=r"^[A-Za-z0-9_-]{43}$")


class SsoTokenRequest(BaseModel):
    code: str = Field(..., min_length=32, max_length=128)
    client_id: str = Field(..., min_length=3, max_length=40)
    client_origin: str = Field(..., min_length=4, max_length=300)
    code_verifier: str = Field(..., min_length=43, max_length=128)


class SsoDeviceStartRequest(BaseModel):
    client_id: Literal["electron", "android", "ios"]


class SsoDeviceApproveRequest(BaseModel):
    client_id: Literal["electron", "android", "ios"]
    user_code: str = Field(..., min_length=6, max_length=12)
    username: Optional[str] = Field(None, max_length=80)
    password: Optional[str] = Field(None, max_length=1024)
    admin_code: Optional[str] = Field("", max_length=32)
    slide_token: str = Field("", max_length=2048)


class SsoDeviceTokenRequest(BaseModel):
    client_id: Literal["electron", "android", "ios"]
    device_code: str = Field(..., min_length=32, max_length=128)
