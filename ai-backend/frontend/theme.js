/* ============================================================
   智枢 Nexus AI · 主题切换（原生 JS，零依赖，零 DOM 结构侵入）
   ------------------------------------------------------------
   用法：在 <head> 中同步引入 <script src="/theme.js"></script>，
        页面里任意元素加 [data-theme-toggle] 即成为切换按钮。
   规则：
     1. localStorage['theme'] 优先（'dark' | 'light'）；
     2. 没存过：桌面跟随 prefers-color-scheme；手机/平板默认浅色。
        部分手机浏览器（MIUI / 微信 WebView）在系统已是浅色时仍把
        prefers-color-scheme 报成 dark，若跟随它，用户会看到“切了浅色还是深色”；
     3. 切换只改 <html data-theme>，颜色全部交给 CSS 变量。
   本脚本在 CSS 之前执行，避免首屏闪白（FOUC）。
   ============================================================ */
(function () {
    'use strict';

    var KEY = 'theme';
    var root = document.documentElement;
    var mq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;

    // 图标使用 currentColor，不写死任何颜色
    var SUN = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ' +
        'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
        '<circle cx="12" cy="12" r="4"/>' +
        '<path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41' +
        'M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"/></svg>';
    var MOON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ' +
        'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
        '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>';

    function stored() {
        try {
            var v = localStorage.getItem(KEY);
            return (v === 'dark' || v === 'light') ? v : null;
        } catch (e) { return null; }
    }

    function systemTheme() {
        return (mq && mq.matches) ? 'dark' : 'light';
    }

    function mobileLike() {
        var ua = navigator.userAgent || '';
        if (/Android|iPhone|iPad|iPod|Mobile|HarmonyOS|Windows Phone/i.test(ua)) return true;
        // iPadOS 13+ 把自己伪装成 Macintosh，用触点数兜底
        return /Macintosh/i.test(ua) && (navigator.maxTouchPoints || 0) > 1;
    }

    function defaultTheme() {
        // 手机浏览器对 prefers-color-scheme 的实现并不可靠，站点默认浅色；
        // 用户真要深色，点一次切换按钮即可记住。
        return mobileLike() ? 'light' : systemTheme();
    }

    function current() {
        return root.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
    }

    // 移动端地址栏配色也取自 CSS 变量真源，脚本本身不写死任何颜色
    function syncMeta() {
        var meta = document.querySelector('meta[name="theme-color"]');
        var scheme = document.querySelector('meta[name="color-scheme"]');
        if (scheme) scheme.setAttribute('content', current() === 'dark' ? 'dark' : 'light');
        if (!meta) return;
        try {
            var bg = getComputedStyle(root).getPropertyValue('--bg-color').trim();
            if (bg) meta.setAttribute('content', bg);
        } catch (e) { /* 样式表未就绪时保留 HTML 里的默认值 */ }
    }

    function syncButtons() {
        var dark = current() === 'dark';
        var nodes = document.querySelectorAll('[data-theme-toggle]');
        for (var i = 0; i < nodes.length; i++) {
            var btn = nodes[i];
            if (!btn.dataset.themeReady) {
                btn.innerHTML =
                    '<span class="theme-ico theme-ico-sun">' + SUN + '</span>' +
                    '<span class="theme-ico theme-ico-moon">' + MOON + '</span>';
                btn.dataset.themeReady = '1';
                btn.addEventListener('click', function () {
                    apply(current() === 'dark' ? 'light' : 'dark', true);
                });
            }
            var label = dark ? '切换到浅色模式' : '切换到深色模式';
            btn.setAttribute('aria-label', label);
            btn.setAttribute('title', label);
            btn.setAttribute('aria-pressed', dark ? 'true' : 'false');
        }
    }

    function apply(theme, persist) {
        theme = (theme === 'dark') ? 'dark' : 'light';
        root.setAttribute('data-theme', theme);
        // 让原生控件（滚动条 / 表单 / 下拉）也跟随。
        // `only` 同时告诉手机浏览器的“强制深色”不要再次反色：
        // 否则部分 Android WebView / 微信 WebView 会在浅色页面上二度压暗。
        root.style.colorScheme = theme === 'dark' ? 'only dark' : 'only light';
        if (persist) {
            try { localStorage.setItem(KEY, theme); } catch (e) { /* 隐私模式忽略 */ }
        }
        syncMeta();
        syncButtons();
        try {
            window.dispatchEvent(new CustomEvent('themechange', { detail: { theme: theme } }));
        } catch (e) { /* 老浏览器忽略 */ }
    }

    // 供业务代码调用。放在首帧 apply 之前，避免某个页面组件在
    // syncButtons 抛错时连 window.NexusTheme 都拿不到。
    window.NexusTheme = {
        get: current,
        set: function (t) { apply(t, true); },
        toggle: function () { apply(current() === 'dark' ? 'light' : 'dark', true); }
    };

    // 首帧立即应用：localStorage > 手机默认浅色 / 桌面系统偏好
    apply(stored() || defaultTheme(), false);

    // 用户没有主动选择过、且桌面端，才跟随系统主题的实时变化
    if (mq) {
        var onChange = function () {
            if (!stored() && !mobileLike()) apply(systemTheme(), false);
        };
        if (mq.addEventListener) mq.addEventListener('change', onChange);
        else if (mq.addListener) mq.addListener(onChange);
    }

    // head 里同步执行时按钮还没解析出来，DOM 就绪后再绑定一次
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', function () { syncButtons(); syncMeta(); });
    } else {
        syncButtons();
        syncMeta();
    }

    // 供业务代码调用
    window.NexusTheme = {
        get: current,
        set: function (t) { apply(t, true); },
        toggle: function () { apply(current() === 'dark' ? 'light' : 'dark', true); }
    };
})();
