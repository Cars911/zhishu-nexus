/*!
 * DSHMotion · 零依赖交互 / 动效层（IIFE, 'use strict'）
 * 与 motion.css 配合；缺失元素、旧浏览器、减少动态偏好下均静默降级。
 */
(function () {
  'use strict';

  const D = document, W = window;
  const $ = (s, r = D) => r.querySelector(s);
  const $$ = (s, r = D) => Array.from(r.querySelectorAll(s));
  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const RMQ = W.matchMedia ? W.matchMedia('(prefers-reduced-motion: reduce)') : null;
  const reducedMotion = () => !!(RMQ && RMQ.matches);
  const FINE = W.matchMedia ? W.matchMedia('(hover: hover) and (pointer: fine)') : null;
  const isFine = () => !FINE || FINE.matches;
  const RAF = W.requestAnimationFrame.bind(W), CAF = W.cancelAnimationFrame.bind(W);
  const now = () => performance.now();
  const EASE = 'var(--dsh-spring, cubic-bezier(.22, 1.2, .36, 1))';
  const on = (t, type, fn, opt) => t.addEventListener(type, fn, opt === undefined ? { passive: true } : opt);
  const vibrate = (ms) => { try { navigator.vibrate && navigator.vibrate(ms); } catch (e) {} };
  const active = () => D.querySelector('.view.active');
  let suppressClickUntil = 0, booted = false;

  // 0) 自愈：如果页面漏引 motion.css，按需补一个（不重复添加）
  function ensureStyles() {
    if ($('link[data-dsh-motion],style[data-dsh-motion]')) return;
    const l = D.createElement('link');
    l.rel = 'stylesheet'; l.href = 'motion.css?v=1'; l.setAttribute('data-dsh-motion', '');
    D.head.appendChild(l);
  }

  // 1) 弹簧积分器：半隐式欧拉 + 240Hz 子步，避免低帧率穿过目标
  function spring(config, from, to, onUpdate, onDone) {
    const c = Object.assign({ stiffness: 180, damping: 26, mass: 1, precision: 0.002, velocity: 0 }, config || {});
    let value = Number(from) || 0, target = Number(to) || 0, vel = Number(c.velocity) || 0, raf = 0, alive = false, last = 0;
    const emit = () => { if (typeof onUpdate === 'function') onUpdate(value, vel); };
    const stop = () => { if (raf) CAF(raf); raf = 0; alive = false; };
    if (reducedMotion()) {
      value = target; emit(); if (onDone) onDone();
      return { cancel() {}, setTarget(v) { value = target = Number(v) || 0; emit(); }, get value() { return value; }, get active() { return false; } };
    }
    const tick = (time) => {
      if (!last) last = time;
      const dt = Math.min((time - last) / 1000, 1 / 30); last = time;
      const steps = Math.max(1, Math.ceil(dt / (1 / 240))), h = dt / steps;
      for (let i = 0; i < steps; i++) {
        vel += (-c.stiffness * (value - target) - c.damping * vel) / c.mass * h;
        value += vel * h;
      }
      emit();
      if (Math.abs(value - target) < c.precision && Math.abs(vel) < Math.max(0.02, c.precision * 40)) {
        stop(); value = target; emit(); if (onDone) onDone(); return;
      }
      raf = RAF(tick);
    };
    alive = true; raf = RAF(tick);
    return {
      cancel: stop,
      setTarget: (v) => { target = Number(v) || 0; last = 0; if (!alive) { alive = true; raf = RAF(tick); } },
      get value() { return value; }, get active() { return alive; }
    };
  }

  // 2) 统一 FX 状态：位移 / 缩放 / 倾斜共用一条 transform，避免多属性互相覆盖
  const FX = new WeakMap();
  const RET = { stiffness: 240, damping: 24, velocity: 0 };
  const TILT_RET = { stiffness: 180, damping: 20 };
  function state(el) {
    let s = FX.get(el);
    if (!s) { s = { x: 0, y: 0, scale: 1, rx: 0, ry: 0, flip: 0, stops: Object.create(null), hover: false, rect: null }; FX.set(el, s); }
    return s;
  }
  function paint(el) {
    const s = state(el);
    const moved = s.x || s.y || s.scale !== 1 || s.rx || s.ry || s.flip > .01;
    if (!moved) { el.style.transform = ''; el.style.willChange = ''; return; }
    el.style.transform = 'translate3d(' + s.x.toFixed(2) + 'px,' + s.y.toFixed(2) + 'px,0) scale(' + s.scale.toFixed(4) + ') rotateX(' + s.rx.toFixed(2) + 'deg) rotateY(' + (s.ry + s.flip).toFixed(2) + 'deg)';
    el.style.willChange = 'transform';
  }
  function stopKeys(el, keys) {
    const s = state(el);
    keys.forEach((k) => { if (s.stops[k]) { s.stops[k].cancel(); delete s.stops[k]; } });
  }
  function fxSpring(el, key, to, cfg) {
    const s = state(el), old = s.stops[key]; if (old) old.cancel();
    const p = spring(cfg || RET, s[key], to, (v) => { s[key] = v; paint(el); }, () => { s[key] = to; delete s.stops[key]; paint(el); });
    if (p.active) s.stops[key] = p;
  }
  function releaseHover(el) {
    const s = state(el); if (!s.hover) return;
    s.hover = false; el.classList.remove('dsh-hover');
    stopKeys(el, ['x', 'y', 'rx', 'ry']);
    fxSpring(el, 'x', 0); fxSpring(el, 'y', 0); fxSpring(el, 'rx', 0, TILT_RET); fxSpring(el, 'ry', 0, TILT_RET);
  }
  function releaseAllHover() { $$('.dsh-hover').forEach(releaseHover); }

  // 3) 字体排列 / 字体设计：变量字重、等宽数字、均衡标题、竖向节奏
  const HEAD = 'h1,h2,h3,h4,.hero-title,.section-title,.card-title,.chat-title,.view-title,.login-title,.draw-title,.modal-title';
  const NUM = '.calc-display,.message-user,.stat strong,.mode-index,.eyebrow,.toast-msg,.list-count,.count,[data-num]';
  function animateType(root) {
    if (!root || reducedMotion()) return;
    const heads = $$('.dsh-vf', root);
    heads.forEach((h) => h.classList.remove('dsh-vf-in'));
    RAF(() => {
      heads.forEach((h) => {
        if (!h.isConnected) return;
        h.classList.add('dsh-vf-in');
        setTimeout(() => { if (h.isConnected) h.classList.remove('dsh-vf-in'); }, 900);
      });
    });
  }
  function enhanceType(root) {
    if (root.nodeType === 1 && root.matches(HEAD)) root.classList.add('dsh-vf', 'dsh-optical');
    $$(HEAD, root).forEach((h) => h.classList.add('dsh-vf', 'dsh-optical'));
    if (root.nodeType === 1 && root.matches(NUM)) root.classList.add('dsh-num');
    $$(NUM, root).forEach((n) => n.classList.add('dsh-num'));
    const rhythm = 'p,.muted,.eyebrow,.section-title,.mode-card p,.chat-title,.modal-msg,.login-sub,.field-hint,.hint';
    if (root.nodeType === 1 && root.matches(rhythm)) root.classList.add('dsh-rhythm');
    $$(rhythm, root).forEach((n) => n.classList.add('dsh-rhythm'));
    if (W.CSS && CSS.supports && CSS.supports('font-variation-settings', 'normal')) {
      $$('h1,h2', root).forEach((h) => h.classList.add('dsh-vf-wide'));
    }
  }

  // 4) 渐进模糊：滚动容器超过 4px 即给所属 .view 加 .is-scrolled，供 CSS 蒙版 / 分层模糊使用
  const SCROLLER = '.messages,.modes-scroll,.app-drawer-body,.modal-body,.calc-keys,.draw-gallery,.python-output,.game-area,.essay-output,.homework-list,.quick-links,.suggestions,.chat-list,.sidebar';
  function syncScrolled(view) {
    if (!view) return;
    const scroller = view.matches(SCROLLER) ? view : $(SCROLLER, view);
    view.classList.toggle('is-scrolled', !!scroller && scroller.scrollTop > 4);
  }
  function initScroll() {
    on(D, 'scroll', (e) => {
      const t = e.target, v = t && t.closest && t.closest('.view');
      if (v) syncScrolled(v);
      releaseAllHover();
    }, { passive: true, capture: true });
    $$('.view').forEach(syncScrolled);
  }

  // 5) 视图进出场 + History：监听所有 .view 的 class 变化（不劫持原 showView）
  const VIEWS = ['view-login', 'view-register', 'view-modes', 'view-chat', 'view-persona', 'view-calculator', 'view-draw', 'view-python', 'view-game', 'view-homework', 'view-essay'];
  const AUTH = { 'view-login': 1, 'view-register': 1 };
  function backControl(v) {
    return v.querySelector('[data-back],.back-btn,#backBtn,#backToModes,.btn-ghost[aria-label*="返回"]') ||
      $$('button,.mode-card', v).find((b) => /返回|工作台/.test(b.textContent || ''));
  }
  let activeView = null, viewRaf = 0, ignoreHistory = false, enterTimer = 0, leaveTimer = 0;
  const historyBack = [], historyForward = [];
  function scheduleView() {
    if (viewRaf) return;
    viewRaf = RAF(() => { viewRaf = 0; syncView(); });
  }
  function syncView() {
    const cur = active();
    if (!cur || cur === activeView) return;
    const prev = activeView; activeView = cur; cancelViewSwipe();
    const pi = prev ? VIEWS.indexOf(prev.id) : -1, ci = VIEWS.indexOf(cur.id);
    const forward = pi < 0 || ci < 0 || ci >= pi;
    if (prev && prev !== cur && !reducedMotion()) {
      prev.classList.add('dsh-view-leave');
      prev.style.transform = 'translate3d(' + (forward ? 26 : -26) + 'px,0,0) scale(.985)';
      clearTimeout(leaveTimer);
      leaveTimer = setTimeout(() => { prev.classList.remove('dsh-view-leave'); prev.style.transform = ''; }, 320);
      cur.classList.remove('dsh-view-enter'); cur.style.setProperty('--dsh-enter-x', (forward ? 24 : -24) + 'px');
      void cur.offsetWidth; cur.classList.add('dsh-view-enter');
      clearTimeout(enterTimer);
      enterTimer = setTimeout(() => cur.classList.remove('dsh-view-enter'), 620);
    }
    if (!reducedMotion()) animateType(cur);
    if (ignoreHistory) ignoreHistory = false;
    else if (prev && prev !== cur && !AUTH[prev.id]) {
      historyBack.push(prev.id); if (historyBack.length > 24) historyBack.shift(); historyForward.length = 0;
    }
    RAF(() => { refreshTabs(); syncScrolled(cur); refreshRanges(); });
  }
  function goBack() {
    if (!activeView || activeView.id === 'view-modes' || AUTH[activeView.id]) return false;
    const from = activeView, ctl = backControl(from);
    ignoreHistory = true;
    if (ctl) {
      historyForward.push(from.id);
      try { ctl.click(); } catch (e) { ignoreHistory = false; return false; }
      setTimeout(() => { ignoreHistory = false; }, 500); return true;
    }
    let id = null;
    while (historyBack.length) { const v = historyBack.pop(); if (v && !AUTH[v] && v !== from.id) { id = v; break; } }
    if (!id) { ignoreHistory = false; return false; }
    historyForward.push(from.id);
    if (!showForward(id)) { ignoreHistory = false; return false; }
    setTimeout(() => { ignoreHistory = false; }, 500); return true;
  }
  function goForward() {
    if (!activeView) return false;
    const to = historyForward.pop(); if (!to) return false;
    historyBack.push(activeView.id); ignoreHistory = true;
    if (!showForward(to)) { ignoreHistory = false; return false; }
    setTimeout(() => { ignoreHistory = false; }, 500); return true;
  }
  function showForward(id) {
    if (typeof W.showView === 'function') { try { W.showView(id); return true; } catch (e) {} }
    const modeMap = { 'view-calculator': 'calc', 'view-draw': 'draw', 'view-python': 'python', 'view-game': 'game', 'view-homework': 'homework', 'view-essay': 'essay', 'view-chat': 'chat' };
    const card = modeMap[id] && $('.mode-card[data-mode="' + modeMap[id] + '"]');
    if (card) { card.click(); return true; }
    return false;
  }
  function initViews() {
    VIEWS.forEach((id) => {
      const v = D.getElementById(id); if (!v) return;
      new MutationObserver(scheduleView).observe(v, { attributes: true, attributeFilter: ['class'] });
    });
    activeView = active(); scheduleView();
    on(D, 'keydown', (e) => {
      if (!e.altKey || e.metaKey || e.ctrlKey) return;
      if (e.key === 'ArrowLeft') { if (goBack()) e.preventDefault(); }
      if (e.key === 'ArrowRight') { if (goForward()) e.preventDefault(); }
    }, { passive: false });
  }

  // 6) 手势驱动视图转场：水平 80px 或速度 0.45px/ms；临界前橡皮筋，方向锁定后 preventDefault
  // 横向可滚动的代码块 / 表格 / 弹窗不参与翻页，避免手机横滑看代码时被误判成「返回」。
  const INTERACTIVE = 'button,a,input,textarea,select,label,[role="button"],[role="tab"],[contenteditable="true"],.toast-item,.app-modal,pre,table,.hljs,.code-copy,.python-code,.python-output,.calc-history,.draw-gallery,.draw-grid,.import-modal,.copilot-panel,.app-drawer';
  const NO_DRAG = 'button,input,textarea,select,label,[role="button"],[role="tab"],[contenteditable="true"],.toast-close,pre,table,.hljs,.import-modal,.copilot-panel';
  let viewSwipe = null;
  function clearViewVisual(view) {
    if (!view) return;
    view.style.transition = ''; view.style.transform = ''; view.style.opacity = '';
    view.classList.remove('dsh-swiping');
    D.body.classList.remove('dsh-swiping');
  }
  function cancelViewSwipe() { if (!viewSwipe) return; clearViewVisual(viewSwipe.view); viewSwipe = null; }
  function initViewSwipe() {
    on(D, 'pointerdown', (e) => {
      if (e.button !== 0 || reducedMotion()) return;
      const view = e.target.closest && e.target.closest('.view.active');
      if (!view || AUTH[view.id] || (e.target.closest && (e.target.closest(INTERACTIVE) || e.target.closest(DISMISS)))) return;
      viewSwipe = { view, x0: e.clientX, y0: e.clientY, dx: 0, t0: now(), id: e.pointerId, moved: false };
    });
    on(D, 'pointermove', (e) => {
      if (!viewSwipe || e.pointerId !== viewSwipe.id) return;
      const d = viewSwipe, dx = e.clientX - d.x0, dy = e.clientY - d.y0;
      if (!d.moved) {
        if (Math.abs(dx) < 10) return;
        if (Math.abs(dx) <= Math.abs(dy)) { viewSwipe = null; return; }
        d.moved = true; d.view.classList.add('dsh-swiping');
        D.body.classList.add('dsh-swiping');
        try { d.view.setPointerCapture(e.pointerId); } catch (err) {}
      }
      e.preventDefault();
      const pull = Math.sign(dx) * Math.min(Math.abs(dx) * 0.9, W.innerWidth * 0.55);
      d.dx = dx; d.lastT = now();
      d.view.style.transform = 'translate3d(' + pull + 'px,0,0)';
    }, { passive: false });
    const finish = (e) => {
      if (!viewSwipe || (e.pointerId !== undefined && e.pointerId !== viewSwipe.id)) return;
      const d = viewSwipe; viewSwipe = null;
      if (!d.moved) return;
      const vx = d.dx / Math.max(16, now() - d.t0);
      const back = d.dx > 0 && (d.dx > 80 || vx > 0.45) && (!!backControl(d.view) || historyBack.length > 0);
      const fwd = d.dx < 0 && (d.dx < -80 || vx < -0.45) && historyForward.length > 0;
      d.view.classList.remove('dsh-swiping');
      if (back || fwd) {
        d.view.style.transition = 'transform .22s ' + EASE + ', opacity .22s ease';
        d.view.style.transform = 'translate3d(' + (back ? W.innerWidth : -W.innerWidth) + 'px,0,0)';
        d.view.style.opacity = '0';
        setTimeout(() => { clearViewVisual(d.view); if (back) goBack(); else goForward(); }, 170);
      } else {
        D.body.classList.remove('dsh-swiping');
        d.view.style.transition = 'transform .38s ' + EASE;
        d.view.style.transform = '';
        setTimeout(() => clearViewVisual(d.view), 400);
      }
    };
    on(D, 'pointerup', finish);
    on(D, 'pointercancel', finish);
  }

  // 7) 自动 stagger + 滚动聚焦：IntersectionObserver 只观察可见项，触发后立刻 unobserve
  const GROUPS = '.modes-grid,.messages,.msg-list,.chat-messages,.quick-links,.suggestions,.calc-keys,.calc-history,.draw-grid,.draw-gallery,.persona-grid,.model-list,.history-list,.save-list,.saved-list,.app-toast-stack,.project-list,.homework-list,.web-results';
  const FOCUSABLE = '.login-card,.chat-panel,.modal,.app-modal,.mode-card,.draw-card,.calc-panel,.persona-card,.game-panel,.homework-card,.essay-card,.panel,.settings-group';
  const revealIO = W.IntersectionObserver ? new IntersectionObserver((entries) => {
    entries.forEach((en) => {
      if (!en.isIntersecting) return;
      const el = en.target; revealIO.unobserve(el); el.classList.add('dsh-in');
      setTimeout(() => { if (!el.isConnected) return; el.classList.remove('dsh-reveal', 'dsh-in'); el.style.removeProperty('--dsh-i'); }, 780);
    });
  }, { threshold: 0.08, rootMargin: '0px 0px -4% 0px' }) : null;
  const focusIO = W.IntersectionObserver ? new IntersectionObserver((entries) => {
    entries.forEach((en) => {
      if (!en.isIntersecting) return;
      const el = en.target; focusIO.unobserve(el); el.classList.add('in-focus');
      setTimeout(() => el.classList.remove('in-focus'), 2400);
    });
  }, { threshold: 0.72 }) : null;
  function enhanceStagger(root) {
    if (reducedMotion() || !revealIO) return;
    const groups = [];
    if (root.nodeType === 1 && root.matches(GROUPS)) groups.push(root);
    groups.push(...$$(GROUPS, root));
    groups.forEach((g) => {
      g.classList.add('dsh-stagger');
      Array.from(g.children).slice(0, 24).forEach((c, i) => {
        if (!c || c.nodeType !== 1 || c.matches('script,style')) return;
        c.style.setProperty('--dsh-i', Math.min(i, 12));
        if (revealIO) { c.classList.add('dsh-reveal'); revealIO.observe(c); }
      });
    });
  }
  function enhanceFocus(root) {
    if (reducedMotion() || !focusIO) return;
    const nodes = [];
    if (root.nodeType === 1 && root.matches(FOCUSABLE)) nodes.push(root);
    nodes.push(...$$(FOCUSABLE, root));
    nodes.forEach((n) => {
      if (n.closest('.app-modal-backdrop,.toast-item')) return;
      n.classList.add('dsh-focusable');
      const p = n.parentElement; if (p) p.classList.add('dsh-focus-group');
      focusIO.observe(n);
    });
  }

  // 8) 流体 Tab：检测 active / aria-selected，用 offset 计算指示器位置；FLIP 过渡交给 CSS
  const TAB_SEL = '.tabs,[role="tablist"]';
  function refreshTabs(root) {
    const groups = [];
    if (root && root.nodeType === 1 && root.matches(TAB_SEL)) groups.push(root);
    if (root) groups.push(...$$(TAB_SEL, root));
    if (!root) groups.push(...$$(TAB_SEL));
    groups.forEach((g) => {
      const tabs = $$('.tab,[role="tab"]', g); if (!tabs.length) return;
      g.classList.add('dsh-tabs');
      let ind = $('.dsh-tab-indicator', g);
      if (!ind) { ind = D.createElement('span'); ind.className = 'dsh-tab-indicator'; ind.setAttribute('aria-hidden', 'true'); g.appendChild(ind); }
      const a = tabs.find((t) => t.classList.contains('active') || t.classList.contains('is-active') || t.getAttribute('aria-selected') === 'true') || tabs[0];
      const first = !g.classList.contains('dsh-tab-ready');
      if (first) ind.style.transition = 'none';
      ind.style.width = a.offsetWidth + 'px'; ind.style.height = a.offsetHeight + 'px';
      ind.style.transform = 'translate3d(' + a.offsetLeft + 'px,' + a.offsetTop + 'px,0)';
      if (first) { void ind.offsetWidth; ind.style.transition = ''; g.classList.add('dsh-tab-ready'); }
    });
  }
  function initTabs() {
    on(D, 'click', (e) => {
      const tab = e.target.closest && e.target.closest('.tab,[role="tab"]'); if (!tab) return;
      const group = tab.closest(TAB_SEL); if (group) RAF(() => refreshTabs(group));
    }, { passive: true });
    on(W, 'resize', () => RAF(() => refreshTabs()), { passive: true });
  }

  // 9) 液态滑块 + 弹性开关：只用 CSS 变量与 class，不重建原生控件
  function refreshRange(el) {
    if (!el || el.type !== 'range') return;
    const min = Number(el.min) || 0, max = Number(el.max) || 100;
    const p = max === min ? 0 : clamp((Number(el.value) - min) / (max - min) * 100, 0, 100);
    el.classList.add('dsh-range');
    el.style.setProperty('--dsh-range-progress', p + '%');
    el.style.setProperty('--dsh-range', p + '%');
  }
  function refreshRanges(root) { $$('input[type="range"]', root || D).forEach(refreshRange); }
  function initRanges() {
    on(D, 'input', (e) => { if (e.target && e.target.type === 'range') refreshRange(e.target); }, { passive: true });
    on(D, 'pointerdown', (e) => {
      const el = e.target; if (!el || el.type !== 'checkbox' || !isFine() || reducedMotion()) return;
      if (!el.matches('.switch,.toggle,.toggle-switch,[role="switch"]')) return;
      el.classList.add('dsh-elastic'); vibrate(8);
      setTimeout(() => el.classList.remove('dsh-elastic'), 280);
    }, { capture: true });
    refreshRanges();
  }

  // 10) 汉堡变叉：实际图标是 #i-menu，用 SVG 交叉淡变 + 按钮 class 驱动 CSS 两线变叉
  function initBurger() {
    const drawer = $('#appDrawer');
    const buttons = $$('#navMenuBtn,#chatMenuBtn');
    if (!drawer || !buttons.length) return;
    const nav = $('#navMenuBtn'); if (nav) nav.classList.add('dsh-has-burger');
    const sync = () => {
      const open = drawer.dataset.open === 'true';
      D.body.classList.toggle('is-open', open);
      D.body.classList.toggle('dsh-drawer-open', open);
      buttons.forEach((b) => { b.classList.toggle('is-open', open); b.setAttribute('aria-expanded', open ? 'true' : 'false'); });
    };
    new MutationObserver(sync).observe(drawer, { attributes: true, attributeFilter: ['data-open', 'aria-hidden'] });
    sync();
  }

  // 11) 底部抽屉：仅移动端接管 .app-drawer，三个高度档位 + 速度吸附；桌面端保持原侧边抽屉
  function initDrawerSheet() {
    const drawer = $('#appDrawer'); if (!drawer) return;
    const mq = W.matchMedia ? matchMedia('(max-width: 900px)') : null;
    let grip = drawer.querySelector('.dsh-sheet-grip');
    if (!grip) { grip = D.createElement('div'); grip.className = 'dsh-sheet-grip'; grip.setAttribute('aria-hidden', 'true'); grip.innerHTML = '<span></span>'; drawer.insertBefore(grip, drawer.firstChild); }
    let drag = null, animTimer = 0;
    const mobile = () => !mq || mq.matches;
    const openNow = () => drawer.dataset.open === 'true';
    const height = () => drawer.getBoundingClientRect().height || 1;
    function apply(pct) {
      drawer.classList.add('dsh-sheet-dragging');
      drawer.style.setProperty('--dsh-sheet-y', clamp(pct, 0, 100) + '%');
    }
    function snapTo(pct) {
      drawer.classList.remove('dsh-sheet-dragging');
      drawer.style.transition = 'transform .45s ' + EASE;
      drawer.style.setProperty('--dsh-sheet-y', clamp(pct, 0, 100) + '%');
      clearTimeout(animTimer);
      animTimer = setTimeout(() => { drawer.style.transition = ''; }, 460);
    }
    function reset() {
      clearTimeout(animTimer); drawer.classList.remove('dsh-sheet-dragging');
      drawer.style.transition = ''; drawer.style.removeProperty('--dsh-sheet-y');
    }
    function sync() {
      if (!mobile()) { reset(); return; }
      if (openNow()) { if (!drag) snapTo(drawer.style.getPropertyValue('--dsh-sheet-y') ? parseFloat(drawer.style.getPropertyValue('--dsh-sheet-y')) : 55); }
      else reset();
    }
    new MutationObserver(sync).observe(drawer, { attributes: true, attributeFilter: ['data-open'] });
    if (mq) { if (mq.addEventListener) mq.addEventListener('change', sync); else if (mq.addListener) mq.addListener(sync); }
    function startDrag(e) {
      if (!mobile() || !openNow()) return;
      drag = { y0: e.clientY, start: parseFloat(drawer.style.getPropertyValue('--dsh-sheet-y')) || 55, lastY: e.clientY, lastT: now(), id: e.pointerId };
      drawer.style.transition = 'none'; drawer.classList.add('dsh-sheet-dragging');
      try { (e.currentTarget || grip).setPointerCapture(e.pointerId); } catch (err) {}
      e.preventDefault();
    }

    on(grip, 'pointerdown', startDrag, { passive: false });
    // 整条头部都可以下拉，不必非得捏住那根 4px 的小横条；按钮区域仍然让给点击。
    const head = drawer.querySelector('.app-drawer-head');
    if (head) {
      on(head, 'pointerdown', (e) => {
        if (e.target.closest && e.target.closest('button,a,input,label,.dsh-sheet-grip')) return;
        startDrag(e);
      }, { passive: false });
    }
    // move/up 挂在 document：即使指针捕获失败或手指滑出把手，也不会卡在拖拽态
    on(D, 'pointermove', (e) => {
      if (!drag || e.pointerId !== drag.id) return;
      const pct = drag.start + ((e.clientY - drag.y0) / height() * 100);
      drag.lastY = e.clientY; drag.lastT = now(); apply(pct); e.preventDefault();
    }, { passive: false });
    const end = (e) => {
      if (!drag || (e.pointerId !== undefined && e.pointerId !== drag.id)) return;
      const d = drag; drag = null;
      const vy = (e.clientY - d.lastY) / Math.max(16, now() - d.lastT);
      const current = parseFloat(drawer.style.getPropertyValue('--dsh-sheet-y')) || 0;
      const snaps = [0, 22, 55, 100]; let target = snaps.reduce((a, b) => Math.abs(b - current) < Math.abs(a - current) ? b : a, 0);
      if (vy > 0.55) target = snaps.find((s) => s > current + 2) ?? 100;
      if (vy < -0.55) target = snaps.slice().reverse().find((s) => s < current - 2) ?? 0;
      if (target >= 100 || current > 74) {
        drawer.style.transition = ''; drawer.style.removeProperty('--dsh-sheet-y');
        const close = $('#appDrawerClose'); if (close) close.click(); else drawer.dataset.open = 'false';
      } else snapTo(target);
    };
    on(D, 'pointerup', end); on(D, 'pointercancel', end);
    sync();
  }

  // 12) 按压回弹 / 触觉微缩：统一处理 .btn / .mode-card / .modal-btn，不阻止原点击
  const PRESS = '.btn-primary,.btn-ghost,.btn-icon,.mode-card,.toggle-btn,.modal-btn,.tab,.draw-card';
  let pressed = null;
  function initPress() {
    on(D, 'pointerdown', (e) => {
      if (e.button !== 0 || reducedMotion()) return;
      const el = e.target.closest && e.target.closest(PRESS);
      if (!el || el.disabled) return;
      if (pressed && pressed !== el) fxSpring(pressed, 'scale', 1, RET);
      pressed = el; stopKeys(el, ['scale']); fxSpring(el, 'scale', 0.96, { stiffness: 520, damping: 30 }); el.classList.add('dsh-pressed');
      if (e.pointerType === 'touch') {
        vibrate(5);
        if (el.animate) { try { el.animate([{ scale: 1 }, { scale: 0.985 }, { scale: 1 }], { duration: 120, easing: 'ease-out' }); } catch (err) {} }
      }
    }, { capture: true });
    const release = () => {
      if (!pressed) return;
      const el = pressed; pressed = null; el.classList.remove('dsh-pressed');
      stopKeys(el, ['scale']); fxSpring(el, 'scale', 1, { stiffness: 300, damping: 15 });
    };
    on(D, 'pointerup', release, { capture: true }); on(D, 'pointercancel', release, { capture: true });
    on(W, 'blur', release);
  }

  // 13) 磁吸 + 3D 视差：鼠标指针最多 6px、倾斜最多 5deg；触摸 / 减少动态关闭
  const MAG = '.btn-primary,.mode-card,[data-magnetic],.dsh-magnetic';
  const TILT = '.mode-card,[data-tilt],.dsh-tilt,.chat-panel,.draw-panel,.panel,.login-card,.calc-panel,.persona-card';
  let hoverEl = null, hoverRaf = 0, hoverRect = null;
  function tilt(el, enabled = true) { if (el) el.classList.toggle('dsh-tilt', !!enabled); }
  function magnetic(el, enabled = true) { if (el) el.classList.toggle('dsh-magnetic', !!enabled); }
  function initMagneticTilt() {
    const allowed = () => isFine() && !reducedMotion();
    const move = (el, e) => {
      if (!allowed()) return;
      const r = hoverRect || el.getBoundingClientRect(), s = state(el);
      const nxp = clamp((e.clientX - r.left) / (r.width || 1) * 2 - 1, -1, 1);
      const nyp = clamp((e.clientY - r.top) / (r.height || 1) * 2 - 1, -1, 1);
      if (el.matches(MAG)) { s.x = nxp * 6; s.y = nyp * 6; }
      if (el.matches(TILT)) { s.ry = nxp * 5; s.rx = -nyp * 5; }
      if (!hoverRaf) hoverRaf = RAF(() => { hoverRaf = 0; if (hoverEl) paint(hoverEl); });
    };
    const enter = (el, e) => {
      if (hoverEl && hoverEl !== el) releaseHover(hoverEl);
      hoverEl = el; state(el).hover = true; el.classList.add('dsh-hover');
      stopKeys(el, ['x', 'y', 'rx', 'ry']); hoverRect = el.getBoundingClientRect(); move(el, e);
    };
    on(D, 'pointermove', (e) => {
      if (!allowed()) { if (hoverEl) { releaseHover(hoverEl); hoverEl = null; } return; }
      const el = e.target.closest && e.target.closest(MAG + ',' + TILT);
      if (!el) { if (hoverEl) { releaseHover(hoverEl); hoverEl = null; hoverRect = null; } return; }
      if (el !== hoverEl) enter(el, e);
      else { if (!hoverRect || !hoverRect.width) hoverRect = el.getBoundingClientRect(); move(el, e); }
    }, { passive: true });
    on(D, 'pointerout', (e) => {
      if (!hoverEl) return;
      const to = e.relatedTarget;
      if (!to || !(hoverEl.contains(to) || hoverEl === to)) { releaseHover(hoverEl); hoverEl = null; hoverRect = null; }
    }, { passive: true });
    on(W, 'scroll', () => { if (hoverEl) { releaseHover(hoverEl); hoverEl = null; hoverRect = null; } }, { passive: true });
  }

  // 14) 水波 + 点击爆散：事件委托；粒子硬上限 80，动画结束自动移除
  function ensureRel(el) { if (!el) return; const st = getComputedStyle(el).position; if (st === 'static') el.classList.add('dsh-ripple-host'); }
  function ripple(el, x, y) {
    if (!el || reducedMotion()) return;
    ensureRel(el);
    const r = el.getBoundingClientRect(), cx = x == null ? r.width / 2 : x - r.left, cy = y == null ? r.height / 2 : y - r.top;
    const span = D.createElement('span'); span.className = 'dsh-ripple'; span.setAttribute('aria-hidden', 'true');
    span.style.left = cx + 'px'; span.style.top = cy + 'px'; span.style.setProperty('--dsh-ripple-size', Math.max(r.width, r.height) * 1.8 + 'px');
    el.appendChild(span); setTimeout(() => span.remove(), 620);
  }
  function burst(el, x, y) {
    if (!el || reducedMotion() || $$('.dsh-burst-p').length > 80) return;
    const r = el.getBoundingClientRect(), cx = x == null ? r.width / 2 : x - r.left, cy = y == null ? r.height / 2 : y - r.top;
    ensureRel(el);
    for (let i = 0; i < 10; i++) {
      const p = D.createElement('span'), a = (Math.PI * 2 * i) / 10 + Math.random() * .35, d = 18 + Math.random() * 26;
      p.className = 'dsh-burst-p'; p.setAttribute('aria-hidden', 'true');
      p.style.left = cx + 'px'; p.style.top = cy + 'px';
      p.style.setProperty('--dx', Math.cos(a) * d + 'px'); p.style.setProperty('--dy', Math.sin(a) * d + 'px');
      el.appendChild(p); setTimeout(() => p.remove(), 680);
    }
  }
  function initClicks() {
    on(D, 'click', (e) => {
      if (now() < suppressClickUntil) return;
      const t = e.target.closest && e.target.closest('.btn-primary,.btn-ghost,.btn-icon,.mode-card,.tab,[role="tab"],[data-ripple]');
      if (!t || t.disabled) return;
      ripple(t, e.clientX, e.clientY);
      if (t.matches('.btn-primary,[data-burst]')) burst(t, e.clientX, e.clientY);
    }, { passive: true, capture: true });
  }

  // 15) 物理碰撞 / 抽走：水平拖拽超过 80px 或速度 0.5px/ms 才抽走；取消时由弹簧回弹并抑制尾随 click
  const DISMISS = '.toast-item,.app-modal,[data-dismiss],.web-result-item,.calc-history-item';
  let dismissDrag = null;
  function resetDismiss(el) {
    el.classList.remove('dsh-dragging');
    el.style.transition = ''; el.style.transform = ''; el.style.opacity = ''; el.style.willChange = '';
  }
  function initDismissSwipe() {
    on(D, 'pointerdown', (e) => {
      if (e.button !== 0 || reducedMotion()) return;
      const el = e.target.closest && e.target.closest(DISMISS);
      if (!el || (e.target.closest && e.target.closest(NO_DRAG))) return;
      dismissDrag = { el, x0: e.clientX, y0: e.clientY, dx: 0, t0: now(), lastT: now(), id: e.pointerId, axis: null, w: el.getBoundingClientRect().width || 320 };
    });
    on(D, 'pointermove', (e) => {
      if (!dismissDrag || e.pointerId !== dismissDrag.id) return;
      const d = dismissDrag, dx = e.clientX - d.x0, dy = e.clientY - d.y0;
      if (!d.axis) {
        if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
        if (Math.abs(dx) <= Math.abs(dy) * 1.15) { dismissDrag = null; return; }
        d.axis = 'x'; d.el.classList.add('dsh-dragging');
        try { d.el.setPointerCapture(e.pointerId); } catch (err) {}
      }
      e.preventDefault();
      const max = d.w * 0.6, beyond = Math.max(0, Math.abs(dx) - max);
      d.dx = Math.sign(dx) * (Math.min(Math.abs(dx), max) + beyond * 0.18); // 边缘阻尼＝碰撞前的橡皮筋
      d.lastT = now();
      d.el.style.transform = 'translate3d(' + d.dx + 'px,0,0)';
      d.el.style.opacity = String(clamp(1 - Math.abs(d.dx) / (d.w * 1.15), 0.2, 1));
    }, { passive: false });
    const end = () => {
      if (!dismissDrag) return;
      const d = dismissDrag; dismissDrag = null; if (!d.axis) return;
      const vx = d.dx / Math.max(16, now() - d.t0);
      const dismiss = Math.abs(d.dx) > 80 || Math.abs(vx) > 0.5;
      if (dismiss) suppressClickUntil = now() + 280; // 仅真实抽走才吞尾随 click，取消不劫持下一次正常点击
      d.el.style.transition = 'none';
      if (dismiss) {
        const out = Math.sign(d.dx || 1) * (d.w + 60);
        spring({ stiffness: 260, damping: 28 }, d.dx, out, (v) => {
          d.el.style.transform = 'translate3d(' + v + 'px,0,0)';
          d.el.style.opacity = String(clamp(1 - Math.abs(v) / (d.w * 1.15), 0, 1));
        }, () => {
          if (d.el.classList.contains('app-modal')) {
            if (typeof W.closeAppModal === 'function') { try { W.closeAppModal(); } catch (e) {} }
            else { const bd = d.el.closest('.app-modal-backdrop'); if (bd) bd.classList.remove('active'); }
            resetDismiss(d.el);
          } else d.el.remove();
        });
      } else {
        spring({ stiffness: 320, damping: 26 }, d.dx, 0, (v) => {
          d.el.style.transform = 'translate3d(' + v + 'px,0,0)';
          d.el.style.opacity = String(clamp(1 - Math.abs(v) / (d.w * 1.15), 0.2, 1));
        }, () => resetDismiss(d.el));
      }
      vibrate(dismiss ? 12 : 4);
    };
    on(D, 'pointerup', end); on(D, 'pointercancel', end);
  }

  // 16) 成功勾选：inline SVG + stroke-dashoffset；同一容器内只保留一枚
  function success(el) {
    if (!el) return;
    el.classList.add('is-success');
    const old = $('.dsh-success-mark', el); if (old) old.remove();
    const ns = 'http://www.w3.org/2000/svg';
    const svg = D.createElementNS(ns, 'svg');
    svg.setAttribute('class', 'dsh-success-mark'); svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    const c = D.createElementNS(ns, 'circle');
    c.setAttribute('cx', '12'); c.setAttribute('cy', '12'); c.setAttribute('r', '10');
    c.setAttribute('fill', 'none'); c.setAttribute('stroke', 'currentColor'); c.setAttribute('stroke-width', '1.4');
    c.setAttribute('class', 'dsh-success-ring'); svg.appendChild(c);
    const p = D.createElementNS(ns, 'path');
    p.setAttribute('d', 'M 7 12.5 L 10.6 16 L 17.5 8.8');
    p.setAttribute('fill', 'none'); p.setAttribute('stroke', 'currentColor');
    p.setAttribute('stroke-width', '2'); p.setAttribute('stroke-linecap', 'round'); p.setAttribute('stroke-linejoin', 'round');
    p.setAttribute('class', 'dsh-success-check'); svg.appendChild(p);
    el.appendChild(svg); vibrate([8, 30, 8]);
    setTimeout(() => svg.remove(), 1800);
  }

  // 17) 骨架屏 API + fetch 包装：>250ms 才显示 #dsh-fetch-bar 与静态骨架条，完成即清理
  function skeleton(el, enabled) {
    if (!el) return;
    el.classList.toggle('is-skeleton', !!enabled);
    el.setAttribute('aria-busy', enabled ? 'true' : 'false');
  }
  let fetchCount = 0, fetchTimer = 0, fetchBar = null;
  function fetchLayer() {
    if (fetchBar) return fetchBar;
    fetchBar = D.createElement('div'); fetchBar.id = 'dsh-fetch-bar'; fetchBar.setAttribute('aria-hidden', 'true');
    D.body.appendChild(fetchBar); return fetchBar;
  }
  function fetchStart() {
    fetchCount++;
    clearTimeout(fetchTimer);
    fetchTimer = setTimeout(() => {
      if (!fetchCount) return;
      D.body.classList.add('dsh-fetching');
      fetchLayer().classList.add('active');
      const main = active() || D.body;
      let sk = $('#dsh-fetch-skeleton', main);
      if (!sk) { sk = D.createElement('div'); sk.id = 'dsh-fetch-skeleton'; sk.setAttribute('aria-hidden', 'true'); sk.innerHTML = '<i></i><i></i><i></i>'; main.appendChild(sk); }
      skeleton(sk, true);
    }, 250);
  }
  function fetchEnd() {
    fetchCount = Math.max(0, fetchCount - 1);
    if (fetchCount) return;
    clearTimeout(fetchTimer);
    D.body.classList.remove('dsh-fetching');
    if (fetchBar) fetchBar.classList.remove('active');
    const sk = $('#dsh-fetch-skeleton'); if (sk) { skeleton(sk, false); sk.remove(); }
  }
  function wrapFetch() {
    if (typeof W.fetch !== 'function' || W.fetch.__dshWrapped) return;
    const native = W.fetch;
    const wrapped = function (input, init) {
      const url = typeof input === 'string' ? input : (input && input.url) || '';
      const isApi = /\/(v1|api)\//.test(url) && !/\/(v1|api)\/health/.test(url);
      if (isApi) fetchStart();
      let p;
      try { p = native.apply(this, arguments); } catch (e) { if (isApi) fetchEnd(); throw e; }
      if (isApi) p.then(fetchEnd, fetchEnd);
      return p;
    };
    wrapped.__dshWrapped = true; W.fetch = wrapped;
  }

  // 18) 液态 blob + 卡片翻面 + DOM 自动增强 / 清理
  function initLiquid(root) {
    const hosts = []; if (root.nodeType === 1 && root.matches('.btn-primary,.avatar,#userAvatar,.avatar-lg')) hosts.push(root);
    hosts.push(...$$('.btn-primary,.avatar,#userAvatar,.avatar-lg', root));
    hosts.forEach((h) => { if (h.querySelector(':scope > .dsh-liquid')) return; h.classList.add('dsh-liquid-host'); const b = D.createElement('span'); b.className = 'dsh-liquid'; b.setAttribute('aria-hidden', 'true'); h.insertBefore(b, h.firstChild); });
  }
  function initFlip(root) {
    // 只对显式声明 data-flip 的元素启用翻面：模式卡片单击要进入视图，
    // 双击翻面会与导航冲突，因此不再自动绑定 .mode-card。
    if (reducedMotion()) return;
    const cards = []; if (root.nodeType === 1 && root.matches('[data-flip]')) cards.push(root);
    cards.push(...$$('[data-flip]', root));
    cards.forEach((c) => {
      if (c.__dshFlipBound) return; c.__dshFlipBound = true; c.classList.add('dsh-flip');
      if (!c.querySelector('.dsh-flip-back')) {
        const h = c.querySelector('h3,.mode-title'), p = c.querySelector('p,.mode-sub');
        const back = D.createElement('div'); back.className = 'dsh-flip-back';
        const kicker = D.createElement('span'); kicker.className = 'dsh-flip-kicker'; kicker.textContent = 'DETAIL';
        const title = D.createElement('h4'); title.textContent = h ? h.textContent : '详情';
        const desc = D.createElement('p'); desc.textContent = p ? p.textContent : '双击卡片返回。';
        const hint = D.createElement('span'); hint.className = 'dsh-flip-hint'; hint.textContent = '双击背面返回';
        back.appendChild(kicker); back.appendChild(title); back.appendChild(desc); back.appendChild(hint);
        c.appendChild(back);
      }
      c.addEventListener('dblclick', () => {
        const flipped = c.classList.toggle('is-flipped');
        fxSpring(c, 'flip', flipped ? 180 : 0, { stiffness: 170, damping: 22 });
        vibrate(6);
      }, { passive: true });
    });
  }
  function enhance(root) {
    if (!root || root.nodeType !== 1) return;
    ensureStyles(); enhanceType(root); enhanceStagger(root); enhanceFocus(root);
    initLiquid(root); initFlip(root);
    const mags = []; if (root.matches(MAG)) mags.push(root); mags.push(...$$(MAG, root)); mags.forEach((el) => el.classList.add('dsh-magnetic'));
    const tilts = []; if (root.matches(TILT)) tilts.push(root); tilts.push(...$$(TILT, root)); tilts.forEach((el) => el.classList.add('dsh-tilt'));
    const presses = []; if (root.matches(PRESS)) presses.push(root); presses.push(...$$(PRESS, root)); presses.forEach((el) => el.classList.add('dsh-pressable'));
    refreshTabs(root); refreshRanges(root);
  }
  function cleanup(root) {
    if (!root || root.nodeType !== 1) return;
    const nodes = [root, ...$$('.dsh-reveal,.dsh-focusable,.dsh-magnetic,.dsh-tilt', root)];
    nodes.forEach((n) => {
      if (revealIO) revealIO.unobserve(n); if (focusIO) focusIO.unobserve(n);
      if (FX.has(n)) { stopKeys(n, ['x', 'y', 'scale', 'rx', 'ry', 'flip']); FX.delete(n); }
    });
    if (hoverEl && root.contains(hoverEl)) hoverEl = null;
  }
  function autoSuccess(root) {
    if (!root || root.nodeType !== 1) return;
    if (root.matches('.toast-item.toast-success')) success(root);
    $$('.toast-item.toast-success', root).forEach(success);
  }
  function observeDOM() {
    const mo = new MutationObserver((ms) => {
      ms.forEach((m) => m.addedNodes.forEach((n) => { if (n.nodeType === 1) { enhance(n); autoSuccess(n); } }));
      ms.forEach((m) => m.removedNodes.forEach((n) => { if (n.nodeType === 1) cleanup(n); }));
    });
    mo.observe(D.body, { childList: true, subtree: true });
  }

  // 19) 点击抑制（仅在已完成的拖拽 / 滑动后吞掉尾随 click，不退化为全局拦截）
  function initClickSuppressor() {
    on(D, 'click', (e) => {
      if (now() < suppressClickUntil) { suppressClickUntil = 0; e.preventDefault(); e.stopPropagation(); }
    }, { capture: true });
  }

  // 20) 公开 API
  window.DSHMotion = {
    spring, success, skeleton,
    tilt(el, enabled) { tilt(el, enabled !== false); },
    magnetic(el, enabled) { magnetic(el, enabled !== false); },
    ripple, burst, reducedMotion
  };

  function boot() {
    if (booted) return; booted = true;
    ensureStyles(); enhance(D.body); animateType(active());
    $$('.toast-item.toast-success').forEach(success);
    initClickSuppressor(); initScroll(); initViews(); initTabs(); initRanges(); initBurger();
    initDrawerSheet(); initPress(); initMagneticTilt(); initClicks(); initViewSwipe(); initDismissSwipe();
    wrapFetch(); observeDOM();
    if (RMQ) {
      const onRM = () => {
        releaseAllHover(); hoverEl = null;
        $$('.dsh-pressable').forEach((el) => { stopKeys(el, ['x', 'y', 'scale', 'rx', 'ry', 'flip']); paint(el); });
        $$('.dsh-flip.is-flipped').forEach((el) => { el.classList.remove('is-flipped'); state(el).flip = 0; paint(el); });
      };
      if (RMQ.addEventListener) RMQ.addEventListener('change', onRM); else if (RMQ.addListener) RMQ.addListener(onRM);
    }
  }
  if (D.readyState === 'loading') D.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
