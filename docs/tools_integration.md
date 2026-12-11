# Tool Registry 接入全站 Agent 流式调度（交接）

> 面向改入口 / `services/` 的同学。本轮**只新增** `schemas/`、`tools/`、`tests/`，后端文件零改动。
> 项目里没有 `main.py`：应用入口是 `ai-backend/api_gateway.py`；流式编排在
> `ai-backend/routers/chat.py::_chat_events`（约 379 行）；上游请求在
> `_open_upstream`（216 行，旧链路）和 `services/robust_ai_adapter.py::_iter_deltas`（321 行，新链路）。

## 0. 先解决 sys.path

`tools/` 和 `schemas/` 在**工作区根目录**，不在 `ai-backend/` 下。后端从 `ai-backend` 启动时找不到它们。
在 `api_gateway.py` 最顶部（业务 import 之前）加一次，或在启动脚本的 `PYTHONPATH` 里加根目录，二选一：

```python
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
```

**不要**新建 `ai-backend/schemas/`：那里已有被 14 个模块引用的 `schemas.py`，同名包会遮蔽它。

## 1. import 什么

```python
from tools.registry import build_default_registry, UserContext  # 等价 from tools import ...
REGISTRY = build_default_registry()      # 或 get_default_registry() 取进程内只读单例
```

`ToolRegistry` / `get_openai_tools_schema()` / `invoke()` 都在 `tools/registry.py`；
4 个严格输入模型在 `schemas/tool_inputs.py`，编排层不用直接 import。

## 2. 把 tools schema 喂给 DeepSeek

`routers/chat.py:388` 现在是 `tools = chat_tools.TOOL_SCHEMAS if req.enable_tools else None`。改成：

```python
tools = REGISTRY.get_openai_tools_schema() if req.enable_tools else None
# 灰度并存：tools = (chat_tools.TOOL_SCHEMAS + REGISTRY.get_openai_tools_schema()) if req.enable_tools else None
```

**上游请求代码不用改**：旧链路 `_open_upstream` 和新链路 `_iter_deltas` 都已把 `tools` 放进 body、
附带 `tool_choice: "auto"`，两条链路吃同一份 schema。模型参数走
`Config.DEEPSEEK_ENDPOINT / DEEPSEEK_MODEL / DEEPSEEK_API_KEY`（`.env`），别硬编码。

内置 4 个工具：`get_homework`、`search_knowledge`、`parse_protocol`、`change_password`（最后一个 `required_role="admin"`）。
不想让模型看见高危工具就过滤：

```python
tools = REGISTRY.get_openai_tools_schema(
    names=["get_homework", "search_knowledge", "parse_protocol"]
)
```

`strict=True` 会加 `function.strict` 并补齐 required；**只在确认上游支持 OpenAI strict mode 时开**，默认关。

## 3. 把 invoke() 塞进流式生成器循环

`_chat_events` 现在只有 `username`，拿不到角色。先在 `chat_stream`（约 454 行）构造身份并传入，
同时把 `_chat_events` 定义改成 `(req, username, user_ctx)`：

```python
user_ctx = UserContext(
    username=current_user["username"],
    role=current_user.get("role", "user"),   # 只信服务端 session，别信请求体
)
return StreamingResponse(_chat_events(req, current_user["username"], user_ctx), ...)
```

然后把循环里约 418 行的 `chat_tools.run_tool` 换掉：

```python
outcome = await asyncio.to_thread(REGISTRY.invoke, name, arguments, user_ctx)
result = json.dumps(outcome, ensure_ascii=False)   # role="tool" 的 content 必须是字符串
```

后面 `messages.append({"role": "tool", "tool_call_id": ..., "content": result})` 保持原样。

三个必须知道的行为：

- `chat_tools.run_tool` 返回 **str**，`invoke()` 返回 **dict**。漏掉 `json.dumps` 会把 dict 塞进 content，上游直接 400。
- `arguments` 是流式碎片拼出的 JSON 字符串，`invoke()` 内部用 `model_validate_json` 直接吃，不要先 `json.loads`。
- 权限拒绝返回 `{"ok": false, "code": "permission_denied"}`，**照常回灌给模型**，别抛异常中断 SSE；
  参数非法返回 `invalid_arguments`（不回灌原始参数）。未知角色一律 fail-closed 拒绝。
  `_MAX_TOOL_ROUNDS = 3` 的轮次上限别动。

## 4. 验收

```bash
cd "C:/Users/Cars/WX_Auto/Ai Chat"
python -m pytest -q tests/test_tool_registry.py          # 17 passed
python -m tools.registry                                 # 直接打印生成的 tools schema
cd ai-backend && python -m pytest -q test_api_contract.py test_gateway_smoke.py   # 11 passed，OpenAPI 仍 96
```

接入后补一条端到端用例：mock 上游返回 `tool_calls`，断言回灌的 `role="tool"` content 是合法 JSON 字符串且含 `"ok": true`。
