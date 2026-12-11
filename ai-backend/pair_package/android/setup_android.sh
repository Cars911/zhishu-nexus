#!/data/data/com.termux/files/usr/bin/bash
# ============================================================
#  setup_android.sh - Android Termux 客户端一键设置（ECDH 版）
#  功能：安装依赖 → 配置服务器 → 测试连接
#  使用：在 Termux 中运行  bash setup_android.sh
# ============================================================

set -e

SERVER_URL="${AI_SERVER_URL:-}"
if [ -z "$SERVER_URL" ]; then
    printf "请输入智枢地址（例如 https://your-domain.example）: "
    if [ -t 0 ]; then
        IFS= read -r SERVER_URL
    elif [ -r /dev/tty ]; then
        IFS= read -r SERVER_URL </dev/tty
    fi
fi
SERVER_URL="${SERVER_URL%/}"
case "$SERVER_URL" in
    http://*|https://*) ;;
    *)
        echo "错误：必须提供以 http:// 或 https:// 开头的智枢地址。"
        exit 1
        ;;
esac
export AI_SERVER_URL="$SERVER_URL"

echo "============================================"
echo "  智枢 Android 客户端设置（ECDH 加密）"
echo "  服务器: $SERVER_URL"
echo "============================================"

# 1. 更新包管理器
echo ""
echo "[1/4] 更新软件包..."
pkg update -y && pkg upgrade -y

# 2. 安装 Python
echo ""
echo "[2/4] 安装 Python..."
pkg install python -y

# 3. 安装 Python 依赖（cryptography 含 ECDH + AES-GCM）
echo ""
echo "[3/4] 安装加密和网络库..."
pip install cryptography requests --upgrade

# 4. 下载客户端脚本
echo ""
echo "[4/4] 下载客户端脚本..."
CLIENT_DIR="$HOME/ai-gateway"
mkdir -p "$CLIENT_DIR"
cd "$CLIENT_DIR"
printf '%s\n' "$SERVER_URL" > server_url.txt

UA="Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36"
if curl -s -A "$UA" -o crypto.py "${SERVER_URL}/pair/android/crypto.py" 2>/dev/null && [ -s crypto.py ]; then
    echo "  ✓ crypto.py 下载成功"
else
    echo "  ✗ 自动下载失败，请手动将 crypto.py 复制到 $CLIENT_DIR/"
fi

# 测试连接
echo ""
echo "============================================"
echo "  测试服务器连接..."
echo "============================================"
if curl -s "${SERVER_URL}/health" | grep -q "ok"; then
    echo "  ✓ 服务器连接成功！"
else
    echo "  ✗ 服务器连接失败，请检查网络"
fi

echo ""
echo "============================================"
echo "  设置完成！"
echo "============================================"
echo ""
echo "使用方法（ECDH 密钥自动协商，无需手动设置密钥）："
echo ""
echo "  1. 登录获取 token："
echo "     cd $CLIENT_DIR"
echo "     python crypto.py login"
echo ""
echo "  2. 添加本地对话（可选）："
echo "     python crypto.py add user '你好'"
echo ""
echo "  3. 加密同步到服务器："
echo "     python crypto.py sync <token>"
echo ""
echo "  4. 下载并解密存档："
echo "     python crypto.py load <token>"
echo ""
echo "  5. 查看待同步数量："
echo "     python crypto.py status"
echo ""
