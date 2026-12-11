# 智枢 Nexus AI · Sprint 冲刺进度（5 天）

> 执行纪律：严格按日推进，单日完成后停下汇报，等待下一步指令。每完成一小项都要回写本文件。

- [x] Day 1：移动端修补（修复输入框被键盘遮挡、适配触摸滑动事件、微信浏览器文件上传提示）
  - [x] 1.1 输入框被软键盘遮挡
  - [x] 1.2 触摸滑动事件适配
  - [x] 1.3 微信浏览器文件上传提示
  - [x] 1.4 自测通过（pytest + 前端冒烟）
- [x] Day 2：对话导入与记忆（完善导入 UI、历史对话打标签、接入基础 RAG 向量化）
  - [x] 2.1 导入弹窗“查看导出教程”按钮 + 暗黑说明页
  - [x] 2.2 对话/消息记录 imported 字段 + 前端气泡标签与微色阶
  - [x] 2.3 SQLite FTS5 本地 RAG：切块入库、/v1/chat 检索 3 段拼 System Prompt
  - [x] 2.4 相关 pytest + 前端自测通过
- [x] Day 3：BYOK 与审批流（打通自带 API Key 逻辑、完善 Agent Copilot 的高危审批弹窗）
  - [x] 3.1 BYOK 闭环：settings 保存 Base URL/Key、请求带 Header、后端拦截绕过额度并防 SSRF
  - [x] 3.2 Copilot 高危工具 requires_approval + SSE approval_required + Event 挂起 60s + approve 唤醒
  - [x] 3.3 前端红底高危授权弹窗（拒绝/同意）
  - [x] 3.4 相关 pytest + 前端自测通过
- [x] Day 4：质感与 SEO（Meta/OG、骨架屏与空状态、异常防白屏、主题过渡、全量测试覆盖率）
  - [x] 4.1 SEO Meta（description/keywords/author/canonical/robots）+ OG/Twitter 社交卡片，og:image 绝对公网路径
  - [x] 4.2 骨架屏流动光效占位块 + 聊天空态欢迎语/图标、列表空态提示
  - [x] 4.3 全局异常边界：网络断开/JSON 解析失败弹出「系统开小差了，请刷新页面重试」卡片
  - [x] 4.4 深色/浅色主题 background-color/color 0.4s ease 平滑过渡
  - [x] 4.5 全量 pytest --cov + 前端 node 回归，摘要见 docs/DAY4_TEST_REPORT.md
- [x] Day 5：开源封版（README/MIT、Docker 化、发布体检、路演大纲）
  - [x] 5.1 README：Slogan / 核心特性（多模型容灾·Agent 审批·BYOK 免绑卡·数据合规）/ Python·FastAPI·JS 徽章 / 快速启动 / MIT，强调宸华科技（个人工作室）
  - [x] 5.2 Dockerfile（python:3.12-slim）+ docker-compose.yml（挂载 data/、映射 8000）+ .dockerignore 排除 .env/data/__pycache__/密钥
  - [x] 5.3 .gitignore 敏感项复核、全量测试 100% 通过、Git v1.0.0 发布指引
  - [x] 5.4 docs/PITCH.md 10 页路演大纲（痛点/方案/亮点/架构/商业模式/未来规划）
- [x] 终审：发布前最后优化（版本统一 / 高危体检 / 论坛页脚 / 全量复测）
  - [x] T.1 版本号统一 V1.0.0：新增 `ai-backend/version.py` 单一真源，OpenAPI、`/health`、启动横幅、README 徽章、发布公告全部对齐
  - [x] T.2 高危文件体检：新增 `scripts/release_check.py`，已跟踪/暂存/源码密钥/`.dockerignore` 四项全 PASS
  - [x] T.3 论坛页脚：`/campus-forum/` 底部标注「由「智枢」网站提供技术与服务支持」
  - [x] T.4 全量复测：后端 2510 passed / 32 subtests，前端 154 passed，浏览器冒烟 13/13

## 执行日志

- 2026-12-07：Sprint 启动，创建进度文件，开始 Day 1。
- 2026-12-07 Day 1 完成：
  - 新增 `ai-backend/frontend/mobile.js`：`computeViewport` 软键盘状态计算、`classifySwipe` 触摸滑动判定、`wechatUploadHint` 微信 UA 提示，以及 DOM 安装器（visualViewport 收缩、焦点兜底、导入弹窗下滑关闭、微信上传提示注入）。
  - `index.html`：viewport 增加 `interactive-widget=resizes-content`，`mobile.js` 在 `app.js` 之前加载。
  - `app.css`：`--app-vh` / `--kb-inset` 布局变量，`body.kb-open` 键盘态（输入区去安全区留白、导入弹窗贴键盘上沿），`.wechat-upload-tip` 常驻提示样式，老 WebView 用 `100vh` 兜底 + `@supports (100dvh)` 升级。
  - `motion.js`：翻页手势跳过 `pre/table/代码块/弹窗/Copilot`，底部抽屉整条头部可下拉。
  - 测试：前端 node 143 passed；后端全量 pytest 2493 passed / 32 subtests passed；Edge + iPhone 14 视口浏览器冒烟 15/15（键盘收缩/恢复、微信提示 Toast、导入弹窗下滑关闭、上滑不误关）。

- 2026-12-07 Day 2 完成：
  - 2.1 导入弹窗头部新增“查看导出教程”按钮；新增暗黑说明页（`.guide-backdrop/.guide-modal`，z-index 9860 覆盖导入弹窗），四步大白话教程：DeepSeek/Kimi 网页版 → 历史对话 → 分享/导出 → 下载 JSON/Markdown 回智枢上传；支持关闭按钮、遮罩点击、Esc 三种关闭方式。
  - 2.2 `conversations` 表新增 `imported INTEGER NOT NULL DEFAULT 0`，含老库幂等 ALTER 迁移；`add_conversation` 增加 `imported` 参数，`add_imported_conversation` 写 1。前端 `addMessage` 支持 `opts.imported`：气泡加 `is-imported` 类与左上角极小“历史导入”淡色标签，背景用 2% 品牌色微色阶区分；加密存档读档时透传 `msg.imported`。
  - 2.3 新增 `services/imported_rag.py`：纯 SQLite FTS5（`imported_chunk_fts` + `imported_chunk_body`，复用 lexical_index 的中文二元组展开），导入落库时按段落切块入库，同 source_id 幂等覆盖；`/v1/chat` 与 SSE 链路在 `_collect_context` 里检索最相关 3 段，拼成带投毒隔离声明的 System Prompt 块；老数据懒回填索引；全程按 owner 隔离，异常就地降级。未引入 ChromaDB 等外部向量库。
  - 测试：后端全量 pytest 2502 passed / 32 subtests passed（新增 `test_imported_rag.py` 7 例 + 导入链路/数据库回归补例）；前端 node 145 passed；Edge 浏览器冒烟 12/12（教程弹出/关闭三路径、暗黑底色、导入标签与微色阶 CSS、气泡标签渲染、无脚本异常）。

- 2026-12-07 Day 3 完成：
  - 3.1 BYOK：`services/byok.py` 同时兼容新头 `X-User-Base-Url` 与旧头 `X-User-Api-Base`；新增 DNS 解析核验，域名解析到回环/私网/链路本地/保留地址一律 400 拒绝，解析失败同样拒绝。前端 `byok.js` 聊天请求改发规范头 `X-User-Base-Url`；settings 页 Base URL/Key/模型加密存本机（既有）。后端聊天链路带 Key 时不记账、不扣平台配额，直连用户上游。
  - 3.2 高危审批：注册表 `services/copilot_tools.py` 中 `run_python`/`delete_data` 标 `requires_approval=True`；`copilot_agent.py` 登记 task_id → SSE 推 `approval_required`（task_id/tool_name/label/args/timeout）→ `asyncio.Event.wait()` 挂起，60s 超时按拒绝处理，取消/超时清理登记；`POST /v1/agent/copilot/approve` 校验用户归属后 `event.set()` 唤醒。新增进程内 E2E 用例：挂起 → 调真实 approve 路由处理器 → 工具恢复执行；补 DNS 隔离/不可解析拒绝等 BYOK 用例。
  - 3.3 前端弹窗：收到 `approval_required` 弹出红色（#E53935 系）警告遮罩，标题「AI 请求执行高危操作：<工具>，是否授权？」（三角形告警用 Lucide `triangle-alert` 内联图标，源码不含 Emoji），底部【拒绝】（POST approved=false 并 abort）/【同意】（POST approved=true 继续）。
  - 测试：后端全量 pytest 2506 passed / 32 subtests passed；前端 node 146 passed。

- 2026-12-07 Day 4 完成：
  - 4.1 `index.html` head 补 description / keywords / author / robots / canonical；OG（og:type/title/description/url/image/site_name/locale）与 Twitter card，`og:image` 用绝对公网路径 `https://zhishu.owo.lat/icon-256.png`。
  - 4.2 `ui-refine.css` 新增 `.nx-skeleton` 系列骨架块与 `nx-skeleton-shimmer` 流动光效关键帧（reduced-motion 关闭）；`app.js` 新增 `syncChatEmptyState`，聊天无消息时显示「欢迎来到智枢」+ 火花图标空态；AI 回复占位先渲染骨架屏、首帧文字到达后解除 `aria-busy`；`settings.js` 安全设备列表为空时显示「暂无已绑定的安全设备」。
  - 4.3 `app-error.js` 重写为零依赖自包含边界：拦截 `window.error` / `unhandledrejection` / 网络异常 / 声明 JSON 但解析失败，弹出「系统开小差了，请刷新页面重试」卡片（重新加载 / 关闭），错误仍 keepalive 上报 `/v1/client/error`。
  - 4.4 `html, body` 加 `transition: background-color 0.4s ease, color 0.4s ease`，`prefers-reduced-motion` 下关闭过渡。
  - 测试：后端全量 pytest `--cov` **2506 passed / 32 subtests passed**，语句覆盖率 **92.03%**（12016/13057，未覆盖 1041，排除 93）；前端 node **153 passed**；覆盖率明细见 `docs/DAY4_TEST_REPORT.md`。

- 2026-12-07 Day 5 完成：
  - 5.1 README 补强：保留 Slogan「一处入口，接管你的全栈智能」；核心特性补齐多模型容灾、全站 Agent 审批、BYOK 免绑卡、数据合规；徽章新增 JavaScript；新增 MIT License 小节；根目录新增 `LICENSE`（Copyright 2026 宸华科技（个人工作室））；底部保留「本项目由宸华科技（个人工作室）倾力打造」。
  - 5.2 Docker 化：既有 Dockerfile 复核（python:3.12-slim、装 requirements、EXPOSE 8000、entrypoint exec uvicorn）；SQLAlchemy 硬依赖并入 `requirements.txt`，移除镜像层重复补装；新增 `ai-backend/main.py` 作为 `main:app` 别名转发到 `api_gateway:app`，entrypoint 启动命令改为 `uvicorn main:app`；新增 `docker-compose.yml`（构建上下文根目录、`./ai-backend/data:/app/data` 持久化、`8000:8000` 映射、可选 env_file）；`.dockerignore` 补 `*.key/*.pem/*.crt/*.p12/*.pfx` 与 compose override 排除。
  - 5.3 体检：`.gitignore` 补证书/私钥/override 编排排除；后端 pytest **2506 passed / 32 subtests**，前端 node **153 passed**，全绿；compose YAML 校验通过。ASGI 真实定义在 `api_gateway.py`，`main.py` 为别名转发，`main:app` 与 `api_gateway:app` 等价。
  - 5.4 新增 `docs/PITCH.md`：10 页路演大纲（封面 → 痛点 → 解决方案 → 容灾 → 安全审批 → BYOK → 技术架构 → 商业模式 → 未来规划 → 行动号召）。


- 2026-12-11 终审（发布前最后优化）：
  - T.1 版本统一：新增 `ai-backend/version.py`（APP_NAME / APP_VERSION=1.0.0 / APP_VERSION_TAG），`api_gateway.py` 的 FastAPI `version` 与启动横幅改为引用常量，`routers/system.py` 的 `/health` 增加 `version` 字段并把 service 改成 `AI 网关 v1.0.0`；README 增加 Version 徽章并把 FastAPI 徽章修正为真实 0.141；`docs/V1.1-更新公告.md` 作废并归档到 `docs/archive/2026-12-07/`，新增 `docs/V1.0.0-发布公告.md`；新增 `tests/test_version_single_source.py` 四例守卫。
  - T.2 高危体检：新增 `scripts/release_check.py`，检查已跟踪文件、暂存区、源码密钥特征、`.dockerignore` 规则；实测 636 个已跟踪文件全部 PASS，唯一命中白名单的模板是 `ai-backend/.env.example`；`git ls-files` 确认无 `.env` / `*.db` / `*.key` / `jwt_secret` / `frpc.toml`。
  - T.3 论坛页脚：`campus-forum/index.html` 新增 `.site-support` 页脚「由「智枢」网站提供技术与服务支持」（链接回主站），桌面/平板/手机三档宽度自适应，并有契约测试锁定。
  - T.4 全量复测：后端 `py -3.12 -m pytest -q` **2510 passed / 32 subtests passed**；前端 `node --test tests/*.test.mjs` **154 passed**；Edge 无头冒烟 **13/13**（`/health` 版本、OpenAPI 版本与标题、主站无异常、论坛页脚文案/尺寸/居中/链接/移动端自适应、论坛无异常）。
