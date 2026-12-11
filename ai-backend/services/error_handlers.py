"""SQLite 错误 → HTTP 语义映射。

背景：并发写入时 `sqlite3` 会等 `busy_timeout`（本项目 5s），等不到就抛
`sqlite3.OperationalError: database is locked`。在那之前它是走到 catch-all 的
`@app.exception_handler(Exception)` —— 用户看到「项目有错误，请联系管理员」，
后台还会写一份 error report，把一个**预期内的瞬时并发**记成了一次「异常」。
"""
import sqlite3

from fastapi.responses import JSONResponse

# sqlite 的锁/忙错误文案在各平台一致：locked / busy
_BUSY_MARKERS = ("locked", "busy")


def is_db_busy(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in _BUSY_MARKERS)


def db_busy_response() -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={"detail": "数据库繁忙，请稍后重试", "error": "db_busy"},
        headers={"Retry-After": "1"},
    )


async def handle_db_operational_error(request, exc: sqlite3.OperationalError) -> JSONResponse:
    if is_db_busy(exc):
        return db_busy_response()
    return JSONResponse(
        status_code=500,
        content={"detail": "数据库错误", "error": "db_error"},
    )
