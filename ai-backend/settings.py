"""集中配置：所有密钥与外部服务参数只从环境变量读取。

原先硬编码在 api_gateway.py 里的 AMAP_KEY / SEARCH_API_KEY 已迁移到 .env；
主密钥缺失或格式错误时在启动阶段直接报错，不再等到请求时才失败。
"""
import os
from pathlib import Path

from config import Config  # noqa: F401  —— 导入即执行 load_dotenv(BASE_DIR / ".env")

BASE_DIR = Path(__file__).resolve().parent

# 应用品牌标识（可通过 .env 的 APP_NAME 覆盖）
APP_NAME = os.getenv("APP_NAME", "Nexus AI").strip()


def _require_hex_key(name: str) -> bytes:
    raw = os.getenv(name, "").strip()
    if not raw:
        raise RuntimeError(
            f"缺少环境变量 {name}：请在 {BASE_DIR / '.env'} 中配置 32 字节 hex 密钥"
        )
    try:
        key = bytes.fromhex(raw)
    except ValueError as exc:
        raise RuntimeError(f"环境变量 {name} 必须是 hex 字符串") from exc
    if len(key) != 32:
        raise RuntimeError(
            f"环境变量 {name} 长度必须为 32 字节（64 位 hex），当前为 {len(key)} 字节"
        )
    return key


# 主密钥（生产环境应从环境变量或密钥管理服务读取）
MASTER_KEY = _require_hex_key("ARCHIVE_MASTER_KEY")
# 服务端存储密钥（数据库静态加密，与客户端网络密钥分离）
STORAGE_KEY = _require_hex_key("STORAGE_MASTER_KEY")

# 高德地图（.env: AMAP_KEY）
AMAP_KEY = os.getenv("AMAP_KEY", "").strip()

# 联网搜索（Tavily 等；.env: SEARCH_API_URL / SEARCH_API_KEY）
SEARCH_API_URL = os.getenv("SEARCH_API_URL", "https://api.tavily.com/search").strip()
SEARCH_API_KEY = os.getenv("SEARCH_API_KEY", "").strip()

# Pollinations 免费画图（无需 Key）
POLLINATIONS_BASE = "https://image.pollinations.ai/prompt"
POLLINATIONS_TIMEOUT = int(os.getenv("POLLINATIONS_TIMEOUT", "30"))

# 阿里云百炼（.env: DASHSCOPE_API_KEY，留空则自动回退到免费 provider）
DASHSCOPE_API_KEY = os.getenv("DASHSCOPE_API_KEY", "").strip()
DASHSCOPE_IMAGE_URL = os.getenv(
    "DASHSCOPE_IMAGE_URL",
    "https://dashscope.aliyuncs.com/compatible-mode/v1/images/generations",
).strip()

# Agnes AI 免费生图（key 易失效，仅作 fallback）
AGNES_API_KEY = os.getenv("AGNES_API_KEY", "").strip()
AGNES_BASE_URL = os.getenv("AGNES_BASE_URL", "https://apihub.agnes-ai.com/v1").strip()
AGNES_IMAGE_MODEL = os.getenv("AGNES_IMAGE_MODEL", "agnes-image-2.1-flash").strip()

# Hugging Face Inference API（留空则跳过）
HF_TOKEN = os.getenv("HF_TOKEN", "").strip()
HF_IMAGE_MODEL = os.getenv(
    "HF_IMAGE_MODEL", "stabilityai/stable-diffusion-xl-base-1.0"
).strip()

# 路径与常量
PAIR_DIR = BASE_DIR / "pair_package"
PAIR_DIR.mkdir(exist_ok=True)

ARCHIVE_TMP = BASE_DIR / "archive_tmp"
ARCHIVE_TMP.mkdir(exist_ok=True)

MAX_RETRY = 5
