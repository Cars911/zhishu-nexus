"""统一出站 HTTP 传输层：显式固定代理与 TLS 校验，杜绝依赖进程环境。

事故背景（2026-11-20，P0）
--------------------------
后端长驻进程本身没有任何 ``HTTP(S)_PROXY`` 环境变量，但 Windows 上
``requests`` 会经 ``urllib.request.getproxies()`` 读到注册表 WinINET 系统代理
（``127.0.0.1:26561``）。该代理是自签 CA 的 TLS 中间人，certifi 不信任，
于是所有对外 HTTPS 请求抛 ``CERTIFICATE_VERIFY_FAILED``：
先是极客百宝箱 6 张卡片全红，修完 ``tool_service`` 后又发现聊天主链路
（``ai_service`` / ``routers/chat.py``）全挂。

两层防御
--------
1. :func:`apply_global_proxy_bypass` —— 进程级兜底，设置 ``NO_PROXY=*``，
   覆盖**所有**未显式注入的调用点（含 httpx、第三方库、未来新增代码）。
   显式传入的 ``proxies`` / ``proxy`` 优先级高于 ``NO_PROXY``，不受影响。
2. :func:`requests_transport_kwargs` / :func:`httpx_transport_kwargs` ——
   关键链路显式注入，即便有人删掉全局兜底，主链路也不会整体瘫痪。

安全红线：**永不设置 ``verify=False``**。企业 MITM 场景用
``TOOLS_CA_BUNDLE`` 指向含该根证书的 CA 包。
"""
import os

__all__ = [
    "apply_global_proxy_bypass",
    "requests_transport_kwargs",
    "httpx_transport_kwargs",
]


def _cfg():
    """延迟导入 Config，避免 ``config.py`` 顶层调用本模块时形成循环依赖。"""
    from config import Config
    return Config


def _bypass_enabled() -> bool:
    """只读环境变量：``apply_global_proxy_bypass`` 在 Config 定义期就会调用。"""
    return os.getenv("TOOLS_BYPASS_SYSTEM_PROXY", "1").strip() == "1"


def apply_global_proxy_bypass() -> bool:
    """让进程内所有 HTTP 客户端默认绕开系统/环境代理。

    ``NO_PROXY`` 只影响「是否采信代理」，不会覆盖调用点显式传入的
    ``proxies``/``proxy``；运维显式配置的 ``NO_PROXY`` 保持原样。
    由 ``config.py`` 在加载 .env 之后调用一次。

    Returns:
        True 表示本次确实写入了兜底值。
    """
    if not _bypass_enabled():
        return False
    applied = False
    for name in ("NO_PROXY", "no_proxy"):
        if not os.environ.get(name):
            os.environ[name] = "*"
            applied = True
    return applied


def requests_transport_kwargs() -> dict:
    """传给 ``requests.get/post/request`` 的关键字参数。

    ``proxies`` 显式传值（``None`` = 直连）可覆盖 requests 从注册表读取的
    系统代理。子类异常分类、日志脱敏等仍由各调用方负责。
    """
    cfg = _cfg()
    kwargs: dict = {}
    proxy = (getattr(cfg, "TOOLS_UPSTREAM_PROXY", "") or "").strip()
    if getattr(cfg, "TOOLS_BYPASS_SYSTEM_PROXY", True):
        kwargs["proxies"] = {
            "http": proxy or None,
            "https": proxy or None,
            "all": proxy or None,
            "all://": proxy or None,
        }
    ca = (getattr(cfg, "TOOLS_CA_BUNDLE", "") or "").strip()
    if ca:
        kwargs["verify"] = ca
    return kwargs


def httpx_transport_kwargs() -> dict:
    """传给 ``httpx.Client/AsyncClient`` 构造器的关键字参数。

    ``trust_env=False`` 让 httpx 不读环境变量里的代理、netrc 与
    ``SSL_CERT_FILE``；需要代理时由 ``TOOLS_UPSTREAM_PROXY`` 显式指定。

    注意：httpx 本身**不读 Windows 注册表代理**（只读环境变量），
    但会话级 ``HTTPS_PROXY`` 会随运行环境漂移，因此同样必须关闭。
    """
    cfg = _cfg()
    kwargs: dict = {"trust_env": False}
    proxy = (getattr(cfg, "TOOLS_UPSTREAM_PROXY", "") or "").strip()
    if proxy:
        kwargs["proxy"] = proxy
    ca = (getattr(cfg, "TOOLS_CA_BUNDLE", "") or "").strip()
    if ca:
        kwargs["verify"] = ca
    return kwargs
