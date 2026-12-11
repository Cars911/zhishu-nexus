/* 门户页服务状态：只读探测 /health，不参与业务请求。 */
(function () {
    'use strict';

    const pill = document.getElementById('serviceStatusPill');
    const text = document.getElementById('serviceStatusText');
    if (!pill || !text) return;

    let generation = 0;
    let timer = 0;
    let hasState = false;

    function setState(tone, label) {
        pill.dataset.tone = tone;
        text.textContent = label;
        hasState = true;
    }

    function schedule() {
        window.clearTimeout(timer);
        timer = window.setTimeout(check, 60000);
    }

    async function check() {
        const current = ++generation;
        if (!hasState) setState('pending', '正在检查服务状态…');

        const controller = typeof AbortController === 'function' ? new AbortController() : null;
        const timeout = window.setTimeout(() => {
            if (controller) controller.abort();
        }, 5000);

        try {
            const response = await fetch('/health', {
                method: 'GET',
                credentials: 'same-origin',
                cache: 'no-store',
                headers: { Accept: 'application/json' },
                signal: controller ? controller.signal : undefined
            });
            const payload = await response.json().catch(() => ({}));
            if (current !== generation) return;

            if (response.ok && (payload.status === 'ok' || payload.status === 'healthy')) {
                setState('ok', '服务运行正常');
            } else {
                setState('warn', response.status === 503 ? '部分服务异常' : '服务状态异常');
            }
        } catch (error) {
            if (current !== generation) return;
            setState('down', '服务暂不可用');
        } finally {
            window.clearTimeout(timeout);
            if (current === generation) schedule();
        }
    }

    document.addEventListener('visibilitychange', function () {
        if (!document.hidden) check();
    });
    window.addEventListener('online', check);

    check();
})();
