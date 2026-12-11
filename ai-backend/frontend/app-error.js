/* 全局异常边界（Error Boundary）：网络断开 / JSON 解析失败 / 未捕获异常时，
   不抛浏览器默认报错白屏，而是优雅弹出提示卡片。零依赖，不引用 app.js 全局。 */
(() => {
    'use strict';

    const genericMessage = '系统开小差了，请刷新页面重试';
    const originalFetch = window.fetch.bind(window);
    let lastReport = '';
    let lastReportAt = 0;

    const WARN_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><path d="M12 9v4"/><path d="M12 17h.01"/></svg>';
    const CLOSE_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>';

    function ensureNotice() {
        let notice = document.getElementById('project-error-notice');
        if (notice) return notice;
        notice = document.createElement('div');
        notice.id = 'project-error-notice';
        notice.className = 'app-error-notice';
        notice.setAttribute('role', 'alert');

        const icon = document.createElement('span');
        icon.className = 'icon';
        icon.innerHTML = WARN_SVG;

        const label = document.createElement('span');
        label.className = 'err-message';
        label.textContent = genericMessage;

        const reload = document.createElement('button');
        reload.type = 'button';
        reload.className = 'err-reload';
        reload.textContent = '重新加载';
        reload.onclick = () => location.reload();

        const close = document.createElement('button');
        close.type = 'button';
        close.className = 'err-close';
        close.innerHTML = CLOSE_SVG;
        close.setAttribute('aria-label', '关闭提示');
        close.onclick = () => notice.remove();

        notice.append(icon, label, reload, close);
        document.body.appendChild(notice);
        return notice;
    }

    async function safeJsonFromResponse(response) {
        try {
            const text = await response.clone().text();
            if (!text || !text.trim()) return {};
            const trimmed = text.trim();
            if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) {
                return { detail: trimmed.slice(0, 200) };
            }
            return JSON.parse(trimmed);
        } catch (e) {
            return { detail: '服务返回了非 JSON 内容，请稍后重试' };
        }
    }

    function reportProjectError(error, source) {
        const message = error instanceof Error ? error.message : String(error);
        const signature = `${source}:${message}`;
        const now = Date.now();
        if (signature === lastReport && now - lastReportAt < 5000) return;
        lastReport = signature;
        lastReportAt = now;

        try {
            ensureNotice();
        } catch (e) {
            return;
        }

        let token = '';
        try { token = localStorage.getItem('ai_gateway_token') || ''; } catch (e) {}
        void originalFetch('/v1/client/error', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                ...(token ? { Authorization: `Bearer ${token}` } : {}),
            },
            body: JSON.stringify({ message, stack: error instanceof Error ? error.stack || '' : '', source }),
            keepalive: true,
        }).catch(() => {});
    }

    function looksLikeJson(headers) {
        const ct = (headers && headers.get('content-type')) || '';
        return ct.includes('application/json');
    }

    function mount() {
        window.addEventListener('error', (event) => reportProjectError(event.error || event.message, 'window.error'));
        window.addEventListener('unhandledrejection', (event) => reportProjectError(event.reason, 'unhandledrejection'));
        window.reportProjectError = reportProjectError;

        window.fetch = async (...args) => {
            const path = String(args[0]);
            const isReportEndpoint = path.includes('/v1/client/error');
            try {
                const response = await originalFetch(...args);
                if (isReportEndpoint) return response;

                // 声明了 JSON 但正文解析不出来：按解析失败上报，避免上层白屏崩溃
                if (looksLikeJson(response.headers)) {
                    try {
                        const text = await response.clone().text();
                        if (text && text.trim()) JSON.parse(text);
                    } catch (e) {
                        reportProjectError(new Error('服务返回了非 JSON 内容，请稍后重试'), `json:${path}`);
                    }
                }

                if (response.status >= 500) {
                    const body = await safeJsonFromResponse(response);
                    const detail = body && typeof body === 'object' ? (body.detail || body.message || `HTTP ${response.status}`) : `HTTP ${response.status}`;
                    reportProjectError(new Error(detail), `api:${path}`);
                }
                return response;
            } catch (error) {
                if (!isReportEndpoint) reportProjectError(error, `network:${path}`);
                throw error;
            }
        };
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', mount);
    } else {
        mount();
    }
})();
