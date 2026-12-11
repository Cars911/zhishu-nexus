# 兼容入口别名。
# ASGI 应用真实定义在 api_gateway.py；这里仅做转发，
# 使 `uvicorn main:app` 与 `uvicorn api_gateway:app` 两种启动方式等价。
from api_gateway import app  # noqa: F401

__all__ = ["app"]
