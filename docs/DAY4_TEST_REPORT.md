# Day 4 测试与覆盖率报告（门面包装与极致体验）

> 生成时间：2026-12-07
> 执行环境：Windows 本地，Python 3.12 / pytest 9.2.0 / pytest-cov 7.1.0 / Node v22.23.2
> 报告口径：后端 Python 覆盖率按 `.coveragerc`（`source = .`，omit `tests/*`、`test_*.py`、`__init__.py`、`venv/*`、`env/*`）统计；前端为原生 JS 静态契约测试，不纳入 Python 覆盖率。

## 一、测试结果摘要

| 维度 | 命令 | 结果 |
| --- | --- | --- |
| 后端全量 pytest | `py -3.12 -m pytest -q --cov=. --cov-report=term --cov-report=json` | **2506 passed**，32 subtests passed，8 warnings，耗时 172.04s |
| 前端全量 node 测试 | `node --test tests/*.test.mjs` | **153 passed**，0 failed，耗时约 1.2s |

- 后端无失败用例、无跳过异常项；8 条 warning 均为 Starlette TestClient cookie 持久化弃用提示，不影响功能。
- 前端在 Day 3 基线 146 passed 之上新增 7 条 Day 4 契约用例（`tests/day4-ui.test.mjs`），合计 153 passed。

## 二、后端覆盖率（真实语句覆盖率）

| 指标 | 数值 |
| --- | --- |
| 语句总数（num_statements） | 13057 |
| 已覆盖语句（covered_lines） | 12016 |
| 未覆盖语句（missing_lines） | 1041 |
| 排除语句（excluded_lines） | 93 |
| **语句覆盖率（percent_covered）** | **92.03%** |

> 本次未启用分支覆盖率（`branch = True`），上表为语句行覆盖率；覆盖率原始 JSON 归档于 `ai-backend/.workbuddy/coverage_day4.json`。

### 覆盖率偏低的主要模块（后续可补强）

| 模块 | 覆盖率 | 说明 |
| --- | --- | --- |
| `services/copilot_tools.py` | 46% | 高危工具注册表与各工具执行分支，部分需真实上游/沙箱环境触发 |
| `services/history_import.py` | 73% | 历史对话导入的异常与边界分支 |
| `services/conversation_import.py` | 76% | 对话导入解析与降级分支 |
| `services/image_service.py` | 75% | 图像生成上游超时/重试分支 |
| `services/webauthn_service.py` | 77% | 凭证注册/校验的异常回退分支 |
| `services/imported_rag.py` | 79% | FTS5 检索与懒回填降级路径 |

其余核心链路（计费、配额、安全、网关、压缩、上下文检索等）覆盖率均在 84%–100% 区间。

## 三、Day 4 交付项自测对照

| 任务 | 交付内容 | 自测结论 |
| --- | --- | --- |
| 4.1 SEO 与分享卡片 | `index.html` head 补 description / keywords / author / robots / canonical；OG `og:type/title/description/url/image/site_name/locale` 与 Twitter card，`og:image` 为绝对公网路径 `https://zhishu.owo.lat/icon-256.png` | 契约测试通过 |
| 4.2 骨架屏与空状态 | `ui-refine.css` 提供 `.nx-skeleton` 流动光效占位块与 shimmer 关键帧；聊天空态「欢迎来到智枢」+ 火花图标；AI 回复占位先渲染骨架屏、首帧文字到达后解除 `aria-busy`；设置页安全设备列表空态「暂无已绑定的安全设备」 | 契约测试通过 |
| 4.3 全局异常防白屏 | `app-error.js` 自包含（不依赖 app.js 全局），拦截 `window.error`、`unhandledrejection`、网络异常与「声明 JSON 但解析失败」，弹出提示卡片「系统开小差了，请刷新页面重试」，支持重新加载 / 关闭 | 脚本语法合法，契约测试通过 |
| 4.4 暗黑模式平滑过渡 | `html, body` 加 `transition: background-color 0.4s ease, color 0.4s ease`；`prefers-reduced-motion` 下关闭过渡 | 契约测试通过 |
| 4.5 全量测试与覆盖率 | 后端全量 pytest 带 `--cov`，摘要写入本报告；前端全量 node 回归 | 见第一、二节 |

## 四、备注与已知限制

- BYOK 上游聊天 HTTP 客户端沿用既有架构，本轮未将整条聊天链路重构为 httpx；SSRF 防护在头解析阶段做域名 + IP 双重校验。
- 前端骨架屏作用于 AI 回复占位气泡与可复用骨架组件；列表类骨架随对应业务异步加载按需接入。
- 覆盖率统计不含前端静态脚本、`tests/` 目录与第三方 vendor 目录。
