"""设备配对引导页与下载（按 UA 分发 Android / iOS）。"""
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse

from settings import PAIR_DIR

router = APIRouter(tags=["pair"])


# ============================================================
#  路由：配对网关（UA 检测 → 分发到安卓 / iOS 包）
#  统一包结构：pair_package/{gateway, android, ios}/
# ============================================================
def detect_os(ua: str) -> str:
    if not ua:
        return "unknown"
    ua_lower = ua.lower()
    if "micromessenger" in ua_lower:
        return "wechat"
    if "macintosh" in ua_lower and "mobile" not in ua_lower:
        return "ios_possible_ipad"
    if "iphone" in ua_lower or "ipad" in ua_lower or "ipod" in ua_lower:
        return "ios"
    if "android" in ua_lower:
        return "android"
    return "unknown"


@router.get("/pair/setup", response_class=HTMLResponse)
def pair_setup(request: Request):
    """网关入口：检测系统 → 自动分发到对应平台设置页"""
    path = PAIR_DIR / "gateway" / "index.html"
    if not path.exists():
        raise HTTPException(status_code=404, detail="网关页面不存在")
    return FileResponse(path)


@router.get("/pair/android/setup", response_class=HTMLResponse)
def pair_android_setup():
    """安卓设置引导页"""
    path = PAIR_DIR / "android" / "setup.html"
    if not path.exists():
        raise HTTPException(status_code=404, detail="页面不存在")
    return FileResponse(path)


@router.get("/pair/ios/setup", response_class=HTMLResponse)
def pair_ios_setup():
    """iOS 设置引导页"""
    path = PAIR_DIR / "ios" / "setup.html"
    if not path.exists():
        raise HTTPException(status_code=404, detail="页面不存在")
    return FileResponse(path)


# ---------- 安卓包下载 ----------
@router.get("/pair/android/crypto.py")
def download_android_crypto():
    path = PAIR_DIR / "android" / "crypto.py"
    if not path.exists():
        raise HTTPException(status_code=404, detail="文件未准备好")
    return FileResponse(path, filename="crypto.py")


@router.get("/pair/android/setup_android.sh")
def download_android_setup():
    path = PAIR_DIR / "android" / "setup_android.sh"
    if not path.exists():
        raise HTTPException(status_code=404, detail="文件未准备好")
    return FileResponse(path, filename="setup_android.sh")


# ---------- iOS 包下载 ----------
@router.get("/pair/ios/crypto_web.js")
def download_ios_crypto_web():
    path = PAIR_DIR / "ios" / "crypto_web.js"
    if not path.exists():
        raise HTTPException(status_code=404, detail="文件未准备好")
    return FileResponse(path, filename="crypto_web.js")


@router.get("/pair/ios/client.js")
def download_ios_client():
    path = PAIR_DIR / "ios" / "client.js"
    if not path.exists():
        raise HTTPException(status_code=404, detail="文件未准备好")
    return FileResponse(path, filename="client.js")


@router.get("/pair/ios/setup.js")
def download_ios_setup():
    path = PAIR_DIR / "ios" / "setup.js"
    if not path.exists():
        raise HTTPException(status_code=404, detail="文件未准备好")
    return FileResponse(path, filename="setup.js")


# ---------- 兼容旧版下载路径（重定向到新结构）----------
@router.get("/pair/crypto.py")
def legacy_crypto_py():
    return FileResponse(PAIR_DIR / "android" / "crypto.py", filename="crypto.py")

@router.get("/pair/crypto.js")
def legacy_crypto_js():
    return FileResponse(PAIR_DIR / "ios" / "client.js", filename="client.js")