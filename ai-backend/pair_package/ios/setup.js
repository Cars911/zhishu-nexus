// ============================================================
//  setup.js - iOS Scriptable 首次设置脚本（ECDH 版）
//  功能：下载加密核心 → 生成设备 ID → 测试服务器连接
//  使用：首次运行 client.js 前执行一次
// ============================================================

const KEYCHAIN_SERVER_URL = "ai_gateway_server_url";
const KEYCHAIN_DEVICE = "ai_gateway_device_id";

async function main() {
  const serverAlert = new Alert();
  serverAlert.title = "配置服务器";
  serverAlert.message = "请输入智枢的公网地址";
  serverAlert.addTextField("https://your-domain.example");
  serverAlert.addAction("继续");
  serverAlert.addCancelAction("取消");
  if (await serverAlert.present() === -1) return;
  const serverUrl = serverAlert.textFieldValue(0).trim().replace(/\/+$/, "");
  if (!/^https?:\/\/[^/]+$/i.test(serverUrl)) {
    await alert("地址无效", "请输入完整的 http:// 或 https:// 网关地址。");
    return;
  }
  Keychain.set(KEYCHAIN_SERVER_URL, serverUrl);

  const a = new Alert();
  a.title = "智枢 · iOS 设置";
  a.message = "即将下载加密核心并配置设备";
  a.addAction("开始");
  a.addCancelAction("取消");
  const idx = await a.present();
  if (idx === -1) return;

  // 1. 下载 crypto_web.js
  const downloadAlert = new Alert();
  downloadAlert.title = "步骤 1/2";
  downloadAlert.message = "正在下载加密核心 (crypto_web.js)...";
  downloadAlert.present();

  let cryptoCode;
  try {
    cryptoCode = await new Request(serverUrl + "/pair/ios/crypto_web.js").loadString();
  } catch (e) {
    await alert("下载失败", `无法连接服务器: ${e.message}`);
    return;
  }

  const fm = FileManager.iCloud();
  const dir = fm.documentsDirectory();
  fm.writeString(fm.joinPath(dir, "crypto_web.js"), cryptoCode);

  // 2. 生成设备 ID
  if (!Keychain.contains(KEYCHAIN_DEVICE)) {
    Keychain.set(KEYCHAIN_DEVICE, UUID.string());
  }
  const devId = Keychain.get(KEYCHAIN_DEVICE);

  // 3. 测试连接
  let connOk = false;
  try {
    const health = await new Request(serverUrl + "/health").loadString();
    connOk = health.includes("ok");
  } catch (e) {}

  const done = new Alert();
  done.title = "设置完成";
  done.message = `设备 ID: ${devId.slice(0, 8)}...\n服务器连接: ${connOk ? "✓ 成功" : "✗ 失败"}\n\n请运行 client.js 开始使用`;
  done.addAction("好的");
  await done.present();
}

async function alert(title, msg) {
  const a = new Alert();
  a.title = title;
  a.message = msg;
  a.addAction("确定");
  await a.present();
}

main();
