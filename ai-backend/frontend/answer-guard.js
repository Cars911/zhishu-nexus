/* ============================================================
   answer-guard.js — 答案展示区合规层（防爬 + 水印）
   - 答案区域拦截右键菜单（不影响输入框 / 表单的右键粘贴）
   - 全屏 Canvas 水印：当前用户 UID（缺失时用用户名），透明度 0.05，倾斜平铺
   零依赖，独立引入即可：
     <link rel="stylesheet" href="/answer-guard.css">
     <script src="/answer-guard.js" defer></script>
   ============================================================ */
(() => {
  'use strict';

  const WATERMARK_ID = 'zhishu-watermark';
  // 与 answer-guard.css 中的选择器保持一致
  const ANSWER_SELECTOR = [
    '.msg.ai .bubble',
    '#homeworkAnswer',
    '#essayResult',
    '.feature-result',
    '[data-answer-guard]'
  ].join(',');

  const TOKEN_KEY = 'ai_gateway_token';
  const USER_KEY = 'ai_gateway_user';

  // ---- 水印参数（按需调整）----
  const OPACITY = 0.05;
  const ROTATE = (-20 * Math.PI) / 180;
  const GAP_X = 260;
  const GAP_Y = 140;
  const FONT = '600 15px -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif';
  const FALLBACK_IDENTITY = '访客';

  let identity = FALLBACK_IDENTITY;
  let canvas = null;
  let ctx = null;
  let dpr = 1;
  let resizeTimer = 0;

  function safeStorageGet(key) {
    try {
      return localStorage.getItem(key);
    } catch {
      return null;
    }
  }

  function readStoredUser() {
    const raw = safeStorageGet(USER_KEY);
    if (!raw) return null;
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === 'object') return parsed;
    } catch {
      /* 历史版本只存了纯字符串用户名 */
    }
    return { username: raw };
  }

  // 优先取 UID；没有 UID 时退回手机号 / 用户名
  function pickIdentity(user) {
    if (!user) return '';
    const value = user.uid || user.user_id || user.id || user.phone || user.username || user.name;
    return value == null ? '' : String(value).trim();
  }

  async function resolveIdentity() {
    if (window.__ZHISHU_USER__) {
      const injected = pickIdentity(window.__ZHISHU_USER__);
      if (injected) {
        identity = injected;
        paint();
      }
    }

    const stored = pickIdentity(readStoredUser());
    if (stored) {
      identity = stored;
      paint();
    }

    const token = safeStorageGet(TOKEN_KEY);
    if (!token) return;
    try {
      const resp = await fetch('/v1/auth/me', {
        headers: { Authorization: 'Bearer ' + token }
      });
      if (!resp.ok) return;
      const me = await resp.json();
      const confirmed = pickIdentity(me);
      if (confirmed) {
        identity = confirmed;
        paint();
      }
    } catch {
      /* 离线 / 未登录：沿用已有水印，不阻断页面 */
    }
  }

  function sizeCanvas() {
    const w = window.innerWidth;
    const h = window.innerHeight;
    // 上限 2：避免高 DPR 机型生成超大画布造成内存抖动；
    // 再按总像素封顶（约 16M），否则超大屏会超出浏览器 canvas 面积上限，整块水印变空白。
    const MAX_PIXELS = 16 * 1024 * 1024;
    let ratio = Math.min(window.devicePixelRatio || 1, 2);
    if (w * h * ratio * ratio > MAX_PIXELS) {
      ratio = Math.max(1, Math.sqrt(MAX_PIXELS / Math.max(1, w * h)));
    }
    dpr = ratio;
    canvas.width = Math.floor(w * dpr);
    canvas.height = Math.floor(h * dpr);
    canvas.style.width = w + 'px';
    canvas.style.height = h + 'px';
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  function paint() {
    if (!ctx) return;
    const w = window.innerWidth;
    const h = window.innerHeight;
    ctx.clearRect(0, 0, w, h);
    ctx.save();
    ctx.globalAlpha = OPACITY;
    ctx.fillStyle = '#0f172a';
    ctx.font = FONT;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.rotate(ROTATE);

    const text = '智枢 · ' + identity;
    const span = Math.ceil(Math.hypot(w, h)) + GAP_X;
    for (let y = -span; y <= span; y += GAP_Y) {
      for (let x = -span; x <= span; x += GAP_X) {
        ctx.fillText(text, x, y);
      }
    }
    ctx.restore();
  }

  function ensureCanvas() {
    if (canvas) return;
    canvas = document.createElement('canvas');
    canvas.id = WATERMARK_ID;
    canvas.setAttribute('aria-hidden', 'true');
    document.body.appendChild(canvas);
    ctx = canvas.getContext('2d');
    sizeCanvas();
  }

  function onResize() {
    window.clearTimeout(resizeTimer);
    resizeTimer = window.setTimeout(() => {
      if (!canvas) return;
      sizeCanvas();
      paint();
    }, 150);
  }

  function blockContextMenu(event) {
    // 用户在设置中心关闭「智枢专属右键菜单」后，把右键完全还给浏览器（翻译/调试）。
    // 移动端长按由 msg-menu.js 自己拦截，不依赖这里。
    if (safeStorageGet('custom_context_menu') === 'false') return undefined;
    const target = event.target;
    // 只拦答案区域：输入框必须保留右键（粘贴 / 输入法 / 拼写检查）
    if (target && typeof target.closest === 'function' && target.closest(ANSWER_SELECTOR)) {
      event.preventDefault();
      return false;
    }
    return undefined;
  }

  function mount() {
    if (!document.body) return;
    if (document.getElementById(WATERMARK_ID)) {
      paint();
      return;
    }
    ensureCanvas();
    paint();
    void resolveIdentity();

    // 捕获阶段拦截，兼容动态插入的答案节点
    document.addEventListener('contextmenu', blockContextMenu, true);
    window.addEventListener('resize', onResize, { passive: true });
    window.addEventListener('orientationchange', onResize, { passive: true });
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) paint();
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mount, { once: true });
  } else {
    mount();
  }

  window.AnswerGuard = {
    mount,
    refresh: paint,
    setIdentity(value) {
      identity = value == null || value === '' ? FALLBACK_IDENTITY : String(value);
      paint();
    }
  };
})();
