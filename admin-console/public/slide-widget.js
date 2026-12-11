/* slide-widget.js — 全站共用的滑动拼图人机验证控件（自包含，无外部依赖）
 *
 * 用法：
 *   <script src="/slide-widget.js"></script>
 *   const captcha = window.SlideWidget.mount(container, {
 *     apiBase: '',                 // 后端基址；跨域时传 'http://localhost:8000'
 *     onToken: token => { ... },  // 验证成功，拿到 slide_token
 *     onReset: () => { ... },     // 验证失效/重置，调用方应清空已存 token
 *   });
 *   captcha.getToken();  captcha.reset();  captcha.destroy();
 *
 * 后端接口：GET {apiBase}/v1/auth/slide-config、POST {apiBase}/v1/auth/slide-verify
 * 提交业务接口时请使用字段名 slide_token（旧 turnstile_token 已废弃）。
 */
(() => {
  const STYLE_ID = 'slide-widget-style';
  const CSS = `
.sw-stage{position:relative;width:100%;max-width:300px;margin:0 auto;border-radius:12px;overflow:hidden;background:#0f172a;user-select:none;-webkit-user-select:none;touch-action:pan-y}
.sw-bg{display:block;width:100%;height:auto}
.sw-piece{position:absolute;top:0;left:0;display:block;border-radius:8px;box-shadow:0 2px 8px rgba(0,0,0,.35);pointer-events:none}
.sw-tip{position:absolute;left:0;right:0;bottom:0;padding:6px 10px;font-size:12px;line-height:1.4;color:#fff;background:linear-gradient(transparent,rgba(15,23,42,.65));text-align:center}
.sw-tip[data-error="true"]{color:#fecaca}
.sw-tip[data-error="false"]{color:#bbf7d0}
.sw-refresh{position:absolute;top:8px;right:8px;width:34px;height:34px;border:0;border-radius:8px;background:rgba(15,23,42,.55);color:#fff;cursor:pointer;font-size:16px;line-height:1;display:grid;place-items:center}
.sw-icon{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.9;stroke-linecap:round;stroke-linejoin:round}
.sw-refresh:hover{background:rgba(15,23,42,.8)}
.sw-track{position:relative;width:100%;max-width:300px;height:46px;margin:10px auto 0;border-radius:10px;background:#e2e8f0;overflow:hidden}
.sw-fill{position:absolute;left:0;top:0;height:100%;width:0;background:#bfdbfe;transition:width .05s linear}
.sw-fill.sw-ok{background:#86efac}
.sw-handle{position:absolute;top:0;left:0;width:50px;height:46px;border:0;border-radius:10px;background:#2563eb;color:#fff;font-size:18px;cursor:grab;touch-action:none;-webkit-tap-highlight-color:transparent}
.sw-handle:hover{background:#1d4ed8}
.sw-handle:disabled{background:#16a34a;cursor:default}
.sw-handle:active{cursor:grabbing}
.sw-error{padding:10px 12px;border-radius:10px;background:#fef2f2;color:#b91c1c;font-size:12px;line-height:1.5}
.sw-retry{min-height:44px;margin-top:8px;padding:0 16px;border:0;border-radius:10px;background:#2563eb;color:#fff;font-size:14px;cursor:pointer;display:inline-flex;align-items:center;gap:6px}
@media (max-width:360px){.sw-tip{font-size:11px;padding:5px 8px}.sw-refresh{top:6px;right:6px;width:32px;height:32px}}
@media (prefers-reduced-motion:reduce){.sw-fill{transition:none}}
`;

  const ICON_PATHS = {
    refresh: '<path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M3 12a9 9 0 1 1 9 9c-2.52 0-4.93-1-6.74-2.74L3 16"/><path d="M3 21v-5h5"/>',
    right: '<path d="m9 18 6-6-6-6"/>',
    check: '<path d="M20 6 9 17l-5-5"/>',
  };

  function icon(name) {
    return `<svg class="sw-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor"`
      + ` stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">`
      + `${ICON_PATHS[name] || ''}</svg>`;
  }

  function ensureStyle() {
    if (document.getElementById(STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = CSS;
    document.head.appendChild(style);
  }

  function roundRect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  function mount(host, options = {}) {
    ensureStyle();
    if (!host) throw new Error('SlideWidget.mount 需要一个容器元素');
    const apiBase = (options.apiBase || '').replace(/\/$/, '');
    const onToken = typeof options.onToken === 'function' ? options.onToken : () => {};
    const onReset = typeof options.onReset === 'function' ? options.onReset : () => {};
    const url = (path) => `${apiBase}${path}`;

    let token = '';
    let busy = false;
    let disposed = false;
    let cleanupPointer = () => {};

    const fail = (message) => {
      token = '';
      onReset();
      host.innerHTML = '';
      const box = document.createElement('div');
      box.className = 'sw-error';
      box.textContent = message;
      const retry = document.createElement('button');
      retry.type = 'button';
      retry.className = 'sw-retry';
      retry.innerHTML = `${icon('refresh')} 重试加载验证`;
      retry.addEventListener('click', () => load());
      box.appendChild(retry);
      host.appendChild(box);
    };

    function load() {
      if (disposed || busy) return;
      busy = true;
      cleanupPointer();
      token = '';
      onReset();
      host.innerHTML = '';

      const stage = document.createElement('div');
      stage.className = 'sw-stage';
      const bg = document.createElement('canvas');
      bg.className = 'sw-bg';
      const piece = document.createElement('canvas');
      piece.className = 'sw-piece';
      const tip = document.createElement('div');
      tip.className = 'sw-tip';
      tip.dataset.error = 'false';
      tip.textContent = '向右拖动滑块，把拼图放回原位';
      const refresh = document.createElement('button');
      refresh.type = 'button';
      refresh.className = 'sw-refresh';
      refresh.title = '刷新验证';
      refresh.innerHTML = icon('refresh');
      stage.append(bg, piece, tip, refresh);

      const track = document.createElement('div');
      track.className = 'sw-track';
      const fill = document.createElement('div');
      fill.className = 'sw-fill';
      const handle = document.createElement('button');
      handle.type = 'button';
      handle.className = 'sw-handle';
      handle.setAttribute('aria-label', '拖动滑块完成安全验证');
      handle.innerHTML = icon('right');
      track.append(fill, handle);
      host.append(stage, track);
      refresh.addEventListener('click', () => { busy = false; load(); });

      fetch(url('/v1/auth/slide-config'), { cache: 'no-store' })
        .then((response) => response.json().then((data) => ({ response, data })))
        .then(({ response, data }) => {
          if (disposed) return;
          if (!response.ok || !data.challenge_id) {
            throw new Error(data.detail || '滑动验证暂不可用，请检查后端服务');
          }
          render({ bg, piece, handle, fill, tip, stage, track, cfg: data });
        })
        .catch((error) => {
          if (disposed) return;
          fail(error instanceof Error ? error.message : '滑动验证加载失败');
        })
        .finally(() => { busy = false; });
    }

    function render(refs) {
      const { bg, piece, handle, fill, tip, stage, track, cfg } = refs;
      const W = cfg.width, H = cfg.height, P = cfg.piece;
      const tx = cfg.target_x, ty = cfg.target_y;
      bg.width = W; bg.height = H; piece.width = P; piece.height = P;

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
      let dragging = false, startX = 0, startLeft = 0, verified = false;

      // 手机窄屏把画布等比缩小显示，但内部坐标始终是后端下发的原始坐标系（W×H），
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
        const hostW = host.clientWidth || W;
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

      // 旋转屏幕 / 弹窗宽度变化时重算比例；宽度不变时跳过，避免 ResizeObserver 自触发循环
      let observer = null;
      if (typeof ResizeObserver !== 'undefined') {
        observer = new ResizeObserver(() => { if (!disposed) layout(); });
        observer.observe(host);
      } else {
        window.addEventListener('resize', layout);
      }

      const onDown = (e) => {
        if (verified || token || disposed) return;
        dragging = true;
        startX = e.clientX;
        startLeft = currentLeft;
        try { handle.setPointerCapture(e.pointerId); } catch { /* 忽略 */ }
        e.preventDefault();
      };
      const onMove = (e) => {
        if (!dragging) return;
        setLeft(startLeft + (e.clientX - startX) / trackScale);
      };
      const onUp = async () => {
        if (!dragging) return;
        dragging = false;
        const finalLeft = currentLeft;
        if (Math.abs(finalLeft - tx) > 8) {
          tip.textContent = '没有对准，请重试';
          tip.dataset.error = 'true';
          setTimeout(() => { if (!disposed && !token) load(); }, 600);
          return;
        }
        verified = true;
        tip.dataset.error = 'false';
        tip.textContent = '验证中…';
        try {
          const response = await fetch(url('/v1/auth/slide-verify'), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ challenge_id: cfg.challenge_id, x: Math.round(finalLeft) }),
          });
          const data = await response.json();
          if (disposed) return;
          if (data.ok && data.slide_token) {
            token = data.slide_token;
            handle.disabled = true;
            handle.innerHTML = icon('check');
            tip.textContent = '验证通过';
            tip.dataset.error = 'false';
            fill.classList.add('sw-ok');
            onToken(token);
          } else {
            verified = false;
            tip.textContent = data.message || '验证失败，请重试';
            tip.dataset.error = 'true';
            setTimeout(() => { if (!disposed && !token) load(); }, 800);
          }
        } catch (error) {
          if (disposed) return;
          verified = false;
          tip.textContent = error instanceof Error ? error.message : '验证请求失败，请重试';
          tip.dataset.error = 'true';
        }
      };

      handle.addEventListener('pointerdown', onDown);
      handle.addEventListener('pointermove', onMove);
      handle.addEventListener('pointerup', onUp);
      handle.addEventListener('pointercancel', onUp);
      cleanupPointer = () => {
        handle.removeEventListener('pointerdown', onDown);
        handle.removeEventListener('pointermove', onMove);
        handle.removeEventListener('pointerup', onUp);
        handle.removeEventListener('pointercancel', onUp);
        if (observer) observer.disconnect();
        else window.removeEventListener('resize', layout);
      };
    }

    load();
    return {
      getToken: () => token,
      reset: () => { token = ''; onReset(); busy = false; load(); },
      destroy: () => { disposed = true; cleanupPointer(); host.innerHTML = ''; },
    };
  }

  window.SlideWidget = { mount };
})();
