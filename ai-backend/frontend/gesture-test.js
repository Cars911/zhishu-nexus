/*!
 * 极客百宝箱 · 手势测试面板
 *
 * 复用 gesture.js 的 GestureController（MediaPipe Hands 通过 CDN 懒加载）：
 *   * 摄像头只在用户点「开启测试」后申请；
 *   * 手掌向左快速移动 -> window.history.back()
 *   * 手掌向右快速移动 -> history.forward()
 *   * 面板不发任何后端请求，视频帧只在本机 canvas 中处理。
 *
 * 这是实验性测试面板：手势不驱动业务状态，只做浏览器历史的前进 / 后退。
 */
(function (global) {
    'use strict';

    var SCRIPT_SRC = '/gesture.js';

    var state = {
        refs: null,
        controller: null,
        starting: false,
        stopping: false,
        runId: 0,
        scriptPromise: null,
        flashTimer: 0,
    };

    function byId(id) {
        return document.getElementById(id);
    }

    function collectRefs() {
        return {
            card: byId('geekGestureCard'),
            panel: byId('geekGesturePanel'),
            close: byId('geekGestureClose'),
            start: byId('geekGestureStart'),
            stop: byId('geekGestureStop'),
            status: byId('geekGestureStatus'),
            statusText: byId('geekGestureStatusText'),
            stage: byId('geekGestureStage'),
            video: byId('geekGestureVideo'),
            canvas: byId('geekGestureCanvas'),
            placeholderTitle: byId('geekGesturePlaceholderTitle'),
            placeholderText: byId('geekGesturePlaceholderText'),
            error: byId('geekGestureError'),
            last: byId('geekGestureLast'),
        };
    }

    function setStatus(tone, text) {
        var refs = state.refs;
        if (!refs || !refs.status) return;
        refs.status.dataset.tone = tone || 'idle';
        if (refs.statusText) refs.statusText.textContent = text || '';
    }

    function setStage(phase, title, detail) {
        var refs = state.refs;
        if (!refs || !refs.stage) return;
        refs.stage.dataset.state = phase || 'idle';
        if (refs.placeholderTitle) refs.placeholderTitle.textContent = title || '摄像头未开启';
        if (refs.placeholderText) refs.placeholderText.textContent = detail || '点击“开启测试”后才会申请权限';
    }

    function clearError() {
        var refs = state.refs;
        if (!refs || !refs.error) return;
        refs.error.hidden = true;
        refs.error.textContent = '';
    }

    function showError(message) {
        var refs = state.refs;
        if (!refs || !refs.error) return;
        refs.error.hidden = false;
        refs.error.textContent = message;
    }

    function setLast(text, tone) {
        var refs = state.refs;
        if (!refs || !refs.last) return;
        refs.last.textContent = text;
        refs.last.dataset.tone = tone || '';
    }

    function scheduleLastReset() {
        if (state.flashTimer) global.clearTimeout(state.flashTimer);
        state.flashTimer = global.setTimeout(function () {
            state.flashTimer = 0;
            if (state.controller && state.controller.running) {
                setLast('等待识别手势…');
            }
        }, 1400);
    }

    function setButtons() {
        var refs = state.refs;
        if (!refs) return;
        var running = !!state.controller && !!state.controller.running;
        if (refs.start) {
            refs.start.disabled = state.starting || running;
            refs.start.textContent = state.starting
                ? '正在开启…'
                : (running ? '测试进行中' : '开启测试');
        }
        if (refs.stop) refs.stop.disabled = !running;
        if (refs.close) refs.close.disabled = false;
    }

    /**
     * 把底层异常翻译成用户能执行的下一步，不把 DOMException / 堆栈直接丢给用户。
     */
    function friendlyCameraError(raw) {
        var message = String(raw || '');
        if (/NotAllowed|Permission|permission|denied|拒绝|未授权|授权/i.test(message)) {
            return '摄像头授权未通过。请在浏览器地址栏或系统隐私设置中允许摄像头，再点「开启测试」重试。';
        }
        if (/NotFound|NotFoundError|Requested device|device not found|没有找到|未找到/i.test(message)) {
            return '没有找到可用的摄像头。请连接摄像头，或换一台设备再试。';
        }
        if (/NotReadable|Could not start|in use|TrackStart|AbortError|占用|无法启动/i.test(message)) {
            return '摄像头暂时被占用或无法启动。请关闭其他正在使用摄像头的应用后再试。';
        }
        if (/Overconstrained|constraint|约束/i.test(message)) {
            return '当前摄像头不支持所需的分辨率。请换一个摄像头，或调整设备后再试。';
        }
        if (/Security|https|localhost|不支持摄像头|mediaDevices/i.test(message)) {
            return '当前页面无法访问摄像头。请使用 HTTPS 或 localhost 打开，并确认浏览器支持摄像头。';
        }
        if (/手势模型|模型脚本|手势脚本|脚本加载|CDN|Hands|网络/i.test(message)) {
            return 'MediaPipe Hands 模型加载失败，可能是网络或 CDN 暂时不可用。请检查网络后重试。';
        }
        return '摄像头没有启动成功。请检查摄像头权限与设备连接后重试。';
    }

    function loadGestureScript() {
        if (global.NexusGesture && typeof global.NexusGesture.GestureController === 'function') {
            return Promise.resolve(global.NexusGesture);
        }
        if (state.scriptPromise) return state.scriptPromise;

        state.scriptPromise = new Promise(function (resolve, reject) {
            var script = document.createElement('script');
            script.src = SCRIPT_SRC;
            script.async = true;
            script.setAttribute('data-nexus-gesture-test', '1');
            script.onload = function () {
                if (global.NexusGesture && typeof global.NexusGesture.GestureController === 'function') {
                    resolve(global.NexusGesture);
                    return;
                }
                reject(new Error('手势模块没有就绪'));
            };
            script.onerror = function () {
                reject(new Error('手势脚本加载失败'));
            };
            document.head.appendChild(script);
        }).catch(function (error) {
            state.scriptPromise = null;
            throw error;
        });

        return state.scriptPromise;
    }

    function handleState(next, info) {
        var refs = state.refs;
        if (!refs) return;

        if (next === 'starting') {
            setStatus('starting', '等待摄像头授权…');
            setStage('starting', '正在申请摄像头…', '请在浏览器弹窗中允许权限');
            setButtons();
            return;
        }

        if (next === 'active') {
            clearError();
            setStatus('active', '识别中 · 挥手试试');
            setStage('active', '摄像头已开启', '识别中');
            setLast('等待识别手势…');
            setButtons();
            return;
        }

        if (next === 'idle') {
            var stopped = state.stopping;
            state.stopping = false;
            if (!state.controller || !state.controller.running) {
                setStatus('idle', stopped ? '已停止，摄像头已释放' : '未开启');
                setStage('idle', '摄像头未开启', '点击“开启测试”后才会申请权限');
            }
            setButtons();
            return;
        }

        if (next === 'error') {
            // 底层 GestureController 已经在错误路径里 stop()；清掉它，下一次点按钮
            // 会创建全新的实例，避免复用已经 rejected 的模型 Promise。
            state.controller = null;
            setStatus('error', '启动失败');
            setStage('error', '无法启动手势测试', '检查摄像头权限或网络后重试');
            setButtons();
            if (info && info.message && state.refs.error && state.refs.error.hidden) {
                showError(friendlyCameraError(info.message));
            }
        }
    }

    function handleSwipe(result) {
        var direction = result && result.direction;
        if (!direction) return;

        if (direction === 'left') {
            setLast('识别到左挥 · 已调用 window.history.back()', 'active');
            // 用户要求的实验行为：左挥后退。
            window.history.back();
        } else if (direction === 'right') {
            setLast('识别到右挥 · 已调用 history.forward()', 'active');
            // 右挥前进；实际效果取决于当前页面是否还有前进记录。
            window.history.forward();
        }
        scheduleLastReset();
    }

    function stopCamera() {
        state.runId += 1;
        state.starting = false;
        state.stopping = true;
        clearError();

        if (state.controller) {
            try { state.controller.stop(); } catch (error) { /* 忽略关闭异常 */ }
            state.controller = null;
        }

        setStatus('idle', '已停止，摄像头已释放');
        setStage('idle', '摄像头未开启', '点击“开启测试”后才会申请权限');
        setLast('摄像头已关闭');
        setButtons();
    }

    async function startCamera() {
        var refs = state.refs;
        if (!refs || state.starting) return;

        if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== 'function') {
            clearError();
            setStatus('error', '摄像头不可用');
            setStage('error', '当前浏览器无法访问摄像头', '请使用 HTTPS 或 localhost 打开');
            showError('当前页面无法访问摄像头。请使用 HTTPS 或 localhost 打开，并确认浏览器支持摄像头。');
            setButtons();
            return;
        }

        var runId = ++state.runId;
        state.starting = true;
        state.stopping = false;
        clearError();
        setStatus('starting', '等待摄像头授权…');
        setStage('starting', '正在申请摄像头…', '请在浏览器弹窗中允许权限');
        setLast('正在加载 MediaPipe Hands…');
        setButtons();

        var controller = null;
        try {
            await loadGestureScript();
            if (runId !== state.runId) return;

            if (!global.NexusGesture || typeof global.NexusGesture.GestureController !== 'function') {
                throw new Error('手势模块没有就绪');
            }

            controller = new global.NexusGesture.GestureController({
                video: refs.video,
                canvas: refs.canvas,
                enableDraw: true,
                onState: handleState,
                onError: function (message) {
                    showError(friendlyCameraError(message));
                    setStatus('error', '启动失败');
                    setStage('error', '无法启动手势测试', '检查摄像头权限或网络后重试');
                },
                onSwipe: handleSwipe,
            });
            state.controller = controller;

            var started = await controller.start();
            if (runId !== state.runId) {
                try { await controller.stop(); } catch (error) { /* 忽略 */ }
                return;
            }
            if (!started) {
                // start() 的 onError / onState 已经更新 UI；这里只保证 controller 可重建。
                if (state.controller === controller) state.controller = null;
            }
        } catch (error) {
            if (runId !== state.runId) return;
            if (controller) {
                try { await controller.stop(); } catch (stopError) { /* 忽略 */ }
            }
            if (state.controller === controller) state.controller = null;
            showError(friendlyCameraError(error && error.message ? error.message : String(error)));
            setStatus('error', '启动失败');
            setStage('error', '无法启动手势测试', '检查摄像头权限或网络后重试');
        } finally {
            if (runId === state.runId) state.starting = false;
            setButtons();
        }
    }

    function openPanel() {
        var refs = state.refs;
        if (!refs || !refs.panel) return;
        refs.panel.hidden = false;
        if (refs.card) refs.card.setAttribute('aria-expanded', 'true');
        clearError();
        setStatus('idle', '未开启');
        setStage('idle', '摄像头未开启', '点击“开启测试”后才会申请权限');
        setLast('等待识别手势…');
        setButtons();
        try {
            refs.panel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        } catch (error) {
            /* 老浏览器不支持 options 时保持原位 */
        }
    }

    function closePanel() {
        var refs = state.refs;
        if (!refs || !refs.panel) return;
        stopCamera();
        refs.panel.hidden = true;
        if (refs.card) refs.card.setAttribute('aria-expanded', 'false');
    }

    function togglePanel() {
        var refs = state.refs;
        if (!refs || !refs.panel) return;
        if (refs.panel.hidden) openPanel();
        else closePanel();
    }

    function bind() {
        var refs = state.refs;
        if (!refs) return;
        if (refs.card) refs.card.addEventListener('click', togglePanel);
        if (refs.close) refs.close.addEventListener('click', closePanel);
        if (refs.start) refs.start.addEventListener('click', startCamera);
        if (refs.stop) refs.stop.addEventListener('click', stopCamera);

        document.addEventListener('visibilitychange', function () {
            if (document.hidden) stopCamera();
        });
        global.addEventListener('pagehide', stopCamera);

        // 工作台切走 / 进登录页时释放摄像头，避免后台占用。
        var view = byId('view-geek');
        if (view && typeof global.MutationObserver === 'function') {
            var observer = new global.MutationObserver(function () {
                if (!view.classList.contains('active')) stopCamera();
            });
            observer.observe(view, { attributes: true, attributeFilter: ['class'] });
        }
    }

    function init() {
        if (!byId('geekGesturePanel')) return;
        state.refs = collectRefs();
        if (!state.refs.card || !state.refs.panel) return;
        bind();
        setButtons();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init, { once: true });
    } else {
        init();
    }

    global.NexusGestureTest = {
        open: openPanel,
        close: closePanel,
        start: startCamera,
        stop: stopCamera,
        isActive: function () { return !!state.controller && state.controller.running; },
    };
})(window);
