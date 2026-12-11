// ============================================================
//  client.js - iOS Scriptable 客户端（ECDH 密钥交换版）
//  使用 WebView 加载 Web Crypto API 实现 ECDH + AES-GCM
//  功能：登录 → 收集本地数据 → ECDH 协商 → 加密上传 / 下载解密
//  使用：在 Scriptable 中运行此脚本
// ============================================================

const KEYCHAIN_SERVER_URL = "ai_gateway_server_url";
const SERVER_URL = (Keychain.contains(KEYCHAIN_SERVER_URL)
  ? Keychain.get(KEYCHAIN_SERVER_URL).trim()
  : "").replace(/\/+$/, "");
const KEYCHAIN_TOKEN = "ai_gateway_token";
const KEYCHAIN_DEVICE = "ai_gateway_device_id";
const LOCAL_DATA_KEY = "ai_gateway_local_data";

// ---------- 加载 crypto_web.js 到 WebView ----------
let webView = null;

async function initWebView() {
  if (webView) return webView;
  const fm = FileManager.iCloud();
  const dir = fm.documentsDirectory();
  const cryptoPath = fm.joinPath(dir, "crypto_web.js");

  let cryptoCode = "";
  if (fm.fileExists(cryptoPath)) {
    cryptoCode = fm.readString(cryptoPath);
  } else {
    // 回退：从服务器下载
    try {
      const resp = await new Request(SERVER_URL + "/pair/ios/crypto_web.js").loadString();
      cryptoCode = resp;
      fm.writeString(cryptoPath, cryptoCode);
    } catch (e) {
      throw new Error("无法加载 crypto_web.js，请先从 /pair/ios/setup 下载");
    }
  }

  const html = `<!DOCTYPE html><html><head><meta charset="utf-8"><script>${cryptoCode}</script></head><body></body></html>`;
  webView = new WebView();
  await webView.loadHTML(html);

  // 等待 crypto 就绪
  for (let i = 0; i < 20; i++) {
    const ready = await webView.evaluateJavaScript("window.__cryptoReady");
    if (ready) break;
    await new Promise(r => setTimeout(r, 100));
  }
  return webView;
}

// ---------- 调用 WebView 中的加密函数 ----------
async function cryptoCall(fn, ...args) {
  await initWebView();
  const argsJson = JSON.stringify(args).replace(/</g, "\\u003c");
  const code = `(async()=>{
    try {
      const r = await window.__crypto.${fn}(...${argsJson});
      return JSON.stringify({ok:true, result:r});
    } catch(e) {
      return JSON.stringify({ok:false, error:e.message});
    }
  })()`;
  const raw = await webView.evaluateJavaScript(code);
  const parsed = JSON.parse(raw);
  if (!parsed.ok) throw new Error(parsed.error);
  return parsed.result;
}

// ---------- 本地数据管理 ----------
function loadLocalData() {
  try {
    const raw = Keychain.get(LOCAL_DATA_KEY);
    return raw ? JSON.parse(raw) : { conversations: [], memories: [], user_state: {} };
  } catch (e) {
    return { conversations: [], memories: [], user_state: {} };
  }
}
function saveLocalData(data) {
  Keychain.set(LOCAL_DATA_KEY, JSON.stringify(data));
}
function addConversation(role, content) {
  const d = loadLocalData();
  d.conversations.push({ role, content, synced: false, timestamp: Math.floor(Date.now() / 1000) });
  saveLocalData(d);
}
function getPending() {
  const d = loadLocalData();
  return {
    conversations: d.conversations.filter(c => !c.synced),
    memories: d.memories || [],
    user_state: d.user_state || {},
  };
}
function markAllSynced() {
  const d = loadLocalData();
  d.conversations.forEach(c => c.synced = true);
  saveLocalData(d);
}
function getDeviceId() {
  if (!Keychain.contains(KEYCHAIN_DEVICE)) {
    Keychain.set(KEYCHAIN_DEVICE, UUID.string());
  }
  return Keychain.get(KEYCHAIN_DEVICE);
}

// ---------- ECDH 密钥交换（WebView 内保存 keyPair + 派生密钥）----------
async function ecdhHandshake(token) {
  await initWebView();
  // WebView 中生成并保存 keyPair
  const genCode = `(async()=>{
    window.__kp = await window.__crypto.ecdhGenerateKeyPair();
    return JSON.stringify({ pubkeyB64: window.__kp.pubkeyB64 });
  })()`;
  const genRaw = await webView.evaluateJavaScript(genCode);
  const { pubkeyB64 } = JSON.parse(genRaw);

  // 发送到服务端
  const resp = await new Request(SERVER_URL + "/v1/context/key-exchange").loadJSON({
    method: "POST",
    headers: { "Authorization": "Bearer " + token, "Content-Type": "application/json" },
    body: JSON.stringify({ client_pubkey: pubkeyB64 }),
  });
  if (!resp.ok) throw new Error(resp.message || "密钥交换失败");

  // WebView 中计算共享密钥并派生 encKey/macKey，存入 window
  const sharedCode = `(async()=>{
    const shared = await window.__crypto.ecdhComputeShared(window.__kp.keyPair, ${JSON.stringify(resp.server_pubkey)});
    const keys = await window.__crypto.deriveKeys(shared);
    window.__encKey = keys.encKey;
    window.__macKey = keys.macKey;
    return "ok";
  })()`;
  await webView.evaluateJavaScript(sharedCode);

  return { sessionId: resp.session_id };
}

// ---------- 登录 ----------
async function login() {
  const started = await new Request(SERVER_URL + "/v1/sso/device/start").loadJSON({
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ client_id: "ios" }),
  });
  if (!started.ok) throw new Error(started.detail || "无法启动统一登录");

  const verificationUrl = `${started.verification_uri}?${new URLSearchParams({
    client_id: "ios",
    user_code: started.user_code,
  })}`;
  const instructions = new Alert();
  instructions.title = "统一登录";
  instructions.message = `设备代码：${started.user_code}\n10 分钟内有效。即将打开浏览器完成登录。`;
  instructions.addAction("打开登录页面");
  instructions.addCancelAction("取消");
  if (await instructions.present() === -1) return null;
  Safari.open(verificationUrl);

  const expiresAt = Date.now() + Number(started.expires_in || 600) * 1000;
  let interval = Number(started.interval || 5);
  while (Date.now() < expiresAt) {
    await new Promise(resolve => setTimeout(resolve, interval * 1000));
    const result = await new Request(SERVER_URL + "/v1/sso/device/token").loadJSON({
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ client_id: "ios", device_code: started.device_code }),
    });
    if (result.status === "approved" && result.token) {
      Keychain.set(KEYCHAIN_TOKEN, result.token);
      await alert("登录成功", `欢迎 ${result.username || "用户"}`);
      return result.token;
    }
    if (result.status === "expired_token") break;
    if (result.status === "slow_down") interval = Math.max(interval, Number(result.interval || 5));
  }
  await alert("登录未完成", "设备登录已过期，请重新尝试。");
  return null;
}

// ---------- 上传同步 ----------
async function sync() {
  let token = Keychain.get(KEYCHAIN_TOKEN);
  if (!token) {
    token = await login();
    if (!token) return;
  }

  const pending = getPending();
  if (pending.conversations.length === 0 && pending.memories.length === 0) {
    await alert("没有待同步数据", "本地数据均已同步");
    return;
  }

  try {
    const { sessionId } = await ecdhHandshake(token);
    const plaintext = JSON.stringify(pending);
    const packed = await cryptoCall("packContextWithStoredKeys", plaintext);

    const archiveId = "arch_" + Date.now() + "_" + Math.random().toString(36).slice(2, 10);
    const headers = { "Authorization": "Bearer " + token, "Content-Type": "application/json" };

    // init
    const init = await new Request(SERVER_URL + "/v1/context/save/init").loadJSON({
      method: "POST", headers,
      body: JSON.stringify({
        session_id: sessionId, archive_id: archiveId,
        total_chunks: packed.total_chunks,
        chunk_hmacs: packed.chunk_hmacs_hex,
        file_hash: packed.file_hash,
        header: packed.header_b64, tail: packed.tail_b64,
      }),
    });
    if (!init.ok) throw new Error(init.message || "init 失败");

    // 上传分片
    for (const chunk of packed.chunks) {
      await new Request(SERVER_URL + "/v1/context/save/chunk").loadJSON({
        method: "POST", headers,
        body: JSON.stringify({
          session_id: sessionId, archive_id: archiveId,
          chunk_index: chunk.index, data: chunk.dataB64,
        }),
      });
    }

    // complete
    for (let attempt = 0; attempt < 6; attempt++) {
      const r = await new Request(SERVER_URL + "/v1/context/save/complete").loadJSON({
        method: "POST", headers,
        body: JSON.stringify({ session_id: sessionId, archive_id: archiveId, context_name: "default" }),
      });
      if (r.ok) {
        markAllSynced();
        await alert("同步成功", "数据已加密上传到服务器");
        return;
      }
      if (r.retry) {
        for (const idx of (r.missing_chunks || [])) {
          await new Request(SERVER_URL + "/v1/context/save/chunk").loadJSON({
            method: "POST", headers,
            body: JSON.stringify({
              session_id: sessionId, archive_id: archiveId,
              chunk_index: idx, data: packed.chunks[idx].dataB64,
            }),
          });
        }
        continue;
      }
      throw new Error(r.message || "上传失败");
    }
    throw new Error("超过最大重试次数");
  } catch (e) {
    await alert("同步失败", e.message);
  }
}

// ---------- 下载解密 ----------
async function load() {
  let token = Keychain.get(KEYCHAIN_TOKEN);
  if (!token) {
    token = await login();
    if (!token) return;
  }

  try {
    const { sessionId } = await ecdhHandshake(token);
    const headers = { "Authorization": "Bearer " + token, "Content-Type": "application/json" };

    const resp = await new Request(SERVER_URL + "/v1/context/load").loadJSON({
      method: "POST", headers,
      body: JSON.stringify({ session_id: sessionId, context_name: "default" }),
    });
    if (!resp.ok) throw new Error(resp.message || "加载失败");

    const plaintext = await cryptoCall(
      "unpackContextWithStoredKeys", resp.header, resp.chunks, resp.tail
    );
    const data = JSON.parse(plaintext);
    const text = JSON.stringify(data, null, 2);
    await alert("解密成功", `对话数: ${data.conversations?.length || 0}\n\n${text.slice(0, 500)}${text.length > 500 ? "..." : ""}`);
  } catch (e) {
    await alert("加载失败", e.message);
  }
}

// ---------- UI 辅助 ----------
async function prompt(title, placeholder) {
  const a = new Alert();
  a.title = title;
  a.addTextField(placeholder || "");
  a.addAction("确定");
  a.addCancelAction("取消");
  const idx = await a.present();
  if (idx === -1) return null;
  return a.textFieldValue(0);
}

async function alert(title, message) {
  const a = new Alert();
  a.title = title;
  a.message = message || "";
  a.addAction("确定");
  await a.present();
}

// ---------- 主菜单 ----------
async function main() {
  if (!SERVER_URL) {
    await alert("服务器未配置", "请先运行 iOS 设置脚本并填写智枢地址。");
    return;
  }
  getDeviceId(); // 确保设备 ID 存在

  const a = new Alert();
  a.title = "智枢 · iOS 客户端";
  a.message = "ECDH 端到端加密";
  a.addAction("登录");
  a.addAction("↑ 同步上传");
  a.addAction("↓ 下载解密");
  a.addAction("+ 添加对话");
  a.addAction("状态");
  a.addCancelAction("退出");

  const idx = await a.present();
  if (idx === -1) return;

  if (idx === 0) await login();
  else if (idx === 1) await sync();
  else if (idx === 2) await load();
  else if (idx === 3) {
    const text = await prompt("输入对话内容", "");
    if (text) {
      addConversation("user", text);
      await alert("已添加", "对话已保存到本地待同步队列");
    }
  } else if (idx === 4) {
    const p = getPending();
    await alert("状态", `待同步对话: ${p.conversations.length}\n待同步记忆: ${p.memories.length}`);
  }

  if (idx !== -1) await main(); // 循环菜单
}

main();
