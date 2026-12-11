# 智枢 Nexus AI - 自托管全栈 AI 统一网关

<p align="center">
  <strong>一处入口，接管你的全栈智能。</strong>
</p>

<p align="center">
  <a href="https://github.com/Cars911/zhishu-nexus"><img src="https://img.shields.io/github/stars/Cars911/zhishu-nexus?style=flat-square&logo=github&label=Stars" alt="GitHub Stars"></a>
  <img src="https://img.shields.io/badge/Version-V1.0.0-4F46E5?style=flat-square" alt="Version V1.0.0">
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white&style=flat-square" alt="Python 3.12">
  <img src="https://img.shields.io/badge/FastAPI-0.141-009688?logo=fastapi&logoColor=white&style=flat-square" alt="FastAPI">
  <img src="https://img.shields.io/badge/JavaScript-ES2024-F7DF1E?logo=javascript&logoColor=black&style=flat-square" alt="JavaScript">
  <img src="https://img.shields.io/badge/Docker-Ready-2496ED?logo=docker&logoColor=white&style=flat-square" alt="Docker Ready">
  <img src="https://img.shields.io/badge/Open%20Source-100%25-0891B2?style=flat-square" alt="Open Source">
  <img src="https://img.shields.io/badge/Free-Forever-16A34A?style=flat-square" alt="Free Forever">
</p>

> **永久免费、全栈开源、AI 为人人所用**
>
> 从 FastAPI 后端、原生前端到 Docker 镜像与启动脚本，全部放在仓库里。你可以自托管、审计、修改和二次开发；数据留在自己的机器上，AI 不应该只属于少数人的服务器。

<p align="center">
  <a href="https://zhishu.owo.lat"><strong>在线体验</strong></a>
  ·
  <a href="#快速开始"><strong>快速开始</strong></a>
  ·
  <a href="#架构"><strong>架构</strong></a>
  ·
  <a href="docs/交接文档.md"><strong>开发文档</strong></a>
</p>

---

## 为什么是智枢

智枢（Nexus AI）是一个可完全自托管的 AI 统一网关。它把**多模型对话、Copilot Agent、AI 工具、记忆与知识库、社区、统一身份、运维监控**收敛到同一个 FastAPI 进程和同一个 SQLite 数据仓中。

不需要在十几个 SaaS 控制台之间来回切换，也不需要在每个客户端里重复实现登录、限流、密钥管理和健康检查。一个入口，一套身份，一份数据，一套可审计的代码。

## 核心亮点

<p align="center">
  <img src="https://img.shields.io/badge/Multi--Model_Failover-LongCat_%2B_DeepSeek-0EA5E9?style=for-the-badge" alt="多模型容灾">
  <img src="https://img.shields.io/badge/Human--in--the--loop-Risk_Approval-F59E0B?style=for-the-badge" alt="高危工具审批">
  <img src="https://img.shields.io/badge/Observability-Trace_%2B_Health-10B981?style=for-the-badge" alt="全链路监控">
  <img src="https://img.shields.io/badge/Edge--Cloud-Compute_Scheduling-8B5CF6?style=for-the-badge" alt="端云协同算力调度">
</p>

- **多模型容灾**：启用 `USE_ROBUST_ADAPTER=true` 后，LongCat 主线路异常时自动回退 DeepSeek，支持重试与指数退避；本地 Ollama 可作为离线或隐私优先的第三通道。
- **全站 Agent 审批（Human-in-the-loop）**：Copilot 执行代码执行、数据删除等高风险工具前必须由人确认；后端以 `asyncio.Event` 挂起协程、SSE 推送审批请求，60 秒超时按拒绝处理，前端红底授权弹窗点「同意」才唤醒继续，拒绝即中止。
- **自带 API Key（BYOK，免绑卡）**：用户可在设置页填入自己的 API Base URL 与 API Key，请求直连自有上游，绕过平台内置额度与计费，无需在平台绑卡；后端对自定义端点做回环 / 私网 / 链路本地地址与 DNS 解析双重 SSRF 校验。
- **数据合规与隐私优先**：对话、记忆与知识库按账号隔离，本地 SQLite / FTS5 存储，加密存档端到端加密；不向第三方出售个人信息，配套隐私政策、儿童隐私规则与社区公约。
- **全链路监控**：每个请求带 Trace ID；提供 `/v1/health/detail` 深度探针、结构化日志和错误报告落盘，问题可定位到具体组件。
- **端云协同算力调度**：云端模型负责弹性吞吐，本地 Ollama 负责隐私与离线任务；同一入口按线路可用性自动切换。

## 一个网关，接管全栈 AI

| 模块 | 能力 |
|------|------|
| **对话与 Copilot** | 多模式对话、流式 SSE、意图识别、ReAct Agent、工具审批 |
| **AI 工具箱** | 生图、OCR 讲题、联网搜索、地图天气、翻译摘要、作文与编程引导 |
| **记忆与知识库** | 用户画像、历史记忆、RAG 文档知识库、Chroma 向量检索 |
| **统一身份** | 账号密码、JWT、SSO + PKCE、设备码、WebAuthn、6 位 PIN |
| **社区与运营** | 论坛、评论、匿名树洞、FTS5 全文检索、举报、通知、管理后台 |
| **安全与数据** | 滑动拼图、限流、安全响应头、加密存档、端到端加密同步 |
| **运维与可观测** | 健康探针、Trace ID、结构化日志、错误上报、服务重启 |

## 架构

```mermaid
flowchart LR
    U["Web / Electron / Android / iOS"] --> G["FastAPI Gateway"]
    G --> A["SSO / JWT / Rate Limit"]
    G --> C["Chat / Copilot"]
    G --> T["AI Tools / OCR / Search"]
    G --> M["Memory / RAG"]
    G --> F["Forum / Admin"]
    C --> R["Robust AI Adapter"]
    R --> L["LongCat"]
    R --> D["DeepSeek"]
    R --> O["Ollama (local)"]
    G --> S[("SQLite / FTS5 / Chroma")]
```

**设计约束**：登录限流、滑动验证和事件总线目前是进程内状态，因此默认使用单 worker；在把这些状态迁移到 Redis 或数据库之前，请不要横向扩容多个后端实例。

## 快速开始

### 1. 克隆并准备配置

```bash
git clone https://github.com/Cars911/zhishu-nexus.git
cd zhishu-nexus

cp ai-backend/.env.example ai-backend/.env
```

Windows PowerShell：

```powershell
Copy-Item ai-backend\.env.example ai-backend\.env
```

至少填写两个主密钥（各自 64 位十六进制）：

```bash
python -c "import secrets; print('ARCHIVE_MASTER_KEY=' + secrets.token_hex(32)); print('STORAGE_MASTER_KEY=' + secrets.token_hex(32))"
```

把输出写进 `ai-backend/.env`，再按需填写模型 API Key。`.env` 包含真实凭据，**不要提交到 Git**。

### 2. Docker 部署

在**仓库根目录**构建镜像（构建上下文必须包含 `ai-backend/` 和 `login-gateway/`）：

```bash
docker build -f Dockerfile -t zhishu-nexus:latest .
```

启动容器，并把数据目录挂载到持久卷：

```bash
docker run -d \
  --name zhishu-nexus \
  --restart unless-stopped \
  -p 8000:8000 \
  --env-file ai-backend/.env \
  -v zhishu-nexus-data:/app/data \
  zhishu-nexus:latest
```

验证启动：

```bash
curl -fsS http://localhost:8000/health
# {"status":"ok", ...}

curl -fsS http://localhost:8000/v1/health/detail
```

打开 `http://localhost:8000/` 进入主站，API 文档在 `http://localhost:8000/docs`。

> 容器入口会自动补齐缺失的 `ARCHIVE_MASTER_KEY` / `STORAGE_MASTER_KEY` 到 `/app/data/runtime_keys.env`。请务必挂载 `/app/data`，否则容器重建后密钥会变，历史加密数据将无法解密。

### 3. 本地 Python 运行（手动）

```bash
cd ai-backend

python -m venv .venv
# Windows：.venv\Scripts\activate
# Linux / macOS：
source .venv/bin/activate

python -m pip install --upgrade pip
python -m pip install -r requirements.txt

python -m uvicorn api_gateway:app --host 0.0.0.0 --port 8000 --workers 1
```

日常桌面使用建议直接双击下面的 GUI，由它统一处理双后端、TLS 和隧道。

### 4. 桌面启动器（GUI / CLI 双版本）

新版启动器有两个独立入口，共享 `launcher/core.ps1` 的启停与健康检查逻辑：

- **GUI 版**：双击根目录的 `启动智枢.cmd`，打开深色 WinForms 启动器。界面提供启动全部、重启全部、停止全部、自检、刷新、打开本机/公网/设置。
- **CLI 版**：运行 `启动智枢CLI.cmd status`，或按需执行 `start` / `stop` / `restart` / `check` / `logs` / `open`。

```powershell
.\启动智枢CLI.cmd status
.\启动智枢CLI.cmd start
.\启动智枢CLI.cmd restart
.\启动智枢CLI.cmd check
.\启动智枢CLI.cmd logs -Service 8000 -Lines 30
.\启动智枢CLI.cmd open -Target public
```

两个版本都只停止确认属于本项目的 `uvicorn api_gateway:app` 进程；端口被其他程序占用时只报告，不误杀。8000 使用 TLS 证书，8001 是本机明文入口，frpc 缺失只跳过。启动器日志在 `logs/launcher/`。

> 旧的 `智枢控制台.cmd` / `智枢控制台.ps1` 仍保留用于兼容；日常建议使用新版 `启动智枢.cmd`。详细说明见 [`launcher/README.md`](launcher/README.md)。

## 最小配置

| 变量 | 作用 | 是否必需 |
|------|------|----------|
| `ARCHIVE_MASTER_KEY` | 加密存档主密钥，64 位 hex | 是 |
| `STORAGE_MASTER_KEY` | 数据库静态加密主密钥，64 位 hex | 是 |
| `JWT_SECRET` | JWT 签名密钥；更换后所有登录态失效 | 生产必需 |
| `USE_ROBUST_ADAPTER` | `true` 启用 LongCat → DeepSeek 多线路容灾适配器 | 按需 |
| `DEEPSEEK_API_KEY` | DeepSeek 对话 / 多模态 fallback | 按需 |
| `LONGCAT_ENDPOINT` / `LONGCAT_API_KEY` | LongCat 主线路；留空则自动直连 DeepSeek | 按需 |
| `OLLAMA_URL` | 本地 Ollama 地址，用于隐私 / 离线通道 | 按需 |
| `CORS_ORIGINS` | 生产环境可信来源白名单 | 生产必需 |
| `SSO_ALLOWED_ORIGINS` | SSO 授权页可信来源 | 跨域时必需 |

完整配置说明见 [`ai-backend/.env.example`](ai-backend/.env.example)。

## 文档

- [交接文档（当前运行态与踩坑）](docs/交接文档.md)
- [历史交接快照（HANDOVER）](docs/HANDOVER.md)
- [新版启动器说明](launcher/README.md)
- [旧版控制台说明（兼容保留）](docs/启动器说明.md)
- [环境变量模板](ai-backend/.env.example)
- [Docker 构建说明](Dockerfile)

## 版本与发布

当前版本 **V1.0.0**，版本号唯一真源是 `ai-backend/version.py` 的 `APP_VERSION`（OpenAPI `info.version`、`/health.version`、启动横幅都引用它）。发布说明见 [`docs/V1.0.0-发布公告.md`](docs/V1.0.0-发布公告.md)。

发布前先跑一次高危文件体检，确认没有把 `.env`、数据库、私钥打进仓库或镜像：

```bash
python scripts/release_check.py
```

## 参与共建

- 给项目一个 **Star**，让更多人看到「AI 为人人所用」。
- 通过 Issue 报告 Bug、提出功能建议，或提交 Pull Request。
- 自托管、写插件、补文档、做前端适配，都是欢迎的贡献方式。
- 涉及密钥、认证或数据安全的问题，请先阅读交接文档的安全章节，再提交最小复现。

## 开源协议

本项目基于 **MIT License** 开源发布，完整文本见 [LICENSE](LICENSE)。

你可以自由使用、复制、修改、合并、发布、分发、再授权与商用，唯一要求是在副本中保留原版权声明与本许可声明；软件按“现状（AS IS）”提供，作者不承担任何担保责任。

---

<p align="center">
  <strong>本项目由「宸华科技」（个人工作室）倾力打造。</strong><br>
  <sub>由个人开发者主导、与 AI 协作完成全栈开发 —— 从架构设计、前后端实现到测试与文档，均由一人 + AI 共同产出。</sub>
</p>
