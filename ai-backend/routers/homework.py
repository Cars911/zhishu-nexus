"""作业识别/讲解、作文生成、Python 学习项目。"""
import asyncio
import base64

from fastapi.responses import Response
from fastapi import APIRouter, Depends, HTTPException

import database
from ai_service import deepseek_chat as _deepseek_chat
from services import call_quota, llm_billing
from services import upstream_gate
from config import Config
from dependencies import get_current_user
from ocr_provider import recognize_image
from schemas import (
    EssayGenerateRequest,
    HomeworkSolveRequest,
    OCRRequest,
    PythonOnboardRequest,
    PythonProjectRequest,
)

router = APIRouter(tags=["homework"])


async def _call_llm(messages, deep_thinking=False):
    """统一走全站上游闸门，避免这些接口绕过并发上限把线程池吃光。"""
    if deep_thinking:
        return await upstream_gate.call_upstream(_deepseek_chat, messages, True)
    # 保持与原 to_thread(fn, messages) 一致的调用形状
    return await upstream_gate.call_upstream(_deepseek_chat, messages)


@router.post("/v1/homework/solve")
async def solve_homework(
    req: HomeworkSolveRequest,
    current_user: dict = Depends(get_current_user),
):
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="题目内容不能为空")
    if len(text) > 30000:
        raise HTTPException(status_code=413, detail="文本不能超过 30000 个字符")

    if req.action == "summary":
        system_prompt = "你是学习笔记整理助手。请用简洁、清晰的要点总结给定的题目解析和结论，不要添加材料中没有的信息。"
        user_prompt = text
    else:
        # 防幻觉强约束：前端 OCR 结果可能残缺，模型不得自行脑补题目
        system_prompt = (
            "你是一个严谨的试卷解析助手。请严格只依据用户提供的文本进行解答。"
            "如果用户提供的题目残缺、缺少选项或没有题号，请直接回复‘题目信息不全，请提供完整题目’，"
            "绝对禁止自行编造、猜测或补充题目信息！"
        )
        user_prompt = (
            "在题目完整的前提下，请先给出明确答案，再用适合学生理解的步骤解释依据；"
            "数学题列出必要算式，语文题说明文本依据。不要输出隐藏思维链。\n\n"
            f"题目文本如下：\n{text}"
        )

    result = await _call_llm([
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ])
    reply = result.get("reply", "").strip()
    if not reply or reply.startswith("[错误]"):
        raise HTTPException(status_code=502, detail=reply or "AI 暂时没有返回内容")

    await asyncio.to_thread(
        llm_billing.bill_llm_call,
        current_user.get("uid"), user_prompt, reply, result.get("usage"),
    )
    await asyncio.to_thread(database.add_conversation, current_user["username"], "user", user_prompt, Config.DEEPSEEK_MODEL)
    await asyncio.to_thread(database.add_conversation, current_user["username"], "assistant", reply, Config.DEEPSEEK_MODEL)
    return {"ok": True, "reply": reply, "action": req.action, "model_used": Config.DEEPSEEK_MODEL}


@router.post("/v1/ocr")
async def ocr_image(
    req: OCRRequest,
    response: Response,
    current_user: dict = Depends(get_current_user),
):
    """后端 OCR：接收 base64 图片，调用 OCR 抽象层（默认 ocrspace → baidu → ...）识别文字。"""
    raw = req.image_base64.strip()
    if raw.startswith("data:"):
        # 去掉 "data:<mime>;base64," 前缀
        raw = raw.split(",", 1)[1]
    try:
        image_bytes = base64.b64decode(raw)
    except Exception:
        raise HTTPException(status_code=400, detail="image_base64 不是合法的 base64")
    if not image_bytes:
        raise HTTPException(status_code=400, detail="图片数据为空")
    if len(image_bytes) > 10 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="图片过大（上限 10MB）")

    # 校验通过、真正调用外部 OCR 之前预扣一次（非法图片不占额度）
    call_quota.charge(current_user.get("uid"), "ocr")

    try:
        result = await recognize_image(image_bytes, req.mime_type)
    except Exception as exc:  # noqa: BLE001 - 外部 OCR 抛错也要退额度
        call_quota.refund(current_user.get("uid"), "ocr")
        raise HTTPException(status_code=503, detail=f"OCR 服务暂不可用: {exc}") from exc
    if not result.get("ok"):
        # 没识别出东西不收钱
        call_quota.refund(current_user.get("uid"), "ocr")
        raise HTTPException(status_code=502, detail=result.get("error") or "OCR 识别失败")
    call_quota.attach_headers(response, "ocr", current_user.get("uid"))
    return {
        "ok": True,
        "provider": result.get("provider"),
        "text": result.get("text"),
        "segments": result.get("segments"),
    }


@router.post("/v1/essay/generate")
async def generate_essay(
    req: EssayGenerateRequest,
    current_user: dict = Depends(get_current_user),
):
    topic = req.topic.strip()
    if not topic:
        raise HTTPException(status_code=400, detail="作文题目不能为空")

    style_name = req.style or "议论文"
    title = (req.title or "").strip() or f"{style_name}：{topic[:20]}"
    target_length = max(200, min(req.length, 2000))

    system_prompt = (
        "你是一名中学语文教师，擅长命题作文训练和语言润色。请直接输出一篇完整作文，"
        "结构清晰，内容充实，语言自然，适合中学生写作训练。"
        "请遵循题目要求，不要在正文前加说明，也不要出现额外注释。"
    )
    user_prompt = (
        f"作文题目：{topic}\n"
        f"作文体裁：{style_name}\n"
        f"目标字数：约{target_length}字\n"
        f"请写一篇完整正文，并在开头给出标题：{title}\n"
        "要求：标题简洁有力，文体符合要求，论点清晰、论据具体、段落有层次。"
    )

    result = await _call_llm([
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ])
    reply = result.get("reply", "").strip()
    if not reply or reply.startswith("[错误]"):
        raise HTTPException(status_code=502, detail=reply or "作文生成失败")

    await asyncio.to_thread(
        llm_billing.bill_llm_call,
        current_user.get("uid"), user_prompt, reply, result.get("usage"),
    )
    await asyncio.to_thread(database.add_conversation, current_user["username"], "user", user_prompt, Config.DEEPSEEK_MODEL)
    await asyncio.to_thread(database.add_conversation, current_user["username"], "assistant", reply, Config.DEEPSEEK_MODEL)
    return {
        "ok": True,
        "title": title,
        "content": reply,
        "style": style_name,
        "length": len(reply),
        "model_used": Config.DEEPSEEK_MODEL,
    }


@router.post("/v1/python/onboard")
async def python_onboard(
    req: PythonOnboardRequest,
    current_user: dict = Depends(get_current_user),
):
    language = req.language or "python"
    system_prompt = (
        "你是一名耐心的编程导师。请用中文一步一步引导新用户完成第一个Python项目，"
        "每一步都简单、清晰、可执行。语气鼓励且专业。"
    )
    user_prompt = (
        f"当前用户正在学习 {language}。请为他生成一个第一次打开编程工作区时的详细引导，"
        "内容包括：1）为什么要先创建项目；2）如何创建第一个项目；3）如何写一个 hello world；"
        "4）如何保存项目到服务端；5）下一步练习建议。不要用过多术语，用鼓励的方式讲。"
    )

    result = await _call_llm([
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ], deep_thinking=True)
    guide = result.get("reply", "").strip() or (
        "第一步：创建一个名为 my_first_project 的 Python 项目。\n"
        "第二步：在代码区写入 print('Hello, World!')。\n"
        "第三步：点击保存，项目会同步到服务器。\n"
        "第四步：逐步练习变量、循环和函数。"
    )
    await asyncio.to_thread(
        llm_billing.bill_llm_call,
        current_user.get("uid"), user_prompt, guide, result.get("usage"),
    )
    return {"ok": True, "language": language, "guide": guide}


@router.get("/v1/python/projects")
def list_python_projects(current_user: dict = Depends(get_current_user)):
    projects = database.list_python_projects(current_user["username"])
    return {"ok": True, "projects": projects}


@router.post("/v1/python/projects")
def create_python_project(
    req: PythonProjectRequest,
    current_user: dict = Depends(get_current_user),
):
    name = (req.name or "my_first_project").strip() or "my_first_project"
    project = database.create_python_project(
        current_user["username"],
        name=name,
        language=req.language,
        code=req.code or "print('Hello, World!')\n",
        description=req.description or "我的第一个 Python 项目",
    )
    if not project:
        raise HTTPException(status_code=500, detail="创建项目失败")
    project["project_id"] = project["id"]
    project.pop("id", None)
    return {"ok": True, **project}


@router.get("/v1/python/projects/{project_id}")
def get_python_project_detail(project_id: int, current_user: dict = Depends(get_current_user)):
    project = database.get_python_project(current_user["username"], project_id)
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")
    project["project_id"] = project["id"]
    project.pop("id", None)
    return {"ok": True, **project}


@router.post("/v1/python/projects/{project_id}/save")
def save_python_project(
    project_id: int,
    req: PythonProjectRequest,
    current_user: dict = Depends(get_current_user),
):
    project = database.save_python_project(
        current_user["username"],
        project_id,
        name=req.name,
        language=req.language,
        code=req.code,
        description=req.description,
    )
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")
    project["project_id"] = project["id"]
    project.pop("id", None)
    return {"ok": True, **project}
