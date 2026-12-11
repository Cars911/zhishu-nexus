/* =========================================================================
   Copilot 智能侧边栏
   - 原生 fetch + SSE 解析（Authorization 走请求头，不把 token 放 URL）
   - approval_required 时暂停在面板内确认；同意 POST 唤醒，拒绝立即 abort
   - 不依赖任何第三方 UI 库；图标全部来自 lucide-icons.js
   ========================================================================= */
(function () {
    'use strict';

    const TOKEN_KEY = 'ai_gateway_token';
    const STREAM_URL = '/v1/agent/copilot';
    const APPROVE_URL = '/v1/agent/copilot/approve';

    const state = {
        open: false,
        running: false,
        controller: null,
        runSeq: 0,
        approval: null,
        approvalBusy: false,
        countdownTimer: null,
        countdownDeadline: 0,
        closeTimer: null,
        focusReturn: null,
        sawSummary: false,
        lastError: false,
        hadContent: false,
    };

    const $ = (id) => document.getElementById(id);

    let panel;
    let scrim;
    let launcher;
    let messages;
    let empty;
    let input;
    let sendBtn;
    let stopBtn;
    let modeSelect;
    let statusEl;
    let statusText;
    let clearBtn;
    let closeBtn;
    let approvalGate;
    let approvalTool;
    let approvalName;
    let approvalArgs;
    let approvalCountdown;
    let approvalError;
    let approveBtn;
    let rejectBtn;
    let topBtns;

    function getToken() {
        try { return localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { return ''; }
    }

    function esc(value) {
        return String(value == null ? '' : value).replace(/[&<>"']/g, (c) => ({
            '&': '&amp;',
            '<': '&lt;',
            '>': '&gt;',
            '"': '&quot;',
            "'": '&#39;'
        }[c]));
    }

    function icon(name, cls) {
        if (typeof window.NexusIcon === 'function') return window.NexusIcon(name, cls || 'icon');
        return '';
    }

    function renderMarkdown(text) {
        if (typeof window.renderMarkdown === 'function') {
            try { return window.renderMarkdown(text); } catch (e) { /* fall through */ }
        }
        return esc(text).replace(/\n/g, '<br>');
    }

    function toast(message, type) {
        if (typeof window.showToast === 'function') {
            try { window.showToast(message, type || 'info', 3600); } catch (e) { /* noop */ }
        }
    }

    function currentViewId() {
        const active = document.querySelector('.view.active');
        return active ? active.id : '';
    }

    function eligible() {
        const view = currentViewId();
        return !!getToken() && view !== 'view-login' && view !== 'view-register';
    }

    function setStatus(text, tone) {
        if (!statusEl || !statusText) return;
        statusText.textContent = text;
        statusEl.setAttribute('data-tone', tone || 'idle');
    }

    function setExpanded(value) {
        const v = value ? 'true' : 'false';
        [launcher].concat(topBtns || []).forEach((btn) => {
            if (btn) btn.setAttribute('aria-expanded', v);
        });
    }

    function syncLauncher() {
        if (!launcher) return;
        const canUse = eligible();
        launcher.hidden = !canUse || state.open;
        setExpanded(state.open);
        (topBtns || []).forEach((btn) => {
            if (btn) btn.disabled = !canUse;
        });
    }

    function setInert(value) {
        if (!panel) return;
        if (value) {
            panel.setAttribute('inert', '');
            try { panel.inert = true; } catch (e) { /* noop */ }
            panel.setAttribute('aria-hidden', 'true');
        } else {
            panel.removeAttribute('inert');
            try { panel.inert = false; } catch (e) { /* noop */ }
            panel.setAttribute('aria-hidden', 'false');
        }
    }

    function closeAppDrawer() {
        // 移动端抽屉 z-index 高于侧边栏；从抽屉入口打开 Copilot 时先收起抽屉，
        // 否则抽屉会盖住刚打开的面板。
        const drawer = document.getElementById('appDrawer');
        if (!drawer || drawer.dataset.open !== 'true') return;
        const backdrop = document.getElementById('appDrawerBackdrop');
        if (backdrop) backdrop.click();
    }

    function openPanel() {
        if (!eligible() || state.open) return;
        closeAppDrawer();
        state.focusReturn = document.activeElement;
        clearTimeout(state.closeTimer);
        state.open = true;
        panel.dataset.open = 'true';
        setInert(false);
        if (scrim) scrim.classList.add('active');
        syncLauncher();
        if (launcher) launcher.hidden = true;
        requestAnimationFrame(() => {
            if (state.approval) {
                if (rejectBtn) rejectBtn.focus();
            } else if (input) {
                input.focus();
            }
            if (messages) messages.scrollTop = messages.scrollHeight;
        });
    }

    function setOpenFalse() {
        state.open = false;
        panel.dataset.open = 'false';
        panel.setAttribute('aria-hidden', 'true');
        if (scrim) scrim.classList.remove('active');
        syncLauncher();
        clearTimeout(state.closeTimer);
        state.closeTimer = setTimeout(() => {
            if (!state.open) setInert(true);
        }, 260);
        if (state.focusReturn && typeof state.focusReturn.focus === 'function') {
            try { state.focusReturn.focus(); } catch (e) { /* noop */ }
        }
        state.focusReturn = null;
    }

    function closePanel() {
        if (!state.open) return;
        const hadApproval = !!state.approval;
        if (hadApproval) {
            // 面板关闭时不能把一个高危审批留在后台等待；先拒绝，再中止流。
            postDecision(false, true).catch(() => {});
        }
        if (state.running) stopCurrent(hadApproval ? '' : '侧边栏已关闭，任务已中止。');
        setOpenFalse();
    }

    // 顶部入口是切换按钮：打开后再次点击应收起侧栏，而不是静默无响应。
    function togglePanel() {
        if (state.open) closePanel();
        else openPanel();
    }

    function setBusy(running) {
        state.running = running;
        if (sendBtn) sendBtn.disabled = running;
        if (stopBtn) stopBtn.hidden = !running;
        if (modeSelect) modeSelect.disabled = running;
        if (clearBtn) clearBtn.disabled = running;
    }

    function scrollBottom() {
        if (!messages) return;
        messages.scrollTop = messages.scrollHeight;
    }

    function ensureMessagesVisible() {
        if (empty) empty.hidden = true;
    }

    function appendNode(node) {
        if (!messages || !node) return;
        ensureMessagesVisible();
        messages.appendChild(node);
        scrollBottom();
    }

    function appendNotice(text, tone) {
        const div = document.createElement('div');
        div.className = 'copilot-notice';
        if (tone) div.setAttribute('data-tone', tone);
        div.textContent = text;
        appendNode(div);
    }

    function appendUser(text) {
        const row = document.createElement('div');
        row.className = 'copilot-row copilot-row-user';
        row.innerHTML = '<div class="copilot-row-meta">你</div><div class="copilot-bubble copilot-bubble-user"></div>';
        row.querySelector('.copilot-bubble').textContent = text;
        appendNode(row);
    }

    function appendThought(text) {
        const row = document.createElement('div');
        row.className = 'copilot-row copilot-row-agent';
        row.innerHTML = '<div class="copilot-row-meta">思考</div><div class="copilot-thought"></div>';
        row.querySelector('.copilot-thought').textContent = text;
        appendNode(row);
    }

    function appendAction(evt) {
        const name = String(evt.tool_name || '');
        const label = String(evt.tool_label || name || '工具');
        const div = document.createElement('div');
        div.className = 'copilot-action';
        div.innerHTML = icon('zap', 'icon icon-sm') + '<span></span><code></code>';
        div.querySelector('span').textContent = evt.content || ('调用' + label);
        div.querySelector('code').textContent = name;
        appendNode(div);
    }

    function appendObservation(text, ok) {
        const div = document.createElement('div');
        div.className = 'copilot-observation';
        div.setAttribute('data-ok', ok ? 'true' : 'false');
        div.textContent = text;
        appendNode(div);
    }

    function appendContent(text) {
        state.hadContent = true;
        const row = document.createElement('div');
        row.className = 'copilot-row copilot-row-agent';
        row.innerHTML = '<div class="copilot-row-meta">Copilot</div><div class="copilot-bubble copilot-bubble-agent"></div>';
        const bubble = row.querySelector('.copilot-bubble');
        bubble.innerHTML = renderMarkdown(text);
        appendNode(row);
    }

    function appendError(text) {
        state.lastError = true;
        const row = document.createElement('div');
        row.className = 'copilot-row copilot-row-agent';
        row.innerHTML = '<div class="copilot-row-meta">执行失败</div><div class="copilot-bubble copilot-bubble-agent copilot-bubble-error"></div>';
        row.querySelector('.copilot-bubble').textContent = String(text || '执行出错');
        appendNode(row);
    }

    function appendSummary(evt) {
        const total = Number(evt.total_tools || 0);
        const used = Array.isArray(evt.tools_used) ? evt.tools_used.filter(Boolean) : [];
        const parts = [total > 0 ? '已执行 ' + total + ' 次工具' : '执行结束'];
        if (used.length) parts.push('工具：' + used.join('、'));
        appendNotice(parts.join(' · '), 'done');
        setStatus('完成', 'done');
    }

    function clearMessages() {
        if (!messages || state.running) return;
        messages.querySelectorAll('.copilot-row, .copilot-notice').forEach((node) => node.remove());
        if (empty) empty.hidden = false;
        setStatus('就绪', 'idle');
        if (input) input.focus();
    }

    // ---------------------------------------------------------------- SSE

    function parseEventBlock(block) {
        const lines = String(block || '').split(/\r?\n/);
        const data = [];
        for (const line of lines) {
            if (!line.startsWith('data:')) continue;
            data.push(line.slice(5).replace(/^ /, ''));
        }
        if (!data.length) return null;
        try { return JSON.parse(data.join('\n')); } catch (e) { return null; }
    }

    async function consumeStream(resp, signal) {
        if (!resp.body || typeof resp.body.getReader !== 'function') {
            throw new Error('当前浏览器不支持流式响应');
        }
        const reader = resp.body.getReader();
        const decoder = new TextDecoder('utf-8');
        let buffer = '';
        const sep = /\r?\n\r?\n/;

        const dispatch = (block) => {
            const evt = parseEventBlock(block);
            if (evt) handleEvent(evt);
        };

        while (true) {
            if (signal.aborted) {
                try { reader.cancel(); } catch (e) { /* noop */ }
                return;
            }
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            let match;
            while ((match = sep.exec(buffer))) {
                const block = buffer.slice(0, match.index);
                buffer = buffer.slice(match.index + match[0].length);
                dispatch(block);
            }
        }
        buffer += decoder.decode();
        if (buffer.trim()) dispatch(buffer);
    }

    function handleEvent(evt) {
        switch (evt.type) {
            case 'thought':
                if (evt.content) appendThought(String(evt.content));
                break;
            case 'action':
                appendAction(evt);
                break;
            case 'approval_required':
                showApproval(evt);
                break;
            case 'observation':
                appendObservation(String(evt.content || ''), evt.ok !== false);
                break;
            case 'content':
                if (evt.content) appendContent(String(evt.content));
                break;
            case 'error':
                // 服务端已经用 error 明确终止本次执行，不再追加“未收到完成标记”。
                state.sawSummary = true;
                appendError(String(evt.content || '执行出错'));
                break;
            case 'summary':
                state.sawSummary = true;
                appendSummary(evt);
                break;
            default:
                break;
        }
    }

    function prettyArgs(raw) {
        if (raw == null) return '{}';
        if (typeof raw === 'object') {
            try { return JSON.stringify(raw, null, 2); } catch (e) { return String(raw); }
        }
        const text = String(raw);
        try { return JSON.stringify(JSON.parse(text), null, 2); } catch (e) { return text; }
    }

    // ---------------------------------------------------------------- 审批

    function stopCountdown() {
        if (state.countdownTimer) {
            clearInterval(state.countdownTimer);
            state.countdownTimer = null;
        }
    }

    function hideApproval() {
        stopCountdown();
        if (!approvalGate) return;
        approvalGate.hidden = true;
        if (approvalError) {
            approvalError.hidden = true;
            approvalError.textContent = '';
        }
        if (approveBtn) approveBtn.disabled = false;
        if (rejectBtn) rejectBtn.disabled = false;
        state.approvalBusy = false;
    }

    function clearApproval() {
        state.approval = null;
        hideApproval();
    }

    function startCountdown(seconds) {
        stopCountdown();
        const total = Math.max(1, Number(seconds) || 60);
        state.countdownDeadline = Date.now() + total * 1000;
        const tick = () => {
            const remaining = Math.max(0, Math.ceil((state.countdownDeadline - Date.now()) / 1000));
            if (approvalCountdown) approvalCountdown.textContent = String(remaining);
            if (remaining <= 0) {
                stopCountdown();
                if (state.approval) {
                    state.approval = null;
                    hideApproval();
                    appendNotice('审批等待超时，后端将按拒绝处理。', 'error');
                    setStatus('等待超时', 'error');
                }
            }
        };
        tick();
        state.countdownTimer = setInterval(tick, 250);
    }

    function showApproval(evt) {
        const taskId = String(evt.task_id || '');
        if (!taskId) {
            appendError('审批事件缺少 task_id，已停止本次执行。');
            stopCurrent('');
            return;
        }
        if (!state.open) openPanel();
        state.approval = {
            taskId: taskId,
            toolName: String(evt.tool_name || ''),
            toolLabel: String(evt.tool_label || evt.tool_name || '未知工具'),
            args: evt.args,
            timeout: Number(evt.timeout) || 60,
        };
        const toolText = state.approval.toolLabel;
        if (approvalTool) approvalTool.textContent = toolText;
        if (approvalName) approvalName.textContent = state.approval.toolName || '未知';
        if (approvalArgs) approvalArgs.textContent = prettyArgs(state.approval.args);
        if (approvalError) {
            approvalError.hidden = true;
            approvalError.textContent = '';
        }
        if (approvalGate) approvalGate.hidden = false;
        if (approveBtn) approveBtn.disabled = false;
        if (rejectBtn) rejectBtn.disabled = false;
        state.approvalBusy = false;
        setStatus('等待批准', 'approval');
        startCountdown(state.approval.timeout);
        setTimeout(() => { if (rejectBtn && state.approval) rejectBtn.focus(); }, 40);
        scrollBottom();
    }

    function setApprovalBusy(busy) {
        state.approvalBusy = busy;
        if (approveBtn) approveBtn.disabled = busy;
        if (rejectBtn) rejectBtn.disabled = busy;
    }

    async function postDecision(approved, silent) {
        if (!state.approval || state.approvalBusy) return false;
        const approval = state.approval;
        setApprovalBusy(true);
        if (approvalError) {
            approvalError.hidden = true;
            approvalError.textContent = '';
        }
        try {
            const token = getToken();
            if (!token) throw new Error('登录状态已失效');
            const resp = await fetch(APPROVE_URL, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'Authorization': 'Bearer ' + token,
                },
                body: JSON.stringify({ task_id: approval.taskId, approved: !!approved }),
                cache: 'no-store',
            });
            if (!resp.ok) {
                let detail = resp.status === 404 ? '审批请求已过期' : '审批提交失败（HTTP ' + resp.status + '）';
                try {
                    const data = await resp.json();
                    if (data && data.detail) detail = String(data.detail);
                } catch (e) { /* noop */ }
                const err = new Error(detail);
                err.status = resp.status;
                throw err;
            }
            state.approval = null;
            hideApproval();
            if (approved) {
                appendNotice('已获得人工批准，继续执行。', 'done');
                setStatus('执行中', 'running');
            } else if (!silent) {
                appendNotice('已拒绝高危操作，正在中止任务。', 'error');
            }
            return true;
        } catch (err) {
            if (err && err.status === 404) {
                state.approval = null;
                hideApproval();
                appendNotice('审批请求已过期，任务将停止。', 'error');
                return false;
            }
            if (approvalError) {
                approvalError.textContent = String((err && err.message) || '审批提交失败，请重试。');
                approvalError.hidden = false;
            }
            setApprovalBusy(false);
            return false;
        }
    }

    async function approveCurrent() {
        if (!state.approval) return;
        await postDecision(true, false);
    }

    async function rejectCurrent() {
        if (!state.approval) return;
        // 先把拒绝请求发出去（不要 await），随后立刻 abort SSE。
        // 否则后端可能在 POST 返回前就继续跑完，用户会看到「拒绝了却还在执行」。
        const pending = postDecision(false, true);
        stopCurrent('已拒绝高危操作，任务已中止。');
        await pending.catch(() => {});
    }

    function stopCurrent(notice) {
        if (state.controller) {
            state.controller.abort();
            state.controller = null;
        }
        state.runSeq += 1;              // 让旧流的 finally 失效，避免覆盖新任务状态
        state.approval = null;
        hideApproval();
        setBusy(false);
        setStatus(notice ? '已停止' : '就绪', 'idle');
        if (notice) appendNotice(notice, 'error');
    }

    // ---------------------------------------------------------------- 发送

    function friendlyError(err) {
        if (!err) return '执行失败';
        if (err.name === 'AbortError') return '';
        return String(err.message || err).slice(0, 220) || '执行失败';
    }

    async function submit() {
        if (state.running) return;
        const text = String(input && input.value || '').trim();
        if (!text) return;
        const token = getToken();
        if (!token) {
            toast('请先登录后再使用 Copilot。', 'warning');
            return;
        }

        appendUser(text);
        input.value = '';
        autoGrow();
        state.sawSummary = false;
        state.lastError = false;
        state.hadContent = false;
        state.approval = null;
        hideApproval();
        setBusy(true);
        setStatus('执行中', 'running');

        const runId = ++state.runSeq;
        const controller = new AbortController();
        state.controller = controller;

        try {
            const params = new URLSearchParams({ query: text, mode: modeSelect ? modeSelect.value : 'smart' });
            const resp = await fetch(STREAM_URL + '?' + params.toString(), {
                method: 'GET',
                headers: {
                    'Accept': 'text/event-stream',
                    'Authorization': 'Bearer ' + token,
                    'Cache-Control': 'no-cache',
                },
                cache: 'no-store',
                signal: controller.signal,
            });
            if (!resp.ok) {
                if (resp.status === 401) {
                    if (typeof window.handleSessionExpired === 'function') window.handleSessionExpired();
                }
                let detail = '请求失败（HTTP ' + resp.status + '）';
                try {
                    const data = await resp.json();
                    if (data && data.detail) detail = String(data.detail);
                } catch (e) { /* noop */ }
                throw new Error(detail);
            }
            await consumeStream(resp, controller.signal);
            if (runId !== state.runSeq) return;
            if (!state.sawSummary) {
                appendNotice('流式连接结束，但未收到完成标记。', 'error');
                setStatus('连接结束', 'error');
            } else if (state.lastError) {
                setStatus('执行失败', 'error');
            } else {
                setStatus('完成', 'done');
            }
        } catch (err) {
            if (runId !== state.runSeq) return;
            if (controller.signal.aborted) return;
            const message = friendlyError(err);
            if (message) appendError(message);
            setStatus('执行失败', 'error');
            if (err && err.status === 401) {
                if (typeof window.handleSessionExpired === 'function') window.handleSessionExpired();
            }
        } finally {
            if (runId !== state.runSeq) return;
            if (state.controller === controller) state.controller = null;
            setBusy(false);
            if (!controller.signal.aborted && state.approval) {
                state.approval = null;
                hideApproval();
            }
            if (!controller.signal.aborted) {
                if (state.lastError) setStatus('执行失败', 'error');
                else if (state.sawSummary) setStatus('完成', 'done');
            }
        }
    }

    function autoGrow() {
        if (!input) return;
        input.style.height = 'auto';
        input.style.height = Math.min(input.scrollHeight || 26, 110) + 'px';
    }

    // ---------------------------------------------------------------- 键盘/焦点

    function trapApprovalFocus(event) {
        if (event.key !== 'Tab' || !state.approval) return;
        const buttons = [rejectBtn, approveBtn].filter(Boolean);
        if (!buttons.length) return;
        event.preventDefault();
        const index = buttons.indexOf(document.activeElement);
        const next = event.shiftKey
            ? buttons[(index <= 0 ? buttons.length : index) - 1]
            : buttons[(index + 1) % buttons.length];
        next.focus();
    }

    function onDocumentKeydown(event) {
        if (!state.open) return;
        if (state.approval) {
            if (event.key === 'Escape') {
                event.preventDefault();
                rejectCurrent();
            }
            return;
        }
        if (event.key === 'Escape') {
            event.preventDefault();
            closePanel();
        }
    }

    // ---------------------------------------------------------------- 初始化

    function bind() {
        panel = $('copilotPanel');
        scrim = $('copilotScrim');
        launcher = $('copilotLauncher');
        messages = $('copilotMessages');
        empty = $('copilotEmpty');
        input = $('copilotInput');
        sendBtn = $('copilotSend');
        stopBtn = $('copilotStop');
        modeSelect = $('copilotMode');
        statusEl = $('copilotStatus');
        statusText = $('copilotStatusText');
        clearBtn = $('copilotClear');
        closeBtn = $('copilotClose');
        approvalGate = $('copilotApproval');
        approvalTool = $('copilotApprovalTool');
        approvalName = $('copilotApprovalName');
        approvalArgs = $('copilotApprovalArgs');
        approvalCountdown = $('copilotApprovalCountdown');
        approvalError = $('copilotApprovalError');
        approveBtn = $('copilotApprove');
        rejectBtn = $('copilotReject');
        topBtns = [$('copilotTopBtn'), $('copilotChatBtn')];

        if (!panel || !launcher || !input || !messages) return;

        setInert(true);
        if (launcher) launcher.hidden = true;
        syncLauncher();

        launcher.addEventListener('click', openPanel);
        topBtns.forEach((btn) => {
            if (btn) btn.addEventListener('click', togglePanel);
        });
        const drawerBtn = $('copilotDrawerBtn');
        if (drawerBtn) {
            drawerBtn.addEventListener('click', () => {
                if (typeof window.closeDrawer === 'function') window.closeDrawer();
                openPanel();
            });
        }
        if (closeBtn) closeBtn.addEventListener('click', closePanel);
        if (clearBtn) clearBtn.addEventListener('click', clearMessages);
        if (scrim) scrim.addEventListener('click', closePanel);
        if (sendBtn) sendBtn.addEventListener('click', submit);
        if (stopBtn) {
            stopBtn.addEventListener('click', () => {
                if (state.approval) rejectCurrent();
                else stopCurrent('已停止当前任务。');
            });
        }
        if (approveBtn) approveBtn.addEventListener('click', approveCurrent);
        if (rejectBtn) rejectBtn.addEventListener('click', rejectCurrent);
        if (approvalGate) approvalGate.addEventListener('keydown', trapApprovalFocus);
        document.addEventListener('keydown', onDocumentKeydown);

        if (input) {
            input.addEventListener('input', autoGrow);
            input.addEventListener('keydown', (event) => {
                if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return;
                event.preventDefault();
                submit();
            });
        }
        document.querySelectorAll('[data-copilot-suggestion]').forEach((btn) => {
            btn.addEventListener('click', () => {
                if (state.running) return;
                input.value = btn.getAttribute('data-copilot-suggestion') || '';
                autoGrow();
                submit();
            });
        });

        // app.js 的 showView 会在每次切换视图后调用；这里再兜底同步一次初始状态。
        setTimeout(syncLauncher, 0);
    }

    window.NexusCopilot = {
        onViewChange: function (viewId) {
            syncLauncher();
            if (viewId === 'view-login' || viewId === 'view-register') {
                if (state.open) closePanel();
            }
        },
        open: openPanel,
        close: closePanel,
        isRunning: function () { return state.running; },
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', bind, { once: true });
    } else {
        bind();
    }
})();
