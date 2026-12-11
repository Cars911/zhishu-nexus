"""网络安全分区后端 API（仅管理员）。

提供两类能力：
1. 安全态势总览 ``/v1/admin/security/overview``：汇总网关层的各项安全配置
   （响应头 / CORS / 文档暴露 / 账户锁定 / 密码策略 / 审计日志 / TLS），
   并给出可量化的检查项（pass / warn / fail），供前端「网络安全」分区展示。
2. 安全事件审计 ``/v1/admin/security/events`` 与其清空接口：读取
   ``services.security_audit`` 记录的认证成败、限流、锁定等事件。

本路由整体 ``include_in_schema=False`` 注册，避免改变公开接口契约（99 个操作数）。
"""
import os

from fastapi import APIRouter, Depends, Request

from dependencies import require_admin
from routers.auth import (
    _LOCKOUT_DURATION_SECONDS,
    _LOCKOUT_MAX_FAILS,
    _LOCKOUT_WINDOW_SECONDS,
)
from services import security_audit

router = APIRouter(tags=["security"])


def _flag(name: str, default: bool = True) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return False
    if raw in ("1", "true", "yes", "on"):
        return True
    return default


@router.get("/v1/admin/security/overview")
def security_overview(request: Request, current_user: dict = Depends(require_admin)):
    # 延迟导入，避免与 api_gateway 的导入顺序形成循环
    from api_gateway import _cors_origins, _DOCS_ENABLED

    headers_enabled = _flag("SECURITY_HEADERS_ENABLED", default=True)
    csp_report_only = _flag("CSP_REPORT_ONLY", default=False)
    tls = request.url.scheme == "https"
    admin_code_set = bool(os.getenv("ADMIN_VERIFY_CODE", "").strip())
    jwt_secret_set = bool(os.getenv("JWT_SECRET", "").strip())
    cors_wildcard = "*" in _cors_origins

    posture = {
        "headers_enabled": headers_enabled,
        "csp_report_only": csp_report_only,
        "cors_origins": _cors_origins,
        "cors_wildcard": cors_wildcard,
        "cors_methods": ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        "docs_enabled": bool(_DOCS_ENABLED),
        "tls": tls,
        "jwt_expire_hours": int(os.getenv("JWT_EXPIRE_HOURS", "12")),
        "password_min_length": 10,
        "admin_password_min_length": 12,
        "password_requires_letter_and_digit": True,
        "account_lockout": {
            "max_fails": _LOCKOUT_MAX_FAILS,
            "window_seconds": _LOCKOUT_WINDOW_SECONDS,
            "duration_seconds": _LOCKOUT_DURATION_SECONDS,
        },
        "login_rate_limit": {"window_seconds": 60, "max_attempts": 10},
        "admin_code_configured": admin_code_set,
        "jwt_secret_configured": jwt_secret_set,
        "audit_log_enabled": True,
    }

    # 量化检查项
    checks = []

    if not headers_enabled:
        checks.append({"id": "headers", "label": "安全响应头（CSP/HSTS 等）", "status": "fail",
                       "detail": "SECURITY_HEADERS_ENABLED 关闭，未施加任何安全响应头"})
    elif csp_report_only:
        checks.append({"id": "headers", "label": "安全响应头（CSP/HSTS 等）", "status": "warn",
                       "detail": "已开启但 CSP 处于「仅上报」模式，未真正拦截"})
    else:
        checks.append({"id": "headers", "label": "安全响应头（CSP/HSTS 等）", "status": "pass",
                       "detail": "CSP / X-Frame-Options / HSTS / Referrer-Policy 等已强制施加"})

    checks.append({
        "id": "tls", "label": "传输层加密 (HTTPS/TLS)",
        "status": "pass" if tls else "warn",
        "detail": "当前为 HTTPS，HSTS 已生效" if tls else "当前为 HTTP，HSTS 不生效（仅本机/内网可接受）",
    })

    checks.append({
        "id": "docs", "label": "API 文档暴露面",
        "status": "pass" if not _DOCS_ENABLED else "warn",
        "detail": "Swagger/ReDoc/OpenAPI 文档已关闭" if not _DOCS_ENABLED
        else "Swagger/ReDoc/OpenAPI 文档仍对外暴露，生产建议 DOCS_ENABLED=0",
    })

    checks.append({
        "id": "cors", "label": "跨域 (CORS) 来源",
        "status": "fail" if cors_wildcard else "pass",
        "detail": "CORS 允许任意来源（*），风险极高" if cors_wildcard
        else f"CORS 为显式白名单（{len(_cors_origins)} 个来源）",
    })

    checks.append({
        "id": "admin_code", "label": "管理员二次验证码",
        "status": "pass" if admin_code_set else "fail",
        "detail": "已配置 ADMIN_VERIFY_CODE" if admin_code_set else "未配置 ADMIN_VERIFY_CODE，管理员登录被禁用（安全）但需补配",
    })

    checks.append({
        "id": "jwt_secret", "label": "JWT 签名密钥",
        "status": "pass" if jwt_secret_set else "warn",
        "detail": "已通过环境变量显式配置" if jwt_secret_set
        else "未配置，启动时使用随机生成并落盘（重启前有效，建议显式配置 JWT_SECRET）",
    })

    checks.append({
        "id": "lockout", "label": "账户暴力破解防护",
        "status": "pass",
        "detail": f"按 IP 限流(10/60s) + 按账户锁定({_LOCKOUT_MAX_FAILS}次/{_LOCKOUT_WINDOW_SECONDS // 60}分钟)",
    })

    checks.append({
        "id": "password", "label": "密码强度策略",
        "status": "pass",
        "detail": "普通≥10位含字母+数字；管理员≥12位含字母+数字",
    })

    checks.append({
        "id": "audit", "label": "安全审计日志",
        "status": "pass",
        "detail": "认证成败 / 限流 / 锁定 / 管理动作均已写入 data/security_audit.log",
    })

    # 态势评分：pass=1, warn=0.5, fail=0
    score_map = {"pass": 1.0, "warn": 0.5, "fail": 0.0}
    score = round(100 * sum(score_map[c["status"]] for c in checks) / len(checks)) if checks else 0

    return {"ok": True, "posture": posture, "checks": checks, "score": score}


@router.get("/v1/admin/security/events")
def security_events(
    category: str = "",
    severity: str = "",
    limit: int = 100,
    offset: int = 0,
    current_user: dict = Depends(require_admin),
):
    """读取安全审计事件（可按类别 / 级别过滤并分页）。"""
    return security_audit.get_events(
        limit=limit, offset=offset,
        category=category or None, severity=severity or None,
    )


@router.post("/v1/admin/security/events/clear")
def clear_security_events(current_user: dict = Depends(require_admin)):
    """清空安全审计日志（仅管理员）。"""
    cleared = security_audit.clear_events()
    security_audit.record_event(
        "admin", "security_log_cleared",
        detail=f"管理员 {current_user.get('username', '')} 清空了 {cleared} 条安全审计日志",
        username=current_user.get("username"), severity="warning",
    )
    return {"ok": True, "cleared": cleared}
