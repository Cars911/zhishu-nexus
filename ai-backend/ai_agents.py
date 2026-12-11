# ai_agents.py
import json
import requests
from config import Config
from path_safety import resolve_within, safe_filename


# ============================================================
#  状态持久化（重启不丢）
#  P0：user_id 属用户可控值，绝不能直接拼进磁盘路径；
#  resolve_within 做 resolve() + Base Directory 边界判定，越界 403。
# ============================================================
def _state_file(user_id: str):
    return resolve_within(Config.STATE_DIR, f"{safe_filename(user_id)}.txt")


def _history_file(user_id: str):
    return resolve_within(Config.HISTORY_DIR, f"{safe_filename(user_id)}.json")


def get_user_state(user_id: str) -> str:
    f = _state_file(user_id)
    if f.exists():
        state = f.read_text(encoding="utf-8").strip()
        if state in ("glasses_on", "glasses_off"):
            return state
    return "glasses_on"


def set_user_state(user_id: str, state: str):
    _state_file(user_id).write_text(state, encoding="utf-8")


def get_history(user_id: str, limit: int = None) -> list:
    f = _history_file(user_id)
    if not f.exists():
        return []
    try:
        history = json.loads(f.read_text(encoding="utf-8"))
        return history[-limit:] if limit else history
    except Exception:
        return []


def save_history(user_id: str, history: list):
    # 保留最近 500 条
    if len(history) > 500:
        history = history[-500:]
    _history_file(user_id).write_text(
        json.dumps(history, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


# ============================================================
#  角色对话
# ============================================================
def role_chat(user_input: str, user_id: str = "default") -> str:
    # 眼镜指令（硬编码，不走模型）
    if any(kw in user_input for kw in ["摘下眼镜", "摘掉眼镜"]):
        set_user_state(user_id, "glasses_off")
        return "（轻轻摘下眼镜，眼睛微微眯起）嗯……这样就看不太清你了。你走慢点。"

    if "戴上眼镜" in user_input:
        set_user_state(user_id, "glasses_on")
        return "（把眼镜戴好，恢复了清冷的神色）好了。你说。"

    state = get_user_state(user_id)
    state_text = "戴着眼镜，高冷话少" if state == "glasses_on" else "摘掉了眼镜，声音变软，会撒娇示弱"

    prompt = (
        f"你是林清音，16岁高二女生。{state_text}。\n"
        f"用户说：{user_input}\n"
        f"回复（以林清音的第一人称）："
    )

    try:
        resp = requests.post(
            Config.OLLAMA_URL,
            json={
                "model": Config.ROLE_MODEL,
                "prompt": prompt,
                "stream": False,
                "options": {"temperature": 0.85, "num_predict": 1024}
            },
            timeout=60
        )
        resp.raise_for_status()
        reply = resp.json().get("response", "").strip() or "嗯。"
    except Exception as e:
        return f"[错误] {e}"

    # 保存历史
    history = get_history(user_id)
    history.append({"role": "user", "content": user_input})
    history.append({"role": "assistant", "content": reply})
    save_history(user_id, history)

    return reply


def complex_task(user_input: str) -> str:
    from workflow import run_workflow
    return run_workflow(user_input)