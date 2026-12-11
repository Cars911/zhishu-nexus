# ============================================================
#  device_risk.py - 设备风险分级
#  五级：green / yellow / orange / red / black
#  维度：设备授权 + IP城市习惯 + GPS/IP匹配 + 时间异常
# ============================================================
import time
import math
from typing import Optional

import database

# 风险等级
RISK_GREEN = "green"
RISK_YELLOW = "yellow"
RISK_ORANGE = "orange"
RISK_RED = "red"
RISK_BLACK = "black"

# 时间窗口（秒）
TIME_NORMAL_RANGE = 24 * 3600  # 允许 24 小时内的时间偏差

# GPS 与 IP 距离阈值（公里），超过则认为不匹配
GPS_IP_DISTANCE_THRESHOLD = 200


def ip_to_city(ip: str) -> str:
    """
    IP → 城市。
    生产环境应调用 IP 地理定位 API（如 ip-api.com / 高德）。
    本地测试返回固定城市。
    """
    if ip.startswith(("127.", "192.168.", "10.", "172.")):
        return "本地"
    if not ip or ip in ("127.0.0.1", "localhost", "::1"):
        return "本地"
    # 占位：实际应调用 API
    try:
        import requests
        resp = requests.get(f"https://ip-api.com/json/{ip}?lang=zh-CN", timeout=3)
        data = resp.json()
        if data.get("status") == "success":
            return data.get("city", "") or data.get("regionName", "")
    except Exception:
        pass
    return "未知"


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """计算两个经纬度之间的距离（公里）"""
    R = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (math.sin(dlat / 2) ** 2 +
         math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) *
         math.sin(dlon / 2) ** 2)
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def parse_gps(gps_str: str) -> Optional[tuple[float, float]]:
    """解析 "lat,lon" 格式"""
    try:
        lat, lon = gps_str.split(",")
        return float(lat), float(lon)
    except Exception:
        return None


def assess_risk(
    device_id: str,
    user_id: str,
    ip: str,
    gps: str,
    client_timestamp: int,
) -> dict:
    """
    综合评估风险等级。
    返回 { level, reason, city, action }
    action: allow / review / quarantine / reject
    """
    reasons = []

    # 1. 设备授权检查
    if not database.is_device_authorized(device_id):
        reasons.append("设备未授权")
        return {
            "level": RISK_RED,
            "reason": "; ".join(reasons),
            "city": "",
            "action": "quarantine",
        }

    # 2. IP 城市检查
    city = ip_to_city(ip)
    device = database.get_device(device_id)
    last_city = device.get("last_city", "") if device else ""

    if last_city and city and city != last_city:
        reasons.append(f"IP城市变化: {last_city} → {city}")
        # 城市变化但设备已授权 → 橙色
        level = RISK_ORANGE
    else:
        level = RISK_GREEN

    # 3. GPS 与 IP 匹配检查
    if gps:
        gps_coords = parse_gps(gps)
        if gps_coords:
            # 简化：如果有上次 GPS，比较距离
            last_gps = device.get("last_gps", "") if device else ""
            if last_gps:
                last_coords = parse_gps(last_gps)
                if last_coords:
                    dist = haversine_km(
                        gps_coords[0], gps_coords[1],
                        last_coords[0], last_coords[1]
                    )
                    if dist > GPS_IP_DISTANCE_THRESHOLD:
                        reasons.append(f"GPS位置跳变: {dist:.0f}km")
                        if level in (RISK_GREEN, RISK_YELLOW):
                            level = RISK_ORANGE

    # 4. 时间检查
    now = int(time.time())
    if abs(client_timestamp - now) > TIME_NORMAL_RANGE:
        reasons.append(f"客户端时间异常: 偏差 {abs(client_timestamp - now) // 3600}h")
        if level == RISK_GREEN:
            level = RISK_YELLOW

    # 5. 频率检查（简单：同一设备 1 分钟内超过 10 次上传 → 黑色）
    # 这里简化处理，实际应引入滑动窗口

    # 综合判断
    if level == RISK_GREEN and not reasons:
        action = "allow"
        reason = "正常"
    elif level == RISK_GREEN:
        # 有轻微原因但仍为绿色
        action = "allow"
        reason = "; ".join(reasons)
    elif level == RISK_YELLOW:
        action = "allow"
        reason = "; ".join(reasons)
    elif level == RISK_ORANGE:
        action = "review"
        reason = "; ".join(reasons)
    elif level == RISK_RED:
        action = "quarantine"
        reason = "; ".join(reasons)
    else:
        action = "reject"
        reason = "; ".join(reasons)

    # 记录风险日志
    database.add_risk_log(
        archive_id="",
        device_id=device_id,
        user_id=user_id,
        risk_level=level,
        reason=reason,
        ip=ip,
        city=city,
        gps=gps,
    )

    # 更新设备信息
    database.update_device_info(device_id, ip=ip, city=city, gps=gps)

    return {
        "level": level,
        "reason": reason,
        "city": city,
        "action": action,
    }


# 中文等级映射
RISK_LABELS = {
    RISK_GREEN: "正常",
    RISK_YELLOW: "关注",
    RISK_ORANGE: "警告",
    RISK_RED: "暂扣",
    RISK_BLACK: "拒绝",
}

ACTION_LABELS = {
    "allow": "正常入库",
    "review": "入库 + 通知管理员",
    "quarantine": "暂扣 + 通知管理员",
    "reject": "拒绝 + 锁定",
}
