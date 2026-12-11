# workflow.py
import time
import requests
from config import Config


# ============================================================
#  所有可用模型
# ============================================================
AVAILABLE_MODELS = {
    "qwen": {
        "name": "本地千问(Qwen)",
        "type": "local",
        "endpoint": Config.OLLAMA_URL,
        "model_name": "qwen2.5:7b"
    },
    "llama": {
        "name": "本地Llama",
        "type": "local",
        "endpoint": Config.OLLAMA_URL,
        "model_name": "llama3.2:3b"
    },
    "glm4": {
        "name": "本地GLM-4",
        "type": "local",
        "endpoint": Config.OLLAMA_URL,
        "model_name": "glm4:latest"
    },
    "deepseek": {
        "name": "云端DeepSeek",
        "type": "cloud",
        "endpoint": Config.DEEPSEEK_ENDPOINT,
        "model_name": Config.DEEPSEEK_MODEL
    }
}


# ============================================================
#  基础调用
# ============================================================
def _call_model(model_key: str, prompt: str, timeout: int = 180) -> str:
    cfg = AVAILABLE_MODELS[model_key]

    try:
        if cfg["type"] == "local":
            resp = requests.post(
                cfg["endpoint"],
                json={
                    "model": cfg["model_name"],
                    "prompt": prompt,
                    "stream": False
                },
                timeout=timeout
            )
            resp.raise_for_status()
            return resp.json().get("response", "").strip()

        else:  # cloud
            if not Config.DEEPSEEK_API_KEY:
                return "[错误] 未配置 DEEPSEEK_API_KEY"
            resp = requests.post(
                cfg["endpoint"],
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {Config.DEEPSEEK_API_KEY}"
                },
                json={
                    "model": cfg["model_name"],
                    "messages": [{"role": "user", "content": prompt}],
                    "stream": False
                },
                timeout=timeout
            )
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"].strip()

    except Exception as e:
        return f"[错误] {e}"


# ============================================================
#  解析思考链
# ============================================================
def _split_thought(text: str):
    if "【答案】" in text:
        parts = text.split("【答案】", 1)
        thought = parts[0].replace("【思考】", "").strip()
        answer = parts[1].strip()
        return thought, answer
    return "", text


# ============================================================
#  单模型模式
# ============================================================
def _run_single(user_input: str, model_key: str) -> dict:
    prompt = f"""你是一个问题解决专家。
请先简要说明你的思考过程，然后给出最终答案。

格式要求：
【思考】
<你的分析过程>
【答案】
<完整答案>

用户问题：{user_input}
"""
    start = time.time()
    raw = _call_model(model_key, prompt)
    thought, answer = _split_thought(raw)
    return {
        "thought": thought,
        "answer": answer,
        "time": round(time.time() - start, 1),
        "models": [model_key]
    }


# ============================================================
#  多模型协作模式
# ============================================================
def _run_multi(user_input: str, model_keys: list) -> dict:
    """选中多个模型时，按顺序串行协作"""
    full_history = []
    previous_output = ""
    start = time.time()

    for idx, model_key in enumerate(model_keys, 1):
        name = AVAILABLE_MODELS[model_key]["name"]

        if idx == 1:
            # 第一个模型：拆解 + 初步分析
            prompt = f"""你是一个初步分析专家。
请把用户问题拆解成要点，并给出你的初步思路。

用户问题：{user_input}
你的分析："""
        elif idx == len(model_keys):
            # 最后一个模型：综合优化
            prompt = f"""你是最终优化专家。
请先说明你的思考过程，再给出最终答案。

格式：
【思考】
<你的思考过程>
【答案】
<最终答案>

用户原问题：{user_input}
前面所有中间结果：
{chr(10).join(full_history)}
"""
        else:
            # 中间模型：补充细节
            prompt = f"""你是一个细节补充专家。
请基于前面的分析，补充操作细节、示例或注意事项。

用户原问题：{user_input}
前面的分析：
{previous_output}
补充细节："""

        reply = _call_model(model_key, prompt)
        previous_output = reply
        full_history.append(f"步骤 {idx}（{name}）：{reply}")

    # 最后一步的思考链解析
    last_reply = full_history[-1].split("：", 1)[1] if "：" in full_history[-1] else full_history[-1]
    thought, answer = _split_thought(last_reply)

    return {
        "thought": thought,
        "answer": answer,
        "time": round(time.time() - start, 1),
        "models": model_keys
    }


# ============================================================
#  统一入口
# ============================================================
def run_workflow(user_input: str, selected_models: list = None) -> dict:
    """
    selected_models: 模型 key 列表，如 ["qwen", "deepseek"]
    如果不传，默认用 ["qwen", "deepseek"]
    """
    if not user_input:
        return {"thought": "", "answer": "请输入有效的问题。", "time": 0, "models": []}

    if not selected_models:
        selected_models = ["qwen", "deepseek"]

    # 过滤掉不存在的模型
    selected_models = [m for m in selected_models if m in AVAILABLE_MODELS]
    if not selected_models:
        return {"thought": "", "answer": "未选择有效模型。", "time": 0, "models": []}

    if len(selected_models) == 1:
        return _run_single(user_input, selected_models[0])
    else:
        return _run_multi(user_input, selected_models)