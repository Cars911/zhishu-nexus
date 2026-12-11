# config.py
import os
from pathlib import Path
from dotenv import load_dotenv

# 加载 .env
BASE_DIR = Path(__file__).parent
load_dotenv(BASE_DIR / ".env")


# 兼容项目里既有的 .env 命名（TOOLS_API_AUTH_HEADER / TOOLS_DAILY_LIMIT），
# 用户按新名或旧名填写都能生效。
_TOOLS_AUTH_HEADER = os.getenv(
    "TOOLS_AUTH_HEADER", os.getenv("TOOLS_API_AUTH_HEADER", "X-API-KEY")
).strip()


# 兼容两种 LongCat 配置写法：直接写完整 ENDPOINT，或只写 OpenAI 兼容的
# API_BASE_URL（例如 https://api.longcat.chat/openai/v1）。
_LONGCAT_BASE_URL = os.getenv("LONGCAT_API_BASE_URL", "").strip()
_LONGCAT_ENDPOINT = os.getenv("LONGCAT_ENDPOINT", "").strip()
if not _LONGCAT_ENDPOINT and _LONGCAT_BASE_URL:
    _LONGCAT_ENDPOINT = _LONGCAT_BASE_URL.rstrip("/")
    if not _LONGCAT_ENDPOINT.endswith("/chat/completions"):
        _LONGCAT_ENDPOINT += "/chat/completions"


class Config:
    # 应用品牌标识（可通过 .env 的 APP_NAME 覆盖）
    APP_NAME = os.getenv("APP_NAME", "Nexus AI")

    # 募捐页的爱发电地址：留空或非 https 时前端回退到爱发电首页。
    AFDIAN_URL = os.getenv("AFDIAN_URL", "https://afdian.com/").strip()

    # DeepSeek
    DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
    DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")
    DEEPSEEK_ENDPOINT = os.getenv("DEEPSEEK_ENDPOINT","https://api.deepseek.com/v1/chat/completions")

    # 主线路：美团 LongCat（OpenAI 兼容协议）。任一项为空即视为未启用，
    # 流式适配器会自动跳过主线路、直接用 DeepSeek。
    LONGCAT_ENDPOINT = _LONGCAT_ENDPOINT
    LONGCAT_API_KEY = os.getenv("LONGCAT_API_KEY", "")
    LONGCAT_MODEL = os.getenv("LONGCAT_MODEL", "LongCat-2.5")
    SEARCH_API_URL = os.getenv("SEARCH_API_URL", "https://api.tavily.com/search")
    SEARCH_API_KEY = os.getenv("SEARCH_API_KEY", "")
    # DeepSeek 多模态模型（用于图片题干理解，作为 OCR fallback）
    # 注意：deepseek-chat 是纯文本模型，不支持 vision。
    # 需要手动配置为视觉模型（如 qwen-vl-ocr / deepseek-vl2 / qwen2.5-vl-7b-instruct 等）。
    # 如使用 OpenAI 兼容接口，可设为 "qwen-vl-ocr" 并相应修改 ENDPOINT。
    DEEPSEEK_MULTIMODAL_MODEL = os.getenv("DEEPSEEK_MULTIMODAL_MODEL", "llava:7b")

    # ---- 微信网页授权（公众号测试号登录）----
    # AppID 是公开标识（本来就会出现在前端跳转 URL 里），可给默认值；
    # AppSecret 等同密码，只从 .env 读取，绝不硬编码。
    WECHAT_APP_ID = os.getenv("WECHAT_APP_ID", "wxf304fa53ac84fbe8").strip()
    WECHAT_APP_SECRET = os.getenv("WECHAT_APP_SECRET", "").strip()
    WECHAT_OAUTH_REDIRECT_URI = os.getenv(
        "WECHAT_OAUTH_REDIRECT_URI", "https://zhishu.owo.lat/v1/auth/wechat/callback"
    ).strip()
    WECHAT_OAUTH_SCOPE = os.getenv("WECHAT_OAUTH_SCOPE", "snsapi_base").strip()
    # TODO: 将默认值改为视觉模型（如 "qwen-vl-ocr"），需确认 API endpoint 和密钥配置

    # OCR 服务商配置（拍照搜题功能用）
    # 百度云 OCR（推荐，免费额度大）
    BAIDU_OCR_AK = os.getenv("BAIDU_OCR_AK", "")
    BAIDU_OCR_SK = os.getenv("BAIDU_OCR_SK", "")
    # 阿里云 OCR（OCR-API 形式，APPCode 鉴权）
    ALIYUN_OCR_KEY = os.getenv("ALIYUN_OCR_KEY", "")
    # 腾讯云 OCR（通用印刷体识别）
    TENCENT_OCR_SECRET_ID = os.getenv("TENCENT_OCR_SECRET_ID", "")
    TENCENT_OCR_SECRET_KEY = os.getenv("TENCENT_OCR_SECRET_KEY", "")
    # OCR.space 免费版（邮箱注册，单 API Key，免信用卡，每月 2.5 万次）
    OCR_SPACE_API_KEY = os.getenv("OCR_SPACE_API_KEY", "")
    # OCR 调用优先级，第一家失败自动 fallback 到下一家
    # 默认：OCR.space → 聚合平台 /image/ocr → 百度 → 阿里 → 腾讯 → DeepSeek 多模态
    OCR_PROVIDER_PRIORITY = [
        p.strip() for p in os.getenv(
            "OCR_PROVIDER_PRIORITY", "ocrspace,aggregator,baidu,aliyun,tencent,deepseek"
        ).split(",") if p.strip()
    ]

    # ---- 第三方 API 聚合平台（极客百宝箱 / 智能搜索 / OCR fallback）----
    # 真实凭据只写在 .env；本文件与版本库只保留占位符，严禁硬编码 Key。
    # Base URL 形如 https://<你的域名>/api；仍是占位符时不会发起任何外网请求。
    TOOLS_API_BASE_URL = os.getenv(
        "TOOLS_API_BASE_URL", "https://YOUR_API_HOST/api"
    ).strip().rstrip("/")
    TOOLS_API_KEY = os.getenv("TOOLS_API_KEY", "").strip()
    # 鉴权模式：x-api-key（默认） / bearer / query
    # 旧配置把 header 写成 Authorization 时自动推断为 bearer
    TOOLS_AUTH_MODE = os.getenv(
        "TOOLS_AUTH_MODE",
        "bearer" if _TOOLS_AUTH_HEADER.lower() == "authorization" else "x-api-key",
    ).strip().lower()
    TOOLS_AUTH_HEADER = _TOOLS_AUTH_HEADER
    TOOLS_AUTH_QUERY_PARAM = os.getenv("TOOLS_AUTH_QUERY_PARAM", "key").strip()
    TOOLS_API_TIMEOUT = int(os.getenv("TOOLS_API_TIMEOUT", "12"))

    # ---- 上游出口控制（P0：Windows 注册表系统代理是 TLS 中间人）----
    # requests 在进程没有显式 HTTP(S)_PROXY 时，会经 urllib.request.getproxies()
    # 读到注册表的 WinINET 系统代理；该代理若用自签 CA 重签 TLS，certifi 必然
    # 抛 CERTIFICATE_VERIFY_FAILED。默认显式直连绕开它，不再依赖进程环境。
    # 0 = 尊重环境/系统代理（需要走代理时用）。
    TOOLS_BYPASS_SYSTEM_PROXY = os.getenv("TOOLS_BYPASS_SYSTEM_PROXY", "1") == "1"
    # 需要走代理时显式指定（留空 = 直连）；配置后忽略注册表/环境代理。
    TOOLS_UPSTREAM_PROXY = os.getenv("TOOLS_UPSTREAM_PROXY", "").strip()
    # 企业 MITM 场景可指向自定义 CA 包路径；留空用 certifi。绝不设 verify=False。
    TOOLS_CA_BUNDLE = os.getenv("TOOLS_CA_BUNDLE", "").strip()

    # 3500 积分/月 ≈ 116 次/天，留余量做单日硬熔断
    TOOLS_DAILY_CALL_LIMIT = int(
        os.getenv("TOOLS_DAILY_CALL_LIMIT", os.getenv("TOOLS_DAILY_LIMIT", "100"))
    )
    # 上游失败后仍可返回过期副本的宽限期（秒）
    TOOLS_STALE_GRACE = int(os.getenv("TOOLS_STALE_GRACE", "86400"))
    # 天气默认城市（前端未传 city 时使用）
    TOOLS_DEFAULT_CITY = os.getenv("TOOLS_DEFAULT_CITY", "北京").strip()
    # 极客百宝箱前端灰度开关：0 = 下线（隐藏卡片并停止所有 /v1/tools/* 请求）
    TOOLS_WIDGET_ENABLED = os.getenv("TOOLS_WIDGET_ENABLED", "1") == "1"
    # 热榜默认平台（UApiPro /misc/hotboard 的 type 为必填枚举）
    TOOLS_DEFAULT_HOTBOARD_TYPE = os.getenv(
        "TOOLS_DEFAULT_HOTBOARD_TYPE", "weibo"
    ).strip().lower()

    # ---- 论坛内容安全：敏感词检测（复用聚合平台，独立于极客百宝箱额度）----
    # 总开关：0 = 完全关闭审核（永不拦截，仅用于应急回滚）
    PROFANITY_ENABLED = os.getenv("PROFANITY_ENABLED", "1") == "1"
    # 远端调用超时（秒）：写路径同步阻塞，必须短
    PROFANITY_TIMEOUT = int(os.getenv("PROFANITY_TIMEOUT", "3"))
    # 检测接口基址：默认从 TOOLS_API_BASE_URL 去掉尾部 /api 得到宿主根，
    # 再拼 /api/v1/text/profanitycheck；如接口在其它基址可单独覆盖。
    PROFANITY_API_BASE_URL = os.getenv("PROFANITY_API_BASE_URL", "").strip().rstrip("/")
    # 远端不可用时是否启用本地词库兜底（仍需配置 PROFANITY_LOCAL_WORDS）
    PROFANITY_LOCAL_FALLBACK_ENABLED = os.getenv("PROFANITY_LOCAL_FALLBACK_ENABLED", "1") == "1"
    # 本地兜底词库：逗号分隔；运维按需补充，代码内不硬编码真实敏感词
    PROFANITY_LOCAL_WORDS = os.getenv("PROFANITY_LOCAL_WORDS", "").strip()

    # Ollama
    OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434/api/generate")
    ROLE_MODEL = os.getenv("ROLE_MODEL", "linqingyin_dual")

    # 网关
    GATEWAY_HOST = os.getenv("GATEWAY_HOST", "0.0.0.0")
    GATEWAY_PORT = int(os.getenv("GATEWAY_PORT", "8000"))

    # 路径
    BASE_DIR = BASE_DIR
    DATA_DIR = BASE_DIR / "data"
    STATE_DIR = DATA_DIR / "states"
    HISTORY_DIR = DATA_DIR / "histories"
    ERROR_LOG = BASE_DIR / "error.log"
    FRONTEND_DIR = BASE_DIR / "frontend"

    @classmethod
    def ensure_dirs(cls):
        cls.STATE_DIR.mkdir(parents=True, exist_ok=True)
        cls.HISTORY_DIR.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# 进程级兜底：.env 加载完、Config 定义完之后立即执行一次。
# 覆盖所有未显式注入传输层参数的出站请求（含 httpx 与第三方库），防止
# Windows 注册表 WinINET 的 TLS 中间人代理让 certifi 抛 SSLError。
# 运维显式设置的 NO_PROXY 不会被覆盖；TOOLS_BYPASS_SYSTEM_PROXY=0 可整体关闭。
# ---------------------------------------------------------------------------
from upstream_transport import apply_global_proxy_bypass as _apply_global_proxy_bypass  # noqa: E402

_apply_global_proxy_bypass()