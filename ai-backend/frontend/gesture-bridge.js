/*! 工作台手势翻页：把 gesture.js 接到「选择一种工作方式」的 11 个模块上。
 * 
 * 设计原则（对着用户的原话）：
 * * 摄像头**必须用户点一下才开**——工作台右上角的「手势翻页」按钮就是那次点击；
 * * 先让用户在演示页学会，再进实际场景：设置里开关打开后，工作台才会出现这个按钮；
 * * 关掉按钮 / 切走视图 / 页面隐藏时立刻释放摄像头；
 * * 手势只做「上一页 / 下一页」，真正的跳转仍由 app.js 的 activateMode 完成，
 *   防止这个小模块越权去改业务状态。 */

(function (global) {
    'use strict';

    var STATE = { controller: null, chip: null, panel: null, video: null, canvas: null, note: null, loading: false };

    function el(tag, cls, text) {
        var node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text) node.textContent = text;
        return node;
    }

    function ensurePanel() {
        if (STATE.panel) return STATE.panel;
        var panel = el('div', 'gesture-fab-panel');
        var head = el('div', 'gesture-fab-head');
        head.appendChild(el('span', 'gesture-fab-title', '手势翻页'));
        var close = el('button', 'gesture-fab-close', '关闭');
        close.type = 'button';
        close.setAttribute('aria-label', '关闭手势控制');
        head.appendChild(close);
        panel.appendChild(head);

        var video = document.createElement('video');
        video.muted = true;
        video.playsInline = true;
        video.setAttribute('playsinline', '');
        video.style.display = 'none';
        var canvas = el('canvas', 'gesture-fab-canvas');
        canvas.width = 220;
        canvas.height = 165;
        var note = el('p', 'gesture-fab-note', '正在申请摄像头…');
        panel.appendChild(video);
        panel.appendChild(canvas);
        panel.appendChild(note);
        document.body.appendChild(panel);

        close.addEventListener('click', function () { stop(); });

        STATE.panel = panel;
        STATE.video = video;
        STATE.canvas = canvas;
        STATE.note = note;
        return panel;
    }

    function setNote(text, tone) {
        if (!STATE.note) return;
        STATE.note.textContent = text;
        STATE.note.dataset.tone = tone || '';
    }

    function loadScript(src) {
        return new Promise(function (resolve, reject) {
            var existing = document.querySelector('script[data-nexus-gesture]');
            if (existing) { resolve(); return; }
            var script = document.createElement('script');
            script.src = src;
            script.async = true;
            script.setAttribute('data-nexus-gesture', '1');
            script.onload = function () { resolve(); };
            script.onerror = function () { reject(new Error('脚本加载失败')); };
            document.head.appendChild(script);
        });
    }

    function stop() {
        if (STATE.controller) {
            try { STATE.controller.stop(); } catch (e) {}
            STATE.controller = null;
        }
        if (STATE.panel) STATE.panel.classList.remove('is-open');
        if (STATE.chip) {
            STATE.chip.classList.remove('is-live');
            STATE.chip.setAttribute('aria-pressed', 'false');
            var label = STATE.chip.querySelector('.gesture-fab-label');
            if (label) label.textContent = '手势翻页';
        }
    }

    async function start() {
        if (STATE.controller) { stop(); return; }
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            global.NexusUI && global.NexusUI.toast ? global.NexusUI.toast('这个浏览器不支持摄像头', 'error') : null;
            return;
        }
        ensurePanel();
        STATE.panel.classList.add('is-open');
        STATE.chip.classList.add('is-live');
        STATE.chip.setAttribute('aria-pressed', 'true');
        var label = STATE.chip.querySelector('.gesture-fab-label');
        if (label) label.textContent = '手势运行中';
        setNote('正在加载手势模型…（首次约 10MB，只下一次）');

        try {
            await loadScript('/gesture.js');
        } catch (e) {
            setNote('手势脚本加载失败，检查网络后重试', 'error');
            stop();
            return;
        }
        var lib = global.NexusGesture;
        if (!lib || typeof lib.GestureController !== 'function') {
            setNote('手势模块没有就绪', 'error');
            stop();
            return;
        }

        STATE.controller = new lib.GestureController({
            video: STATE.video,
            canvas: STATE.canvas,
            enableDraw: true,
            onState: function (state, info) {
                if (state === 'active') {
                    setNote('识别中：手掌向左 / 向右快速一挥');
                } else if (state === 'starting') {
                    setNote('正在申请摄像头…');
                } else if (state === 'idle') {
                    setNote('已停止，摄像头已释放');
                } else if (state === 'error') {
                    setNote((info && info.message) || '手势识别出错', 'error');
                }
            },
            onError: function (error) {
                setNote((error && error.message) || '手势识别出错', 'error');
                stop();
            },
            onSwipe: function (result) {
                var direction = result && result.direction;
                if (!direction) return;
                if (STATE.note) {
                    setNote(direction === 'left' ? '识别到左挥 → 下一个' : '识别到右挥 → 上一个');
                    setTimeout(function () {
                        if (STATE.controller) setNote('识别中：手掌向左 / 向右快速一挥');
                    }, 1200);
                }
                document.dispatchEvent(new CustomEvent('nexus:gesture-swipe', { detail: result }));
            }
        });
        try {
            await STATE.controller.start();
        } catch (e) {
            setNote((e && e.message) || '摄像头启动失败', 'error');
            stop();
        }
    }

    function ensureChip() {
        if (STATE.chip) return STATE.chip;
        var host = document.querySelector('#view-modes .top-right')
            || document.querySelector('#view-modes .modes-head')
            || document.querySelector('#view-modes');
        if (!host) return null;
        var chip = el('button', 'gesture-fab');
        chip.type = 'button';
        chip.id = 'gestureFab';
        chip.setAttribute('aria-pressed', 'false');
        chip.innerHTML = '<svg class="icon icon-sm" aria-hidden="true"><use href="#i-camera"></use></svg>'
            + '<span class="gesture-fab-label">手势翻页</span>';
        chip.addEventListener('click', function () { start(); });
        host.appendChild(chip);
        STATE.chip = chip;
        return chip;
    }

    function mount() {
        if (!ensureChip()) return false;
        document.addEventListener('visibilitychange', function () {
            if (document.hidden) stop();
        });
        return true;
    }

    function unmount() {
        stop();
        if (STATE.chip && STATE.chip.parentNode) STATE.chip.parentNode.removeChild(STATE.chip);
        STATE.chip = null;
        if (STATE.panel && STATE.panel.parentNode) STATE.panel.parentNode.removeChild(STATE.panel);
        STATE.panel = null;
    }

    global.NexusGestureBridge = {
        mount: mount,
        unmount: unmount,
        start: start,
        stop: stop,
        isActive: function () { return !!STATE.controller; }
    };
})(window);
