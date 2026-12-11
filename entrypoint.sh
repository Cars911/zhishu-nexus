#!/bin/sh
# ============================================================
# 微信云托管容器入口：解决 settings.py 在导入期强制校验
# ARCHIVE_MASTER_KEY / STORAGE_MASTER_KEY 导致启动失败的问题。
#
# 优先级：云托管控制台注入的环境变量 > 持久化文件 > 自动生成。
# 不修改任何业务代码，不在镜像里硬编码任何密钥。
#
# 注意：自动生成/持久化的密钥写在 /app/data/runtime_keys.env。
# 必须把云托管的 CFS 挂载到 /app/data，否则容器重启后密钥会变，
# 已加密的数据将无法解密；实例数也必须固定为 1。
# ============================================================
set -e

KEYS_FILE="${KEYS_FILE:-/app/data/runtime_keys.env}"
mkdir -p "$(dirname "$KEYS_FILE")"

_read_key() {
    [ -f "$KEYS_FILE" ] || return 0
    sed -n "s/^$1=//p" "$KEYS_FILE" | head -n 1
}

_gen_key() {
    python -c 'import secrets; print(secrets.token_hex(32))'
}

ARCHIVE_KEY="${ARCHIVE_MASTER_KEY:-}"
STORAGE_KEY="${STORAGE_MASTER_KEY:-}"

[ -n "$ARCHIVE_KEY" ] || ARCHIVE_KEY=$(_read_key ARCHIVE_MASTER_KEY)
[ -n "$STORAGE_KEY" ] || STORAGE_KEY=$(_read_key STORAGE_MASTER_KEY)

[ -n "$ARCHIVE_KEY" ] || ARCHIVE_KEY=$(_gen_key)
[ -n "$STORAGE_KEY" ] || STORAGE_KEY=$(_gen_key)

# 原子写回，权限 600；值只落挂载卷，不进镜像、不进 Git。
printf 'ARCHIVE_MASTER_KEY=%s\nSTORAGE_MASTER_KEY=%s\n' \
    "$ARCHIVE_KEY" "$STORAGE_KEY" > "$KEYS_FILE.tmp"
mv -f "$KEYS_FILE.tmp" "$KEYS_FILE"
chmod 600 "$KEYS_FILE"

export ARCHIVE_MASTER_KEY="$ARCHIVE_KEY"
export STORAGE_MASTER_KEY="$STORAGE_KEY"

exec uvicorn main:app --host 0.0.0.0 --port 8000 \
    --log-config /app/uvicorn-log-config.json
