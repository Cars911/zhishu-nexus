(() => {
  const TOKEN_ENDPOINT = '/v1/sso/token';
  const DEVICE_START_ENDPOINT = '/v1/sso/device/start';
  const DEVICE_TOKEN_ENDPOINT = '/v1/sso/device/token';
  const TOKEN_KEY = 'ai_gateway_token';
  const USER_KEY = 'ai_gateway_user';
  const HANDOFF_PREFIX = 'ai_sso_handoff:';
  const HANDOFF_TTL = 5 * 60 * 1000;

  // 微信内置浏览器 / 移动端的 UA 特征；iPadOS 13+ 会伪装成 macOS，用触点数量兜底。
  const MOBILE_UA_RE = /(Android|iPhone|iPod|iPad|Windows Phone|HarmonyOS|MicroMessenger|Mobile)/i;

  function isMobileClient() {
    const ua = navigator.userAgent || '';
    if (MOBILE_UA_RE.test(ua)) return true;
    return navigator.maxTouchPoints > 1 && /Macintosh/i.test(ua);
  }

  // 移动端没有可用的 opener，拿不到 postMessage 回传的 code；
  // 把 PKCE verifier 暂存到同源 localStorage，由网关页自行换票后回跳主站。
  function writeHandoff(state, payload) {
    try {
      localStorage.setItem(
        HANDOFF_PREFIX + state,
        JSON.stringify({ ...payload, expiresAt: Date.now() + HANDOFF_TTL })
      );
      // 顺手清理过期的交接记录，避免长期堆积
      for (let i = localStorage.length - 1; i >= 0; i -= 1) {
        const key = localStorage.key(i);
        if (!key || !key.startsWith(HANDOFF_PREFIX)) continue;
        try {
          const record = JSON.parse(localStorage.getItem(key));
          if (!record || !record.expiresAt || record.expiresAt < Date.now()) {
            localStorage.removeItem(key);
          }
        } catch {
          localStorage.removeItem(key);
        }
      }
    } catch {
      // 隐私模式 / 存储被禁用：退回纯 opener 流程，不阻断登录
    }
  }

  function base64Url(bytes) {
    let binary = '';
    for (const byte of bytes) binary += String.fromCharCode(byte);
    return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '');
  }

  function randomValue(byteCount = 32) {
    const bytes = new Uint8Array(byteCount);
    window.crypto.getRandomValues(bytes);
    return base64Url(bytes);
  }

  async function makeChallenge(verifier) {
    const digest = await window.crypto.subtle.digest(
      'SHA-256',
      new TextEncoder().encode(verifier)
    );
    return base64Url(new Uint8Array(digest));
  }

  async function readJson(response) {
    let payload;
    try {
      payload = await response.json();
    } catch {
      throw new Error(`登录网关返回无效响应（HTTP ${response.status}）。`);
    }
    if (!response.ok) {
      throw new Error(payload.detail || payload.message || `登录失败（HTTP ${response.status}）。`);
    }
    return payload;
  }

  async function loginWithGateway(clientId, gatewayBaseUrl, timeoutMs = 300_000, mode = 'login') {
    const gateway = new URL(gatewayBaseUrl);
    const verifier = randomValue(32);
    const state = randomValue(24);
    const clientOrigin = window.location.origin;
    const mobile = isMobileClient();
    const popup = window.open(
      'about:blank',
      `ai-login-${state.slice(0, 8)}`,
      'popup,width=480,height=720,resizable=yes,scrollbars=yes'
    );
    try {
      const challenge = await makeChallenge(verifier);
      const url = new URL('/login-gateway/', gateway.origin);
      url.searchParams.set('client_id', clientId);
      url.searchParams.set('client_origin', clientOrigin);
      url.searchParams.set('state', state);
      url.searchParams.set('code_challenge', challenge);
      if (mode === 'register') url.searchParams.set('mode', 'register');
      // 移动端标记：网关页据此渲染「3 秒倒计时 + 降级回跳」
      if (mobile) {
        url.searchParams.set('platform', 'mobile');
        writeHandoff(state, { verifier, clientId, clientOrigin });
      }
      if (!popup) {
        if (!mobile) throw new Error('浏览器拦截了登录窗口，请允许弹出窗口后重试。');
        // 微信常直接拦截 window.open：同标签页跳转，登录后由网关页自行回跳
        window.location.assign(url.href);
        return new Promise(() => {});
      }
      popup.location.replace(url.href);
    } catch (error) {
      if (popup && !popup.closed) popup.close();
      throw error instanceof Error ? error : new Error('无法启动统一登录。');
    }

    return new Promise((resolve, reject) => {
      let settled = false;
      let exchanging = false;
      let closeCheck;
      let timeout;
      let onStorage = null;
      const finish = (error, value, options = {}) => {
        if (settled) return;
        settled = true;
        window.removeEventListener('message', onMessage);
        if (onStorage) window.removeEventListener('storage', onStorage);
        if (closeCheck) window.clearInterval(closeCheck);
        if (timeout) window.clearTimeout(timeout);
        // 移动端保留弹窗：由网关页自己走「倒计时 → 回跳/关闭」，避免 UI 一闪而过
        if (!options.keepPopup && !popup.closed) popup.close();
        if (error) reject(error);
        else resolve(value);
      };
      const onMessage = async (event) => {
        if (event.source !== popup || event.origin !== gateway.origin) return;
        const message = event.data;
        if (!message || message.type !== 'login-gateway:authorized') return;
        if (exchanging) return;
        if (message.state !== state || typeof message.code !== 'string') {
          finish(new Error('登录验证状态不匹配，请重新登录。'));
          return;
        }
        exchanging = true;
        window.clearInterval(closeCheck);
        try {
          const response = await fetch(new URL(TOKEN_ENDPOINT, gateway.origin), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              code: message.code,
              client_id: clientId,
              client_origin: clientOrigin,
              code_verifier: verifier
            })
          });
          finish(null, await readJson(response));
        } catch (error) {
          finish(error instanceof Error ? error : new Error('无法完成登录。'));
        }
      };
      window.addEventListener('message', onMessage);
      // 移动端兜底信号：网关页换票后写入 TOKEN_KEY，同源的其他标签页会收到 storage 事件
      if (mobile) {
        onStorage = (event) => {
          if (event.key !== TOKEN_KEY || !event.newValue || exchanging) return;
          exchanging = true;
          finish(null, {
            ok: true,
            token: event.newValue,
            username: localStorage.getItem(USER_KEY) || '用户',
            via: 'mobile-storage'
          }, { keepPopup: true });
        };
        window.addEventListener('storage', onStorage);
      }
      closeCheck = window.setInterval(() => {
        if (popup.closed && !exchanging) finish(new Error('登录窗口已关闭。'));
      }, 500);
      timeout = window.setTimeout(
        () => finish(new Error('登录已超时，请重试。')),
        timeoutMs
      );
    });
  }

  async function startDeviceLogin(clientId, gatewayBaseUrl) {
    const gateway = new URL(gatewayBaseUrl);
    const response = await fetch(new URL(DEVICE_START_ENDPOINT, gateway.origin), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ client_id: clientId })
    });
    const result = await readJson(response);
    return {
      ...result,
      verification_uri: `${result.verification_uri}?${new URLSearchParams({
        client_id: clientId,
        user_code: result.user_code
      })}`
    };
  }

  async function waitForDeviceLogin(
    clientId,
    deviceCode,
    gatewayBaseUrl,
    onPending,
    signal
  ) {
    const gateway = new URL(gatewayBaseUrl);
    let intervalMs = 5000;
    while (!signal?.aborted) {
      await new Promise((resolve, reject) => {
        const onAbort = () => {
          window.clearTimeout(timer);
          reject(new DOMException('Aborted', 'AbortError'));
        };
        const timer = window.setTimeout(() => {
          signal?.removeEventListener('abort', onAbort);
          resolve();
        }, intervalMs);
        signal?.addEventListener('abort', onAbort, { once: true });
      });
      if (signal?.aborted) break;
      const response = await fetch(new URL(DEVICE_TOKEN_ENDPOINT, gateway.origin), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ client_id: clientId, device_code: deviceCode }),
        signal
      });
      const result = await readJson(response);
      if (result.ok && result.status === 'approved') return result;
      if (result.status === 'expired_token') throw new Error('设备登录已过期，请重新开始。');
      if (result.status === 'slow_down') intervalMs = Math.max(intervalMs, (result.interval || 5) * 1000);
      onPending?.(result.status);
    }
    throw new DOMException('Aborted', 'AbortError');
  }

  // 注册复用同一套 PKCE 弹窗流程，仅让网关以注册模式打开（网关已有完整滑动拼图）
  async function registerWithGateway(clientId, gatewayBaseUrl) {
    return loginWithGateway(clientId, gatewayBaseUrl, 300_000, 'register');
  }

  window.LoginGateway = { loginWithGateway, registerWithGateway, startDeviceLogin, waitForDeviceLogin };
})();
