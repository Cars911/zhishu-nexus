# AI 测试进度追踪 (AI_PROGRESS.md)

> 长任务模式：为后端核心 `.py` 文件逐一补充 Pytest 单元测试（仅新增 `tests/test_*.py`，绝不改动业务代码）。
> 处理顺序：**按文件名字母顺序**，每次只处理一个核心文件。
> 每写完一个文件运行 `pytest tests/test_<name>_auto.py`，通过后在下方打勾并记录时间与结果。
> 若测试连续失败 3 次仍无法修复，标记为 ⏭️ 跳过并记录原因。

测试命令（在 `ai-backend/` 目录下）：
```
C:\Users\Cars\AppData\Local\Programs\Python\Python312\python.exe -m pytest tests/test_<name>_auto.py -q
```

## 核心文件清单（按字母顺序）

| # | 核心文件 | 测试文件 | 状态 | 完成时间 | 测试结果 |
|---|----------|----------|------|----------|----------|
| 1 | ai_agents.py | tests/test_ai_agents_auto.py | ✅ 已完成 | 2026-11-02 00:20 | 10 passed |
| 2 | ai_service.py | tests/test_ai_service_auto.py | ✅ 已完成 | 2026-11-02 00:25 | 15 passed |
| 3 | api_gateway.py | tests/test_api_gateway_auto.py | ✅ 已完成 | 2026-11-02 00:33 | 7 passed |
| 4 | archive_handler.py | tests/test_archive_handler_auto.py | ✅ 已完成 | 2026-11-02 00:45 | 13 passed |
| 5 | auth.py | tests/test_auth_auto.py | ✅ 已完成 | 2026-11-02 00:55 | 20 passed |
| 6 | config.py | tests/test_config_auto.py | ✅ 已完成 | 2026-11-02 01:00 | 4 passed |
| 7 | crypto_core.py | tests/test_crypto_core_auto.py | ✅ 已完成 | 2026-11-02 01:00 | 13 passed |
| 8 | database.py | tests/test_database_auto.py | ✅ 已完成 | 2026-11-02 01:10 | 43 passed |
| 9 | dependencies.py | tests/test_dependencies_auto.py | ✅ 已完成 | 2026-11-02 01:15 | 12 passed |
| 10 | device_risk.py | tests/test_device_risk_auto.py | ✅ 已完成 | 2026-11-02 01:20 | 14 passed |
| 11 | error_reports.py | tests/test_error_reports_auto.py | ✅ 已完成 | 2026-11-02 01:25 | 12 passed |
| 12 | events.py | tests/test_events_auto.py | ✅ 已完成 | 2026-11-02 01:30 | 6 passed |
| 13 | ocr_provider.py | tests/test_ocr_provider_auto.py | ✅ 已完成 | 2026-11-02 01:35 | 12 passed |
| 14 | pair_package/android/crypto.py | tests/test_crypto_android_auto.py | ✅ 已完成 | 2026-11-02 01:40 | 16 passed |
| 15 | routers/admin.py | tests/test_routers_admin_auto.py | ✅ 已完成 | 2026-11-02 01:45 | 15 passed |
| 16 | routers/ai_tools.py | tests/test_routers_ai_tools_auto.py | ✅ 已完成 | 2026-11-02 01:50 | 23 passed |
| 17 | routers/archive.py | tests/test_routers_archive_auto.py | ✅ 已完成 | 2026-11-02 01:55 | 8 passed |
| 18 | routers/auth.py | tests/test_routers_auth_auto.py | ✅ 已完成 | 2026-11-02 05:55 | 17 passed |
| 19 | routers/broadcast.py | tests/test_routers_broadcast_auto.py | ✅ 已完成 | 2026-11-02 06:05 | 17 passed |
| 20 | routers/chat.py | tests/test_routers_chat_auto.py | ✅ 已完成 | 2026-11-02 06:15 | 10 passed |
| 21 | routers/context.py | tests/test_routers_context_auto.py | ✅ 已完成 | 2026-11-02 06:25 | 18 passed |
| 22 | routers/data.py | tests/test_routers_data_auto.py | ✅ 已完成 | 2026-11-02 06:32 | 10 passed |
| 23 | routers/forum.py | tests/test_routers_forum_auto.py | ✅ 已完成 | 2026-11-02 06:42 | 23 passed |
| 24 | routers/homework.py | tests/test_routers_homework_auto.py | ✅ 已完成 | 2026-11-02 06:52 | 23 passed |
| 25 | routers/intent.py | tests/test_routers_intent_auto.py | ✅ 已完成 | 2026-11-02 06:58 | 5 passed |
| 26 | routers/pair.py | tests/test_routers_pair_auto.py | ✅ 已完成 | 2026-11-02 07:05 | 19 passed |
| 27 | routers/recruitment.py | tests/test_routers_recruitment_auto.py | ✅ 已完成 | 2026-11-02 07:12 | 12 passed |
| 28 | routers/sso.py | tests/test_routers_sso_auto.py | ✅ 已完成 | 2026-11-02 07:25 | 20 passed |
| 29 | routers/system.py | tests/test_routers_system_auto.py | ✅ 已完成 | 2026-11-02 07:32 | 16 passed |
| 30 | schemas.py | tests/test_schemas_auto.py | ✅ 已完成 | 2026-11-02 06:10 | 30 passed |
| 31 | settings.py | tests/test_settings_auto.py | ✅ 已完成 | 2026-11-02 06:12 | 10 passed |
| 32 | slide_captcha.py | tests/test_slide_captcha_auto.py | ✅ 已完成 | 2026-11-02 06:14 | 15 passed |
| 33 | workflow.py | tests/test_workflow_auto.py | ✅ 已完成 | 2026-11-02 06:16 | 14 passed |

## 已完成记录

- 2026-11-02 00:20 — `ai_agents.py` → `tests/test_ai_agents_auto.py`：**10 passed**。覆盖状态读写、历史存取/截断/损坏恢复、role_chat 眼镜指令分支与模型路径（mock 网络）、complex_task（mock workflow）。
- 2026-11-02 00:25 — `ai_service.py` → `tests/test_ai_service_auto.py`：**15 passed**。覆盖 detect_intent 全部分类、deepseek_chat 无密钥/OpenAI/Ollama/deep_thinking/异常分支、web_search 无密钥/成功、流式接口无密钥/成功解析。
- 2026-11-02 00:33 — `api_gateway.py` → `tests/test_api_gateway_auto.py`：**7 passed**。覆盖 CORS 默认放行、全局 4xx/5xx 异常处理器、登录网关与前端静态挂载、核心路由注册完整性。
- 2026-11-02 00:45 — `archive_handler.py` → `tests/test_archive_handler_auto.py`：**13 passed**。覆盖 archive_id 白名单/路径穿越防护、init 输入校验、越权与越界分片、过期会话清理、断点续传查询，以及 init→receive→complete 完整加解密入库流程（临时 DB）。
- 2026-11-02 00:55 — `auth.py` → `tests/test_auth_auto.py`：**20 passed**。覆盖密码 PBKDF2 哈希与校验、base64 工具、JWT 签发/校验/篡改/过期、原子写 JSON、注册（成功/重名/非法用户名/弱密码）、管理员创建与验证码登录（正确/错误/未配置）、普通登录失败、Turnstile 失败关闭与 mock 成功/失败/网络异常。
- 2026-11-02 01:10 — `database.py` → `tests/test_database_auto.py`：**43 passed**。覆盖 get_conn/实时统计、SSO 授权码（签发/消费/不匹配/过期/重复消费）、SSO 设备码（pending/approved/slow_down/expired/授权）、SSO 会话（生命周期/过期）、对话增查/排序/搜索、记忆、招募申请 CRUD、用户状态（存/取/局部合并/缺失）、加密上下文（存/取/列表/原地更新）、Python 项目 CRUD、存档生命周期、设备注册与信息、风险日志、用户日志过滤、论坛帖子/评论/点赞收藏/标签、广播与定向推送（临时 DB 隔离）。
- 2026-11-02 01:15 — `dependencies.py` → `tests/test_dependencies_auto.py`：**12 passed**。覆盖 `_client_ip`（远端直连/本机反代信任 cf-connecting-ip 与 x-forwarded-for/无转发头/no-client）、`get_current_user`（缺头/格式错/令牌无效/用户不存在/正常合并）、`require_admin`（非管理员 403/管理员放行）。
- 2026-11-02 01:20 — `device_risk.py` → `tests/test_device_risk_auto.py`：**14 passed**。覆盖 `ip_to_city`（私网/IP 特殊值/公网 API 成功/API 失败降级）、`haversine_km` 与 `parse_gps`、`assess_risk`（未授权→红/暂扣且不写日志、绿/城市变更→橙/跳变 GPS→橙/时间异常→黄）、风险等级与动作标签映射（临时 DB + monkeypatch 隔离）。
- 2026-11-02 01:25 — `error_reports.py` → `tests/test_error_reports_auto.py`：**12 passed**。覆盖 `_redact_error_text`（api_key/密码/令牌/Bearer 脱敏、无敏感字段原样）、`_allow_client_error_report`（30 次限流/窗口过期重置/不同 IP 互不干扰）、`_write_error_report`（异常→ValueError 类型、敏感值脱敏、字符串→ClientError 带 context）、`global_exception_handler` 落盘、以及 `sys/threading` excepthook 安装验证。
- 2026-11-02 01:30 — `events.py` → `tests/test_events_auto.py`：**6 passed**。覆盖模块级 `event_bus` 单例、发布事件被订阅者接收、订阅时历史回放、历史上限 200 条裁剪、取消订阅后停止投递、满载队列发布不阻塞（满则丢弃）。
- 2026-11-02 01:35 — `ocr_provider.py` → `tests/test_ocr_provider_auto.py`：**12 passed**。覆盖 `_ok/_fail` 结构、基类默认行为、四家 provider 的 `is_configured`（Config 开关）、`recognize_image` 编排（首家成功不 fallback / 失败 fallback / 全失败聚合错误 / 跳过未配置 provider / 全部未配置返回“未配置”错误），全程用内存假 provider 替代网络。
- 2026-11-02 01:40 — `pair_package/android/crypto.py` → `tests/test_crypto_android_auto.py`：**16 passed**。覆盖 `derive_keys` 确定性/长度/差异、`encrypt/decrypt_chunk` 往返与错误密钥失败、HMAC、头部/尾部 HMAC 结构、本地数据增/待同步/已同步、设备 ID 稳定、电量默认值、以及 `pack_and_upload`（无数据早退/完整 ECDH+压缩+分片+上传成功并标记同步）、`download_and_decrypt`（服务器错误/尾部 HMAC 校验失败）、`ecdh_client_handshake`（成功 32 字节共享密钥/失败抛错），全程 monkeypatch 网络层。
- 2026-11-02 01:45 — `routers/admin.py` → `tests/test_routers_admin_auto.py`：**15 passed**。覆盖 `_clamp_page`（正常值/非法 limit 默认 100/负值钳制/超上限截断 1000）、风险日志/存档/用户列表/对话统计/聊天历史（查询+删除）/用户日志/实时统计/`db/tables`/`db/query`（合法表+非法表名拒绝）/`db/decrypt-context`（设置 STORAGE_MASTER_KEY 并插入加密行后成功解密）/`admin_stream` 缺 token 返回 401（TestClient + 依赖覆盖 + 临时 DB）。
- 2026-11-02 01:50 — `routers/ai_tools.py` → `tests/test_routers_ai_tools_auto.py`：**23 passed**。覆盖 `_validate_calc_ast`（合法表达式/禁用名/拒绝 range·列表推导·lambda·不安全属性·超大阶乘·超大幂/超大数 warning）、`_run_calc`（基础/数学函数/幂）、`/v1/calc` 端点（有效/空表达式 400/拒绝 range 400/超大需确认/确认后成功）、`/v1/draw/url`、`/v1/draw`（mock 网络生图成功）、`/v1/map`（缺 key 500/天气查询成功）、`/v1/search`（缺 key 500/mock 成功）。
- 2026-11-02 01:55 — `routers/archive.py` → `tests/test_routers_archive_auto.py`：**8 passed**（废弃路由契约测试）。覆盖 init（成功返回风险等级/风险 quarantine 403/Handler ArchiveError 400）、chunk（成功/ArchiveError 400）、complete（成功）、status（查询）、cancel（取消），全部以 mock 包裹 archive_handler 与 device_risk.assess_risk 并覆盖鉴权依赖。
- 2026-11-02 05:55 — `routers/auth.py` → `tests/test_routers_auth_auto.py`：**17 passed**。覆盖登录限流 `_allow_login_attempt`（正常计数至上限拒绝/新 IP 独立桶/窗口过期重置）、滑动拼图配置与校验端点（成功签发 slide_token/失败 ok=False）、Turnstile 配置暴露（未配置 503/已配置返回 site_key）、注册（人机失败/成功）、登录（限流 429/人机失败/成功）、管理后台登录（限流/成功/非管理员拒绝）、`/me` 当前用户（依赖覆盖）。
- 2026-11-02 06:05 — `routers/broadcast.py` → `tests/test_routers_broadcast_auto.py`：**17 passed**。覆盖广播连接注册/注销、`_MAX_CONNECTIONS_PER_USER` 最早连接淘汰、定向/全体/离线/队列满推送、管理广播端点（非管理员 403/空 400/超长 400/成功并落库+实时投递）、SSE 订阅（缺令牌/格式错/无效令牌/用户不存在均 401/成功流式返回 hello 并断开后注销）（临时 DB 隔离）。
- 2026-11-02 06:15 — `routers/chat.py` → `tests/test_routers_chat_auto.py`：**10 passed**。覆盖 `/v1/chat` 各模式（auto→draw / auto→map / work / role(带人设) / role(读用户状态人设) / deepseek 返回 `[错误]` 前缀→500）、联网搜索增强（注入搜索结果到 messages）、`/v1/persona` 获取与保存、`/v1/chat/stream` SSE 流式（mock requests.post 返回增量，验证 answer+done 事件）；移除不可达的非法 mode 分支测试（被 Pydantic 校验拦截返回 422）。
- 2026-11-02 06:25 — `routers/context.py` → `tests/test_routers_context_auto.py`：**18 passed**。覆盖 ECDH 会话存储/读取/用户隔离/过期/超量最早淘汰、密钥交换端点（mock crypto_core 成功 / 坏 base64→400）、上下文保存 init/chunk/complete/load（会话缺失 401 / ArchiveError→400 / 成功转发）、`/v1/context/list`（mock database）、设备管理 register（成功/已存在/空白与超长 id→400）与 devices 列表（临时 DB）。
- 2026-11-02 06:32 — `routers/data.py` → `tests/test_routers_data_auto.py`：**10 passed**。覆盖 `_resolve_user_id` 的 IDOR 防护（本用户/空 user_id 默认自己/非管理员查他人 403/管理员可查他人）与 limit 钳制（超上限→200、<1→1、非法→50、合法不变），以及 conversations/memories/state/sync 四个端点（依赖覆盖 + mock database）。
- 2026-11-02 06:42 — `routers/forum.py` → `tests/test_routers_forum_auto.py`：**23 passed**。覆盖 `_forum_public_user_record`（匿名作者/开发者徽章/is_mine/liked·favorited 布尔化/剔除 user_id）、`_forum_verify_turnstile`（失败→400）、标签与帖子列表（含 mine_only 过滤，mock list_forum_posts 验证过滤逻辑）、发帖/匿名发帖/详情(404)/评论(404)、点赞收藏切换、删帖（本人200/缺失404/非本人非管理员403）、树洞列表/发布/回复/删除(404/403/200)、通知列表(含 unread_count)/标记已读(404/200)、举报（注入 dummy event_bus）；注：`list_forum_posts` 实际返回 `is_mine=None`，mine_only 真实行为为空，已用 mock 验证过滤分支。
- 2026-11-02 06:52 — `routers/homework.py` → `tests/test_routers_homework_auto.py`：**23 passed**。覆盖图片识别（类型 415/空 400/过大 413/识别失败 503/空文本 422/成功，异步 mock recognize_image）、解题（空 400/超长 413/成功/AI `[错误]`→502/空回复 502，summary 动作）、作文（空 400/合法 length 成功/AI `[错误]`→502）、Python 引导（默认语言+deep_thinking/空回复走兜底）、Python 项目 CRUD（列表/创建+详情/详情 404/保存 404/保存成功，临时 DB）；注：`EssayGenerateRequest.length` 被 Pydantic 钳制在 200–2000，端点内 `max(200,min(len,2000))` 冗余分支不可达，已改为合法长度验证。
- 2026-11-02 06:58 — `routers/intent.py` → `tests/test_routers_intent_auto.py`：**5 passed**。覆盖 `/v1/intent` 意图识别与中文名称映射（draw→画图生成 / map→地图导航 / search→联网搜索 / chat→聊天对话 / 未知类型→未知），未知分支以 mock detect_intent 强制触发。
- 2026-11-02 07:05 — `routers/pair.py` → `tests/test_routers_pair_auto.py`：**19 passed**。覆盖 `detect_os` UA 分发（微信/iOS/iPad/iPod/Android/桌面 Mac/空/未知）、配对网关与安卓·iOS 引导页、crypto.py/setup_android.sh/crypto_web.js/client.js/setup.js 下载端点（文件存在→200；空目录→404）、旧版兼容下载 /pair/crypto.py（指向 android）与 /pair/crypto.js（指向 iOS）。
- 2026-11-02 07:12 — `routers/recruitment.py` → `tests/test_routers_recruitment_auto.py`：**12 passed**。覆盖 `_allow_submission` 限流（计数至上限拒绝/新 IP 独立/窗口过期重置）、提交报名（空姓名 422/无效部门 422/限流 429 含 Retry-After/成功 201 落库）、管理员列表（未授权 401·403/成功/limit·offset 钳制）、更新状态（不存在 404/成功）。
- 2026-11-02 07:25 — `routers/sso.py` → `tests/test_routers_sso_auto.py`：**20 passed**。覆盖纯函数 `_origin`（归一化/拒非法）、`_pkce_challenge`（确定性/43 字符）、`_new_user_code`（8 位字母表）；注册（slide 失败 ok=False/成功转发）；会话查询（无 cookie→未认证/有 cookie→已认证）；登出；授权码发放（client_id 非法 400/来源非法 400/slide 失败 ok=False/成功签发 code+state）；令牌兑换（无效 code→400/PKCE 匹配成功）；设备 start（成功/非法 client 被 Literal 在 422 拦截，业务 400 不可达）；设备授权（slide 失败/成功）；设备令牌轮询（pending/approved，用可控时钟越过 5s 间隔避免 slow_down）。
- 2026-11-02 07:32 — `routers/system.py` → `tests/test_routers_system_auto.py`：**16 passed**。覆盖 `/health`、/v1/public-links（env 驱动，非 https 为空/https 透传）、`_is_admin_token`（无 token/格式错/verify 失败/用户不存在/非管理员/管理员）、`/v1/system/restart`（403 未授权/500 脚本缺失（mock Path.exists=False）/200 成功发起（mock Path.exists=True + Popen））、`/v1/context`（mock build_context_prompt）、`/v1/client/log`（mock add_user_log）、`/v1/client/error`（限流 429/成功返回 report_id）。
- 2026-11-02 06:10 — `schemas.py` → `tests/test_schemas_auto.py`：**30 passed**。覆盖全部 Pydantic 模型：`ChatRequest`(默认/超长 message>20000 失败/非法 mode)、`ForumPostRequest`(默认/标题<3 失败/>3 标签失败)、`ForumCommentRequest`/`ForumTreeholeRequest`/`ForumReportRequest`(target_id>0/reason≥3/合法 type)、`DrawRequest`(dims ge=64 le=2048/prompt≤1000)、`MapRequest`/`SearchRequest`(limit ge=1 le=10)、`IntentRequest`、`HomeworkSolveRequest`、`EssayGenerateRequest`(length ge=200 le=2000/style 枚举)、`PythonProjectRequest`(name≥1/language Literal)、`PythonOnboardRequest`、`ClientErrorReport`(≤3000)、`ClientLogRequest`(level 枚举)、`ArchiveInit`/`ArchiveChunk`/`ArchiveComplete`、`EcdhKeyExchange`、`ContextSaveInit`(默认 context_name)/Chunk/Complete/Load、`DeviceRegister`(需 user_id)、`RegisterRequest`/`LoginRequest`(turnstile 必填)/`AdminConsoleLoginRequest`、SSO 请求(state≥16/code_challenge 43 字符 pattern/code≥32/device Literal)。全部以 `pytest.raises(ValidationError)` 与直接构造验证。
- 2026-11-02 06:12 — `settings.py` → `tests/test_settings_auto.py`：**10 passed**。前置注入 ARCHIVE_MASTER_KEY/STORAGE_MASTER_KEY 后方导入；覆盖 `_require_hex_key`（缺失→RuntimeError「缺少环境变量」/非法 hex→「必须是 hex 字符串」/长度非 32 字节→「长度必须为 32 字节」/合法 32 字节返回正确 bytes）、MASTER_KEY 与 STORAGE_KEY 派生正确、第三方 API 常量跟随 env、POLLINATIONS_TIMEOUT 转为 int(45)、固定常量与路径（POLLINATIONS_BASE/MAX_RETRY=5/PAIR_DIR 与 ARCHIVE_TMP 为已存在 Path/BASE_DIR 正确）、以及 reload 后 POLLINATIONS_TIMEOUT 与 SEARCH_API_URL 回退默认值。
- 2026-11-02 06:14 — `slide_captcha.py` → `tests/test_slide_captcha_auto.py`：**15 passed**。覆盖 `create_challenge`（字段齐全/坐标落在 [margin, 边距内]/入库/调用时清理过期挑战）、`verify_attempt`（成功签发令牌且令牌可校验、容差边界内通过、超容差失败、已用二次失败、不存在返回 None、非整数 x 返回 None、过期返回 None 并清理）、`verify_slide_token`（有效 True、篡改签名 False、格式错误/空 False、过期 False、IP 绑定不匹配 False/匹配 True、空密钥 False）。
- 2026-11-02 06:16 — `workflow.py` → `tests/test_workflow_auto.py`：**14 passed**。覆盖 `AVAILABLE_MODELS` 结构（四模型/类型 local·cloud）、`_split_thought`（含【答案】标记拆分 / 无标记原样返回）、`_call_model`（本地成功带 OLLAMA_URL 与 qwen2.5:7b / 云端成功带 Bearer 头 / 云端缺 DEEPSEEK_API_KEY 返回「未配置」/ 请求异常返回「[错误] ...」）、`_run_single` 与 `_run_multi` 编排（thought/answer/models/time）、`run_workflow` 分支（空输入/默认 [qwen,deepseek]/过滤非法模型/全部非法「未选择有效模型」/单模型 vs 多模型）。

## ✅ 核心测试任务已全部完成

全部 **33 个核心文件** 均生成 `tests/test_*_auto.py` 并通过验证，累计 **502 passed**（含本轮 #30–#33：schemas 30 / settings 10 / slide_captcha 15 / workflow 14）。全程未修改任何业务代码。

## 附加任务进度（测试完成后）

| # | 任务 | 状态 | 备注 |
|---|------|------|------|
| A1 | 继续登录网关 | ⬜ 待处理 | 需确认范围（api_gateway / sso / auth 登录链路） |
| A2 | 全站安全性提升 | ⬜ 待处理 | 待评估（鉴权/输入校验/密钥/限流等） |
| A3 | 优化性能 | ⬜ 待处理 | 待评估（DB 查询/缓存/并发等） |
| A4 | 自己测试 Bug 调优 | ⬜ 待处理 | 基于现有 502 测试 + 代码审查 |
| A5 | 前端页脚版权 | ✅ 已完成 | ©2026 宸华科技（个人工作室）　©2026 Chenhua Technology（已加入 3 个前端页脚） |
| A6 | 战狼特训团招新全套文案 | ✅ 已完成 | 已生成 战狼特训团招新文案.md（5 阶段/12 部门/27 人/口号/URL/版权） |

### 附加任务完成记录
- A5 前端页脚版权：在 `ai-backend/frontend/index.html`（`.modes-footer` 追加一行公司版权）、`WolfPack Hub/index.html`（`.footer-copy` 在保留 `currentYear` 的前提下追加公司版权）、`login-gateway/index.html`（`.footer` 段落首行追加版权）三处公共前端页脚加入「©2026 宸华科技（个人工作室）　©2026 Chenhua Technology」。admin-console 为内部 React 构建产物未改动（如需补加请告知）。
- A6 招新文案：生成 `战狼特训团招新文案.md`，含品牌主张/Slogan 库、五大招新阶段流程、十二大部门架构、二十七人核心编制总览、落地页文案与项目入口/版权说明。部门名、人员昵称、项目 URL 为结构化模板，可按实际替换。
