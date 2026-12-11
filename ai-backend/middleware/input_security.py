# middleware/input_security.py
# ============================================================
#  智枢 · 统一输入安全中间件（Input Security Guardrails）
#
#  纯 ASGI 中间件（不用 BaseHTTPMiddleware）：自己读取并回放 request body，
#  避免 Starlette BaseHTTPMiddleware 在流式请求下的 body 消费陷阱。
#
#  覆盖范围：
#    - POST / PUT / PATCH 的 application/json (+json) Body：
#        递归遍历所有字符串值 → 拦截 Prompt Injection / SQL 注入（400）
#        → 去 HTML 标签与危险字符 → 手机号 / 身份证号替换为 [REDACTED]
#    - multipart/form-data：对每个文件部件执行「后缀白名单 + Magic Number
#        + 10MB 上限 + 图片马」校验；原始 body 字节原样回放，不破坏上传。
#    - 其余方法 / Content-Type 直接放行，不改变既有行为。
#
#  ⚠️ 接入说明（重要）：
#    按本次任务的约束，main.py / api_gateway.py 不允许改动，所以本中间件
#    **默认未挂载到主应用**，也不会改变 OpenAPI 的 99 操作数契约。
#    待并行模块合并后，由负责人在 api_gateway.py 加一行即可启用：
#
#        from middleware.input_security import install_input_security
#        install_input_security(app)   # 放在 app 创建之后、启动之前
#
#    也可用 ``app.add_middleware(InputSecurityMiddleware, config=...)`` 手工挂载。
#    纯函数能力全部在 services/guardrails.py，可单独作为依赖 / 钩子调用。
# ============================================================
from __future__ import annotations

import json
import os
import re
from typing import Any

from starlette.responses import JSONResponse

from services.guardrails import (
    GuardrailsConfig,
    GuardrailViolation,
    enforce_upload,
    inspect_text,
)

GUARDED_METHODS = frozenset({"POST", "PUT", "PATCH"})
MAX_JSON_DEPTH = 32

# 凭据类字段：仍做注入检测，但不做清洗 / 脱敏，避免把密码、token 改坏
DEFAULT_NO_TRANSFORM_KEYS = frozenset({
    "password", "passwd", "pwd", "new_password", "old_password",
    "token", "access_token", "refresh_token", "id_token",
    "api_key", "apikey", "secret", "client_secret", "private_key",
    "signature", "slide_token", "captcha", "verify_code",
})

_BOUNDARY_RE = re.compile(r'boundary=(?:"([^"]+)"|([^;\s]+))', re.IGNORECASE)
_FILENAME_RE = re.compile(rb'filename\s*=\s*"([^"]*)"', re.IGNORECASE)


class InputSecurityMiddleware:
    """FastAPI / Starlette 输入安全中间件（纯 ASGI，零业务耦合）。"""

    def __init__(self, app, *, config: GuardrailsConfig | None = None) -> None:
        self.app = app
        self.config = config or GuardrailsConfig.from_env()
        raw = os.getenv("GUARDRAILS_NO_TRANSFORM_KEYS", "").strip()
        self.no_transform_keys = (
            frozenset(k.strip().lower() for k in raw.split(",") if k.strip())
            if raw
            else DEFAULT_NO_TRANSFORM_KEYS
        )

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        cfg = self.config
        if (
            not cfg.enabled
            or scope.get("method", "").upper() not in GUARDED_METHODS
        ):
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "") or ""
        if any(path.startswith(prefix) for prefix in cfg.skip_paths if prefix):
            await self.app(scope, receive, send)
            return

        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        content_type_raw = headers.get(b"content-type", b"").decode("latin-1")
        content_type = content_type_raw.split(";", 1)[0].strip().lower()
        is_json = content_type == "application/json" or content_type.endswith("+json")
        is_multipart = content_type == "multipart/form-data"
        if not (is_json or is_multipart):
            await self.app(scope, receive, send)
            return

        declared_length = headers.get(b"content-length", b"")
        if declared_length.isdigit() and int(declared_length) > cfg.max_body_bytes:
            await self._error(scope, send, 413, "请求体超过安全上限", kind="payload_too_large")
            return

        body, too_large = await self._read_body(receive, cfg.max_body_bytes)
        if too_large:
            await self._error(scope, send, 413, "请求体超过安全上限", kind="payload_too_large")
            return

        new_body = body

        if is_multipart:
            violation = self._check_multipart(content_type_raw, body, cfg)
            if violation is not None:
                await self._error(
                    scope, send, violation.status_code, violation.message,
                    kind=violation.kind, findings=violation.findings, field=violation.field,
                )
                return
        elif body:
            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None  # 非法 JSON 原样交给下游，由其返回自己的 4xx
            if payload is not None:
                try:
                    cleaned = self._walk(payload, cfg, path="$", key="", depth=0)
                except GuardrailViolation as exc:
                    await self._error(
                        scope, send, exc.status_code, exc.message,
                        kind=exc.kind, findings=exc.findings, field=exc.field,
                    )
                    return
                new_body = json.dumps(cleaned, ensure_ascii=False).encode("utf-8")

        if new_body != body:
            self._patch_content_length(scope, len(new_body))

        await self.app(scope, self._replay(new_body), send)

    # ---------------- JSON 递归清洗 ----------------
    def _walk(self, value: Any, cfg: GuardrailsConfig, *, path: str, key: str, depth: int) -> Any:
        if depth > MAX_JSON_DEPTH:
            raise GuardrailViolation(
                "JSON 层级过深", kind="payload_too_deep", field=path
            )

        if isinstance(value, str):
            result = inspect_text(value, config=cfg, field_name=path)
            if result.blocked:
                raise GuardrailViolation(
                    result.reason, findings=result.findings, field=path
                )
            if key.lower() in self.no_transform_keys:
                return value  # 凭据字段保持原样，只做检测
            return result.cleaned

        if isinstance(value, dict):
            return {
                k: self._walk(v, cfg, path=f"{path}.{k}", key=str(k), depth=depth + 1)
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [
                self._walk(v, cfg, path=f"{path}[{i}]", key=key, depth=depth + 1)
                for i, v in enumerate(value)
            ]
        return value

    # ---------------- multipart 文件校验 ----------------
    def _check_multipart(
        self, content_type_raw: str, body: bytes, cfg: GuardrailsConfig
    ) -> GuardrailViolation | None:
        match = _BOUNDARY_RE.search(content_type_raw)
        if not match:
            return None  # 无法解析 boundary 时不阻断，交由下游处理
        boundary = (match.group(1) or match.group(2)).encode("latin-1")
        delimiter = b"--" + boundary

        for part in body.split(delimiter)[1:]:
            if part.startswith(b"--"):
                continue  # 结束标记
            head, sep, data = part.partition(b"\r\n\r\n")
            if not sep:
                continue
            filename_match = _FILENAME_RE.search(head)
            if not filename_match:
                continue  # 普通表单字段，不参与文件校验
            filename = filename_match.group(1).decode("utf-8", "replace")
            content = data
            if content.startswith(b"\r\n"):
                content = content[2:]
            if content.endswith(b"\r\n"):
                content = content[:-2]
            try:
                enforce_upload(filename, content, config=cfg)
            except GuardrailViolation as exc:
                return exc
        return None

    # ---------------- ASGI 工具 ----------------
    @staticmethod
    async def _read_body(receive, limit: int) -> tuple[bytes, bool]:
        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                break
            chunk = message.get("body", b"") or b""
            total += len(chunk)
            if total > limit:
                return b"", True
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        return b"".join(chunks), False

    @staticmethod
    def _replay(body: bytes):
        """把已经消费掉的 body 重新喂给下游，且不会在二次调用时挂起。"""
        done = False

        async def receive():
            nonlocal done
            if done:
                return {"type": "http.request", "body": b"", "more_body": False}
            done = True
            return {"type": "http.request", "body": body, "more_body": False}

        return receive

    @staticmethod
    def _patch_content_length(scope, size: int) -> None:
        original = scope.get("headers", [])
        scope["headers"] = [
            (k, v) for k, v in original if k.lower() != b"content-length"
        ] + [(b"content-length", str(size).encode("ascii"))]

    @staticmethod
    async def _error(scope, send, status: int, detail: str, **extra) -> None:
        payload: dict[str, Any] = {
            "detail": detail,
            "error": extra.get("kind") or "input_security_violation",
        }
        if extra.get("findings"):
            payload["findings"] = list(extra["findings"])
        if extra.get("field"):
            payload["field"] = extra["field"]
        response = JSONResponse(
            status_code=status,
            content=payload,
            headers={"X-Input-Guard": "blocked"},
        )
        await response(scope, InputSecurityMiddleware._replay(b""), send)


def install_input_security(app, *, config: GuardrailsConfig | None = None):
    """一行接入：``install_input_security(app)``。

    不调用它，主应用行为完全不变（满足「不改 main.py」的并行开发约束）。
    """
    app.add_middleware(InputSecurityMiddleware, config=config or GuardrailsConfig.from_env())
    return app
