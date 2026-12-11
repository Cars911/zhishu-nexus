# services/security_headers.py
"""安全响应头中间件（防御性加固，统一在网关层施加）。

默认开启，提供：
- Content-Security-Policy：约束脚本 / 连接 / 资源来源，禁止被iframe嵌套（防点击劫持），
  禁止 ``<base>`` 劫持与表单外投，禁止插件对象注入；- X-Content-Type-Options: nosniff（防 MIME 嗅探）；
- X-Frame-Options: DENY（旧浏览器防点击劫持，与 CSP frame-ancestors 互补）；
- Referrer-Policy: strict-origin-when-cross-origin（减少外链泄漏）；
- Permissions-Policy：关闭敏感硬件能力（定位 / 麦克风 / 摄像头 / 支付 / USB 等）；
- Cross-Origin-Opener-Policy: same-origin（缓解跨源窗口劫持）；
- Strict-Transport-Security：仅 HTTPS 下下发（防降级）。

所有行为均可通过环境变量开关 / 覆盖，且 CSP 支持 ``CSP_REPORT_ONLY=1`` 先以
「仅上报」模式灰度，便于在不破坏现网的前提下观察违规。
"""
from __future__ import annotations

import os
from typing import Iterable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response


def _env_flag(name: str, default: bool = True) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return False
    if raw in ("1", "true", "yes", "on"):
        return True
    return default


def _env_list(name: str, default: Iterable[str]) -> list[str]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return list(default)
    return [t.strip() for t in raw.split() if t.strip()]


#: 允许使用摄像头的页面（其余页面一律 camera=()）。
#: 只列手势演示页与主站入口：它们必须调用 getUserMedia，且摄像头画面只留在本地 canvas。
#: ``/app/`` 是把同一份 SPA 挂在落地页前缀上的入口，必须和 ``/`` 同等放开，
#: 否则从宣传页进工作台时手势翻页会被 ``camera=()`` 直接拒绝。
CAMERA_PATHS = (
    "/gesture-demo.html",
    "/gesture-demo",
    "/",
    "/index.html",
    "/app/",
    "/app/index.html",
)


def _permissions_policy(path: str) -> str:
    """按请求路径生成 Permissions-Policy。

    默认全站禁用（地理定位/麦克风/摄像头/支付/USB/陀螺仪…）；
    只有手势演示页放开 ``camera=(self)`` —— 仅本站自己的脚本能申请摄像头，
    嵌入的第三方 iframe 依然不行。
    """
    camera = "camera=(self)" if path in CAMERA_PATHS else "camera=()"
    return (
        f"geolocation=(), microphone=(), {camera}, payment=(), "
        "usb=(), interest-cohort=(), gyroscope=(), magnetometer=()"
    )


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, *args, **kwargs):
        super().__init__(app, *args, **kwargs)
        self.enabled = _env_flag("SECURITY_HEADERS_ENABLED", default=True)
        self.csp_report_only = _env_flag("CSP_REPORT_ONLY", default=False)

        # 脚本来源：本应用单文件 SPA 同时包含内联脚本与若干 CDN 依赖
        # （Puter AI SDK、marked、DOMPurify），因此基线放行 self + 这两个 CDN +
        # 'unsafe-inline'。后续若把内联脚本改为 nonce 注入，可去掉 'unsafe-inline'。
        # 'wasm-unsafe-eval'：手势模块用 MediaPipe 的 WebAssembly 做手部识别，
        # Chrome 97+ 起实例化 wasm 必须显式声明这一项，否则被 CSP 拦下。
        self.script_src = _env_list(
            "CSP_SCRIPT_SRC",
            [
                "'self'",
                "'unsafe-inline'",
                "'wasm-unsafe-eval'",
                "https://js.puter.com",
                "https://cdn.jsdelivr.net",
            ],
        )
        # 连接来源：同源调用后端 + Puter 官方 API；其余外链需管理员显式追加 CSP_CONNECT_SRC。
        # cdn.jsdelivr.net 是 MediaPipe Hands 拉 .wasm / .data / 模型文件的来源，
        # 它走的是 fetch（= connect-src），不是 script-src。
        # 本机 admin-console（:5174）的「游戏中心」探活也是 fetch，默认放行回环地址。
        self.connect_src = _env_list(
            "CSP_CONNECT_SRC",
            [
                "'self'",
                "https://js.puter.com",
                "https://*.puter.com",
                "https://cdn.jsdelivr.net",
                "http://localhost:5174",
                "http://127.0.0.1:5174",
            ],
        )
        # 本机 admin-console 的游戏中心用 iframe 嵌入；没有 frame-src 时
        # default-src 'self' 会把它拦掉，表现为一片空白 + CSP 控制台报错。
        self.frame_src = _env_list(
            "CSP_FRAME_SRC",
            ["'self'", "http://localhost:5174", "http://127.0.0.1:5174"],
        )
        self.img_src = _env_list(
            "CSP_IMG_SRC", ["'self'", "data:", "blob:", "https:"]
        )
        self.style_src = _env_list("CSP_STYLE_SRC", ["'self'", "'unsafe-inline'"])
        self.font_src = _env_list("CSP_FONT_SRC", ["'self'", "data:"])
        self.worker_src = _env_list("CSP_WORKER_SRC", ["'self'", "blob:"])

    def _build_csp(self, scheme: str) -> str:
        directives = [
            "default-src 'self'",
            f"script-src {' '.join(self.script_src)}",
            f"style-src {' '.join(self.style_src)}",
            f"img-src {' '.join(self.img_src)}",
            f"font-src {' '.join(self.font_src)}",
            f"connect-src {' '.join(self.connect_src)}",
            f"frame-src {' '.join(self.frame_src)}",
            f"worker-src {' '.join(self.worker_src)}",
            "frame-ancestors 'none'",
            "base-uri 'self'",
            "form-action 'self'",
            "object-src 'none'",
        ]
        if scheme == "https":
            directives.append("upgrade-insecure-requests")
        return "; ".join(directives)

    async def dispatch(self, request: Request, call_next) -> Response:
        response = await call_next(request)

        if not self.enabled:
            return response

        scheme = request.url.scheme
        csp = self._build_csp(scheme)

        # CSP：默认强制；CSP_REPORT_ONLY=1 时改为仅上报（不阻断，便于灰度）。
        if self.csp_report_only:
            response.headers["Content-Security-Policy-Report-Only"] = csp
        else:
            response.headers["Content-Security-Policy"] = csp

        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Permissions-Policy"] = _permissions_policy(request.url.path)
        if scheme == "https":
            response.headers["Strict-Transport-Security"] = (
                "max-age=31536000; includeSubDomains"
            )
        return response
