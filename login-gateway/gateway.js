(() => {
  const params = new URLSearchParams(window.location.search);
  const clientId = params.get('client_id') || '';
  const clientOrigin = params.get('client_origin') || '';
  const state = params.get('state') || '';
  const codeChallenge = params.get('code_challenge') || '';
  const requestedMode = params.get('mode') || 'login';
  // 移动端（微信内置浏览器）特供流程：登录成功后不依赖 opener，改用倒计时 + 降级回跳。
  // platform=mobile 是主信号；若该参数在跳转中被剥掉，用 UA 兜底识别，
  // 避免移动端落到「未检测到发起登录的应用窗口」的死路。
  const MOBILE_UA_RE = /(Android|iPhone|iPod|iPad|Windows Phone|HarmonyOS|MicroMessenger|Mobile)/i;
  const isMobileFlow =
    params.get('platform') === 'mobile' ||
    MOBILE_UA_RE.test(navigator.userAgent || '') ||
    (navigator.maxTouchPoints > 1 && /Macintosh/i.test(navigator.userAgent || ''));
  const isDeviceClient = ['electron', 'android', 'ios'].includes(clientId);

  // 纯内联 SVG（Lucide 轮廓）：不依赖图标字体，颜色跟随按钮/主题。
  const ICON_PATHS = {
    refresh: '<path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M3 12a9 9 0 1 1 9 9c-2.52 0-4.93-1-6.74-2.74L3 16"/><path d="M3 21v-5h5"/>',
    right: '<path d="m9 18 6-6-6-6"/>',
    check: '<path d="M20 6 9 17l-5-5"/>',
  };
  function icon(name) {
    return '<svg class="sc-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor"'
      + ' stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
      + (ICON_PATHS[name] || '') + '</svg>';
  }

  const form = document.getElementById('auth-form');
  const notice = document.getElementById('notice');
  const submit = document.getElementById('submit');
  const consent = document.getElementById('privacy-consent');
  const password = document.getElementById('password');
  const slideHost = document.getElementById('slide-captcha');
  let slideToken = '';
  let slideBusy = false;
  let submitBusy = false;
  let slideResizeCleanup = null;
  let currentSession = null;
  let registering = requestedMode === 'register';
  document.getElementById('user-code').value = params.get('user_code') || '';

  // ---- 指纹 / 面容登录（无用户名可发现凭据 + PIN/密码二次验证）----
  const WEB_CLIENT_IDS = ['main-web', 'admin-console', 'campus-forum'];
  const bioBox = document.getElementById('biometric-login');
  const bioIdentify = document.getElementById('bio-identify');
  const bioFactorBox = document.getElementById('bio-factor');
  const bioLoginBtn = document.getElementById('bio-login-btn');
  const bioLoginError = document.getElementById('bio-login-error');
  const bioError = document.getElementById('bio-error');
  const bioAccountName = document.getElementById('bio-account-name');
  const bioPin = document.getElementById('bio-pin');
  const bioPassword = document.getElementById('bio-password');
  const bioAdminCode = document.getElementById('bio-admin-code');
  const bioPinField = document.getElementById('bio-pin-field');
  const bioPasswordField = document.getElementById('bio-password-field');
  const bioAdminField = document.getElementById('bio-admin-field');
  const bioSubmit = document.getElementById('bio-submit');
  const bioSwitch = document.getElementById('bio-switch');
  const bioCancel = document.getElementById('bio-cancel');
  let bioSupported = false;
  let bioIdentity = null;
  let bioFactorMode = 'pin';
  let bioBusy = false;

  function consentAccepted() {
    return !consent || consent.checked;
  }

  function b64urlToBytes(value) {
    const raw = atob(String(value || '').replace(/-/g, '+').replace(/_/g, '/'));
    const out = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i += 1) out[i] = raw.charCodeAt(i);
    return out;
  }

  function bytesToB64url(buffer) {
    const bytes = new Uint8Array(buffer);
    let text = '';
    for (let i = 0; i < bytes.length; i += 1) text += String.fromCharCode(bytes[i]);
    return btoa(text).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }

  function gatewayDeviceId() {
    const key = 'nexus.device_id';
    let id = '';
    try { id = localStorage.getItem(key) || ''; } catch { /* 存储禁用时退回临时 id */ }
    if (!id) {
      id = (crypto && typeof crypto.randomUUID === 'function')
        ? crypto.randomUUID()
        : 'dev-' + Math.random().toString(36).slice(2) + Date.now().toString(36);
      try { localStorage.setItem(key, id); } catch { /* 忽略 */ }
    }
    return id;
  }

  function bioSay(node, message) {
    if (node) node.textContent = message || '';
  }

  function bioSessionActive() {
    return !registering && currentSession && hasAuthorizedSession();
  }

  function updateBiometricVisibility() {
    if (!bioBox) return;
    const visible = bioSupported
      && !isDeviceClient
      && WEB_CLIENT_IDS.includes(clientId)
      && !bioSessionActive()
      && consentAccepted();
    bioBox.hidden = !visible;
  }

  function syncBioFactor() {
    if (!bioIdentity) return;
    const usePin = bioFactorMode === 'pin';
    bioPinField.hidden = !usePin;
    bioPasswordField.hidden = usePin;
    const adminPassword = !usePin && bioIdentity.role === 'admin';
    bioAdminField.hidden = !adminPassword;
    bioSwitch.hidden = !bioIdentity.has_pin;
    bioSwitch.textContent = usePin ? '改用账号密码' : '改用 PIN';
    bioSubmit.textContent = usePin ? '用 PIN 进入智枢' : '用账号密码进入智枢';
    if (!usePin && bioIdentity.role === 'admin') {
      bioAdminCode.setAttribute('required', 'required');
    } else {
      bioAdminCode.removeAttribute('required');
      bioAdminCode.value = '';
    }
    bioSay(bioError, '');
    if (usePin) bioPin.focus();
    else bioPassword.focus();
  }

  function resetBiometricFactor() {
    bioIdentity = null;
    bioFactorMode = 'pin';
    bioIdentify.hidden = false;
    bioFactorBox.hidden = true;
    bioAccountName.textContent = '';
    bioPin.value = '';
    bioPassword.value = '';
    bioAdminCode.value = '';
    bioSay(bioLoginError, '');
    bioSay(bioError, '');
    updateBiometricVisibility();
    bioLoginBtn.focus();
  }

  function showBiometricAccount(data) {
    bioIdentity = data;
    bioAccountName.textContent = data.display_name || data.username || '已绑定账号';
    bioFactorMode = data.has_pin ? 'pin' : 'password';
    bioIdentify.hidden = true;
    bioFactorBox.hidden = false;
    syncBioFactor();
  }

  async function startBiometricLogin() {
    if (bioBusy) return;
    bioSay(bioLoginError, '');
    if (!consentAccepted()) {
      bioSay(bioLoginError, '请先勾选《用户隐私协议》与《儿童个人信息保护规则》。');
      return;
    }
    if (!WEB_CLIENT_IDS.includes(clientId) || !clientOrigin || !state || !codeChallenge) {
      bioSay(bioLoginError, '登录请求缺少安全参数，请返回应用重新点击登录。');
      return;
    }
    bioBusy = true;
    bioLoginBtn.disabled = true;
    try {
      const optionsResponse = await fetch('/v1/auth/webauthn/discover/options', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
        cache: 'no-store'
      });
      const optionsData = await optionsResponse.json().catch(() => ({}));
      if (!optionsResponse.ok || !optionsData.options) {
        throw new Error(optionsData.detail || '暂时无法读取指纹/面容登录配置。');
      }
      const options = optionsData.options;
      const publicKey = {
        challenge: b64urlToBytes(options.challenge),
        rpId: options.rpId,
        timeout: options.timeout || 60000,
        userVerification: options.userVerification || 'required',
        allowCredentials: (options.allowCredentials || []).map((item) => ({
          type: 'public-key',
          id: b64urlToBytes(item.id)
        }))
      };
      let credential;
      try {
        credential = await navigator.credentials.get({ publicKey });
      } catch (error) {
        if (error && error.name === 'NotAllowedError') {
          throw new Error('没有找到这台设备的指纹/面容凭据。请先用账号密码登录，再到设置中心绑定。');
        }
        if (error && error.name === 'SecurityError') {
          throw new Error('当前域名不允许使用指纹/面容登录，请通过 HTTPS 访问。');
        }
        throw new Error('指纹/面容验证未完成：' + ((error && error.name) || '未知错误'));
      }
      if (!credential || !credential.rawId) throw new Error('系统没有返回指纹/面容凭据。');

      const verifyResponse = await fetch('/v1/auth/webauthn/discover/verify', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          challenge: options.challenge,
          credential_id: bytesToB64url(credential.rawId),
          client_data_json: bytesToB64url(credential.response.clientDataJSON),
          authenticator_data: bytesToB64url(credential.response.authenticatorData),
          signature: bytesToB64url(credential.response.signature)
        })
      });
      const identity = await verifyResponse.json().catch(() => ({}));
      if (!verifyResponse.ok || !identity.ok || !identity.ticket) {
        throw new Error(identity.detail || identity.message || '指纹/面容校验失败。');
      }
      showBiometricAccount(identity);
    } catch (error) {
      bioSay(bioLoginError, error instanceof Error ? error.message : '指纹/面容登录失败。');
    } finally {
      bioBusy = false;
      bioLoginBtn.disabled = false;
    }
  }

  async function submitBiometricFactor() {
    if (bioBusy || !bioIdentity || !bioIdentity.ticket) return;
    bioSay(bioError, '');
    const usePin = bioFactorMode === 'pin';
    if (usePin && !/^\d{6}$/.test(bioPin.value.trim())) {
      bioSay(bioError, '请输入 6 位数字 PIN。');
      bioPin.focus();
      return;
    }
    if (!usePin && !bioPassword.value) {
      bioSay(bioError, '请输入账号密码。');
      bioPassword.focus();
      return;
    }
    if (!usePin && bioIdentity.role === 'admin' && !bioAdminCode.value.trim()) {
      bioSay(bioError, '管理员账号使用密码登录时，需要填写管理员验证码。');
      bioAdminCode.focus();
      return;
    }
    bioBusy = true;
    bioSubmit.disabled = true;
    try {
      const response = await fetch('/v1/sso/biometric/authorize', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ticket: bioIdentity.ticket,
          second_factor: usePin ? 'pin' : 'password',
          pin: usePin ? bioPin.value.trim() : '',
          password: usePin ? '' : bioPassword.value,
          admin_code: usePin ? '' : bioAdminCode.value.trim(),
          device_id: gatewayDeviceId(),
          client_id: clientId,
          client_origin: clientOrigin,
          state,
          code_challenge: codeChallenge
        })
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok || !result.ok) {
        throw new Error(result.detail || result.message || '二次验证失败，请重试。');
      }
      completeAuthorization(result);
    } catch (error) {
      bioSay(bioError, error instanceof Error ? error.message : '二次验证失败，请重试。');
    } finally {
      bioBusy = false;
      bioSubmit.disabled = false;
    }
  }

  bioLoginBtn.addEventListener('click', startBiometricLogin);
  bioSubmit.addEventListener('click', submitBiometricFactor);
  bioSwitch.addEventListener('click', () => {
    if (!bioIdentity || !bioIdentity.has_pin) return;
    bioFactorMode = bioFactorMode === 'pin' ? 'password' : 'pin';
    syncBioFactor();
  });
  bioCancel.addEventListener('click', resetBiometricFactor);
  if (consent) consent.addEventListener('change', updateBiometricVisibility);
  (async () => {
    if (!window.isSecureContext || !window.PublicKeyCredential || !navigator.credentials) return;
    if (typeof window.PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable !== 'function') return;
    try {
      bioSupported = await window.PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable();
    } catch { bioSupported = false; }
    updateBiometricVisibility();
  })();

  function syncSubmitState() {
    submit.disabled = submitBusy || !consentAccepted();
  }

  function showNotice(message, error = false) {
    notice.textContent = message;
    notice.dataset.error = error ? 'true' : 'false';
    notice.hidden = !message;
  }

  // ---- 移动端专用：登录成功后的全屏倒计时与降级回跳 ----
  const HANDOFF_PREFIX = 'ai_sso_handoff:';
  const TOKEN_KEY = 'ai_gateway_token';
  const USER_KEY = 'ai_gateway_user';
  const MOBILE_RETURN_SECONDS = 3;

  // 发起页（同源）在打开弹窗前暂存的 PKCE verifier，用于本页自行换票
  function readHandoff(key) {
    try {
      const record = JSON.parse(localStorage.getItem(HANDOFF_PREFIX + key) || 'null');
      if (!record || !record.verifier || !record.expiresAt || record.expiresAt < Date.now()) {
        return null;
      }
      return record;
    } catch {
      return null;
    }
  }

  function clearHandoff(key) {
    try {
      localStorage.removeItem(HANDOFF_PREFIX + key);
    } catch {
      /* 存储被禁用时忽略 */
    }
  }

  // 用 code + verifier 换 JWT，并写入主站读取的同一个 localStorage key。
  // 失败不阻塞回跳：SSO 会话 Cookie 仍在，用户可在主站重新登录。
  async function exchangeCodeForMobile(code, key) {
    const handoff = readHandoff(key);
    if (!handoff) return false;
    try {
      const response = await fetch('/v1/sso/token', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          code,
          client_id: handoff.clientId,
          client_origin: handoff.clientOrigin,
          code_verifier: handoff.verifier
        })
      });
      const data = await response.json();
      if (!response.ok || !data.ok) {
        throw new Error(data.detail || data.message || `登录票据兑换失败（HTTP ${response.status}）`);
      }
      localStorage.setItem(TOKEN_KEY, data.token);
      localStorage.setItem(USER_KEY, data.username || '用户');
      return true;
    } catch (error) {
      console.warn('[sso] 移动端换票失败，将仅依赖 SSO 会话 Cookie 回跳：', error);
      return false;
    } finally {
      clearHandoff(key);
    }
  }

  function showMobileReturnOverlay() {
    const existing = document.getElementById('sso-mobile-return');
    if (existing) return existing.querySelector('#sso-countdown');

    const style = document.createElement('style');
    style.textContent = `
      #sso-mobile-return {
        position: fixed; inset: 0; z-index: 9999;
        display: flex; flex-direction: column; align-items: center; justify-content: center;
        gap: 16px; padding: 32px; text-align: center;
        background: var(--bg-color, #f8fafc); color: var(--text-primary, #1e293b);
        animation: sso-fade-in .18s ease-out;
      }
      #sso-mobile-return .sso-badge {
        width: 88px; height: 88px; border-radius: 50%;
        display: grid; place-items: center;
        background: var(--brand-gradient, linear-gradient(135deg, #3b82f6, #8b5cf6));
        color: #fff; box-shadow: 0 18px 50px -22px rgba(59, 130, 246, .55);
      }
      #sso-mobile-return .sso-badge svg {
        width: 42px; height: 42px; fill: none; stroke: currentColor;
        stroke-width: 2; stroke-linecap: round; stroke-linejoin: round;
      }
      #sso-mobile-return h2 { margin: 6px 0 0; font-size: 20px; font-weight: 600; }
      #sso-mobile-return .sso-count {
        font-size: 44px; font-weight: 700; line-height: 1.1;
        font-variant-numeric: tabular-nums; color: var(--brand-primary, #3b82f6);
      }
      #sso-mobile-return p {
        margin: 0; font-size: 14px; line-height: 1.8; color: var(--text-secondary, #64748b);
      }
      #sso-mobile-return .sso-bar {
        width: min(220px, 62vw); height: 4px; border-radius: 999px; overflow: hidden;
        background: var(--border-color, rgba(15, 23, 42, .1));
      }
      #sso-mobile-return .sso-bar i {
        display: block; height: 100%; width: 0;
        background: var(--brand-gradient, linear-gradient(135deg, #3b82f6, #8b5cf6));
        transition: width 1s linear;
      }
      #sso-mobile-return button {
        margin-top: 8px; padding: 12px 24px; font-size: 15px; font-weight: 600;
        border-radius: var(--radius-control, 16px);
        border: 1px solid var(--border-color, rgba(15, 23, 42, .12));
        background: var(--card-bg, #fff); color: var(--text-primary, #1e293b);
      }
      @keyframes sso-fade-in { from { opacity: 0 } to { opacity: 1 } }
    `;
    const box = document.createElement('div');
    box.id = 'sso-mobile-return';
    box.setAttribute('role', 'status');
    box.setAttribute('aria-live', 'assertive');
    box.innerHTML = `
      <div class="sso-badge" aria-hidden="true">${icon('check')}</div>
      <h2>登录成功</h2>
      <div class="sso-count"><span id="sso-countdown">${MOBILE_RETURN_SECONDS}</span>s</div>
      <p>登录成功，${MOBILE_RETURN_SECONDS} 秒后自动跳转回主站…<br>若长时间未跳转，请点击下方按钮</p>
      <div class="sso-bar"><i id="sso-progress"></i></div>
      <button type="button" id="sso-return-now">立即返回</button>
    `;
    document.head.append(style);
    document.body.append(box);
    document.documentElement.style.overflow = 'hidden';
    box.querySelector('#sso-return-now').addEventListener('click', () => leaveForMobile());
    return box.querySelector('#sso-countdown');
  }

  // 降级链：a 让父页跳转 → b 关闭自身 → c 自救跳转。
  // 微信会静默拦截跨域 opener 与 window.close()，所以 a/b 必须各自 try-catch，
  // 并用「300ms 后本页仍存活」来判定是否真的关掉了。
  function leaveForMobile() {
    try {
      if (window.opener && !window.opener.closed) {
        window.opener.location.replace('/');
      }
    } catch (error) {
      console.warn('[sso] 无法操作父窗口（跨域或被拦截），继续兜底：', error);
    }

    try {
      window.close();
    } catch (error) {
      console.warn('[sso] 关闭弹窗被拦截，继续兜底：', error);
    }

    window.setTimeout(() => {
      try {
        window.location.replace('/');
      } catch {
        window.location.href = '/';
      }
    }, 300);
  }

  function runMobileReturn(code, key) {
    const countdown = showMobileReturnOverlay();
    const progress = document.getElementById('sso-progress');
    if (progress) window.requestAnimationFrame(() => { progress.style.width = '100%'; });

    // 倒计时期间并行换票：成功后主站标签页会收到 storage 事件，直接进入已登录态
    void exchangeCodeForMobile(code, key);

    let remaining = MOBILE_RETURN_SECONDS;
    const timer = window.setInterval(() => {
      remaining -= 1;
      if (countdown) countdown.textContent = String(Math.max(0, remaining));
      if (remaining <= 0) {
        window.clearInterval(timer);
        leaveForMobile();
      }
    }, 1000);
  }

  // ---- 滑动拼图人机验证（替代 Cloudflare Turnstile）----
  function roundRect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  function loadSlideCaptcha() {
    if (slideBusy) return;
    slideBusy = true;
    slideToken = '';
    if (slideResizeCleanup) { slideResizeCleanup(); slideResizeCleanup = null; }
    slideHost.innerHTML = '';
    slideHost.hidden = false;

    const stage = document.createElement('div');
    stage.className = 'sc-stage';
    const bg = document.createElement('canvas');
    bg.className = 'sc-bg';
    const piece = document.createElement('canvas');
    piece.className = 'sc-piece';
    const tip = document.createElement('div');
    tip.className = 'sc-tip';
    tip.textContent = '向右拖动滑块，把拼图放回原位';
    const refresh = document.createElement('button');
    refresh.type = 'button';
    refresh.className = 'sc-refresh';
    refresh.title = '刷新验证';
    refresh.innerHTML = icon('refresh');
    stage.append(bg, piece, tip, refresh);

    const track = document.createElement('div');
    track.className = 'sc-track';
    const fill = document.createElement('div');
    fill.className = 'sc-fill';
    const handle = document.createElement('button');
    handle.type = 'button';
    handle.className = 'sc-handle';
    handle.setAttribute('aria-label', '拖动滑块完成安全验证');
    handle.innerHTML = icon('right');
    track.append(fill, handle);

    slideHost.append(stage, track);

    const reload = () => loadSlideCaptcha();
    refresh.addEventListener('click', reload);

    fetch('/v1/auth/slide-config', { cache: 'no-store' })
      .then((response) => response.json().then((data) => ({ response, data })))
      .then(({ response, data }) => {
        if (!response.ok || !data.challenge_id) {
          throw new Error(data.detail || '滑动验证暂不可用，请检查网关配置。');
        }
        renderSlidePuzzle({ bg, piece, handle, fill, stage, track, tip, refresh, cfg: data });
      })
      .catch((error) => {
        tip.textContent = error instanceof Error ? error.message : '滑动验证加载失败';
        tip.dataset.error = 'true';
      })
      .finally(() => { slideBusy = false; });
  }

  function renderSlidePuzzle(refs) {
    const { bg, piece, handle, fill, stage, track, tip, refresh, cfg } = refs;
    const W = cfg.width, H = cfg.height, P = cfg.piece;
    const tx = cfg.target_x, ty = cfg.target_y;
    bg.width = W; bg.height = H; piece.width = P; piece.height = P;

    // 背景：渐变 + 随机圆点作为纹理
    const drawBackground = (ctx) => {
      const g = ctx.createLinearGradient(0, 0, W, H);
      g.addColorStop(0, '#3b82f6');
      g.addColorStop(1, '#6366f1');
      ctx.fillStyle = g;
      ctx.fillRect(0, 0, W, H);
      let seed = 0;
      for (const ch of cfg.challenge_id) seed = (seed * 31 + ch.charCodeAt(0)) >>> 0;
      const rnd = () => { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return seed / 0x7fffffff; };
      for (let i = 0; i < 7; i += 1) {
        ctx.beginPath();
        ctx.arc(rnd() * W, rnd() * H, 10 + rnd() * 26, 0, Math.PI * 2);
        ctx.fillStyle = `rgba(255,255,255,${0.06 + rnd() * 0.10})`;
        ctx.fill();
      }
    };

    const bctx = bg.getContext('2d');
    drawBackground(bctx);
    // 缺口（阴影槽）
    bctx.save();
    roundRect(bctx, tx, ty, P, P, 8);
    bctx.clip();
    bctx.fillStyle = 'rgba(0,0,0,0.38)';
    bctx.fillRect(tx, ty, P, P);
    bctx.restore();
    bctx.strokeStyle = 'rgba(255,255,255,0.9)';
    bctx.lineWidth = 2;
    roundRect(bctx, tx + 1, ty + 1, P - 2, P - 2, 8);
    bctx.stroke();

    // 拼图块：平移绘制同样的背景，使其落位时与缺口吻合
    const pctx = piece.getContext('2d');
    pctx.save();
    roundRect(pctx, 0, 0, P, P, 8);
    pctx.clip();
    pctx.translate(-tx, -ty);
    drawBackground(pctx);
    pctx.restore();
    pctx.strokeStyle = 'rgba(255,255,255,0.95)';
    pctx.lineWidth = 2;
    roundRect(pctx, 1, 1, P - 2, P - 2, 8);
    pctx.stroke();

    const maxLeft = W - P;
    let imgScale = 1;
    let trackScale = 1;
    let currentLeft = 0;
    let lastWidth = -1;
    let dragging = false;
    let startX = 0;
    let startLeft = 0;

    // 手机窄屏把画布等比缩小显示，但内部坐标始终保持后端下发的 300px 坐标系，
    // 提交给 slide-verify 的 x 仍是原始值，后端校验逻辑无需调整。
    const setLeft = (left) => {
      const v = Math.max(0, Math.min(maxLeft, left));
      currentLeft = v;
      piece.style.left = `${v * imgScale}px`;
      handle.style.left = `${v * trackScale}px`;
      fill.style.width = `${v * trackScale + (handle.offsetWidth || 50) / 2}px`;
      return v;
    };

    const layout = (force = false) => {
      const hostW = slideHost.clientWidth || W;
      if (!force && hostW === lastWidth) return;
      lastWidth = hostW;
      stage.style.maxWidth = `${W}px`;
      track.style.maxWidth = `${W}px`;
      imgScale = Math.min(1, (stage.clientWidth || W) / W);
      bg.style.width = `${W * imgScale}px`;
      bg.style.height = `${H * imgScale}px`;
      piece.style.width = `${P * imgScale}px`;
      piece.style.height = `${P * imgScale}px`;
      piece.style.top = `${ty * imgScale}px`;
      const handleW = handle.offsetWidth || 50;
      trackScale = Math.max(0.1, ((track.clientWidth || W) - handleW) / maxLeft);
      setLeft(currentLeft);
    };
    layout(true);

    let observer = null;
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(() => layout());
      observer.observe(slideHost);
      slideResizeCleanup = () => observer.disconnect();
    } else {
      window.addEventListener('resize', layout);
      slideResizeCleanup = () => window.removeEventListener('resize', layout);
    }

    const onDown = (e) => {
      if (slideToken) return;
      dragging = true;
      startX = e.clientX;
      startLeft = currentLeft;
      try { handle.setPointerCapture(e.pointerId); } catch (_) { /* 忽略 */ }
      e.preventDefault();
    };
    const onMove = (e) => {
      if (!dragging) return;
      setLeft(startLeft + (e.clientX - startX) / trackScale);
    };
    const onUp = () => {
      if (!dragging) return;
      dragging = false;
      const finalLeft = currentLeft;
      if (Math.abs(finalLeft - tx) <= 8) {
        submitSlide(refs, finalLeft);
      } else {
        tip.textContent = '没有对准，请重试';
        tip.dataset.error = 'true';
        // 留出时间让用户看到提示，避免移动端手滑时连续瞬间重置
        setTimeout(() => loadSlideCaptcha(), 600);
      }
    };
    handle.addEventListener('pointerdown', onDown);
    handle.addEventListener('pointermove', onMove);
    handle.addEventListener('pointerup', onUp);
    handle.addEventListener('pointercancel', onUp);
  }

  async function submitSlide(refs, x) {
    const { handle, tip, fill } = refs;
    tip.dataset.error = 'false';
    tip.textContent = '验证中…';
    try {
      const response = await fetch('/v1/auth/slide-verify', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ challenge_id: refs.cfg.challenge_id, x: Math.round(x) }),
      });
      const data = await response.json();
      if (data.ok && data.slide_token) {
        slideToken = data.slide_token;
        handle.disabled = true;
        handle.innerHTML = icon('check');
        tip.textContent = '验证通过';
        tip.dataset.error = 'false';
        fill.classList.add('sc-ok');
      } else {
        tip.textContent = data.message || '验证失败，请重试';
        tip.dataset.error = 'true';
        loadSlideCaptcha();
      }
    } catch (error) {
      tip.textContent = error instanceof Error ? error.message : '验证请求失败，请重试';
      tip.dataset.error = 'true';
      loadSlideCaptcha();
    }
  }

  function resetSlideCaptcha() {
    loadSlideCaptcha();
  }

  function hasAuthorizedSession() {
    return clientId !== 'admin-console'
      || currentSession?.admin_authenticated === true;
  }

  function renderMode() {
    const useSession = !registering
      && currentSession
      && hasAuthorizedSession();
    document.getElementById('username').required = !useSession;
    password.required = !useSession;
    document.getElementById('user-code-field').hidden = !isDeviceClient;
    document.getElementById('sso-session').hidden = !useSession;
    document.getElementById('session-identity').textContent = useSession
      ? `已登录为 ${currentSession.username}${currentSession.role === 'admin' ? '（管理员）' : ''}`
      : '';
    document.getElementById('switch-account').hidden = !useSession;
    document.getElementById('username-field').hidden = Boolean(useSession);
    document.getElementById('password-field').hidden = Boolean(useSession);
    // 管理员验证码只属于管理控制台的登录流程。主站、论坛、设备授权页
    // 都使用普通账号体系，不再向所有用户展示这个额外输入框。
    const needsAdminCode = clientId === 'admin-console' && !registering && !useSession;
    document.getElementById('admin-code-field').hidden = !needsAdminCode;
    document.querySelector('#admin-code-field span').textContent =
      '管理员验证码（仅管理控制台）';
    // 隐藏时清空，避免密码管理器或上一次输入把验证码带进普通登录请求。
    if (!needsAdminCode) {
      const adminCode = document.getElementById('admin-code');
      if (adminCode) adminCode.value = '';
    }
    document.getElementById('registration').hidden = isDeviceClient || clientId === 'admin-console';
    document.getElementById('description').textContent = isDeviceClient
      ? `验证设备代码并登录你的账号，即可安全授权${clientId === 'electron' ? ' Electron' : clientId === 'android' ? ' Android' : ' iOS'}设备。`
      : clientId === 'admin-console'
        ? '使用管理员账号登录管理控制台。'
        : '使用一个账号安全访问已连接的智枢服务。';
    document.getElementById('toggle-register').textContent = registering
      ? '返回登录'
      : '创建新账号';
    document.getElementById('page-title').textContent = registering ? '创建账号' : '统一登录';
    document.getElementById('password').autocomplete = registering
      ? 'new-password'
      : 'current-password';
    slideHost.hidden = false;
    submit.textContent = registering
      ? '创建账号'
      : useSession
        ? isDeviceClient ? '授权设备' : '继续登录'
        : isDeviceClient ? '授权设备' : '安全登录';
    updateBiometricVisibility();
  }

  async function submitRegistration(body) {
    const response = await fetch('/v1/sso/register', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    const result = await response.json();
    if (!response.ok || !result.ok) {
      throw new Error(result.detail || result.message || '注册失败。');
    }
    const logoutResponse = await fetch('/v1/sso/logout', { method: 'POST' });
    if (!logoutResponse.ok) {
      throw new Error('账号已创建，但无法清除当前登录会话，请稍后切换账号。');
    }
    currentSession = null;
    resetSlideCaptcha();
    registering = false;
    password.value = '';
    showNotice('账号创建成功，请使用新账号登录。');
    renderMode();
  }

  function completeAuthorization(result) {
    password.value = '';
    if (bioBox) bioBox.hidden = true;
    if (isDeviceClient) {
      form.hidden = true;
      document.getElementById('registration').hidden = true;
      showNotice('设备授权成功，请返回设备继续登录。');
      return;
    }
    // 移动端（微信内置浏览器）：通常没有可用的 opener，也不能依赖 window.close()，
    // 改走「全屏倒计时 → 父页跳转 → 关闭自身 → 当前页自救」的降级链。
    if (isMobileFlow) {
      form.hidden = true;
      document.getElementById('registration').hidden = true;
      showNotice('登录成功，正在返回主站…');
      runMobileReturn(result.code, state);
      return;
    }
    if (!window.opener || window.opener.closed) {
      throw new Error('未检测到发起登录的应用窗口，请返回应用重新点击登录。');
    }
    window.opener.postMessage(
      { type: 'login-gateway:authorized', code: result.code, state: result.state },
      clientOrigin
    );
    showNotice('登录成功，正在返回应用…');
    window.setTimeout(() => window.close(), 400);
  }

  async function submitAuthorization(body) {
    const endpoint = isDeviceClient
      ? '/v1/sso/device/authorize'
      : '/v1/sso/authorize';
    const response = await fetch(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    const result = await response.json();
    if (!response.ok || !result.ok) {
      throw new Error(result.detail || result.message || '登录失败，请检查账号信息。');
    }
    completeAuthorization(result);
  }

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    showNotice('');
    if (!consentAccepted()) {
      showNotice('请先阅读并勾选《用户隐私协议》与《儿童个人信息保护规则》。', true);
      syncSubmitState();
      return;
    }
    if (!slideToken) {
      showNotice('请完成滑动验证。', true);
      syncSubmitState();
      return;
    }
    submitBusy = true;
    syncSubmitState();
    const useSession = !registering
      && currentSession
      && hasAuthorizedSession();
    const common = {
      slide_token: slideToken,
      ...(useSession ? {} : {
        username: document.getElementById('username').value.trim(),
        password: password.value
      })
    };
    try {
      if (registering) {
        await submitRegistration(common);
      } else {
        const credentials = {
          ...common,
          admin_code: document.getElementById('admin-code').value.trim()
        };
        if (isDeviceClient) {
          const userCode = document.getElementById('user-code').value
            .replace(/-/g, '')
            .trim()
            .toUpperCase();
          await submitAuthorization({ ...credentials, client_id: clientId, user_code: userCode });
        } else {
          if (!['main-web', 'admin-console', 'campus-forum'].includes(clientId)) {
            throw new Error('登录来源无效，请从需要登录的应用重新打开此页面。');
          }
          if (!clientOrigin || !state || !codeChallenge) {
            throw new Error('登录请求缺少安全参数，请返回应用重新点击登录。');
          }
          await submitAuthorization({
            ...credentials,
            client_id: clientId,
            client_origin: clientOrigin,
            state,
            code_challenge: codeChallenge
          });
        }
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : '请求失败，请稍后重试。';
      // 主站/论坛/设备授权页不显示管理员验证码；管理员账号误从这些入口登录时，
      // 给出明确去处，避免用户看到“管理员验证码错误”却无处输入。
      const friendlyMessage = clientId !== 'admin-console' && message.includes('管理员验证码')
        ? '管理员账号请从管理控制台登录（localhost:5174）。'
        : message;
      showNotice(friendlyMessage, true);
      resetSlideCaptcha();
    } finally {
      submitBusy = false;
      syncSubmitState();
    }
  });

  document.getElementById('toggle-register').addEventListener('click', () => {
    registering = !registering;
    showNotice('');
    resetSlideCaptcha();
    renderMode();
    if (registering) loadSlideCaptcha();
  });

  document.getElementById('switch-account').addEventListener('click', async () => {
    try {
      const response = await fetch('/v1/sso/logout', { method: 'POST' });
      if (!response.ok) throw new Error('无法切换账号，请重试。');
      currentSession = null;
      renderMode();
      loadSlideCaptcha();
    } catch (error) {
      showNotice(error instanceof Error ? error.message : '无法切换账号。', true);
    }
  });

  if (consent) consent.addEventListener('change', syncSubmitState);
  syncSubmitState();
  renderMode();
  fetch('/v1/sso/session', { cache: 'no-store' })
    .then((response) => response.json())
    .then((session) => {
      if (session.authenticated) currentSession = session;
      renderMode();
      loadSlideCaptcha();
    })
    .catch((error) => {
      showNotice(error instanceof Error ? error.message : '无法检查统一登录状态。', true);
      loadSlideCaptcha();
    });
})();
