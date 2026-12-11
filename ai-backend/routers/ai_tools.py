"""AI 工具：画图、计算器、地图、联网搜索。"""
import asyncio
import ast
import io
import os
import operator
import sys
import time

import requests
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel

import database
from ai_service import deepseek_chat, web_search as _web_search
from services import call_quota, image_service, llm_billing
from services import upstream_gate
from dependencies import get_current_user
from path_safety import PathTraversalError, safe_filename
from events import event_bus
from schemas import DrawRequest, MapRequest, SearchRequest
from settings import (
    AGNES_API_KEY,
    AGNES_BASE_URL,
    AGNES_IMAGE_MODEL,
    AMAP_KEY,
    DASHSCOPE_API_KEY,
    DASHSCOPE_IMAGE_URL,
    HF_IMAGE_MODEL,
    HF_TOKEN,
    POLLINATIONS_BASE,
    POLLINATIONS_TIMEOUT,
    SEARCH_API_KEY,
)

# 搜索整请求预算：主源 15s 超时后再走聚合平台，最坏能把线程按住半分钟。
# 用 wait_for 给调用方一个硬上限（线程本身仍会跑到自己的 socket 超时，这是 Python 的限制）。
DEFAULT_SEARCH_TOTAL_BUDGET = 25.0


def search_total_budget() -> float:
    """每次调用都读环境变量，方便测试与线上调参（非法值回落默认）。"""
    raw = os.getenv("SEARCH_TOTAL_BUDGET")
    if raw is None or not raw.strip():
        return DEFAULT_SEARCH_TOTAL_BUDGET
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_SEARCH_TOTAL_BUDGET
    return value if value > 0 else DEFAULT_SEARCH_TOTAL_BUDGET


router = APIRouter(tags=["ai-tools"])

# 画图是一次「最多四个 provider 依次重试」的链路。每个 provider 自己有 requests 超时，
# 但串起来最坏情况是 4 × 超时——单 worker 的线程池就这么被占住了（anyio 默认 40 个线程，
# 40 个这样的请求就能把整个应用的同步端点一起拖死）。所以这里加两个上限：
# 单次尝试上限 + 整请求预算，预算用完直接 504，不再往下试。
_DRAW_ATTEMPT_TIMEOUT = float(os.getenv("DRAW_ATTEMPT_TIMEOUT", "30"))
_DRAW_TOTAL_BUDGET = float(os.getenv("DRAW_TOTAL_BUDGET", "75"))
# 单测里替换成假时钟，就能确定性地验证「预算用完就停」，不必真的等超时
_now = time.monotonic


def _draw_with_agnes(prompt: str, width: int, height: int, model: str) -> bytes:
    """调用 Agnes AI 生图（免费，兼容 OpenAI 格式），返回图片二进制"""
    # prompt 增强：自动加质量描述词，提升生成质量
    quality_suffix = "，高质量，高清细节，专业摄影，8k，杰作"
    enhanced_prompt = prompt if any(k in prompt for k in ["高质量", "高清", "8k", "杰作", "masterpiece", "high quality"]) else prompt + quality_suffix

    # 将宽高转为 Agnes 支持的 size + ratio
    ratio = f"{width}:{height}"
    ratio_map = {
        "1024:1024": "1:1", "768:1024": "3:4", "1024:768": "4:3",
        "1280:720": "16:9", "720:1280": "9:16", "1024:1536": "2:3",
        "1536:1024": "3:2"
    }
    ratio = ratio_map.get(ratio, ratio)
    total = width * height
    if total <= 1024 * 1024:
        size = "2K"
    elif total <= 1536 * 1536:
        size = "3K"
    elif total <= 2048 * 2048:
        size = "4K"
    else:
        size = "4K"

    payload = {
        "model": model or AGNES_IMAGE_MODEL,
        "prompt": enhanced_prompt,
        "size": size,
        "ratio": ratio,
        "response_format": "url"
    }
    headers = {
        "Authorization": f"Bearer {AGNES_API_KEY}",
        "Content-Type": "application/json"
    }

    # 重试 2 次，但 401/403（key 失效）立即抛出，不浪费时间
    last_err = None
    for attempt in range(3):
        try:
            resp = requests.post(f"{AGNES_BASE_URL}/images/generations", json=payload, headers=headers, timeout=30)
            if resp.status_code in (401, 403):
                # key 失效，立刻跳出重试循环，让上层 fallback 到 Pollinations
                raise RuntimeError(f"Agnes key 失效(HTTP {resp.status_code}): {resp.text[:120]}")
            if resp.status_code != 200:
                last_err = f"HTTP {resp.status_code} - {resp.text[:200]}"
                print(f"[Agnes] 尝试 {attempt+1} 失败: {last_err}", flush=True)
                continue

            data = resp.json()
            if "data" not in data or not data["data"]:
                last_err = f"返回异常: {resp.text[:200]}"
                print(f"[Agnes] 尝试 {attempt+1} 返回异常", flush=True)
                continue

            item = data["data"][0]
            img_url = item.get("url")
            b64 = item.get("b64_json")

            if img_url:
                img_resp = requests.get(img_url, timeout=20)
                if img_resp.status_code == 200:
                    print(f"[Agnes] 生图成功，大小={len(img_resp.content)} bytes", flush=True)
                    return img_resp.content
                last_err = f"下载图片失败 HTTP {img_resp.status_code}"
            elif b64:
                import base64
                content = base64.b64decode(b64)
                print(f"[Agnes] 生图成功(b64)，大小={len(content)} bytes", flush=True)
                return content
            else:
                last_err = "返回数据中无图片"
        except requests.Timeout:
            last_err = "请求超时"
            print(f"[Agnes] 尝试 {attempt+1} 超时", flush=True)
        except RuntimeError:
            # 401/403 直接抛出，不再重试
            raise
        except Exception as e:
            last_err = str(e)
            print(f"[Agnes] 尝试 {attempt+1} 异常: {e}", flush=True)

    raise RuntimeError(f"Agnes 生图失败(重试3次): {last_err}")


def _draw_with_hf(prompt: str, width: int, height: int) -> bytes:
    """调用 Hugging Face Inference API（免费，需 HF_TOKEN）"""
    if not HF_TOKEN:
        raise RuntimeError("HF_TOKEN 未配置")
    api_url = f"https://api-inference.huggingface.co/models/{HF_IMAGE_MODEL}"
    headers = {"Authorization": f"Bearer {HF_TOKEN}", "Content-Type": "application/json"}
    payload = {"inputs": prompt, "parameters": {"width": width, "height": height}}
    resp = requests.post(api_url, json=payload, headers=headers, timeout=30)
    if resp.status_code != 200:
        raise RuntimeError(f"HF 返回 {resp.status_code}: {resp.text[:200]}")
    if not resp.headers.get("content-type", "").startswith("image/"):
        raise RuntimeError(f"HF 返回非图片: {resp.headers.get('content-type')}")
    return resp.content


def _draw_with_qwen(prompt: str, width: int, height: int, model: str) -> bytes:
    """调用阿里云百炼 qwen-image 系列生成图片，返回图片二进制"""
    payload = {
        "model": model,
        "prompt": prompt,
        "size": f"{width}x{height}",
        "n": 1
    }
    headers = {
        "Authorization": f"Bearer {DASHSCOPE_API_KEY}",
        "Content-Type": "application/json"
    }
    resp = requests.post(DASHSCOPE_IMAGE_URL, json=payload, headers=headers, timeout=120)
    if resp.status_code != 200:
        raise RuntimeError(f"百炼生图失败: HTTP {resp.status_code} - {resp.text[:300]}")

    data = resp.json()
    if "data" not in data or not data["data"]:
        raise RuntimeError(f"百炼返回异常: {resp.text[:300]}")

    img_url = data["data"][0].get("url")
    if not img_url:
        raise RuntimeError("百炼返回数据中无图片 URL")

    img_resp = requests.get(img_url, timeout=60)
    if img_resp.status_code != 200:
        raise RuntimeError(f"下载图片失败: HTTP {img_resp.status_code}")
    return img_resp.content


def _draw_with_pollinations(prompt: str, width: int, height: int, model: str) -> bytes:
    """调用 Pollinations 免费生图，返回图片二进制"""
    from urllib.parse import quote
    encoded = quote(prompt)
    url = (
        f"{POLLINATIONS_BASE}/{encoded}"
        f"?width={width}&height={height}"
        f"&model={model}&nologo=true"
    )
    resp = requests.get(url, timeout=POLLINATIONS_TIMEOUT, stream=True)
    if resp.status_code != 200:
        raise RuntimeError(f"Pollinations 返回 {resp.status_code}")
    if not resp.content:
        raise RuntimeError("Pollinations 返回空内容")
    return resp.content


async def _call_llm(messages, deep_thinking=False):
    """统一走全站上游闸门，避免这些接口绕过并发上限把线程池吃光。"""
    if deep_thinking:
        return await upstream_gate.call_upstream(deepseek_chat, messages, True)
    # 保持与原 to_thread(fn, messages) 一致的调用形状
    return await upstream_gate.call_upstream(deepseek_chat, messages)


@router.post("/v1/draw")
async def draw(req: DrawRequest, current_user: dict = Depends(get_current_user)):
    """
    画图接口，返回图片二进制。
    provider: auto / agnes / qwen / pollinations / hf
    auto 优先级: Pollinations（最稳）→ 百炼 → Agnes → HF
    """
    user_id = current_user.get("username", "unknown")
    provider = req.provider
    if provider == "auto":
        provider = "pollinations"  # Pollinations 设为默认首选（免费 + 稳定）

    # 校验尺寸（百炼要求总像素在 512*512 ~ 2048*2048 之间）
    total_pixels = req.width * req.height
    if provider == "qwen" and (total_pixels < 512 * 512 or total_pixels > 2048 * 2048):
        scale = (2048 * 2048 / total_pixels) ** 0.5 if total_pixels > 2048 * 2048 else (512 * 512 / total_pixels) ** 0.5
        req.width = int(req.width * scale)
        req.height = int(req.height * scale)

    # 生图是花钱的第三方调用：按用户每日次数预扣，超了直接 429（不做 check-then-act）
    call_quota.charge(current_user.get("uid"), "draw")

    print(f"[Draw] 用户={user_id}, provider={provider}, prompt={req.prompt[:50]}, size={req.width}x{req.height}", flush=True)

    # 主备双通道：配了 NexaAPI / Cloudflare 的 key 就走高质量通道（FLUX.1 Pro → FLUX.1 schnell），
    # 一个 key 都没配时回退到下面那套免费多 provider 链，功能不会因为还没申请 key 就断掉。
    if image_service.configured_channels():
        try:
            t0 = time.time()
            image_uri = await image_service.generate_image(req.prompt, req.width, req.height)
            content = await image_service.fetch_image_bytes(image_uri)
            elapsed = time.time() - t0
            media_type = image_service.guess_media_type(image_uri, content)
            provider = "cloudflare" if image_uri.startswith("data:") else "nexa"
            print(f"[Draw] 成功! provider={provider}(flux), 耗时={elapsed:.1f}s, 大小={len(content)} bytes", flush=True)
            database.add_user_log(
                user_id,
                "draw",
                f"provider={provider}, prompt={req.prompt[:80]}, size={req.width}x{req.height}, 耗时={elapsed:.1f}s",
                "success",
            )
            asyncio.create_task(event_bus.publish("draw", f"用户={user_id}, provider={provider}, 耗时={elapsed:.1f}s", "success"))
            image_response = Response(content=content, media_type=media_type)
            call_quota.attach_headers(image_response, "draw", current_user.get("uid"))
            return image_response
        except image_service.ImageServiceNotConfigured:
            pass  # 上面刚判过，防御性兜底
        except image_service.ImageServiceError as exc:
            # 两条通道都挂了：额度还回去，给一个用户能看懂的错误，而不是 500
            call_quota.refund(current_user.get("uid"), "draw")
            print(f"[Draw] 双通道全部失败: {exc}", flush=True)
            database.add_user_log(user_id, "draw", f"双通道失败: {exc}", "error")
            asyncio.create_task(event_bus.publish("draw", f"用户={user_id} 生图失败: {exc}", "error"))
            raise HTTPException(status_code=503, detail=str(exc))

    # fallback 顺序：用户指定的 → Pollinations → 百炼 → Agnes → HF
    # 单 provider 失败立即跳下一个，不重复重试浪费时间
    providers = [provider]
    # 避免重复添加
    candidates = [
        ("pollinations", True),                          # 始终可用（免费无 key）
        ("qwen", bool(DASHSCOPE_API_KEY)),               # 配了百炼 key 才加入
        ("agnes", bool(AGNES_API_KEY)),                  # 配了 Agnes 才加入（key 可能失效，仍尝试）
        ("hf", bool(HF_TOKEN)),                           # 配了 HF token 才加入
    ]
    for name, available in candidates:
        if name not in providers and available:
            providers.append(name)

    last_err = None
    deadline = _now() + max(1.0, _DRAW_TOTAL_BUDGET)
    for p in providers:
        remaining = deadline - _now()
        if remaining <= 0.05:
            last_err = last_err or "整请求预算已用完"
            print(f"[Draw] 预算用完，停止重试（已试 {p} 之前）", flush=True)
            break
        budget = min(max(0.05, _DRAW_ATTEMPT_TIMEOUT), remaining)
        try:
            t0 = time.time()
            if p == "agnes":
                content = await asyncio.wait_for(
                    asyncio.to_thread(_draw_with_agnes, req.prompt, req.width, req.height, req.model),
                    timeout=budget,
                )
                mt = "image/png"
            elif p == "qwen":
                content = await asyncio.wait_for(
                    asyncio.to_thread(_draw_with_qwen, req.prompt, req.width, req.height, req.model),
                    timeout=budget,
                )
                mt = "image/png"
            elif p == "hf":
                content = await asyncio.wait_for(
                    asyncio.to_thread(_draw_with_hf, req.prompt, req.width, req.height),
                    timeout=budget,
                )
                mt = "image/png"
            else:
                content = await asyncio.wait_for(
                    asyncio.to_thread(_draw_with_pollinations, req.prompt, req.width, req.height, "flux"),
                    timeout=budget,
                )
                mt = "image/jpeg"
            elapsed = time.time() - t0
            print(f"[Draw] 成功! provider={p}, 耗时={elapsed:.1f}s, 大小={len(content)} bytes", flush=True)
            # 记录日志
            database.add_user_log(user_id, "draw", f"provider={p}, prompt={req.prompt[:80]}, size={req.width}x{req.height}, 耗时={elapsed:.1f}s", "success")
            asyncio.create_task(event_bus.publish("draw", f"用户={user_id}, provider={p}, 耗时={elapsed:.1f}s", "success"))
            image_response = Response(content=content, media_type=mt)
            # 前端要能显示「今天还能画几张」，光在 429 上给头没用
            call_quota.attach_headers(image_response, "draw", current_user.get("uid"))
            return image_response
        except (requests.Timeout, asyncio.TimeoutError):
            last_err = f"{p} 超时"
            print(f"[Draw] {p} 超时，尝试下一个", flush=True)
            continue
        except Exception as e:
            last_err = f"{p}: {str(e)[:150]}"
            print(f"[Draw] {p} 失败: {e}", flush=True)
            continue

    # 一张图都没生成出来：把预扣的额度还回去
    call_quota.refund(current_user.get("uid"), "draw")
    print(f"[Draw] 全部失败: {last_err}", flush=True)
    database.add_user_log(user_id, "draw", f"全部失败: {last_err}", "error")
    asyncio.create_task(event_bus.publish("draw", f"用户={user_id} 生图全部失败: {last_err}", "error"))
    # 全是超时说明是上游慢/不可用，给 504 而不是 500
    if last_err and "超时" in str(last_err) or (last_err and "预算" in str(last_err)):
        raise HTTPException(status_code=504, detail=f"生图超时: {last_err}")
    raise HTTPException(status_code=500, detail=f"生图失败: {last_err}")


# ============================================================
#  Python 计算器接口（安全沙箱执行）
# ============================================================
import math as _math
import cmath as _cmath

_CALC_SAFE_NAMES = {
    # 数学函数
    "abs": abs, "round": round, "min": min, "max": max, "sum": sum, "len": len,
    "pow": pow, "divmod": divmod, "all": all, "any": any, "sorted": sorted,
    "range": range, "enumerate": enumerate, "zip": zip, "map": map, "filter": filter,
    # 数学模块
    "math": _math, "cmath": _cmath,
    "pi": _math.pi, "e": _math.e, "tau": _math.tau, "inf": _math.inf, "nan": _math.nan,
    "sin": _math.sin, "cos": _math.cos, "tan": _math.tan, "asin": _math.asin,
    "acos": _math.acos, "atan": _math.atan, "atan2": _math.atan2,
    "sinh": _math.sinh, "cosh": _math.cosh, "tanh": _math.tanh,
    "exp": _math.exp, "log": _math.log, "log2": _math.log2, "log10": _math.log10,
    "sqrt": _math.sqrt, "cbrt": _cmath.sqrt, "factorial": _math.factorial,
    "floor": _math.floor, "ceil": _math.ceil, "trunc": _math.trunc,
    "degrees": _math.degrees, "radians": _math.radians, "hypot": _math.hypot,
    "gcd": _math.gcd, "lcm": _math.lcm,
    "erf": _math.erf, "erfc": _math.erfc, "gamma": _math.gamma, "lgamma": _math.lgamma,
    # 类型转换
    "int": int, "float": float, "complex": complex, "str": str, "bool": bool,
    "list": list, "tuple": tuple, "set": set, "dict": dict, "frozenset": frozenset,
    # 常量
    "True": True, "False": False, "None": None,
}


class CalcRequest(BaseModel):
    expression: str  # Python 表达式，如 "1+2*3" 或 "math.sin(math.pi/4)"
    confirm_big: bool = False  # 用户确认超大数计算


_MAX_EXPR_LEN = 500
_MAX_RANGE_LEN = 100_000
_MAX_FACTORIAL = 5_000
_MAX_POW_EXP = 100_000
_ITER_CONSUMERS = {"sum", "min", "max", "sorted", "all", "any", "list", "tuple", "set", "frozenset", "dict"}
_LAZY_ITERATORS = {"range", "map", "filter", "zip", "enumerate"}


def _const_int(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return node.value
    return None


def _validate_calc_ast(tree) -> str:
    """AST 白名单校验，返回超大数提示（空串=无风险）。

    关键目的：拒绝一切能产生大规模循环的语法（推导式、range、map 等），
    防止 sum(range(10**9)) 这类表达式把线程/CPU 拖死。
    """
    warning = ""
    for node in ast.walk(tree):
        if isinstance(node, (ast.Expression, ast.Load, ast.Store)):
            continue
        if isinstance(node, (ast.BinOp,)):
            if isinstance(node.op, ast.Pow):
                base = _const_int(node.left)
                exp = _const_int(node.right)
                if exp is None:
                    raise ValueError("幂运算指数必须是整数常量")
                if exp > _MAX_POW_EXP:
                    raise ValueError(f"幂运算指数过大（上限 {_MAX_POW_EXP}）")
                if base is not None and base >= 2 and exp >= 1000:
                    warning = f"{base}**{exp} 结果位数很大"
            continue
        if isinstance(node, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod,
                             ast.Pow, ast.USub, ast.UAdd)):
            continue
        if isinstance(node, (ast.UnaryOp, ast.Tuple, ast.List, ast.Set, ast.Dict)):
            continue
        if isinstance(node, ast.Constant):
            continue
        if isinstance(node, ast.Name):
            if node.id not in _CALC_SAFE_NAMES:
                raise ValueError(f"不允许的名称: {node.id}")
            continue
        if isinstance(node, ast.Attribute):
            if not (isinstance(node.value, ast.Name) and node.value.id in {"math", "cmath"}):
                raise ValueError("不允许的属性访问")
            if node.attr.startswith("_") or node.attr not in _CALC_SAFE_NAMES:
                raise ValueError(f"不允许的函数: {node.attr}")
            continue
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                fname = func.id
            elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id in {"math", "cmath"}:
                fname = func.attr
                if func.attr.startswith("_") or func.attr not in _CALC_SAFE_NAMES:
                    raise ValueError(f"不允许的函数: {func.attr}")
            else:
                raise ValueError("不允许的调用形式")
            if fname not in _CALC_SAFE_NAMES:
                raise ValueError(f"不允许的函数: {fname}")
            if fname in _LAZY_ITERATORS:
                raise ValueError("计算器不支持 range/map/filter/zip/enumerate")
            if fname in _ITER_CONSUMERS:
                if not node.args:
                    raise ValueError(f"{fname} 需要参数")
                arg = node.args[0]
                if not isinstance(arg, (ast.List, ast.Tuple, ast.Set, ast.Dict, ast.Constant)):
                    raise ValueError(f"{fname} 的参数必须是字面量")
            if fname == "factorial":
                if not node.args or _const_int(node.args[0]) is None:
                    raise ValueError("factorial 参数必须是整数常量")
                n = _const_int(node.args[0])
                if n > _MAX_FACTORIAL:
                    raise ValueError(f"factorial 参数过大（上限 {_MAX_FACTORIAL}）")
                if n >= 100:
                    warning = f"factorial({n}) 结果位数很大"
            if fname == "pow":
                if len(node.args) != 2 or _const_int(node.args[1]) is None:
                    raise ValueError("pow 指数必须是整数常量")
                exp = _const_int(node.args[1])
                if exp > _MAX_POW_EXP:
                    raise ValueError(f"幂运算指数过大（上限 {_MAX_POW_EXP}）")
                base = _const_int(node.args[0])
                if base is not None and base >= 2 and exp >= 1000:
                    warning = f"{base}**{exp} 结果位数很大"
            continue
        # 其余节点（推导式、lambda、下标、比较、if 表达式等）一律拒绝
        raise ValueError(f"不支持的语法: {type(node).__name__}")
    return warning


# 纯 AST 解释器的运算符映射：只覆盖 _validate_calc_ast 放行的 7 个二元运算
# 与 2 个一元运算，其余语法在校验阶段已被拒绝。
_CALC_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_CALC_UNARY_OPS = {
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def _eval_calc_node(node):
    """递归解释已通过白名单校验的 AST —— 彻底替代 ``eval(compile(...))``。

    请求链路里不再有任何直接执行用户代码字符串的入口；能算什么完全由
    ``_validate_calc_ast`` 与 ``_CALC_SAFE_NAMES`` 决定。
    """
    if isinstance(node, ast.Expression):
        return _eval_calc_node(node.body)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        try:
            return _CALC_SAFE_NAMES[node.id]
        except KeyError as exc:
            raise ValueError(f"未知名称: {node.id}") from exc
    if isinstance(node, ast.Attribute):
        return getattr(_eval_calc_node(node.value), node.attr)
    if isinstance(node, ast.Tuple):
        return tuple(_eval_calc_node(x) for x in node.elts)
    if isinstance(node, ast.List):
        return [_eval_calc_node(x) for x in node.elts]
    if isinstance(node, ast.Set):
        return {_eval_calc_node(x) for x in node.elts}
    if isinstance(node, ast.Dict):
        result = {}
        for key_node, value_node in zip(node.keys, node.values):
            if key_node is None:  # {**mapping} 展开
                result.update(_eval_calc_node(value_node))
            else:
                result[_eval_calc_node(key_node)] = _eval_calc_node(value_node)
        return result
    if isinstance(node, ast.UnaryOp):
        fn = _CALC_UNARY_OPS.get(type(node.op))
        if fn is None:
            raise ValueError(f"不支持的一元运算: {type(node.op).__name__}")
        return fn(_eval_calc_node(node.operand))
    if isinstance(node, ast.BinOp):
        fn = _CALC_BIN_OPS.get(type(node.op))
        if fn is None:
            raise ValueError(f"不支持的二元运算: {type(node.op).__name__}")
        return fn(_eval_calc_node(node.left), _eval_calc_node(node.right))
    if isinstance(node, ast.Call):
        if node.keywords:
            raise ValueError("不支持关键字参数")
        if isinstance(node.func, ast.Name):
            fn = _CALC_SAFE_NAMES.get(node.func.id)
        elif isinstance(node.func, ast.Attribute):
            fn = _eval_calc_node(node.func)
        else:
            raise ValueError("不允许的调用形式")
        if not callable(fn):
            raise ValueError("对象不可调用")
        return fn(*[_eval_calc_node(a) for a in node.args])
    raise ValueError(f"不支持的语法: {type(node).__name__}")


def _run_calc(expr: str, allow_huge: bool) -> dict:
    """纯字面量优先用 ast.literal_eval，其余表达式走白名单 AST 解释器。

    两条路径都不会把用户字符串交给 eval / exec / compile。
    """
    tree = ast.parse(expr, mode="eval")
    _validate_calc_ast(tree)

    old_limit = None
    if allow_huge:
        try:
            old_limit = sys.get_int_max_str_digits()
            sys.set_int_max_str_digits(0)
        except Exception:
            old_limit = None
    try:
        # 列表/字典/字符串/数字等纯字面量交给标准库；含 math.sqrt、** 等
        # 运算的表达式会在这里抛 ValueError，再落到白名单解释器。
        try:
            result = ast.literal_eval(tree)
        except (ValueError, SyntaxError, TypeError):
            result = _eval_calc_node(tree)
        truncated = False
        if isinstance(result, (int, float, complex, bool)):
            value = str(result)
            kind = type(result).__name__
        elif isinstance(result, (list, tuple, set, frozenset, dict, str)):
            value = str(result)
            kind = type(result).__name__
        else:
            value = repr(result)
            kind = type(result).__name__
        if len(value) > 5000:
            value = value[:5000] + f"...(已截断，共 {len(value)} 位)"
            truncated = True
        return {"value": value, "kind": kind, "truncated": truncated}
    finally:
        if old_limit is not None:
            try:
                sys.set_int_max_str_digits(old_limit)
            except Exception:
                pass


@router.post("/v1/calc")
async def calc(req: CalcRequest, current_user: dict = Depends(get_current_user)):
    """
    安全执行 Python 数学表达式，返回结果。

    - AST 白名单：只允许算术、math/cmath 函数与安全的转换函数；
    - 拒绝可产生大规模迭代的语法（range/map/推导式等），并限制阶乘/幂指数上限；
    - 求值放到线程池并加 5 秒超时，避免阻塞事件循环；
    - 超大数（factorial(N>=100)、N**M>=1000）仍需用户确认。
    """
    expr = (req.expression or "").strip()
    if not expr:
        raise HTTPException(400, "表达式为空")
    if len(expr) > _MAX_EXPR_LEN:
        raise HTTPException(400, f"表达式过长（>{_MAX_EXPR_LEN} 字符）")

    try:
        tree = ast.parse(expr, mode="eval")
        warning = _validate_calc_ast(tree)
    except SyntaxError as e:
        raise HTTPException(400, f"语法错误: {e.msg}")
    except ValueError as e:
        raise HTTPException(400, str(e))

    if warning and not req.confirm_big:
        return {
            "ok": False,
            "need_confirm": True,
            "warning": warning,
            "detail": f"- {warning}\n- 结果会自动截断显示前 5000 位",
            "expression": expr,
        }

    user_id = current_user.get("username", "unknown")
    t0 = time.time()
    try:
        outcome = await asyncio.wait_for(
            asyncio.to_thread(_run_calc, expr, bool(req.confirm_big)),
            timeout=5.0,
        )
    except asyncio.TimeoutError:
        raise HTTPException(400, "计算超时（超过 5 秒），请简化表达式")
    except SyntaxError as e:
        raise HTTPException(400, f"语法错误: {e.msg}")
    except NameError as e:
        raise HTTPException(400, f"未定义的名称: {e}")
    except ZeroDivisionError:
        raise HTTPException(400, "除零错误")
    except OverflowError:
        raise HTTPException(400, "数值溢出")
    except RecursionError:
        raise HTTPException(400, "递归过深")
    except ValueError as e:
        if "Exceeds the limit" in str(e) or "4300" in str(e):
            raise HTTPException(400, "结果整数过大，请确认后重试（前端会弹超大数确认窗）")
        raise HTTPException(400, f"数值错误: {e}")
    except Exception as e:
        raise HTTPException(400, f"计算错误: {type(e).__name__}: {e}")

    elapsed = time.time() - t0
    value = outcome["value"]
    kind = outcome["kind"]
    truncated = outcome["truncated"]
    asyncio.create_task(event_bus.publish("calc", f"用户={user_id}, 表达式={expr[:80]}, 结果={value[:50]} ({kind})", "info"))
    return {
        "ok": True,
        "expression": expr,
        "result": value,
        "type": kind,
        "elapsed": round(elapsed, 6),
        "truncated": truncated,
        "huge": bool(warning),
    }



@router.get("/v1/draw/url")
def draw_url(
    prompt: str, 
    width: int = 1024, 
    height: int = 1024, 
    provider: str = "auto",
    current_user: dict = Depends(get_current_user)  # <--- 加上这一行
):
    """只返回 URL 的轻量接口（仅 Pollinations 支持直接 URL）"""
    from urllib.parse import quote
    encoded = quote(prompt)
    url = f"{POLLINATIONS_BASE}/{encoded}?width={width}&height={height}&nologo=true"
    return {"ok": True, "url": url, "message": "图片生成地址已返回"}


# ============================================================
#  路由：高德地图
# ============================================================
@router.post("/v1/map")
async def map_service(
    req: MapRequest, 
    current_user: dict = Depends(get_current_user)  # <--- 加上这行
):
    """支持：POI 搜索、天气查询"""
    # ... 下面代码不变
    if not AMAP_KEY or AMAP_KEY == "在这里填你的高德Key":
        raise HTTPException(status_code=500, detail="未配置高德地图 API Key")

    try:
        if "天气" in req.query or "气温" in req.query:
            url = "https://restapi.amap.com/v3/weather/weatherInfo"
            params = {
                "key": AMAP_KEY,
                "city": req.city or req.query,
                "extensions": "base"
            }
        else:
            url = "https://restapi.amap.com/v3/place/text"
            params = {
                "key": AMAP_KEY,
                "keywords": req.query,
                "city": req.city,
                "offset": 5,
                "page": 1,
                "extensions": "base"
            }

        resp = await asyncio.to_thread(requests.get, url, params=params, timeout=10)
        data = resp.json()

        if data.get("status") != "1":
            return {"ok": False, "message": data.get("info", "未知错误")}

        results = []
        if "pois" in data:
            for poi in data["pois"][:5]:
                results.append({
                    "name": poi.get("name"),
                    "address": poi.get("address"),
                    "location": poi.get("location"),
                    "type": poi.get("type")
                })
        elif "lives" in data:
            for live in data["lives"]:
                results.append({
                    "city": live.get("city"),
                    "weather": live.get("weather"),
                    "temperature": live.get("temperature"),
                    "wind": f"{live.get('winddirection') or ''}{live.get('windpower') or ''}"
                })

        return {"ok": True, "results": results, "message": "查询成功"}

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"高德地图调用失败: {e}")

# ============================================================
#  路由：联网搜索
# ============================================================
@router.post("/v1/search")
async def search_service(
    req: SearchRequest,
    response: Response,
    current_user: dict = Depends(get_current_user),
):
    if not SEARCH_API_KEY:
        raise HTTPException(status_code=500, detail="未配置搜索 API Key")

    # 联网搜索按次计费：先看 key 是否配置，再预扣次数，避免配置错误也白扣
    call_quota.charge(current_user.get("uid"), "search")

    try:
        results = await asyncio.wait_for(
            asyncio.to_thread(_web_search, req.query, req.limit), timeout=search_total_budget()
        )
        call_quota.attach_headers(response, "search", current_user.get("uid"))
        return {"ok": True, "results": results, "message": "搜索成功"}
    except asyncio.TimeoutError:
        # 主源 15s + 聚合平台再超时，线程会被占住几十秒；超预算就放弃并退还额度
        call_quota.refund(current_user.get("uid"), "search")
        raise HTTPException(status_code=504, detail="搜索超时，请稍后重试")
    except Exception as e:
        # 上游没给结果，这一格额度要还回去，不能让用户为一次失败买单
        call_quota.refund(current_user.get("uid"), "search")
        raise HTTPException(status_code=500, detail=f"搜索失败: {e}")


# ============================================================
#  AI 实用工具箱：摘要 / 翻译
# ============================================================
# 送入模型的单篇文本上限，避免超长 token 拖垮请求。
_SUMMARY_MAX_CHARS = 20000
# PDF 二进制上限：以前 await file.read() 会把整个文件读进内存，
# 一个 300MB 的「PDF」就能把单 worker 打到 OOM。解析前先卡住。
_SUMMARY_MAX_PDF_BYTES = 20 * 1024 * 1024


def _extract_pdf_text(data: bytes) -> str:
    """用 pypdf 从 PDF 二进制提取全部页面文本。

    pypdf 只在「真的有人上传 PDF」时才需要，所以这里延迟导入：它光 import
    就要 ~340ms（占启动 import 的 12%），为了一个不常用的功能让每次重启
    都多等三分之一秒不划算。
    """
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    parts: list = []
    for page in reader.pages:
        try:
            parts.append(page.extract_text() or "")
        except Exception:
            # 单页解析失败不影响整体（加密页/扫描页等）
            continue
    return "\n".join(p for p in parts if p).strip()


@router.post("/v1/tools/summary")
async def tool_summary(
    text: str = Form(""),
    file: UploadFile = File(None),
    current_user: dict = Depends(get_current_user),
):
    """
    接收长文本或 PDF 文件，调用大模型输出约 300 字摘要。

    - 二选一：表单字段 `text`（长文本）或上传 `file`（PDF）；
    - 两者都为空返回 400；上传非 PDF 返回 400；
    - PDF 解析后的纯文本上限 _SUMMARY_MAX_CHARS，超出自动截断并标记 truncated。
    """
    user_id = current_user.get("username", "unknown")
    content = ""
    source = None

    if file is not None and file.filename:
        # P0：上传 filename 是用户可控值，越界内容直接 403，绝不信任。
        # 本接口只在内存解析 PDF、不落盘，但必须挡住将来的落盘改造踩坑。
        try:
            safe_filename(file.filename)
        except PathTraversalError:
            raise HTTPException(status_code=403, detail="文件名包含路径穿越字符")
        raw = await file.read(_SUMMARY_MAX_PDF_BYTES + 1)
        if len(raw) > _SUMMARY_MAX_PDF_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"PDF 过大（上限 {_SUMMARY_MAX_PDF_BYTES // (1024 * 1024)}MB）",
            )
        if raw[:5] != b"%PDF-":
            raise HTTPException(status_code=400, detail="仅支持 PDF 文件（需以 %PDF 开头）")
        try:
            content = _extract_pdf_text(raw)
            source = "pdf"
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"PDF 解析失败: {e}")
    else:
        content = (text or "").strip()
        source = "text"

    if not content:
        raise HTTPException(status_code=400, detail="文本内容与 PDF 均为空，无法生成摘要")

    truncated = len(content) > _SUMMARY_MAX_CHARS
    if truncated:
        content = content[:_SUMMARY_MAX_CHARS]

    messages = [
        {
            "role": "system",
            "content": (
                "你是一个专业的文本摘要助手。请用简体中文输出一段约300字的摘要，"
                "抓住核心观点与关键事实，语言通顺、不列要点、不要添加原文没有的信息。"
            ),
        },
        {"role": "user", "content": content},
    ]

    try:
        result = await _call_llm(messages)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"摘要生成失败: {e}")

    summary = (result.get("reply") or "").strip()
    if not summary or summary.startswith("[错误]"):
        raise HTTPException(status_code=500, detail=summary or "摘要生成失败")

    await asyncio.to_thread(
        llm_billing.bill_llm_call,
        current_user.get("uid"), content, summary, result.get("usage"),
    )
    asyncio.create_task(
        event_bus.publish(
            "tools.summary",
            f"用户={user_id}, 来源={source}, 输入={len(content)}字",
            "success",
        )
    )
    return {
        "ok": True,
        "summary": summary,
        "source": source,
        "input_chars": len(content),
        "truncated": truncated,
    }


class ToolTranslateRequest(BaseModel):
    text: str
    target_lang: str = "auto"  # auto / zh / en


@router.post("/v1/tools/translate")
async def tool_translate(
    req: ToolTranslateRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    中英互译。target_lang:
    - "zh" → 译成中文；"en" → 译成英文；
    - "auto"（默认）→ 按是否含中文自动判定目标语言。
    """
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="待翻译文本为空")

    target = (req.target_lang or "auto").strip().lower()
    has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in text)

    if target == "auto":
        target = "en" if has_cjk else "zh"
    elif target in ("zh", "zh-cn", "chinese", "中文"):
        target = "zh"
    elif target in ("en", "en-us", "english", "英文"):
        target = "en"
    else:
        raise HTTPException(status_code=400, detail=f"不支持的目标语言: {req.target_lang}")

    source_lang = "zh" if has_cjk else "en"
    lang_name = "中文" if target == "zh" else "英文"

    messages = [
        {
            "role": "system",
            "content": (
                f"你是一个专业的翻译专家。请将用户的内容准确翻译成{lang_name}，"
                "只输出译文本身，不要解释、不要使用引号包裹、不要添加任何前缀。"
            ),
        },
        {"role": "user", "content": text},
    ]

    try:
        result = await _call_llm(messages)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"翻译失败: {e}")

    translated = (result.get("reply") or "").strip()
    if not translated or translated.startswith("[错误]"):
        raise HTTPException(status_code=500, detail=translated or "翻译失败")

    await asyncio.to_thread(
        llm_billing.bill_llm_call,
        current_user.get("uid"), text, translated, result.get("usage"),
    )
    asyncio.create_task(
        event_bus.publish(
            "tools.translate",
            f"用户={current_user.get('username', 'unknown')}, {source_lang}->{target}",
            "success",
        )
    )
    return {
        "ok": True,
        "translated": translated,
        "source_lang": source_lang,
        "target_lang": target,
    }
