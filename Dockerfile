# syntax=docker/dockerfile:1
# ============================================================
# 智枢网关 / 微信云托管部署镜像
#
# 构建上下文必须是项目根目录，不能是 ai-backend/：
#   docker build -f Dockerfile -t zhishu-gateway:latest .
# 原因：api_gateway.py:216 挂载了父目录的 login-gateway/，
# 只把 ai-backend/ 当上下文会让 StaticFiles 在启动时找不到目录而崩。
# ============================================================
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OBS_LOG_STREAM=stdout \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# ca-certificates：出站 HTTPS 调上游 API（requests/httpx 走系统 CA）必需。
# curl：云托管健康检查与排障用。
# apt 缓存必须清掉，否则镜像平白多几十 MB。
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/* \
    && apt-get clean

# 先只 COPY 依赖清单再安装，命中 Docker 层缓存；--no-cache-dir 不落 pip 缓存。
# SQLAlchemy 已在 requirements.txt 中（models.py / user_store.py 硬依赖）。
COPY ai-backend/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r /app/requirements.txt

COPY ai-backend/ /app/
COPY login-gateway/ /login-gateway/
COPY uvicorn-log-config.json /app/uvicorn-log-config.json
COPY entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

# 预留给云托管 CFS 的挂载点；.dockerignore 已排除本地 data/，镜像内不会有用户数据。
RUN mkdir -p /app/data

EXPOSE 8000

# ============================================================
# 致命问题：容器重启数据清零
# ============================================================
# 实际数据文件不是 data/nexus.db，而是：
#   /app/data/ai_gateway.db  —— database.DB_PATH（会话/记忆/设备/审计等）
#   /app/data/users.db       —— user_store.DEFAULT_DB_PATH（用户表）
# 两者都在容器可写层，重启/重建即丢。.dockerignore 也排除了 data/。
#
# 【方案 A：当前唯一可落地 —— 微信云托管挂载文件存储 CFS】
# 1) 在与云托管同地域的 VPC/子网里创建「文件存储 CFS」文件系统和挂载点（NFS）。
# 2) 云托管控制台 -> 服务详情 -> 私有网络：启用，选同一个 VPC 和子网。
# 3) 服务详情 -> 存储挂载：启用 -> 类型选「文件存储 CFS」-> 选择文件系统 ID、挂载点 ID。
# 4) 远程目录填 /（或专用子目录），权限选「读写」。
# 5) 实例挂载路径必须填 /app/data —— 必须和上面两个 DB_PATH 对齐，填错等于没挂。
#    平台禁止挂载到 /、/proc、/sys、/dev、/var/run、/app/cert。
# 6) 多副本共用同一 CFS 时，SQLite 的跨进程文件锁不可靠：
#    把实例最小值/最大值都设为 1；要横向扩容必须先做方案 B。
# 7) 首次部署前把 users.db / ai_gateway.db 放进 CFS 对应目录，否则用户表是空的。
#    JWT 密钥不要落盘：在云托管「环境变量」注入 JWT_SECRET，容器会优先用它。
#
# 【方案 B：切云 MySQL —— 需要改 .py，本任务禁止，必须交给业务侧】
# 当前代码里根本没有 DATABASE_URL：
#   database.py:13 是硬编码 DB_PATH + 原生 sqlite3.connect，
#   routers/admin.py 里还有直连 sqlite3 的端点，
#   只有 user_store.py 读 USERS_DATABASE_URL（且需 mysql+pymysql 方言）。
# 所以「改环境变量 DATABASE_URL 就自动切 MySQL」在当前版本不成立，别被这句话骗了。
# 真要切：业务侧把 database.py 抽成 SQLAlchemy engine（由 DATABASE_URL 构造），
# 清理 routers/admin.py 的直连 sqlite3，再把 USERS_DATABASE_URL 指向同一个
# mysql+pymysql://user:pass@host:3306/db，最后做数据迁移。
#
# 【密钥】.dockerignore 排除了所有 .env，必须在云托管「环境变量」里注入：
#   JWT_SECRET / ADMIN_VERIFY_CODE / SLIDE_CAPTCHA_SECRET / 各上游 API Key。
# ARCHIVE_MASTER_KEY / STORAGE_MASTER_KEY 现在改为可选：entrypoint.sh 优先用平台
# 注入值；未注入时自动生成 32 字节 hex 并持久化到 /app/data/runtime_keys.env，
# 避免 settings.py 在导入期抛 RuntimeError 让容器起不来。
#
# 【日志】PYTHONUNBUFFERED=1 让应用 print 立刻进 stdout；
# OBS_LOG_STREAM=stdout 是 services/structured_logger.py 的默认值，显式写出防误配；
# --log-config 把 uvicorn 的 error/access 日志也从 stderr 改到 stdout，
# 因为云托管日志采集默认只抓 stdout。
#
# 【入口】ASGI 对象定义在 api_gateway.py，main.py 仅做 `from api_gateway import app` 别名转发，
# 因此 `uvicorn main:app` 与 `uvicorn api_gateway:app` 等价。--host 必须是 0.0.0.0，
# 127.0.0.1 会让平台探针连不上。entrypoint.sh 完成密钥补齐后 exec uvicorn，PID 1 信号透传正常。
CMD ["/app/entrypoint.sh"]
