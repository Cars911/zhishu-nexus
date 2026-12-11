"""意图识别（不调用大模型）。"""
from fastapi import APIRouter

from ai_service import detect_intent
from schemas import IntentRequest

router = APIRouter(tags=["intent"])


@router.post("/v1/intent")
def intent(req: IntentRequest):
    intent_type = detect_intent(req.message)
    intent_names = {
        "chat": "聊天对话",
        "draw": "画图生成",
        "map": "地图导航",
        "search": "联网搜索"
    }
    return {
        "intent": intent_type,
        "intent_name": intent_names.get(intent_type, "未知"),
        "message": f"识别为「{intent_names.get(intent_type, '未知')}」意图"
    }