"""智枢版本号唯一真源。

任何对外展示（OpenAPI ``info.version``、``/health`` 响应、启动横幅、README 徽章、
发布公告）都必须引用这里的常量，禁止再手写 ``2.1`` / ``2.2`` / ``V1.1`` 等散落版本串。

修订记录：
- 2026-12-07 V1.0.0：首个开源正式版，统一此前并存的 2.1 / 2.2 / V1.1 口径。
"""

APP_NAME = "智枢 Nexus AI"
APP_VERSION = "1.0.0"
APP_VERSION_TAG = f"v{APP_VERSION}"

__all__ = ["APP_NAME", "APP_VERSION", "APP_VERSION_TAG"]
