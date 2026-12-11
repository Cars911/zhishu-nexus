/*!
 * 智枢 · 移动端适配层（mobile.js）
 * ------------------------------------------------------------------
 * 组成：
 *   1. computeViewport()     软键盘 / visualViewport 状态计算（纯函数）
 *   2. classifySwipe()       触摸滑动判定（纯函数，方向锁定 + 时长 + 距离）
 *   3. wechatUploadHint()    微信内置浏览器的文件上传提示（纯函数）
 *   4. install()             DOM 胶水：键盘避让、上传提示、导入弹窗下滑关闭
 *
 * 设计取舍：
 *   * 纯函数放前面，`node --test tests/mobile.test.mjs` 可零依赖直测；
 *   * 键盘避让不猜浏览器：以 visualViewport.height 为准收缩 body，并在
 *     iOS 自动滚动页面后把 scrollY 拉回 0，避免输入框停在键盘后面；
 *   * 触摸滑动只做「上滑不接管、下滑才拖拽」的方向锁，避免和内容滚动打架。
 *
 * 脚本需在 app.js 之前同步加载；DOM 就绪后才安装（依赖 app.js 的 showToast）。
 */
(function (root, factory) {
  'use strict';
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) {
    root.NexusMobile = api;
    // 浏览器里自动安装；Node 单测只 require 纯函数，不碰 DOM。
    if (root.document) {
      try { api.install(); } catch (e) { /* 安装失败不能拖垮主站脚本 */ }
    }
  }
})(typeof window !== 'undefined' ? window : null, function () {
  'use strict';

  var KEYBOARD_MIN_PX = 120;
  var SWIPE_MIN_PX = 56;
  var SWIPE_MAX_MS = 800;

  function toNumber(value, fallback) {
    var n = Number(value);
    return isFinite(n) ? n : fallback;
  }

  /**
   * 计算当前可视区域与软键盘状态。
   * @param {{innerHeight?:number, viewportHeight?:number, viewportOffsetTop?:number,
   *          baselineHeight?:number, threshold?:number}} input
   * @returns {{height:number, inset:number, offsetTop:number, keyboardOpen:boolean, baseline:number}}
   *   height      应作为 body 高度的可视高度（px）
   *   inset       键盘在布局视口底部占掉的高度（px），供 fixed 元素贴键盘上沿
   *   offsetTop   iOS 为了让输入框可见而滚动页面的偏移，键盘关闭时应为 0
   */
  function computeViewport(input) {
    var m = input || {};
    var inner = Math.max(0, toNumber(m.innerHeight, 0));
    var vv = Math.max(0, toNumber(m.viewportHeight, 0));
    var top = Math.max(0, toNumber(m.viewportOffsetTop, 0));
    var threshold = Math.max(40, toNumber(m.threshold, KEYBOARD_MIN_PX));

    // 没有 visualViewport（旧浏览器 / 测试环境）时退化为 innerHeight，永不误判键盘。
    if (vv <= 0) {
      return {
        height: Math.round(inner),
        inset: 0,
        offsetTop: 0,
        keyboardOpen: false,
        baseline: Math.round(inner),
      };
    }

    // baseline 记录「键盘未弹出时的最大高度」，Android 的 resizes-content
    // 会把 innerHeight 一起缩小，单看 innerHeight 差值会漏判。
    var base = Math.max(toNumber(m.baselineHeight, 0), inner, vv);
    var covered = base > 0 ? base - vv : 0;
    var keyboardOpen = covered > threshold;

    return {
      height: Math.round(vv),
      inset: keyboardOpen ? Math.round(Math.max(0, inner - vv - top)) : 0,
      offsetTop: keyboardOpen ? Math.round(top) : 0,
      keyboardOpen: keyboardOpen,
      baseline: Math.round(base),
    };
  }

  /**
   * 判定一次水平滑动。
   * @param {{dx:number, dy:number, duration:number,
   *          minDistance?:number, maxDuration?:number, axisRatio?:number}} input
   * @returns {'left'|'right'|null} left = 手指向左（内容向左翻），right = 手指向右
   */
  function classifySwipe(input) {
    var m = input || {};
    var dx = toNumber(m.dx, 0);
    var dy = toNumber(m.dy, 0);
    var ms = Math.max(0, toNumber(m.duration, 0));
    var minPx = Math.max(16, toNumber(m.minDistance, SWIPE_MIN_PX));
    var maxMs = Math.max(120, toNumber(m.maxDuration, SWIPE_MAX_MS));
    var ratio = Math.max(1, toNumber(m.axisRatio, 1.25));

    if (ms > maxMs) return null;
    if (Math.abs(dx) < minPx) return null;
    // 纵向分量必须明显小于横向，避免把「斜着滚动」当成翻页。
    if (Math.abs(dx) < Math.abs(dy) * ratio) return null;
    return dx < 0 ? 'left' : 'right';
  }

  /**
   * 微信内置浏览器的文件上传提示。
   * @param {string} ua navigator.userAgent
   * @returns {string} 非微信浏览器返回空串
   */
  function wechatUploadHint(ua) {
    var src = String(ua || '');
    if (!/MicroMessenger/i.test(src)) return '';
    if (/iPhone|iPad|iPod/i.test(src)) {
      return '微信内置浏览器不支持选择本地文件：请点右上角「···」，选择「在浏览器打开」后再上传。';
    }
    return '微信内置浏览器可能无法选择文件：若点击后没有反应，请点右上角「···」，选择「在浏览器打开」后再上传。';
  }

  // ---------------- 以下为 DOM 胶水（浏览器专用） ----------------

  function isTextField(el) {
    if (!el) return false;
    var tag = String(el.tagName || '').toLowerCase();
    if (tag === 'textarea') return true;
    if (tag !== 'input') return !!el.isContentEditable;
    var type = String(el.type || 'text').toLowerCase();
    return ['text', 'search', 'email', 'url', 'tel', 'password', 'number',
      'date', 'datetime-local', 'month', 'time', 'week'].indexOf(type) >= 0;
  }

  function scrollParentOf(el, doc) {
    var p = el && el.parentElement;
    while (p && p !== doc.body) {
      var style = null;
      try { style = window.getComputedStyle(p); } catch (e) { style = null; }
      if (style) {
        var oy = style.overflowY;
        if ((oy === 'auto' || oy === 'scroll') && p.scrollHeight > p.clientHeight + 1) return p;
      }
      p = p.parentElement;
    }
    return null;
  }

  function installViewport(doc, win) {
    var root = doc.documentElement;
    var body = doc.body;
    if (!root || !body) return null;

    var vv = win.visualViewport || null;
    var baseline = Math.max(win.innerHeight || 0, vv ? vv.height : 0);
    var rafId = 0;
    var lastOpen = false;
    var focusTimers = [];

    function metrics() {
      return computeViewport({
        innerHeight: win.innerHeight,
        viewportHeight: vv ? vv.height : win.innerHeight,
        viewportOffsetTop: vv ? vv.offsetTop : 0,
        baselineHeight: baseline,
      });
    }

    function apply() {
      rafId = 0;
      var state = metrics();

      if (state.keyboardOpen) {
        root.style.setProperty('--app-vh', state.height + 'px');
        root.style.setProperty('--kb-inset', state.inset + 'px');
        body.classList.add('kb-open');
      } else {
        root.style.removeProperty('--app-vh');
        root.style.removeProperty('--kb-inset');
        body.classList.remove('kb-open');
        // 键盘收起后 iOS 可能留下一段滚动偏移，直接拉回顶部。
        if ((win.scrollY || win.pageYOffset || 0) > 0) {
          try { win.scrollTo(0, 0); } catch (e) { /* 忽略 */ }
        }
      }

      if (state.keyboardOpen !== lastOpen) {
        lastOpen = state.keyboardOpen;
        try {
          win.dispatchEvent(new win.CustomEvent('nexus:keyboard', { detail: state }));
        } catch (e) { /* 忽略 */ }
        // 键盘吃掉消息区高度后，停留在底部的对话应该继续贴底（只跟随，不强制）。
        if (state.keyboardOpen) {
          win.setTimeout(function () {
            if (typeof win.scrollMessages === 'function') {
              try { win.scrollMessages(); } catch (e) { /* 忽略 */ }
            }
          }, 80);
        }
      }
    }

    function schedule() {
      if (!rafId && win.requestAnimationFrame) rafId = win.requestAnimationFrame(apply);
      else if (!rafId) apply();
    }

    // iOS 为了让输入框露出来会滚动布局视口；body 已收缩到可视高度后，
    // 再把 scrollY 按回 0，输入区才会稳稳贴在键盘上沿。
    function onViewportScroll() {
      var state = metrics();
      if (state.keyboardOpen && state.offsetTop > 0) {
        try { win.scrollTo(0, 0); } catch (e) { /* 忽略 */ }
      }
      schedule();
    }

    function onResize() {
      var inner = win.innerHeight || 0;
      if (inner > baseline) baseline = inner;
      schedule();
    }

    function onOrientation() {
      baseline = 0;
      win.setTimeout(function () {
        baseline = Math.max(win.innerHeight || 0, vv ? vv.height : 0);
        apply();
      }, 260);
    }

    function revealField(el) {
      if (!isTextField(el) || !metrics().keyboardOpen) return;
      var vh = metrics().height;
      var rect = el.getBoundingClientRect();
      if (!rect || (!rect.width && !rect.height)) return;
      var overflowBottom = rect.bottom - (vh - 8);
      var overflowTop = 8 - rect.top;
      if (overflowBottom <= 0 && overflowTop <= 0) return;
      var delta = overflowBottom > 0 ? overflowBottom + 16 : -overflowTop;
      var scroller = scrollParentOf(el, doc);
      if (scroller) {
        scroller.scrollTop += delta;
      } else {
        try { win.scrollBy(0, delta); } catch (e) { /* 忽略 */ }
      }
    }

    function onFocusIn(event) {
      var el = event.target;
      if (!isTextField(el)) return;
      focusTimers.forEach(function (t) { win.clearTimeout(t); });
      focusTimers = [
        win.setTimeout(function () { revealField(el); }, 280),
        win.setTimeout(function () { revealField(el); }, 560),
      ];
    }

    function onFocusOut() {
      focusTimers.forEach(function (t) { win.clearTimeout(t); });
      focusTimers = [];
      win.setTimeout(schedule, 120);
    }

    win.addEventListener('resize', onResize, { passive: true });
    win.addEventListener('orientationchange', onOrientation, { passive: true });
    if (vv) {
      vv.addEventListener('resize', schedule, { passive: true });
      vv.addEventListener('scroll', onViewportScroll, { passive: true });
    }
    doc.addEventListener('focusin', onFocusIn, true);
    doc.addEventListener('focusout', onFocusOut, true);

    apply();

    return {
      apply: apply,
      metrics: metrics,
      destroy: function () {
        win.removeEventListener('resize', onResize);
        win.removeEventListener('orientationchange', onOrientation);
        if (vv) {
          vv.removeEventListener('resize', schedule);
          vv.removeEventListener('scroll', onViewportScroll);
        }
        doc.removeEventListener('focusin', onFocusIn, true);
        doc.removeEventListener('focusout', onFocusOut, true);
      },
    };
  }

  function installWechatUploadGuard(doc, win) {
    var hint = wechatUploadHint(win.navigator && win.navigator.userAgent);
    if (!hint) return null;
    var lastToastAt = 0;

    function notify() {
      var now = Date.now();
      if (now - lastToastAt < 4000) return;
      lastToastAt = now;
      if (typeof win.showToast === 'function') {
        win.showToast(hint, 'warning', 5600);
      }
    }

    doc.addEventListener('click', function (event) {
      var target = event.target;
      if (!target || !target.closest) return;
      if (target.closest('input[type="file"]') || target.closest('label[for]') ||
          target.closest('.import-drop, .homework-file')) {
        notify();
      }
    }, true);

    function addTip(host, before) {
      if (!host || host.querySelector('.wechat-upload-tip')) return;
      var tip = doc.createElement('p');
      tip.className = 'wechat-upload-tip';
      tip.setAttribute('role', 'note');
      tip.textContent = hint;
      if (before && host.firstChild) host.insertBefore(tip, host.firstChild);
      else host.appendChild(tip);
    }

    var importPanel = doc.getElementById('importPanelFile');
    if (importPanel) addTip(importPanel, true);
    var homeworkLabel = doc.querySelector('#view-homework .homework-file');
    if (homeworkLabel && homeworkLabel.parentElement) addTip(homeworkLabel.parentElement, false);

    return { hint: hint };
  }

  function installImportSheetSwipe(doc, win) {
    var backdrop = doc.getElementById('importModalBackdrop');
    if (!backdrop) return null;
    var modal = backdrop.querySelector('.import-modal');
    var head = backdrop.querySelector('.import-modal-head');
    if (!modal || !head) return null;

    var drag = null;

    function isMobile() {
      try {
        return win.matchMedia('(max-width: 640px)').matches;
      } catch (e) {
        return (win.innerWidth || 0) <= 640;
      }
    }

    function canStart(target) {
      if (!isMobile() || backdrop.hidden) return false;
      if (target && target.closest && target.closest('button,a,input,textarea,label')) return false;
      return true;
    }

    function onDown(event) {
      if (!canStart(event.target)) return;
      drag = {
        id: event.pointerId,
        y0: event.clientY,
        t0: Date.now(),
        lastY: event.clientY,
        lastT: Date.now(),
        dy: 0,
        active: false,
      };
      try { head.setPointerCapture(event.pointerId); } catch (e) { /* 忽略 */ }
    }

    function onMove(event) {
      if (!drag || event.pointerId !== drag.id) return;
      var dy = event.clientY - drag.y0;
      drag.lastY = event.clientY;
      drag.lastT = Date.now();

      if (!drag.active) {
        if (Math.abs(dy) < 8) return;
        // 上滑不接管：把滚动留给弹窗内容，只有下拉才是「关弹窗」。
        if (dy < 0) { drag = null; return; }
        drag.active = true;
        modal.classList.add('is-sheet-dragging');
      }

      event.preventDefault();
      drag.prevY = drag.lastY;
      drag.prevT = drag.lastT;
      drag.dy = Math.max(0, dy);
      modal.style.transform = 'translate3d(0,' + drag.dy + 'px,0)';
      modal.style.opacity = String(Math.max(.6, 1 - drag.dy / 520));
    }

    function finish(event) {
      if (!drag || (event.pointerId !== undefined && event.pointerId !== drag.id)) return;
      var d = drag;
      drag = null;
      if (!d.active) return;

      var vy = (d.lastY - (d.prevY || d.lastY)) / Math.max(16, d.lastT - (d.prevT || d.lastT - 16));
      var dismiss = d.dy > 96 || vy > .5;
      modal.classList.remove('is-sheet-dragging');
      modal.style.transition = 'transform .24s ease, opacity .24s ease';

      if (dismiss) {
        modal.style.transform = 'translate3d(0,110%,0)';
        modal.style.opacity = '0';
        win.setTimeout(function () {
          var close = doc.getElementById('importModalClose');
          if (close) close.click();
          modal.style.transition = '';
          modal.style.transform = '';
          modal.style.opacity = '';
        }, 220);
      } else {
        modal.style.transform = '';
        modal.style.opacity = '';
        win.setTimeout(function () { modal.style.transition = ''; }, 260);
      }
    }

    head.addEventListener('pointerdown', onDown, { passive: true });
    head.addEventListener('pointermove', onMove, { passive: false });
    head.addEventListener('pointerup', finish);
    head.addEventListener('pointercancel', finish);

    return {
      destroy: function () {
        head.removeEventListener('pointerdown', onDown);
        head.removeEventListener('pointermove', onMove);
        head.removeEventListener('pointerup', finish);
        head.removeEventListener('pointercancel', finish);
      },
    };
  }

  function install() {
    if (typeof window === 'undefined' || !window.document) return null;
    var doc = window.document;
    var booted = null;

    function boot() {
      if (booted) return booted;
      booted = {
        viewport: installViewport(doc, window),
        wechat: installWechatUploadGuard(doc, window),
        importSwipe: installImportSheetSwipe(doc, window),
      };
      return booted;
    }

    if (doc.readyState === 'loading') {
      doc.addEventListener('DOMContentLoaded', boot, { once: true });
      return { install: boot };
    }
    boot();
    return { install: boot };
  }

  var api = {
    KEYBOARD_MIN_PX: KEYBOARD_MIN_PX,
    SWIPE_MIN_PX: SWIPE_MIN_PX,
    SWIPE_MAX_MS: SWIPE_MAX_MS,
    computeViewport: computeViewport,
    classifySwipe: classifySwipe,
    wechatUploadHint: wechatUploadHint,
    isTextField: isTextField,
    install: install,
  };

  return api;
});
