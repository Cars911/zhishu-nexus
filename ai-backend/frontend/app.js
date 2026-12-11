/* 主站业务逻辑：由 index.html 内联脚本抽出，同步加载，执行时机不变 */
        // ===== 工具函数 =====
        const $ = id => document.getElementById(id);
        const GAMES_HUB_URL = 'http://localhost:5174/games';
        const TOKEN_KEY = 'ai_gateway_token';
        const USER_KEY = 'ai_gateway_user';

        function getToken() { return localStorage.getItem(TOKEN_KEY); }
        function setToken(t) { localStorage.setItem(TOKEN_KEY, t); }
        // 只清登录令牌，保留 USER_KEY 作为下次指纹 / PIN 解锁的账号提示。
        // USER_KEY 不是凭证，真正的校验仍由 WebAuthn 签名或 PIN 服务端完成。
        function clearToken() { localStorage.removeItem(TOKEN_KEY); }

        // 内联 SVG 图标引用（图标库在 body 顶部）
        function iconSvg(name, cls = 'icon') {
            return `<svg class="${cls}" aria-hidden="true"><use href="#${name}"></use></svg>`;
        }

        function escapeHtml(value) {
            return String(value ?? '').replace(/[&<>"']/g, c => ({
                '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
            }[c]));
        }

        // 只允许 http(s) 链接，避免搜索结果注入 javascript: URL
        function safeUrl(url) {
            try {
                const parsed = new URL(String(url), window.location.origin);
                return (parsed.protocol === 'http:' || parsed.protocol === 'https:') ? parsed.href : '';
            } catch (e) { return ''; }
        }

        // 按字素拆分，避免 emoji / 组合字符在流式动画里被拆坏。
        const graphemeSegmenter = (typeof Intl !== 'undefined' && Intl.Segmenter)
            ? new Intl.Segmenter('zh', { granularity: 'grapheme' })
            : null;
        function splitGraphemes(text) {
            const value = String(text ?? '');
            return graphemeSegmenter
                ? Array.from(graphemeSegmenter.segment(value), part => part.segment)
                : Array.from(value);
        }

        // 文件名截断：省略号放在扩展名前，类型一眼可辨。
        function truncateFileName(name, max = 24) {
            const raw = String(name ?? '');
            const limit = Math.max(5, Number(max) || 24);
            const chars = Array.from(raw);
            if (chars.length <= limit) return raw;

            const dot = raw.lastIndexOf('.');
            const hasExt = dot > 0 && dot < raw.length - 1;
            const ext = hasExt ? raw.slice(dot) : '';
            const extChars = Array.from(ext);
            const keep = limit - extChars.length - 1;
            if (keep < 1) return chars.slice(0, limit - 1).join('') + '…';

            const stem = hasExt ? raw.slice(0, dot) : raw;
            return Array.from(stem).slice(0, keep).join('') + '…' + ext;
        }

        // 中文输入法防误发：isComposing 内不发送，选词结束 500ms 内拦截回车。
        function installImeEnterGuard(input, send, cooldown = 500) {
            if (!input) return;
            let composing = false;
            let compositionEndedAt = -Infinity;

            input.addEventListener('compositionstart', () => { composing = true; });
            input.addEventListener('compositionend', () => {
                composing = false;
                compositionEndedAt = performance.now();
            });
            input.addEventListener('keydown', event => {
                if (event.key !== 'Enter' || event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return;
                if (event.isComposing || composing || event.keyCode === 229) return;

                if (performance.now() - compositionEndedAt < cooldown) {
                    event.preventDefault();
                    return;
                }
                event.preventDefault();
                send();
            }, true);
        }

        // 只把本次新增的末尾字符包成动画 span；不重排已有 Markdown 结构。
        function wrapStreamChars(bubble, count) {
            if (!bubble || count <= 0) return;
            if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;

            const walker = document.createTreeWalker(bubble, NodeFilter.SHOW_TEXT, {
                acceptNode(node) {
                    const parent = node.parentElement;
                    if (!parent || parent.closest('pre, code, script, style')) return NodeFilter.FILTER_REJECT;
                    return NodeFilter.FILTER_ACCEPT;
                }
            });
            const nodes = [];
            while (walker.nextNode()) nodes.push(walker.currentNode);
            let remaining = Math.min(80, Math.max(0, Number(count) || 0));

            for (let i = nodes.length - 1; i >= 0 && remaining > 0; i -= 1) {
                const node = nodes[i];
                const text = node.nodeValue || '';
                if (!text) continue;

                const units = splitGraphemes(text);
                const take = Math.min(remaining, units.length);
                const start = units.length - take;
                const prefix = units.slice(0, start).join('');
                const tail = units.slice(start).join('');
                const fragment = document.createDocumentFragment();

                if (prefix) fragment.appendChild(document.createTextNode(prefix));
                let index = 0;
                for (const unit of units.slice(start)) {
                    const span = document.createElement('span');
                    span.className = 'stream-char';
                    span.textContent = unit;
                    span.style.animationDelay = Math.min(index * 8, 160) + 'ms';
                    fragment.appendChild(span);
                    index += 1;
                }
                node.parentNode.replaceChild(fragment, node);
                remaining -= take;
            }
        }

        const VIEW_TITLES = {
            'view-login': '登录',
            'view-register': '注册',
            'view-modes': '工作台',
            'view-chat': '对话',
            'view-persona': '人设设置',
            'view-calculator': '计算器',
            'view-draw': '画图生成',
            'view-python': 'Python 编程',
            'view-game': '俄罗斯方块',
            'view-homework': '拍照搜题',
            'view-essay': '作文生成',
            'view-games': '游戏专区',
            'view-geek': '极客百宝箱'
        };
        function showView(id) {
            closeDrawer();
            document.querySelectorAll('.view').forEach(v => {
                const on = v.id === id;
                v.classList.toggle('active', on);
                v.setAttribute('aria-hidden', on ? 'false' : 'true');
            });
            const target = $(id);
            if (target) target.scrollTop = 0;
            document.title = `${VIEW_TITLES[id] || '智枢'} · 智枢`;
            // 聊天视图进入时滚到底部，其余视图回到顶部
            requestAnimationFrame(() => {
                const view = $(id);
                if (!view) return;
                const messages = view.querySelector('.messages');
                if (messages) { messages.scrollTop = messages.scrollHeight; return; }
                view.querySelectorAll('.modes-scroll, .draw-main, .feature-main, .python-main, .game-main, .persona-setup, .geek-widget-extra')
                    .forEach(el => { el.scrollTop = 0; });
            });
            // 智枢Agent侧边栏按登录态/当前视图显示或隐藏；copilot.js 可能尚未加载，做可选调用。
            if (window.NexusCopilot && typeof window.NexusCopilot.onViewChange === 'function') {
                try { window.NexusCopilot.onViewChange(id); } catch (e) { console.warn('智枢Agent视图同步失败:', e); }
            }
        }

        let sessionExpiryNotified = false;
        function handleSessionExpired() {
            if (sessionExpiryNotified) return;
            sessionExpiryNotified = true;
            clearToken();
            try { stopBroadcastStream(); } catch (e) {}
            showToast('登录状态已过期，请重新登录', 'warning', 4000);
            showView('view-login');
            initQuickUnlock();
            setTimeout(() => { sessionExpiryNotified = false; }, 4000);
        }

        // ===== 全局请求错误提示 =====
        // 后端契约（只读对接，不改后端）：
        //   429 → {detail, error, retry_after} + Retry-After 头（限流 / Token 配额）
        //   400 → {detail, error:"input_security_violation"} + X-Input-Guard: blocked
        // 命中后统一走优雅 Toast，调用方通过 WeakSet 判断「已提示」，不再写满屏红。
        const UX_TOASTED_RESPONSES = new WeakSet();
        let lastApiToast = { message: '', at: 0 };

        function wasApiToastHandled(resp) {
            try { return UX_TOASTED_RESPONSES.has(resp); } catch (e) { return false; }
        }

        // 这些状态码由全局 Toast 统一说明，调用方看 wasApiToastHandled() 就不再重复报错。
        // 413 请求体过大 / 502 上游异常 / 503 服务繁忙 / 504 超时 —— 用户至少要看到「为什么」。
        const API_TOAST_STATUSES = new Set([400, 413, 429, 502, 503, 504]);

        async function notifyApiStatus(resp) {
            if (!window.UxGuard || !API_TOAST_STATUSES.has(resp.status)) return false;
            let payload = {};
            try {
                // clone：绝不消费原始 body，调用方仍可 parseJsonResponse / 读 SSE
                const text = await resp.clone().text();
                if (text && text.trim()) payload = JSON.parse(text);
            } catch (e) { /* 非 JSON 错误体：按状态码给兜底文案 */ }
            const verdict = window.UxGuard.classifyApiError(resp.status, payload, resp.headers);
            if (!verdict.handled) return false;
            UX_TOASTED_RESPONSES.add(resp);
            const now = Date.now();
            // 一批并发请求同时被限流时只弹一次，避免 Toast 叠屏
            if (verdict.message === lastApiToast.message && now - lastApiToast.at < 1200) return true;
            lastApiToast = { message: verdict.message, at: now };
            try { showToast(verdict.message, verdict.type, 4200); } catch (e) { /* Toast 容器尚未就绪时不阻断请求 */ }
            return true;
        }

        async function api(path, opts = {}) {
            const headers = { ...(opts.headers || {}) };
            if (!headers['Content-Type'] && !(opts.body instanceof FormData)) headers['Content-Type'] = 'application/json';
            const token = getToken();
            if (token) headers['Authorization'] = `Bearer ${token}`;
            // BYOK 只附加到聊天接口，绝不把用户 Key 带到资料/设置等普通请求。
            if (window.NexusByok) {
                try {
                    Object.assign(headers, await window.NexusByok.headersFor(path));
                } catch (e) {
                    console.warn('读取本机 API Key 失败，已回落平台通道:', e);
                }
            }
            const resp = await fetch(path, { ...opts, headers });
            if (resp.status === 401 && !/^\/v1\/auth\/(login|register|slide-config|slide-verify)/.test(path)) handleSessionExpired();
            await notifyApiStatus(resp);
            return resp;
        }

        async function parseJsonResponse(resp, fallbackMessage = '服务返回异常，请稍后重试') {
            const text = await resp.text();
            if (!text || !text.trim()) return {};
            try {
                return JSON.parse(text);
            } catch (e) {
                const trimmed = text.trim();
                throw new Error(trimmed.slice(0, 180) || fallbackMessage);
            }
        }

        // ===== Python 项目工作区 =====
        const starterPythonCode = 'print("Hello, World!")\nname = "my_first_project"\nprint(f"欢迎来到 {name}！")';
        let pythonProjects = [];
        let selectedPythonProjectId = null;

        function setPythonStatus(message, isError = false) {
            const status = $('pythonStatus');
            status.textContent = message;
            status.style.color = isError ? 'var(--red)' : 'var(--green)';
        }

        function selectPythonProject(project) {
            selectedPythonProjectId = project ? Number(project.project_id ?? project.id) : null;
            $('pythonProjectName').value = project ? project.name : 'my_first_project';
            $('pythonCode').value = project && project.code ? project.code : starterPythonCode;
            $('pythonProjectSelect').value = selectedPythonProjectId ? String(selectedPythonProjectId) : '';
            setPythonStatus(project ? `已打开项目：${project.name}` : '新项目尚未保存');
            renderPythonProjects();
        }

        function renderPythonProjects() {
            const select = $('pythonProjectSelect');
            const list = $('pythonProjectList');
            select.innerHTML = '<option value="">新建项目</option>' + pythonProjects.map(project => {
                const id = Number(project.project_id ?? project.id);
                return `<option value="${id}">${escapeHtml(project.name)}</option>`;
            }).join('');
            if (selectedPythonProjectId) select.value = String(selectedPythonProjectId);
            list.innerHTML = pythonProjects.length ? pythonProjects.map(project => {
                const id = Number(project.project_id ?? project.id);
                const active = id === selectedPythonProjectId ? ' active' : '';
                return `<button class="python-project-option${active}" type="button" data-project-id="${id}"><span>${escapeHtml(project.name)}</span><small>Python</small></button>`;
            }).join('') : '<p class="python-muted">还没有项目，保存后会显示在这里。</p>';
            list.querySelectorAll('[data-project-id]').forEach(button => {
                button.onclick = () => {
                    const project = pythonProjects.find(item => Number(item.project_id ?? item.id) === Number(button.dataset.projectId));
                    if (project) selectPythonProject(project);
                };
            });
        }

        async function loadPythonProjects() {
            setPythonStatus('正在加载项目…');
            try {
                const resp = await api('/v1/python/projects');
                const data = await resp.json();
                if (!resp.ok) throw new Error(data.detail || '项目列表加载失败');
                pythonProjects = Array.isArray(data.projects) ? data.projects : [];
                renderPythonProjects();
                const current = pythonProjects.find(project => Number(project.project_id ?? project.id) === selectedPythonProjectId);
                selectPythonProject(current || pythonProjects[0] || null);
            } catch (error) {
                pythonProjects = [];
                renderPythonProjects();
                setPythonStatus(error.message || '项目加载失败，请重试', true);
            }
        }

        async function openPythonWorkspace() {
            showView('view-python');
            await loadPythonProjects();
            const onboardKey = `ai_gateway_python_onboard_${localStorage.getItem(USER_KEY) || 'user'}`;
            if (localStorage.getItem(onboardKey)) return;
            const guide = $('pythonGuide');
            guide.hidden = false;
            guide.textContent = '第一步：创建项目。第二步：在代码区写下 print("Hello, World!")。第三步：点击“创建并保存项目”，代码就会保存到你的账号。AI 正在补充个性化建议…';
            try {
                const resp = await api('/v1/python/onboard', { method: 'POST', body: JSON.stringify({ language: 'python' }), signal: AbortSignal.timeout(30000) });
                const data = await resp.json();
                if (!resp.ok) throw new Error(data.detail || '引导暂时不可用');
                if (!data.guide || String(data.guide).startsWith('[错误]')) throw new Error('AI 引导暂时不可用');
                guide.textContent = data.guide;
                localStorage.setItem(onboardKey, 'done');
            } catch (error) {
                guide.textContent = '第一步：创建项目。第二步：在代码区写下 print("Hello, World!")。第三步：点击“创建并保存项目”，代码就会保存到你的账号。';
                localStorage.setItem(onboardKey, 'done');
                setPythonStatus('已显示基础引导；AI 个性化引导暂时不可用', true);
            }
        }

        async function savePythonProject() {
            const name = $('pythonProjectName').value.trim() || 'my_first_project';
            const payload = {
                name,
                language: 'python',
                code: $('pythonCode').value,
                description: '我的 Python 项目'
            };
            const isUpdate = selectedPythonProjectId !== null;
            const path = isUpdate ? `/v1/python/projects/${selectedPythonProjectId}/save` : '/v1/python/projects';
            $('pythonSaveBtn').disabled = true;
            setPythonStatus('正在保存到服务器…');
            try {
                const resp = await api(path, { method: 'POST', body: JSON.stringify(payload) });
                const data = await resp.json();
                if (!resp.ok) throw new Error(data.detail || '保存失败');
                const saved = { ...data, project_id: Number(data.project_id ?? data.id) };
                pythonProjects = [saved, ...pythonProjects.filter(project => Number(project.project_id ?? project.id) !== saved.project_id)];
                selectedPythonProjectId = saved.project_id;
                $('pythonProjectName').value = saved.name;
                renderPythonProjects();
                setPythonStatus('项目已保存到服务器');
            } catch (error) {
                setPythonStatus(error.message || '保存失败，请检查网络后重试', true);
            } finally {
                $('pythonSaveBtn').disabled = false;
            }
        }

        $('pythonSaveBtn').onclick = savePythonProject;
        $('pythonNewBtn').onclick = () => selectPythonProject(null);
        $('pythonProjectSelect').onchange = event => {
            const project = pythonProjects.find(item => Number(item.project_id ?? item.id) === Number(event.target.value));
            selectPythonProject(project || null);
        };

        // Python executes in a worker so slow or infinite loops cannot freeze the UI.
        let pythonWorker = null;
        let pythonRunId = 0;
        let pythonLoadTimer = null;
        let pythonExecutionTimer = null;

        function stopPythonWorker() {
            clearTimeout(pythonLoadTimer);
            clearTimeout(pythonExecutionTimer);
            if (pythonWorker) pythonWorker.terminate();
            pythonWorker = null;
        }

        function setPythonRunLabel(text) {
            const label = $('pythonRunLabel');
            if (label) label.textContent = text;
        }

        function runPythonCode() {
            const runButton = $('pythonRunBtn');
            const outputPanel = $('pythonOutputPanel');
            const output = $('pythonOutput');
            const runId = ++pythonRunId;
            outputPanel.hidden = false;
            output.textContent = '首次运行会加载 Python 运行环境，请稍候…';
            runButton.disabled = true;
            runButton.setAttribute('aria-busy', 'true');
            setPythonRunLabel('正在启动…');

            if (!pythonWorker) pythonWorker = new Worker('/python_runner.js');
            pythonWorker.onmessage = event => {
                const data = event.data || {};
                if (data.id !== runId) return;
                if (data.type === 'loading') {
                    setPythonStatus('正在启动 Python 运行环境…');
                    pythonLoadTimer = setTimeout(() => {
                        stopPythonWorker();
                        output.textContent = 'Python 运行环境加载超时，请检查网络后重试。';
                        setPythonStatus('运行环境加载超时', true);
                        runButton.disabled = false;
                        runButton.setAttribute('aria-busy', 'false');
                        setPythonRunLabel('运行');
                    }, 90000);
                    return;
                }
                if (data.type === 'ready') {
                    clearTimeout(pythonLoadTimer);
                    output.textContent = '正在运行代码…';
                    setPythonStatus('Python 已启动，正在运行…');
                    setPythonRunLabel('运行中…');
                    pythonExecutionTimer = setTimeout(() => {
                        stopPythonWorker();
                        output.textContent = '程序运行超过 12 秒，已停止以保护页面。';
                        setPythonStatus('运行超时，已停止程序', true);
                        runButton.disabled = false;
                        runButton.setAttribute('aria-busy', 'false');
                        setPythonRunLabel('运行');
                    }, 12000);
                    return;
                }
                if (data.type === 'result') {
                    clearTimeout(pythonLoadTimer);
                    clearTimeout(pythonExecutionTimer);
                    output.textContent = data.output || '（程序已运行，没有输出）';
                    setPythonStatus(data.ok ? '运行完成' : '运行出错', !data.ok);
                    runButton.disabled = false;
                    runButton.setAttribute('aria-busy', 'false');
                    setPythonRunLabel('运行');
                }
            };
            pythonWorker.onerror = error => {
                stopPythonWorker();
                output.textContent = '无法启动 Python 运行环境，请刷新页面后重试。';
                setPythonStatus('Python 运行环境启动失败', true);
                runButton.disabled = false;
                runButton.setAttribute('aria-busy', 'false');
                setPythonRunLabel('运行');
                console.error('Python worker error:', error.message);
            };
            pythonWorker.postMessage({ id: runId, code: $('pythonCode').value });
        }

        $('pythonRunBtn').onclick = runPythonCode;

        // ===== Python AI 助手 =====
        function renderPythonMarkdown(text) {
            try {
                const html = window.marked ? window.marked.parse(String(text || '')) : escapeHtml(text).replace(/\n/g, '<br>');
                return sanitizeHtml(html);
            } catch (e) {
                return escapeHtml(text).replace(/\n/g, '<br>');
            }
        }

        function closePythonAiPanel() {
            $('pythonAiPanel').hidden = true;
            $('pythonAiToggle').setAttribute('aria-expanded', 'false');
        }

        function addPythonAiMessage(role, content, pending = false) {
            const message = document.createElement('article');
            message.className = `python-ai-message ${role}${pending ? ' pending' : ''}`;
            const bubble = document.createElement('div');
            bubble.className = 'python-ai-bubble';
            if (role === 'assistant') bubble.innerHTML = renderPythonMarkdown(content);
            else bubble.textContent = content;
            message.appendChild(bubble);

            if (role === 'assistant' && !pending) {
                decorateCodeBlocks(bubble);
                const codeBlock = String(content).match(/```(?:python|py)\s*\r?\n([\s\S]*?)```/i);
                if (codeBlock && codeBlock[1].trim()) {
                    const applyButton = document.createElement('button');
                    applyButton.className = 'python-ai-apply';
                    applyButton.type = 'button';
                    applyButton.textContent = '将代码写入编辑器';
                    applyButton.onclick = () => {
                        $('pythonCode').value = codeBlock[1].replace(/\r?\n$/, '');
                        setPythonStatus('AI 代码已写入编辑器，检查后点击“保存项目”');
                        closePythonAiPanel();
                    };
                    message.appendChild(applyButton);
                }
            }

            $('pythonAiMessages').appendChild(message);
            $('pythonAiMessages').scrollTop = $('pythonAiMessages').scrollHeight;
            return message;
        }

        let pythonAiBusy = false;
        async function askPythonAi(prompt) {
            if (!prompt || pythonAiBusy) return;
            pythonAiBusy = true;
            $('pythonAiSend').disabled = true;
            $('pythonAiSend').setAttribute('aria-busy', 'true');
            addPythonAiMessage('user', prompt);
            const pending = addPythonAiMessage('assistant', '正在阅读当前代码并思考…', true);
            const projectCode = $('pythonCode').value.slice(0, 12000);
            const message = [
                '你是一位耐心、准确的 Python 编程导师。请使用 Markdown 回答。',
                '用户问题或需求：', prompt,
                `当前项目：${$('pythonProjectName').value || 'my_first_project'}`,
                '当前 Python 代码：', '```python', projectCode, '```',
                '如果用户要求编写、修复或改进代码，请给出完整、可直接运行的 Python 代码，并使用 ```python 代码块。代码块外用简短中文说明。不要声称代码已经运行。'
            ].join('\n\n');

            try {
                const resp = await api('/v1/chat', {
                    method: 'POST',
                    body: JSON.stringify({ message, mode: 'work', deep_thinking: false })
                });
                const data = await parseJsonResponse(resp, 'AI 服务返回异常');
                if (!resp.ok) throw new Error(data.detail || 'AI 暂时无法回复，请稍后重试');
                pending.remove();
                addPythonAiMessage('assistant', data.reply || 'AI 返回了空回复，请重试。');
            } catch (error) {
                const bubble = pending.querySelector('.python-ai-bubble');
                bubble.classList.add('is-error');
                bubble.textContent = error.message || '网络错误，请稍后重试。';
            } finally {
                pythonAiBusy = false;
                $('pythonAiSend').disabled = false;
                $('pythonAiSend').setAttribute('aria-busy', 'false');
            }
        }

        $('pythonAiToggle').onclick = () => {
            $('pythonAiPanel').hidden = false;
            $('pythonAiToggle').setAttribute('aria-expanded', 'true');
            setTimeout(() => {
                if (window.matchMedia('(min-width: 641px)').matches) $('pythonAiInput').focus();
            }, 60);
        };
        $('pythonAiClose').onclick = closePythonAiPanel;
        $('pythonAiWriteBtn').onclick = () => askPythonAi('请根据我的项目目标，直接编写一份完整、适合初学者的 Python 代码。先询问我想实现什么功能；如果我已经在前文说明目标，就直接给出完整代码。');
        $('pythonAiForm').onsubmit = event => {
            event.preventDefault();
            const input = $('pythonAiInput');
            const prompt = input.value.trim();
            if (!prompt) return;
            input.value = '';
            askPythonAi(prompt);
        };
        $('pythonAiInput').onkeydown = event => {
            if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
                event.preventDefault();
                $('pythonAiForm').requestSubmit();
            }
        };

        // ===== 拍照搜题与作文生成 =====
        function renderFeatureMarkdown(text) {
            try {
                const html = window.marked ? window.marked.parse(String(text || '')) : escapeHtml(text || '').replace(/\n/g, '<br>');
                return sanitizeHtml(html);
            } catch (e) {
                return escapeHtml(text || '').replace(/\n/g, '<br>');
            }
        }

        function setFeatureStatus(id, message, isError = false) {
            const status = $(id);
            status.textContent = message;
            status.classList.toggle('error', isError);
        }

        let homeworkPreviewUrl = '';

        // ===== 拍照搜题：OCR 完全在浏览器端完成（Puter.js），后端只接收校对后的纯文本 =====
        function getPuterAI() {
            return window.puter && window.puter.ai ? window.puter.ai : null;
        }

        async function recognizeWithPuter(file) {
            const ai = getPuterAI();
            if (!ai || typeof ai.img2txt !== 'function') {
                throw new Error('OCR 组件尚未加载完成，请检查网络（js.puter.com）后刷新页面重试');
            }
            if (!file) throw new Error('请先拍照或选择一张题目图片');
            if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) {
                throw new Error('仅支持 JPG、PNG 或 WebP 图片');
            }
            if (file.size > 10 * 1024 * 1024) {
                throw new Error('图片不能超过 10 MB，请压缩后重试');
            }

            const raw = await ai.img2txt(file);
            // Puter.js 不同版本可能返回字符串或 { text } 对象，统一归一化
            const text = typeof raw === 'string'
                ? raw
                : (raw && typeof raw === 'object' && typeof raw.text === 'string' ? raw.text : '');
            const cleaned = String(text || '').trim();
            if (!cleaned) {
                throw new Error('没有识别到文字，请换一张更清晰的图片，或直接在右侧手动输入题目');
            }

            $('homeworkText').value = cleaned;
            $('homeworkAnswer').innerHTML = '';
            setFeatureStatus('homeworkStatus', '请校对识别结果，如有缺失请手动补充');
            return cleaned;
        }

        async function runHomeworkRecognition(file, button) {
            if (button && button.disabled) return;
            if (button) {
                button.disabled = true;
                button.setAttribute('aria-busy', 'true');
                button.textContent = '正在识别…';
            }
            setFeatureStatus('homeworkStatus', '正在识别图片中的题目（浏览器端 OCR）…');
            try {
                await recognizeWithPuter(file);
            } catch (error) {
                setFeatureStatus(
                    'homeworkStatus',
                    error && error.message ? error.message : '图片识别失败，请重试',
                    true
                );
            } finally {
                if (button) {
                    button.disabled = false;
                    button.setAttribute('aria-busy', 'false');
                    button.textContent = '识别题目';
                }
            }
        }

        $('homeworkFile').onchange = event => {
            const file = event.target.files && event.target.files[0];
            const preview = $('homeworkPreview');
            if (!file) return;
            if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) {
                event.target.value = '';
                preview.hidden = true;
                setFeatureStatus('homeworkStatus', '仅支持 JPG、PNG 或 WebP 图片', true);
                return;
            }
            if (file.size > 10 * 1024 * 1024) {
                event.target.value = '';
                preview.hidden = true;
                setFeatureStatus('homeworkStatus', '图片不能超过 10 MB，请压缩后重试', true);
                return;
            }
            if (homeworkPreviewUrl) URL.revokeObjectURL(homeworkPreviewUrl);
            homeworkPreviewUrl = URL.createObjectURL(file);
            preview.src = homeworkPreviewUrl;
            preview.hidden = false;
            preview.onerror = () => { preview.hidden = true; setFeatureStatus('homeworkStatus', '图片预览失败，仍可尝试识别', true); };
            $('homeworkText').value = '';
            $('homeworkAnswer').innerHTML = '';
            // 选图即自动识别，结果写入右侧「校对题目」文本框供人工校对
            void runHomeworkRecognition(file, $('homeworkRecognizeBtn'));
        };

        // 「识别题目」按钮保留为手动重试入口，同样只走浏览器端 OCR，不上传后端
        $('homeworkRecognizeBtn').onclick = () => {
            const file = $('homeworkFile').files && $('homeworkFile').files[0];
            return runHomeworkRecognition(file, $('homeworkRecognizeBtn'));
        };

        $('homeworkSolveBtn').onclick = async () => {
            const text = $('homeworkText').value.trim();
            if (!text) { setFeatureStatus('homeworkStatus', '请先识别图片，或在题目框中输入题目', true); return; }
            const button = $('homeworkSolveBtn');
            if (button.disabled) return;
            button.disabled = true;
            button.setAttribute('aria-busy', 'true');
            button.textContent = '正在生成解析…';
            setFeatureStatus('homeworkStatus', '正在逐步分析题目…');
            try {
                const resp = await api('/v1/homework/solve', {
                    method: 'POST',
                    body: JSON.stringify({ text, action: 'solve' })
                });
                const data = await parseJsonResponse(resp, '题目解析服务返回异常');
                if (!resp.ok) throw new Error(data.detail || '题目解析失败，请重试');
                $('homeworkAnswer').innerHTML = renderFeatureMarkdown(data.reply);
                decorateCodeBlocks($('homeworkAnswer'));
                setFeatureStatus('homeworkStatus', `解析完成${data.model_used ? ` · ${data.model_used}` : ''}`);
            } catch (error) {
                setFeatureStatus('homeworkStatus', error.message || '题目解析失败，请重试', true);
            } finally {
                button.disabled = false;
                button.setAttribute('aria-busy', 'false');
                button.textContent = '查看题目解析';
            }
        };

        $('homeworkSummaryBtn').onclick = async () => {
            const text = $('homeworkText').value.trim();
            if (!text) { setFeatureStatus('homeworkStatus', '请先识别图片，或在题目框中输入题目', true); return; }
            const button = $('homeworkSummaryBtn');
            if (button.disabled) return;
            button.disabled = true;
            button.setAttribute('aria-busy', 'true');
            button.textContent = '正在总结…';
            setFeatureStatus('homeworkStatus', '正在用 AI 总结题目要点…');
            try {
                const resp = await api('/v1/homework/solve', {
                    method: 'POST',
                    body: JSON.stringify({ text, action: 'summary' })
                });
                const data = await parseJsonResponse(resp, 'AI 总结服务返回异常');
                if (!resp.ok) throw new Error(data.detail || 'AI 总结失败，请重试');
                $('homeworkAnswer').innerHTML = renderFeatureMarkdown(data.reply);
                decorateCodeBlocks($('homeworkAnswer'));
                setFeatureStatus('homeworkStatus', `总结完成${data.model_used ? ` · ${data.model_used}` : ''}`);
            } catch (error) {
                setFeatureStatus('homeworkStatus', error.message || 'AI 总结失败，请重试', true);
            } finally {
                button.disabled = false;
                button.setAttribute('aria-busy', 'false');
                button.textContent = 'AI 总结';
            }
        };

        $('essayLength').oninput = event => { $('essayLengthValue').textContent = event.target.value; };
        $('essayForm').onsubmit = async event => {
            event.preventDefault();
            const topic = $('essayTopic').value.trim();
            if (!topic) { setFeatureStatus('essayStatus', '请先填写作文题目或要求', true); $('essayTopic').focus(); return; }
            const button = $('essayGenerateBtn');
            if (button.disabled) return;
            button.disabled = true;
            button.setAttribute('aria-busy', 'true');
            button.textContent = '正在生成…';
            setFeatureStatus('essayStatus', '正在根据题目生成作文…');
            try {
                const resp = await api('/v1/essay/generate', {
                    method: 'POST',
                    body: JSON.stringify({
                        topic,
                        title: $('essayTitle').value.trim(),
                        style: $('essayStyle').value,
                        length: Number($('essayLength').value)
                    })
                });
                const data = await parseJsonResponse(resp, '作文生成服务返回异常');
                if (!resp.ok) throw new Error(data.detail || '作文生成失败，请重试');
                $('essayResultTitle').textContent = data.title || '生成结果';
                $('essayResultMeta').textContent = `${data.style || $('essayStyle').value} · ${data.length || 0} 字`;
                $('essayResult').innerHTML = renderFeatureMarkdown(data.content);
                decorateCodeBlocks($('essayResult'));
                setFeatureStatus('essayStatus', '作文生成完成');
                if (window.matchMedia('(max-width: 640px)').matches) {
                    $('essayResult').scrollIntoView({ behavior: 'smooth', block: 'start' });
                }
            } catch (error) {
                setFeatureStatus('essayStatus', error.message || '作文生成失败，请重试', true);
            } finally {
                button.disabled = false;
                button.setAttribute('aria-busy', 'false');
                button.textContent = '生成作文';
            }
        };

        $('homeworkBack').onclick = () => showView('view-modes');
        $('essayBack').onclick = () => showView('view-modes');

        // ===== 俄罗斯方块 =====
        const TETRIS_WIDTH = 10;
        const TETRIS_HEIGHT = 18;
        const TETRIS_SHAPES = [
            [[1, 1, 1, 1]], [[1, 1], [1, 1]], [[0, 1, 0], [1, 1, 1]],
            [[0, 1, 1], [1, 1, 0]], [[1, 1, 0], [0, 1, 1]],
            [[1, 0, 0], [1, 1, 1]], [[0, 0, 1], [1, 1, 1]]
        ];
        let tetrisBoard = [];
        let tetrisPiece = null;
        let tetrisScore = 0;
        let tetrisLines = 0;
        let tetrisTimer = null;
        let tetrisRunning = false;

        function emptyTetrisBoard() { return Array.from({ length: TETRIS_HEIGHT }, () => Array(TETRIS_WIDTH).fill(0)); }
        function newTetrisPiece() {
            const matrix = TETRIS_SHAPES[Math.floor(Math.random() * TETRIS_SHAPES.length)].map(row => [...row]);
            return { matrix, x: Math.floor((TETRIS_WIDTH - matrix[0].length) / 2), y: 0 };
        }
        function canPlaceTetris(matrix, x, y) {
            return matrix.every((row, rowIndex) => row.every((cell, columnIndex) => {
                if (!cell) return true;
                const nextX = x + columnIndex;
                const nextY = y + rowIndex;
                return nextX >= 0 && nextX < TETRIS_WIDTH && nextY < TETRIS_HEIGHT && (nextY < 0 || !tetrisBoard[nextY][nextX]);
            }));
        }
        function renderTetris() {
            const boardEl = $('tetrisBoard');
            if (!boardEl) return;
            const cells = tetrisBoard.map(row => [...row]);
            if (tetrisPiece) tetrisPiece.matrix.forEach((row, rowIndex) => row.forEach((cell, columnIndex) => {
                const x = tetrisPiece.x + columnIndex;
                const y = tetrisPiece.y + rowIndex;
                if (cell && y >= 0 && y < TETRIS_HEIGHT && x >= 0 && x < TETRIS_WIDTH) cells[y][x] = 2;
            }));
            boardEl.innerHTML = cells.flat().map(cell => `<span class="tetris-cell${cell === 1 ? ' filled' : cell === 2 ? ' active-piece' : ''}" role="gridcell"></span>`).join('');
            $('tetrisScore').textContent = String(tetrisScore);
            $('tetrisLines').textContent = String(tetrisLines);
        }
        function lockTetrisPiece() {
            tetrisPiece.matrix.forEach((row, rowIndex) => row.forEach((cell, columnIndex) => {
                const x = tetrisPiece.x + columnIndex;
                const y = tetrisPiece.y + rowIndex;
                if (cell && y >= 0 && y < TETRIS_HEIGHT && x >= 0 && x < TETRIS_WIDTH) tetrisBoard[y][x] = 1;
            }));
            const remaining = tetrisBoard.filter(row => row.some(cell => !cell));
            const cleared = TETRIS_HEIGHT - remaining.length;
            while (remaining.length < TETRIS_HEIGHT) remaining.unshift(Array(TETRIS_WIDTH).fill(0));
            tetrisBoard = remaining;
            tetrisLines += cleared;
            tetrisScore += cleared ? [0, 100, 300, 500, 800][Math.min(cleared, 4)] : 10;
            tetrisPiece = newTetrisPiece();
            if (!canPlaceTetris(tetrisPiece.matrix, tetrisPiece.x, tetrisPiece.y)) {
                stopTetris('游戏结束，点击“重新开始”再来一局');
                return;
            }
            renderTetris();
        }
        function moveTetris(dx, dy) {
            if (!tetrisRunning || !tetrisPiece) return;
            if (canPlaceTetris(tetrisPiece.matrix, tetrisPiece.x + dx, tetrisPiece.y + dy)) {
                tetrisPiece.x += dx;
                tetrisPiece.y += dy;
                renderTetris();
            } else if (dy > 0) lockTetrisPiece();
        }
        function rotateTetris() {
            if (!tetrisRunning || !tetrisPiece) return;
            const rotated = tetrisPiece.matrix[0].map((_, index) => tetrisPiece.matrix.map(row => row[index]).reverse());
            if (canPlaceTetris(rotated, tetrisPiece.x, tetrisPiece.y)) {
                tetrisPiece.matrix = rotated;
                renderTetris();
            }
        }
        function stopTetris(message) {
            tetrisRunning = false;
            clearInterval(tetrisTimer);
            $('tetrisStatus').textContent = message;
            renderTetris();
        }
        function startTetris() {
            clearInterval(tetrisTimer);
            tetrisBoard = emptyTetrisBoard();
            tetrisPiece = newTetrisPiece();
            tetrisScore = 0;
            tetrisLines = 0;
            tetrisRunning = true;
            $('tetrisStatus').textContent = '游戏进行中';
            renderTetris();
            tetrisTimer = setInterval(() => moveTetris(0, 1), 520);
        }

        $('tetrisLeft').onclick = () => moveTetris(-1, 0);
        $('tetrisRight').onclick = () => moveTetris(1, 0);
        $('tetrisDown').onclick = () => moveTetris(0, 1);
        $('tetrisRotate').onclick = rotateTetris;
        $('tetrisRestart').onclick = startTetris;
        document.addEventListener('keydown', event => {
            if (!$('view-game').classList.contains('active')) return;
            const actions = { ArrowLeft: () => moveTetris(-1, 0), ArrowRight: () => moveTetris(1, 0), ArrowDown: () => moveTetris(0, 1), ArrowUp: rotateTetris };
            if (actions[event.key]) { event.preventDefault(); actions[event.key](); }
        });
        $('gameBack').onclick = () => { stopTetris('游戏已暂停'); showView('view-modes'); };
        $('gamesBack').onclick = () => { closeGamesIframe(); showView('view-modes'); };
        $('gamesReload').onclick = () => { openGamesIframe(); };

        async function openGamesIframe() {
            const status = $('gamesIframeStatus');
            const iframe = $('gamesIframe');
            if (!iframe) return;
            status.textContent = '正在连接管理后台…';
            const ctrl = new AbortController();
            const timer = setTimeout(() => ctrl.abort(), 3000);
            try {
                await fetch(GAMES_HUB_URL, { method: 'GET', mode: 'no-cors', cache: 'no-store', signal: ctrl.signal });
            } catch (e) {
                status.textContent = '管理后台未连接：admin-console 需运行于 :5174。若通过 https 域名访问本页，浏览器会拦截本地 http 嵌入，请改用 http://localhost:8000 或新标签打开管理后台。';
                return;
            } finally {
                clearTimeout(timer);
            }
            iframe.src = GAMES_HUB_URL;
            status.textContent = '';
        }

        function closeGamesIframe() {
            const iframe = $('gamesIframe');
            if (iframe) iframe.src = 'about:blank';
        }
        $('pythonBack').onclick = () => {
            stopPythonWorker();
            $('pythonRunBtn').disabled = false;
            $('pythonRunBtn').setAttribute('aria-busy', 'false');
            setPythonRunLabel('运行');
            closePythonAiPanel();
            showView('view-modes');
        };

        function focusOnDesktop(el) {
            if (!el) return;
            if (window.matchMedia('(min-width: 641px)').matches) el.focus();
        }

        // 错误提示在每次提交前清空（登录/注册均已迁移到统一网关弹窗，无本地输入框）


        // ===== 二级密码（PIN）：只在这台设备上快速解锁 =====
        const DEVICE_KEY = 'nexus.device_id';

        function deviceId() {
            let id = localStorage.getItem(DEVICE_KEY);
            if (!id) {
                id = (window.crypto && crypto.randomUUID)
                    ? crypto.randomUUID()
                    : 'dev-' + Math.random().toString(36).slice(2) + Date.now().toString(36);
                localStorage.setItem(DEVICE_KEY, id);
            }
            return id;
        }

        function hidePinUnlock() {
            const box = $('pinUnlock');
            if (box) box.hidden = true;
        }

        async function initPinUnlock(who) {
            deviceId();
            if (getToken()) return false;
            const last = (who || localStorage.getItem(USER_KEY) || '').trim();
            if (!last) return false;
            const box = $('pinUnlock');
            const btn = $('pinUnlockBtn');
            const err = $('pinError');
            if (box) box.hidden = true;
            if (btn) btn.disabled = false;   // 上次锁定后重新初始化时要恢复可点
            if (err) err.textContent = '';
            try {
                const resp = await fetch(
                    `/v1/auth/pin/status?username=${encodeURIComponent(last)}&device_id=${encodeURIComponent(deviceId())}`
                );
                if (!resp.ok) return false;
                const info = await resp.json();
                if (!info.usable) return false;
                if (!box) return false;
                box.hidden = false;
                if (info.locked_until && info.locked_until * 1000 > Date.now()) {
                    if (err) err.textContent = '尝试次数过多，请用密码登录';
                    if (btn) btn.disabled = true;
                }
                // 手机上不要自动弹出数字键盘；桌面才聚焦。
                focusOnDesktop($('pinInput'));
                return true;
            } catch (e) {
                /* 网络失败就安静退回密码登录 */
                return false;
            }
        }

        /* ===== 生物识别（WebAuthn）解锁 ===== */
    function b64uToBytes(value) {
        const raw = atob((value || '').replace(/-/g, '+').replace(/_/g, '/'));
        const out = new Uint8Array(raw.length);
        for (let i = 0; i < raw.length; i += 1) out[i] = raw.charCodeAt(i);
        return out;
    }

    function bytesToB64u(buffer) {
        const bytes = new Uint8Array(buffer);
        let text = '';
        for (let i = 0; i < bytes.length; i += 1) text += String.fromCharCode(bytes[i]);
        return btoa(text).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
    }

    // WebAuthn 的“浏览器有接口”不等于“这台设备真的有指纹/面容”。
    // 先问平台认证器是否可用，避免在没有传感器或没有录入生物识别的手机上
    // 显示一个点了只会报错的按钮；不可用时静默退回密码登录。
    async function platformAuthenticatorAvailable() {
        if (!window.isSecureContext || !window.PublicKeyCredential || !navigator.credentials) {
            return false;
        }
        if (typeof window.PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable !== 'function') {
            return false;
        }
        try {
            return await window.PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable();
        } catch (e) {
            return false;
        }
    }

    async function initBioUnlock(who) {
        const panel = document.getElementById('bioUnlock');
        const button = document.getElementById('bioUnlockBtn');
        const error = document.getElementById('bioError');
        if (!panel || !button) return false;
        if (getToken()) return false;  // 已登录不需要解锁入口
        if (panel) panel.hidden = true;
        if (!window.PublicKeyCredential || !navigator.credentials) return false;  // 旧浏览器直接不显示
        if (!(await platformAuthenticatorAvailable())) return false;  // 无指纹/面容的机型不显示入口

        const whoName = (who || localStorage.getItem(USER_KEY) || '').trim();
        if (!whoName) return false;
        let info = null;
        try {
            const resp = await fetch(`/v1/auth/webauthn/login/options`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ username: whoName }),
            });
            info = await resp.json();
        } catch (e) {
            return false;
        }
        if (getToken() || !info || !info.enabled || !info.options) return false;
        panel.hidden = false;

        // 用 onclick 而不是 addEventListener：退出登录 / 会话过期后可能重新初始化，
        // 赋值会替换旧处理器，避免重复绑定导致一次点击跑两遍。
        button.onclick = async () => {
            error.textContent = '';
            button.disabled = true;
            try {
                const opts = info.options;
                const publicKey = {
                    challenge: b64uToBytes(opts.challenge),
                    rpId: opts.rpId,
                    timeout: opts.timeout,
                    userVerification: opts.userVerification || 'preferred',
                    allowCredentials: (opts.allowCredentials || []).map((item) => ({
                        type: item.type,
                        id: b64uToBytes(item.id),
                    })),
                };
                let assertion;
                try {
                    assertion = await navigator.credentials.get({ publicKey });
                } catch (e) {
                    const name = (e && e.name) || '';
                    if (name === 'NotSupportedError' || name === 'SecurityError' || name === 'InvalidStateError') {
                        panel.hidden = true;
                        error.textContent = '这台设备暂不支持指纹 / 面容，请用密码登录';
                        return;
                    }
                    error.textContent = name === 'NotAllowedError'
                        ? '没有验证通过，或者你取消了'
                        : '系统没有完成验证：' + (name || '未知错误');
                    return;
                }
                if (!assertion) { error.textContent = '系统没有返回凭据'; return; }

                const resp = await fetch('/v1/auth/webauthn/login/verify', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        username: whoName,
                        credential_id: bytesToB64u(assertion.rawId),
                        client_data_json: bytesToB64u(assertion.response.clientDataJSON),
                        authenticator_data: bytesToB64u(assertion.response.authenticatorData),
                        signature: bytesToB64u(assertion.response.signature),
                    }),
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok || !data.token) {
                    error.textContent = data.detail || '解锁失败，请用密码登录';
                    return;
                }
                setToken(data.token);
                if (data.nickname) localStorage.setItem('nexus.nickname', data.nickname);
                enterApp();
            } finally {
                button.disabled = false;
            }
        };
        return true;
    }

    // 登录页的快捷解锁入口：指纹/面容与 PIN 都依赖“上次登录的用户名”。
    // 退出或会话过期时 clearToken() 只清 token、保留 USER_KEY，这里重新初始化，
    // 避免页面加载时还带着旧 token 就被提前 return，之后再也不显示。
    function setQuickSwitch(visible) {
        const sw = $('quickSwitch');
        if (sw) sw.hidden = !visible;
        if (!visible) {
            const acc = $('quickAccount');
            if (acc) acc.hidden = true;
        }
    }

    function showQuickAccount() {
        const sw = $('quickSwitch');
        const acc = $('quickAccount');
        const msg = $('quickAccountMsg');
        if (sw) sw.hidden = true;
        if (acc) acc.hidden = false;
        if (msg) msg.textContent = '';
        const input = $('quickAccountInput');
        if (input) {
            input.value = '';
            input.focus();
        }
    }

    async function unlockWithOtherAccount() {
        const input = $('quickAccountInput');
        const msg = $('quickAccountMsg');
        const btn = $('quickAccountBtn');
        const who = (input && input.value || '').trim();
        if (!who) {
            if (msg) msg.textContent = '请输入用户名';
            return;
        }
        const previous = localStorage.getItem(USER_KEY);
        localStorage.setItem(USER_KEY, who);
        if (msg) msg.textContent = '';
        if (btn) btn.disabled = true;
        const pinBox = $('pinUnlock');
        const bioBox = $('bioUnlock');
        if (pinBox) pinBox.hidden = true;
        if (bioBox) bioBox.hidden = true;
        try {
            const [pin, bio] = await Promise.all([initPinUnlock(who), initBioUnlock(who)]);
            if (!pin && !bio) {
                if (previous) localStorage.setItem(USER_KEY, previous);
                else localStorage.removeItem(USER_KEY);
                if (msg) msg.textContent = '这个账号在本机没有可用的指纹 / PIN，请用密码登录';
                return;
            }
            const acc = $('quickAccount');
            if (acc) acc.hidden = true;
            const sw = $('quickSwitch');
            if (sw) sw.hidden = true;
        } finally {
            if (btn) btn.disabled = false;
        }
    }

    async function initQuickUnlock() {
        if (getToken()) { setQuickSwitch(false); return; }
        const who = (localStorage.getItem(USER_KEY) || '').trim();
        if (!who) {
            const pinBox = $('pinUnlock');
            const bioBox = $('bioUnlock');
            if (pinBox) pinBox.hidden = true;
            if (bioBox) bioBox.hidden = true;
            setQuickSwitch(true);
            return;
        }
        setQuickSwitch(false);
        const [pin, bio] = await Promise.all([initPinUnlock(who), initBioUnlock(who)]);
        if (!pin && !bio) setQuickSwitch(true);
    }

    async function unlockWithPin() {
            const err = $('pinError');
            const input = $('pinInput');
            const btn = $('pinUnlockBtn');
            err.textContent = '';
            const pin = (input.value || '').trim();
            if (!/^\d{6}$/.test(pin)) {
                err.textContent = '请输入 6 位数字';
                return;
            }
            btn.disabled = true;
            try {
                const resp = await fetch('/v1/auth/pin/verify', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        username: localStorage.getItem(USER_KEY) || '',
                        pin,
                        device_id: deviceId(),
                    }),
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok) {
                    err.textContent = data.detail || '解锁失败，请用密码登录';
                    input.value = '';
                    input.focus();
                    return;
                }
                setToken(data.token);
                localStorage.setItem(USER_KEY, data.username || data.nickname || '用户');
                hidePinUnlock();
                enterApp();
            } catch (e) {
                err.textContent = '网络异常，请用密码登录';
            } finally {
                btn.disabled = false;
            }
        }

        // ===== 登录 =====
        function privacyAccepted(inputId) {
            const input = $(inputId);
            return !!(input && input.checked);
        }

        function syncPrivacyGate(inputId, buttonId) {
            const input = $(inputId);
            const button = $(buttonId);
            if (!input || !button) return;
            const sync = () => {
                const busy = button.getAttribute('aria-busy') === 'true';
                button.disabled = busy || !input.checked;
            };
            input.addEventListener('change', sync);
            sync();
        }

        function setLoginBusy(busy) {
            const btn = $('loginBtn');
            btn.disabled = busy || !privacyAccepted('loginPrivacyConsent');
            btn.setAttribute('aria-busy', busy ? 'true' : 'false');
            $('loginBtnLabel').textContent = busy ? '登录中…' : '登录';
        }

        async function doLogin() {
            const err = $('loginError');
            err.textContent = '';
            if (!privacyAccepted('loginPrivacyConsent')) {
                err.textContent = '请先阅读并勾选《用户隐私协议》与《儿童个人信息保护规则》';
                return;
            }
            setLoginBusy(true);
            try {
                if (!window.LoginGateway) throw new Error('统一登录服务尚未加载，请刷新页面重试');
                const data = await window.LoginGateway.loginWithGateway('main-web', window.location.origin);
                setToken(data.token);
                localStorage.setItem(USER_KEY, data.username || '用户');
                enterApp();
            } catch (e) {
                err.textContent = e.message || '网络错误，请稍后重试';
            } finally {
                setLoginBusy(false);
            }
        }

        $('loginBtn').onclick = doLogin;
        syncPrivacyGate('loginPrivacyConsent', 'loginBtn');

        if ($('pinUnlockBtn')) {
            $('pinUnlockBtn').onclick = unlockWithPin;
            $('pinUsePassword').onclick = () => {
                hidePinUnlock();
                setLoginBusy(false);
            };
            $('pinInput').addEventListener('keydown', (e) => {
                if (e.key === 'Enter') unlockWithPin();
            });
            if ($('quickSwitchBtn')) $('quickSwitchBtn').onclick = showQuickAccount;
            if ($('quickAccountBtn')) $('quickAccountBtn').onclick = unlockWithOtherAccount;
            if ($('quickAccountInput')) {
                $('quickAccountInput').addEventListener('keydown', (e) => {
                    if (e.key === 'Enter') unlockWithOtherAccount();
                });
            }
            initQuickUnlock();
        }

        // ===== 注册 =====
        function setRegBusy(busy) {
            const btn = $('regBtn');
            btn.disabled = busy || !privacyAccepted('regPrivacyConsent');
            btn.setAttribute('aria-busy', busy ? 'true' : 'false');
            $('regBtnLabel').textContent = busy ? '正在打开…' : '打开统一注册';
        }

        async function doRegister() {
            const err = $('regError');
            err.textContent = '';
            if (!privacyAccepted('regPrivacyConsent')) {
                err.textContent = '请先阅读并勾选《用户隐私协议》与《儿童个人信息保护规则》';
                return;
            }
            setRegBusy(true);
            try {
                if (!window.LoginGateway || !window.LoginGateway.registerWithGateway) {
                    throw new Error('统一登录服务尚未加载，请刷新页面重试');
                }
                const data = await window.LoginGateway.registerWithGateway('main-web', window.location.origin);
                setToken(data.token);
                localStorage.setItem(USER_KEY, data.username || '用户');
                enterApp();
            } catch (e) {
                err.textContent = e.message || '网络错误，请稍后重试';
            } finally {
                setRegBusy(false);
            }
        }

        $('regBtn').onclick = doRegister;
        syncPrivacyGate('regPrivacyConsent', 'regBtn');

        // ===== 极客百宝箱 v2（按需加载，首屏不再下载 55 KB） =====
        // 独立 IIFE 已拆到 geek-widget.js；仅在进入工作台 / 百宝箱视图时
        // 动态注入，登录页首屏完全不请求该资源。初始化只执行一次。
        // CSP script-src 含 'self'，同源动态脚本被放行。
        let geekReadyPromise = null;
        function ensureGeekWidget() {
            if (!geekReadyPromise) {
                geekReadyPromise = new Promise((resolve, reject) => {
                    const script = document.createElement('script');
                    script.src = 'geek-widget.js?v=1';
                    script.onload = resolve;
                    script.onerror = () => {
                        geekReadyPromise = null;   // 允许下次重试
                        reject(new Error('极客百宝箱资源加载失败'));
                    };
                    document.head.appendChild(script);
                }).then(() => {
                    if (typeof window.geekWidgetInit === 'function') return window.geekWidgetInit();
                });
            }
            return geekReadyPromise;
        }

        // ===== 免费通道高峰期提示 =====
        // 限流中间件会在每个正常响应上带 X-Free-Channel-Busy；
        // 这里轮询一个轻量公开接口读取它，不额外新增后端接口。
        let crowdTimer = null;
        async function refreshCrowdBanner() {
            const banner = $('crowdBanner');
            if (!banner) return;
            if (!getToken()) {
                banner.hidden = true;
                return;
            }
            if (window.NexusByok) {
                try {
                    if (await window.NexusByok.isConfigured()) {
                        banner.hidden = true;
                        return;
                    }
                } catch (e) { /* 加密存储不可用时按未配置处理 */ }
            }
            try {
                const resp = await fetch('/v1/public-links', {
                    headers: { 'Accept': 'application/json' },
                    cache: 'no-store'
                });
                const busy = resp.ok && resp.headers.get('x-free-channel-busy') === '1';
                banner.hidden = !busy;
            } catch (e) {
                banner.hidden = true;
            }
        }
        function startCrowdMonitor() {
            if (crowdTimer) return;
            refreshCrowdBanner().catch(() => {});
            crowdTimer = setInterval(() => {
                refreshCrowdBanner().catch(() => {});
            }, 25000);
        }

        // ===== 进入应用 =====
        function revealBoot() {
            document.documentElement.classList.remove('nexus-booting');
        }

        function renderUserIdentity(profile) {
            profile = profile || {};
            const fallback = localStorage.getItem(USER_KEY) || '用户';
            const displayName = String(profile.display_name || profile.nickname || profile.username || fallback).trim() || fallback;
            if (profile.username) localStorage.setItem(USER_KEY, profile.username);
            if (profile.nickname) localStorage.setItem('nexus.nickname', profile.nickname);
            else localStorage.removeItem('nexus.nickname');

            const nameNode = $('userName');
            if (nameNode) {
                nameNode.textContent = displayName;
                nameNode.title = displayName;
            }

            const avatarNode = $('userAvatar');
            if (avatarNode) {
                avatarNode.innerHTML = '';
                if (profile.avatar_url) {
                    const img = new Image();
                    img.alt = '';
                    img.src = profile.avatar_url;
                    avatarNode.appendChild(img);
                } else {
                    avatarNode.textContent = displayName.charAt(0).toUpperCase();
                }
            }
        }

        async function refreshUserIdentity() {
            if (!getToken()) return { ok: false, unauthorized: false };
            try {
                const resp = await fetch('/v1/auth/me', {
                    headers: { 'Authorization': 'Bearer ' + getToken() },
                    cache: 'no-store',
                    signal: AbortSignal.timeout(3000)
                });
                if (!resp.ok) {
                    return {
                        ok: false,
                        unauthorized: resp.status === 401 || resp.status === 403
                    };
                }
                const profile = await resp.json();
                if (profile && profile.username) renderUserIdentity(profile);
                return { ok: true, unauthorized: false };
            } catch (e) {
                console.warn('刷新个人资料失败:', e);
                return { ok: false, unauthorized: false };
            }
        }

        let identityReady = Promise.resolve({ ok: false, unauthorized: false });

        const profileChannel = typeof BroadcastChannel === 'function'
            ? new BroadcastChannel('nexus-profile') : null;
        if (profileChannel) {
            profileChannel.onmessage = () => { refreshUserIdentity(); };
        }
        window.addEventListener('storage', (event) => {
            if (event.key === 'nexus.profile.rev') refreshUserIdentity();
        });
        window.addEventListener('pageshow', (event) => {
            if (event.persisted) refreshUserIdentity();
        });

        function enterApp() {
            revealBoot();
            const cachedName = localStorage.getItem(USER_KEY) || '用户';
            renderUserIdentity({
                username: cachedName,
                display_name: localStorage.getItem('nexus.nickname') || cachedName
            });
            showView('view-modes');
            identityReady = refreshUserIdentity();
            setupGestureWorkbench();
            startCrowdMonitor();
            // 启动广播订阅
            if (typeof startBroadcastStream === 'function') startBroadcastStream();
            // 工作台数据：10 分钟内命中本地缓存时零网络请求
            // 工作台先渲染，再异步加载百宝箱，不阻塞首屏
        requestAnimationFrame(() => { ensureGeekWidget().catch(() => {}); });
            consumeLandingQuery();
        }

        // ===== 工作台手势翻页（纯前端，摄像头只在用户点按钮后才开） =====
        let gestureMounted = false;
        function gestureModeOrder() {
            return Array.from(document.querySelectorAll('#view-modes .mode-card[data-mode]'))
                .map(card => card.dataset.mode);
        }
        function handleGestureSwipe(event) {
            const view = $('view-modes');
            if (!view || !view.classList.contains('active')) return;
            const order = gestureModeOrder();
            if (!order.length) return;
            const direction = event && event.detail && event.detail.direction;
            let index = order.indexOf(currentMode);
            if (index < 0) index = 0;
            const step = direction === 'left' ? 1 : -1;
            const next = Math.min(order.length - 1, Math.max(0, index + step));
            if (next === index) return;
            activateMode(order[next]);
        }
        function setupGestureWorkbench() {
            if (gestureMounted) return;
            if (!window.NexusGestureBridge) return;
            let prefs = {};
            try {
                prefs = window.NexusPrefs ? window.NexusPrefs.load() : {};
            } catch (e) {
                prefs = {};
            }
            if (!prefs.gesture) return;
            if (!window.NexusGestureBridge.mount()) return;
            gestureMounted = true;
            document.addEventListener('nexus:gesture-swipe', handleGestureSwipe);
        }

        // ===== 宣传门户首屏输入直通：/app/?q=... =====
        // 门户页把用户输入编码进 q 参数，主站登录后自动填入聊天框并发送。
        // 用一次性标记防止刷新 / 多处 enterApp 调用导致重复发送。
        let landingQueryConsumed = false;
        function consumeLandingQuery() {
            if (landingQueryConsumed) return;
            let q = '', deep = false, web = false;
            try {
                const params = new URLSearchParams(location.search);
                q = (params.get('q') || '').trim();
                deep = params.get('deep') === '1';
                web = params.get('web') === '1';
            } catch (e) { return; }
            if (!q) return;
            landingQueryConsumed = true;
            q = q.slice(0, 2000);

            // 清掉地址栏参数，避免刷新时重复提问
            try {
                const url = new URL(location.href);
                ['q', 'deep', 'web'].forEach(k => url.searchParams.delete(k));
                history.replaceState(null, '', url.pathname + url.search + url.hash);
            } catch (e) { /* 忽略 */ }

            // 同步首屏的两个开关状态到聊天页
            if (deep) { deepThinking = true; setToggle($('thinkToggle'), true); }
            if (web) { webSearch = true; setToggle($('searchToggle'), true); }

            startChat('role');
            const input = $('promptInput');
            input.value = q;
            input.style.height = 'auto';
            input.style.height = Math.min(input.scrollHeight, 160) + 'px';
            sendMessage();
        }

        // ===== 退出 =====
        function doLogout() {
            if (typeof stopBroadcastStream === 'function') stopBroadcastStream();
            clearToken();
            closeDrawer();
            showView('view-login');
            initQuickUnlock();
            showToast('已退出登录', 'info', 1800);
        }
        $('logoutBtn').onclick = doLogout;

        // ===== 视图切换 =====
        function openRegisterView() {
            showView('view-register');
            focusOnDesktop($('regBtn'));
        }
        $('toRegister').onclick = openRegisterView;
        $('toRegister').addEventListener('keydown', e => {
            if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openRegisterView(); }
        });
        function openLoginView() {
            showView('view-login');
            initQuickUnlock();
        }
        $('toLogin').onclick = openLoginView;
        $('toLogin').addEventListener('keydown', e => {
            if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openLoginView(); }
        });
        // ===== 模式选择 =====
        let currentMode = 'role';

        async function openPersonaSetup() {
            showView('view-persona');
            $('personaText').value = '';
            try {
                const resp = await api('/v1/persona');
                const data = await parseJsonResponse(resp, '人设服务返回异常');
                if (resp.ok) $('personaText').value = (data.persona || {}).description || '';
            } catch (e) {
                showToast('人设读取失败，可以直接重新填写', 'warning', 3200);
            }
        }

        function activateMode(mode) {
            currentMode = mode;
            if (mode === 'draw') {
                showView('view-draw');
            } else if (mode === 'calc') {
                showView('view-calculator');
            } else if (mode === 'python') {
                openPythonWorkspace();
            } else if (mode === 'game') {
                showView('view-game');
                startTetris();
            } else if (mode === 'homework') {
                showView('view-homework');
            } else if (mode === 'essay') {
                showView('view-essay');
            } else if (mode === 'role') {
                openPersonaSetup();
            } else if (mode === 'games') {
                showView('view-games');
                openGamesIframe();
            } else if (mode === 'geek') {
                showView('view-geek');
                ensureGeekWidget()
                    .then(() => { if (typeof window.geekWidgetEnter === 'function') window.geekWidgetEnter(); })
                    .catch(() => {});
            } else {
                startChat(mode);
            }
        }

        document.querySelectorAll('.mode-card[data-mode]').forEach(card => {
            if (!card.hasAttribute('role')) card.setAttribute('role', 'button');
            if (!card.hasAttribute('tabindex')) card.setAttribute('tabindex', '0');
            card.addEventListener('click', () => activateMode(card.dataset.mode));
            card.addEventListener('keydown', e => {
                if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); activateMode(card.dataset.mode); }
            });
        });

        // ===== 人设 =====
        document.querySelectorAll('.persona-chip').forEach(chip => {
            chip.onclick = () => { $('personaText').value = chip.dataset.p; $('personaText').focus(); };
        });
        $('personaBack').onclick = () => showView('view-modes');
        $('savePersonaBtn').onclick = async () => {
            const desc = $('personaText').value.trim();
            if (!desc) { showToast('请输入人设描述', 'warning'); $('personaText').focus(); return; }
            const btn = $('savePersonaBtn');
            if (btn.disabled) return;
            const originalLabel = btn.textContent;
            btn.disabled = true;
            btn.textContent = '保存中…';
            try {
                const resp = await api('/v1/persona', {
                    method: 'POST',
                    body: JSON.stringify({ description: desc })
                });
                const data = await parseJsonResponse(resp, '人设服务返回异常');
                if (resp.ok && data.ok) startChat('role');
                else throw new Error(data.detail || data.message || '保存失败');
            } catch (e) {
                showToast(e.message || '保存失败，请重试', 'error');
            } finally {
                btn.disabled = false;
                btn.textContent = originalLabel;
            }
        };

        // ===== 聊天 =====
        let deepThinking = false;
        let webSearch = false;
        let personaDesc = '';
        let chatBusy = false;

        function setToggle(btn, active) {
            btn.classList.toggle('active', active);
            btn.setAttribute('aria-pressed', active ? 'true' : 'false');
        }
        $('thinkToggle').onclick = function() {
            deepThinking = !deepThinking;
            setToggle(this, deepThinking);
        };
        $('searchToggle').onclick = function() {
            webSearch = !webSearch;
            setToggle(this, webSearch);
        };
        $('backBtn').onclick = () => showView('view-modes');

        function sanitizeHtml(html) {
            if (window.DOMPurify) return DOMPurify.sanitize(html, { USE_PROFILES: { html: true } });
            // DOMPurify 未加载时的最小兜底：移除脚本/事件属性/javascript: 链接
            const template = document.createElement('template');
            template.innerHTML = html;
            template.content.querySelectorAll('script,style,iframe,object,embed,link,meta,form').forEach(node => node.remove());
            template.content.querySelectorAll('*').forEach(node => {
                [...node.attributes].forEach(attr => {
                    const name = attr.name.toLowerCase();
                    if (name.startsWith('on')) { node.removeAttribute(attr.name); return; }
                    if ((name === 'href' || name === 'src') && /^\s*javascript:/i.test(attr.value)) node.removeAttribute(attr.name);
                });
            });
            return template.innerHTML;
        }

        function renderMarkdown(text) {
            if (!text) return '';
            try {
                const html = window.marked ? marked.parse(String(text)) : escapeHtml(text).replace(/\n/g, '<br>');
                return sanitizeHtml(html);
            } catch (e) {
                return escapeHtml(text).replace(/\n/g, '<br>');
            }
        }

        function normalizeCodeLang(raw) {
            const lang = String(raw || '').trim().toLowerCase().replace(/^language-/, '');
            const aliases = {
                js: 'javascript', ts: 'typescript', py: 'python', sh: 'bash',
                shell: 'bash', yml: 'yaml', md: 'markdown', text: 'plaintext',
                'c++': 'cpp', 'c#': 'csharp', cs: 'csharp', objc: 'objectivec',
                golang: 'go', rs: 'rust'
            };
            return aliases[lang] || lang;
        }

        function codeLangLabel(lang) {
            const labels = {
                javascript: 'JavaScript', typescript: 'TypeScript', python: 'Python',
                bash: 'Bash', shell: 'Shell', json: 'JSON', html: 'HTML', xml: 'XML',
                css: 'CSS', scss: 'SCSS', sql: 'SQL', java: 'Java', c: 'C', cpp: 'C++',
                csharp: 'C#', go: 'Go', rust: 'Rust', ruby: 'Ruby', php: 'PHP',
                objectivec: 'Objective-C', yaml: 'YAML', markdown: 'Markdown', plaintext: '纯文本', text: '纯文本'
            };
            return labels[lang] || (lang ? lang.toUpperCase() : '代码');
        }

        async function copyTextToClipboard(text) {
            try {
                if (navigator.clipboard && navigator.clipboard.writeText) {
                    await navigator.clipboard.writeText(text);
                    return;
                }
            } catch (e) { /* 权限或非安全上下文时走兜底 */ }
            const area = document.createElement('textarea');
            area.value = text;
            area.setAttribute('readonly', '');
            area.style.position = 'fixed';
            area.style.left = '-9999px';
            area.style.opacity = '0';
            document.body.appendChild(area);
            area.select();
            let ok = false;
            try { ok = document.execCommand && document.execCommand('copy'); } catch (e) { ok = false; }
            area.remove();
            if (!ok) throw new Error('copy failed');
        }

        function decorateCodeBlocks(root) {
            if (!root || !root.querySelectorAll) return;
            const blocks = Array.from(root.querySelectorAll('pre'));
            if (root.matches && root.matches('pre')) blocks.unshift(root);
            blocks.forEach(pre => {
                if (!pre || pre.dataset.codeEnhanced === '1') return;
                const codeEl = pre.querySelector('code');
                if (!codeEl) return;
                pre.dataset.codeEnhanced = '1';

                const raw = codeEl.textContent || '';
                let lang = '';
                const langClass = Array.from(codeEl.classList).find(c => /^language-/.test(c));
                if (langClass) lang = normalizeCodeLang(langClass.slice(9));

                // highlight.js：显式 fenced language 优先，未标注时自动识别。
                if (window.hljs) {
                    try {
                        let result;
                        if (lang && hljs.getLanguage(lang)) {
                            result = hljs.highlight(raw, { language: lang, ignoreIllegals: true });
                        } else {
                            result = hljs.highlightAuto(raw);
                            lang = normalizeCodeLang(result.language || lang);
                        }
                        codeEl.innerHTML = result.value;
                        codeEl.classList.add('hljs');
                    } catch (e) {
                        codeEl.textContent = raw;
                    }
                }

                let langEl = pre.querySelector('.code-lang');
                if (!langEl) {
                    langEl = document.createElement('span');
                    langEl.className = 'code-lang';
                    pre.insertBefore(langEl, codeEl);
                    pre.classList.add('has-code-meta');
                }
                langEl.textContent = codeLangLabel(lang);

                if (pre.querySelector('.code-copy')) return;
                const button = document.createElement('button');
                button.type = 'button';
                button.className = 'code-copy';
                button.textContent = '复制';
                button.title = '复制代码';
                button.setAttribute('aria-label', '复制代码');
                button.addEventListener('click', async () => {
                    const code = codeEl ? codeEl.textContent : pre.textContent;
                    try {
                        await copyTextToClipboard(code);
                        button.textContent = '已复制';
                    } catch (e) {
                        button.textContent = '复制失败';
                    }
                    setTimeout(() => { button.textContent = '复制'; }, 1600);
                });
                pre.appendChild(button);
            });
        }

        function renderWebResults(results) {
            const items = (results || []).slice(0, 5).map((r, i) => {
                const url = safeUrl(r.url);
                const title = escapeHtml(r.title || url || '未命名来源');
                return url
                    ? `<div class="web-result-item">[${i + 1}] <a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${title}</a></div>`
                    : `<div class="web-result-item">[${i + 1}] ${title}</div>`;
            }).join('');
            return `<div class="web-results"><div class="web-results-title">${iconSvg('i-globe', 'icon icon-sm')}联网搜索结果</div>${items}</div>`;
        }

        let chatScrollController = null;

        function createChatScrollController() {
            const scroller = $('messageContainer');
            const button = $('jumpLatest');
            if (!scroller) return null;

            const THRESHOLD = 24;
            const HISTORY_LINES = 3;
            const computedLineHeight = parseFloat(window.getComputedStyle(scroller).lineHeight);
            const LINE_HEIGHT = Number.isFinite(computedLineHeight) ? computedLineHeight : 24;

            let follow = true;
            let jumping = false;
            let jumpTimer = 0;
            let raf = 0;

            const distance = () => Math.max(
                0,
                scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight
            );

            const updateButton = () => {
                if (!button) return;
                const show = distance() > LINE_HEIGHT * HISTORY_LINES;
                button.hidden = !show;
                button.setAttribute('aria-hidden', show ? 'false' : 'true');
            };

            const onScroll = () => {
                if (!jumping) follow = distance() <= THRESHOLD;
                updateButton();
            };

            const onWheel = event => {
                if (event.deltaY < 0) {
                    follow = false;
                    updateButton();
                }
            };

            const onTouchMove = () => {
                follow = false;
                updateButton();
            };

            const stick = () => {
                if (!follow) {
                    updateButton();
                    return;
                }
                cancelAnimationFrame(raf);
                raf = requestAnimationFrame(() => {
                    scroller.scrollTop = scroller.scrollHeight;
                    updateButton();
                });
            };

            const toBottom = (behavior = 'smooth') => {
                follow = true;
                jumping = true;
                clearTimeout(jumpTimer);
                scroller.scrollTo({ top: scroller.scrollHeight, behavior });
                jumpTimer = window.setTimeout(() => {
                    jumping = false;
                    updateButton();
                }, behavior === 'smooth' ? 500 : 0);
            };

            const reset = () => {
                follow = true;
                jumping = false;
                clearTimeout(jumpTimer);
                scroller.scrollTop = scroller.scrollHeight;
                updateButton();
            };

            scroller.addEventListener('scroll', onScroll, { passive: true });
            scroller.addEventListener('wheel', onWheel, { passive: true });
            scroller.addEventListener('touchmove', onTouchMove, { passive: true });
            if (button) button.addEventListener('click', () => toBottom('smooth'));

            updateButton();

            return {
                stick,
                toBottom,
                reset,
                isFollowing: () => follow,
            };
        }

        function scrollMessages(force = false) {
            if (!chatScrollController) chatScrollController = createChatScrollController();
            if (!chatScrollController) return;
            if (force) chatScrollController.toBottom('auto');
            else chatScrollController.stick();
        }

        function initChatSidebarResizer() {
            const shell = $('chatShell');
            const sidebar = $('chatSidebar');
            const handle = $('chatSidebarResizer');
            if (!shell || !sidebar || !handle) return;

            const isDesktop = () => window.matchMedia('(min-width: 901px)').matches;
            let dragging = false;
            let pointerId = null;
            let currentWidth = sidebar.getBoundingClientRect().width || 218;
            let lastWidth = currentWidth;
            let restoreWidth = currentWidth;

            const setAria = width => {
                handle.setAttribute('aria-valuenow', String(Math.round(width)));
            };

            const collapse = () => {
                lastWidth = currentWidth || lastWidth;
                sidebar.hidden = true;
                shell.classList.add('is-sidebar-collapsed');
                setAria(0);
            };

            const applyWidth = value => {
                if (!isDesktop()) return;
                const max = shell.clientWidth * .8;
                // 登录页等隐藏状态下 clientWidth 为 0，此时只落宽度，不能误判成 80% 折叠。
                if (shell.clientWidth > 0 && value > max) {
                    collapse();
                    return;
                }
                const width = Math.max(180, Math.min(max || 218, value));
                sidebar.hidden = false;
                shell.classList.remove('is-sidebar-collapsed');
                shell.style.setProperty('--chat-sidebar-w', width + 'px');
                currentWidth = width;
                lastWidth = width;
                setAria(width);
            };

            const releasePointer = () => {
                if (pointerId == null) return;
                try {
                    if (handle.hasPointerCapture(pointerId)) handle.releasePointerCapture(pointerId);
                } catch (e) { /* pointer capture 已释放 */ }
                pointerId = null;
            };

            const reset = () => {
                dragging = false;
                releasePointer();
                shell.classList.remove('is-dragging');
                sidebar.hidden = false;
                applyWidth(restoreWidth || lastWidth || 218);
            };

            document.addEventListener('keydown', event => {
                if (event.key !== 'Escape') return;
                if (!dragging && !shell.classList.contains('is-sidebar-collapsed')) return;
                reset();
            });

            handle.addEventListener('pointerdown', event => {
                if (!isDesktop() || event.button !== 0) return;
                dragging = true;
                pointerId = event.pointerId;
                restoreWidth = currentWidth || lastWidth || 218;
                shell.classList.add('is-dragging');
                try { handle.setPointerCapture(pointerId); } catch (e) { /* noop */ }
                event.preventDefault();
            });

            handle.addEventListener('pointermove', event => {
                if (!dragging || event.pointerId !== pointerId) return;
                const rect = shell.getBoundingClientRect();
                applyWidth(event.clientX - rect.left);
            });

            const endDrag = event => {
                if (!dragging || (pointerId != null && event.pointerId !== pointerId)) return;
                dragging = false;
                releasePointer();
                shell.classList.remove('is-dragging');
            };
            handle.addEventListener('pointerup', endDrag);
            handle.addEventListener('pointercancel', endDrag);

            handle.addEventListener('dblclick', () => {
                if (!isDesktop()) return;
                const max = shell.clientWidth * .8;
                restoreWidth = Math.min(max, Math.max(180, shell.clientWidth / 2));
                applyWidth(restoreWidth);
            });

            handle.addEventListener('keydown', event => {
                if (event.key === 'Escape') reset();
            });

            window.addEventListener('resize', () => {
                if (isDesktop() && !sidebar.hidden) applyWidth(currentWidth);
            });

            applyWidth(currentWidth);
        }

        function startChat(mode) {
            currentMode = mode;
            $('chatTitle').innerHTML = mode === 'work' ? '工作模式 <span class="mode-tag" id="modeTag">DeepSeek</span>' : '角色对话 <span class="mode-tag" id="modeTag">角色</span>';
            $('messageContainer').innerHTML = '';
            personaDesc = '';
            // 加载人设（失败不阻塞进入对话）
            if (mode === 'role') {
                api('/v1/persona').then(r => r.json()).then(d => {
                    personaDesc = (d.persona || {}).description || '';
                }).catch(() => {});
            }
            addMessage('ai', mode === 'work' ? '你好，我是 DeepSeek 工作助手。有什么可以帮你的？' : '你好呀～有什么想聊的？');
            showView('view-chat');
            if (chatScrollController) chatScrollController.reset();
            focusOnDesktop($('promptInput'));
        }

        function attachMessageActions(msg) {
            const wrap = msg && msg.querySelector('.bubble-wrap');
            if (!wrap || wrap.querySelector('.msg-actions')) return null;

            const actions = document.createElement('div');
            actions.className = 'msg-actions';
            actions.innerHTML = `<button class="msg-tts" type="button" data-tts aria-label="朗读这条回答" aria-pressed="false" title="朗读这条回答">
                ${iconSvg('i-volume', 'icon icon-sm')}<span>朗读</span>
            </button>
            <button class="msg-like" type="button" aria-label="点赞这条回答" aria-pressed="false" title="点赞这条回答">
                ${iconSvg('i-heart', 'icon icon-sm')}<span>赞</span>
            </button>`;
            wrap.appendChild(actions);

            const button = actions.querySelector('.msg-like');
            let pressed = false;
            let timer = 0;
            button.addEventListener('click', () => {
                pressed = !pressed;
                button.setAttribute('aria-pressed', String(pressed));
                button.classList.remove('is-popping');
                void button.offsetWidth;
                button.classList.add('is-popping');
                clearTimeout(timer);
                timer = window.setTimeout(() => button.classList.remove('is-popping'), 460);
            });
            return actions;
        }

        const CHAT_EMPTY_HTML = `
            <div class="nx-empty" id="chatEmptyState">
                <span class="nx-empty-icon"><svg class="icon" aria-hidden="true"><use href="#i-spark"></use></svg></span>
                <h3>欢迎来到智枢</h3>
                <p>输入消息开始对话；本地记忆与历史导入都会在这里呈现。</p>
            </div>`;

        function syncChatEmptyState() {
            const box = $('messageContainer');
            if (!box) return;
            const hero = box.querySelector('.nx-empty');
            if (box.querySelectorAll('.msg').length > 0) {
                if (hero) hero.remove();
                return;
            }
            if (!hero) box.insertAdjacentHTML('afterbegin', CHAT_EMPTY_HTML);
        }

        function addMessage(role, content, opts = {}) {
            const msg = document.createElement('div');
            msg.className = `msg ${role}`;
            const isImported = Boolean(opts.imported);
            if (isImported) msg.classList.add('is-imported');
            const userName = localStorage.getItem(USER_KEY) || 'U';
            const avatar = role === 'user' ? escapeHtml(userName.charAt(0).toUpperCase()) : 'AI';
            let extra = '';
            if (opts.thought) {
                extra = `<details class="think-box" open>
                    <summary class="think-header">${iconSvg('i-chevron-down', 'icon icon-sm arrow-icon')}${iconSvg('i-spark', 'icon icon-sm')}思考过程</summary>
                    <div class="think-content">${escapeHtml(opts.thought)}</div>
                </details>`;
            }
            if (opts.webResults) extra = renderWebResults(opts.webResults) + extra;
            const importedTag = isImported ? '<span class="imported-tag" title="来自历史对话导入">历史导入</span>' : '';
            msg.innerHTML = `
                <div class="avatar-sm" aria-hidden="true">${avatar}</div>
                <div class="bubble-wrap">
                    ${importedTag}
                    ${extra}
                    <div class="bubble">${role === 'user' ? escapeHtml(content).replace(/\n/g,'<br>') : renderMarkdown(content)}</div>
                </div>
            `;
            $('messageContainer').appendChild(msg);
            if (role === 'ai' && opts.actions !== false) attachMessageActions(msg);
            decorateCodeBlocks(msg);
            syncChatEmptyState();
            scrollMessages();
            return msg;
        }

        // 流式请求核心：把 text 的回复写进已存在的 aiMsg（首次发送与重新生成共用）
        async function runChatStream(text, aiMsg, options = {}) {
            if (chatBusy) return;
            chatBusy = true;
            const input = $('promptInput');
            const sendBtn = $('sendBtn');
            sendBtn.disabled = true;
            sendBtn.setAttribute('aria-busy', 'true');

            const bubble = aiMsg.querySelector('.bubble');
            const bubbleWrap = aiMsg.querySelector('.bubble-wrap');
            if (bubble) {
                bubble.className = 'bubble';
                bubble.removeAttribute('aria-busy');
                bubble.innerHTML = '<div class="nx-skeleton-group" style="gap:10px" aria-label="正在加载"><div class="nx-skeleton nx-skeleton-line w-80"></div><div class="nx-skeleton nx-skeleton-line w-60"></div><div class="nx-skeleton nx-skeleton-line w-40"></div></div>';
                bubble.setAttribute('aria-busy', 'true');
            }
            let aiActions = null;
            let thinkBox = null, thinkContent = null;
            let fullThink = '', fullAnswer = '';

            // 打字机：SSE 到达的正文先入队，再按帧匀速吐到气泡，避免整块刷屏
            let answerQueue = '', typingTimer = null, codeDecorateTimer = null;
            let lastRenderedLength = 0;
            const setStreamingCursor = (active) => {
                if (!bubble) return;
                bubble.classList.toggle('is-streaming', !!active);
            };
            const renderAnswer = () => {
                const nextLength = splitGraphemes(fullAnswer).length;
                const delta = Math.max(0, nextLength - lastRenderedLength);
                bubble.removeAttribute('aria-busy');
                bubble.innerHTML = renderMarkdown(fullAnswer);
                wrapStreamChars(bubble, delta);
                lastRenderedLength = nextLength;
                // 流式期间代码块也带高亮/复制；持续分段时做 120ms 防抖，done 再强制收口。
                if (codeDecorateTimer) {
                    window.clearTimeout(codeDecorateTimer);
                    codeDecorateTimer = null;
                }
                if (bubble.querySelector('pre')) {
                    codeDecorateTimer = window.setTimeout(() => {
                        codeDecorateTimer = null;
                        decorateCodeBlocks(bubble);
                        scrollMessages();
                    }, 120);
                }
                scrollMessages();
            };
            const startTyping = () => {
                if (typingTimer) return;
                setStreamingCursor(true);
                typingTimer = window.setInterval(() => {
                    if (!answerQueue) return;
                    const step = Math.max(1, Math.ceil(answerQueue.length / 18));
                    fullAnswer += answerQueue.slice(0, step);
                    answerQueue = answerQueue.slice(step);
                    renderAnswer();
                }, 24);
            };
            const flushTyping = () => {
                if (answerQueue) {
                    fullAnswer += answerQueue;
                    answerQueue = '';
                    renderAnswer();
                }
                if (typingTimer) { window.clearInterval(typingTimer); typingTimer = null; }
                // done / error / abort 后统一收起光标，避免残留闪烁。
                setStreamingCursor(false);
            };
            const ensureThinkBox = () => {
                if (thinkBox) return;
                thinkBox = document.createElement('details');
                thinkBox.className = 'think-box';
                thinkBox.open = true;
                thinkBox.innerHTML = `<summary class="think-header">${iconSvg('i-chevron-down', 'icon icon-sm arrow-icon')}${iconSvg('i-spark', 'icon icon-sm')}深度思考中<span class="thinking-dots"></span></summary><div class="think-content"></div>`;
                bubbleWrap.insertBefore(thinkBox, bubble);
                thinkContent = thinkBox.querySelector('.think-content');
            };
            const collapseThinkBox = () => {
                if (!thinkBox || !thinkBox.open) return;
                thinkBox.open = false;
                const header = thinkBox.querySelector('.think-header');
                header.innerHTML = `${iconSvg('i-chevron-down', 'icon icon-sm arrow-icon')}${iconSvg('i-spark', 'icon icon-sm')}思考过程（${fullThink.length} 字）`;
            };

            try {
                const resp = await api('/v1/chat/stream', {
                    method: 'POST',
                    body: JSON.stringify({
                        message: text,
                        mode: currentMode,
                        model: (window.NexusPrefs ? window.NexusPrefs.load().model : 'auto'),
                        deep_thinking: deepThinking || (window.NexusPrefs ? window.NexusPrefs.load().deepThinking : false),
                        web_search: webSearch,
                        persona: currentMode === 'role' ? personaDesc : null
                    })
                });

                if (!resp.ok) {
                    if (wasApiToastHandled(resp)) {
                        // 429 / 400 已由全局 Toast 说明原因：首次发送撤掉空的 AI 占位气泡并还原输入，
                        // 用户改完可直接重发；重新生成时保留原气泡位置并给出可读提示。
                        if (options.keepOnHandled) {
                            bubble.classList.add('bubble-error');
                            bubble.textContent = '请求未完成，请稍后重试';
                        } else {
                            aiMsg.remove();
                            input.value = text;
                            input.dispatchEvent(new Event('input'));
                        }
                        return;
                    }
                    let detail = `请求失败（${resp.status}）`;
                    try {
                        const errData = await parseJsonResponse(resp);
                        detail = errData.detail || errData.message || detail;
                    } catch (e) { /* 保留状态码提示 */ }
                    throw new Error(detail);
                }
                if (!resp.body) throw new Error('当前浏览器不支持流式响应');

                const ux = window.UxGuard;
                if (!ux) throw new Error('前端状态模块未加载，请刷新页面重试');
                const reader = resp.body.getReader();
                const decoder = new TextDecoder();
                const sseState = ux.createSseState();
                const shownNotices = new Set();

                // 流中途失败时，已经流出来的内容是用户等了几十秒的成果，不能一键清空。
                // 有内容就在下面追加一行虚线标记，没有内容才整块替换成错误文案。
                const appendInterruptNote = (message) => {
                    flushTyping();
                    bubble.classList.add('bubble-error', 'bubble-error-partial');
                    const note = document.createElement('div');
                    note.className = 'bubble-error-note';
                    note.textContent = '（回答中断：' + message + '）';
                    bubble.appendChild(note);
                    scrollMessages();
                };

                const handleSseEvent = (evt) => {
                    if (evt.type === 'thinking') {
                        // 思考增量：进可折叠面板，并实时滚到底部
                        ensureThinkBox();
                        fullThink += evt.content || '';
                        if (thinkContent) {
                            thinkContent.textContent = fullThink;
                            thinkContent.scrollTop = thinkContent.scrollHeight;
                        }
                    } else if (evt.type === 'thinking_start') {
                        // 兼容旧版后端的协议（灰度期）
                        ensureThinkBox();
                    } else if (evt.type === 'thinking_end') {
                        collapseThinkBox();
                    } else if (evt.type === 'content' || evt.type === 'answer') {
                        // 正文增量：正文一开始就把思考面板折叠，让出视觉焦点
                        collapseThinkBox();
                        answerQueue += evt.content || '';
                        startTyping();
                    } else if (evt.type === 'action') {
                        const chip = document.createElement('div');
                        chip.className = 'tool-action';
                        chip.innerHTML = iconSvg('i-spark', 'icon icon-sm') + ' ' + escapeHtml(evt.content || '调用工具');
                        bubbleWrap.insertBefore(chip, bubble);
                        scrollMessages();
                    } else if (evt.type === 'system_notice') {
                        // 多线路容灾：主线路挂了切备用时后端下发，聊天气泡上方浅色提示框
                        const label = ux.systemNoticeText(evt.content || evt.message);
                        if (shownNotices.has(label)) return;  // 重连 / 重复下发不叠加
                        shownNotices.add(label);
                        const note = document.createElement('div');
                        note.className = 'system-notice';
                        note.setAttribute('role', 'status');
                        note.setAttribute('aria-live', 'polite');
                        note.innerHTML = (window.NexusIcon ? NexusIcon('zap', 'icon icon-sm') : iconSvg('i-info', 'icon icon-sm')) +
                            '<span>' + escapeHtml(label) + '</span>';
                        bubbleWrap.insertBefore(note, bubble);
                        scrollMessages();
                    } else if (evt.type === 'web_results') {
                        const template = document.createElement('template');
                        template.innerHTML = renderWebResults(evt.results);
                        bubbleWrap.insertBefore(template.content.firstChild, thinkBox || bubble);
                    } else if (evt.type === 'error') {
                        const reason = evt.message || 'AI 返回了错误';
                        if (fullAnswer && fullAnswer.trim()) {
                            appendInterruptNote(reason);
                        } else {
                            flushTyping();
                            bubble.classList.add('bubble-error');
                            bubble.textContent = reason;
                        }
                    } else if (evt.type === 'done') {
                        flushTyping();
                        // done 是流式输出的唯一收口点：光标必须立即消失。
                        bubble.classList.remove('is-streaming');
                        if (codeDecorateTimer) {
                            window.clearTimeout(codeDecorateTimer);
                            codeDecorateTimer = null;
                        }
                        collapseThinkBox();
                        decorateCodeBlocks(bubble);
                        if (!aiActions) aiActions = attachMessageActions(aiMsg);
                        if (aiActions) aiActions.hidden = false;
                        scrollMessages();
                        if (!fullAnswer && !fullThink) {
                            bubble.textContent = '（无回复内容）';
                        }
                        if (window.NexusPrefs && window.NexusPrefs.load().tts && fullAnswer) {
                            speakText(fullAnswer);
                        }
                    }
                };

                const consumeSseEvents = (events) => {
                    for (const evt of events) {
                        try { handleSseEvent(evt); } catch (e) { /* 忽略单条坏事件，不打断整条流 */ }
                    }
                };

                while (true) {
                    const { done, value } = await reader.read();
                    if (done) break;
                    // ux.parseSseChunk 兼容 event: 行 / CRLF / 无空行 / 分块 / 坏帧
                    consumeSseEvents(ux.parseSseChunk(decoder.decode(value, { stream: true }), sseState));
                }
                // 收尾：flush 多字节解码残留 + 落地无空行结尾的尾帧
                consumeSseEvents(ux.parseSseChunk(decoder.decode(), sseState));
                consumeSseEvents(ux.finalizeSse(sseState));
            } catch (e) {
                const reason = e.message || '网络错误，请稍后重试';
                if (fullAnswer && fullAnswer.trim()) {
                    appendInterruptNote(reason);
                } else {
                    bubble.classList.add('bubble-error');
                    bubble.textContent = reason;
                }
            } finally {
                flushTyping();
                chatBusy = false;
                sendBtn.disabled = false;
                sendBtn.setAttribute('aria-busy', 'false');
                if (input === document.activeElement) focusOnDesktop(input);
            }
        }

        // 首次发送：先落用户气泡，再交给 runChatStream 渲染 AI 回复
        async function sendMessage() {
            if (chatBusy) return;
            const input = $('promptInput');
            const text = input.value.trim();
            if (!text) return;
            input.value = '';
            input.style.height = 'auto';

            scrollMessages(true);
            addMessage('user', text);
            const aiMsg = addMessage('ai', '', { actions: false });
            await runChatStream(text, aiMsg);
        }

        function previousUserText(aiMsg) {
            let node = aiMsg && aiMsg.previousElementSibling;
            while (node) {
                if (node.classList && node.classList.contains('msg') && node.classList.contains('user')) {
                    const bubble = node.querySelector('.bubble');
                    return bubble ? bubble.innerText.trim() : '';
                }
                node = node.previousElementSibling;
            }
            return '';
        }

        function resetAiMessage(aiMsg) {
            if (!aiMsg) return;
            aiMsg.querySelectorAll('.think-box, .tool-action, .system-notice, .web-results, .msg-actions, .bubble-error-note').forEach(node => node.remove());
            const bubble = aiMsg.querySelector('.bubble');
            if (bubble) {
                bubble.className = 'bubble';
                bubble.innerHTML = '';
            }
        }

        async function regenerateMessage(aiMsg) {
            if (!aiMsg || !aiMsg.classList.contains('ai')) return false;
            if (chatBusy) {
                showToast('正在生成回答，请稍候', 'info');
                return false;
            }
            const text = previousUserText(aiMsg);
            if (!text) {
                showToast('没有找到对应的提问，无法重新生成', 'warning');
                return false;
            }
            resetAiMessage(aiMsg);
            scrollMessages();
            await runChatStream(text, aiMsg, { keepOnHandled: true });
            return true;
        }

        // 反馈先打真实接口；仓库暂未提供 /v1/user/feedback 时落本地 Mock，交互不报错。
        async function sendMessageFeedback(aiMsg, kind) {
            const bubble = aiMsg && aiMsg.querySelector('.bubble');
            const content = bubble ? bubble.innerText.trim() : '';
            const payload = {
                kind: kind === 'dislike' ? 'dislike' : 'like',
                question: previousUserText(aiMsg).slice(0, 1000),
                answer: content.slice(0, 2000),
                page: location.pathname,
                created_at: new Date().toISOString(),
            };
            let delivered = false;
            try {
                const resp = await api('/v1/user/feedback', {
                    method: 'POST',
                    body: JSON.stringify(payload),
                });
                delivered = resp.ok;
            } catch (e) { /* 网络不可用时走本地 Mock */ }

            if (!delivered) {
                try {
                    const key = 'nexus.feedback.mock';
                    const list = JSON.parse(localStorage.getItem(key) || '[]');
                    list.push(payload);
                    localStorage.setItem(key, JSON.stringify(list.slice(-200)));
                } catch (e) { /* 隐私模式下 localStorage 不可写，忽略 */ }
            }
            const word = payload.kind === 'like' ? '感谢你的认可' : '已记录，我们会继续改进';
            showToast(delivered ? word : word + '（已本地记录）', 'success');
            return true;
        }

        window.NexusChat = {
            regenerate: regenerateMessage,
            feedback: sendMessageFeedback,
            previousUserText
        };

        $('sendBtn').onclick = sendMessage;
        installImeEnterGuard($('promptInput'), sendMessage);
        $('promptInput').addEventListener('input', function() {
            this.style.height = 'auto';
            this.style.height = Math.min(this.scrollHeight, 160) + 'px';
        });

        // ===== 端到端加密：对话上下文保存 / 读取 =====
        // 收集当前对话消息
        function collectMessages() {
            const msgs = $('messageContainer').querySelectorAll('.msg');
            const list = [];
            msgs.forEach(m => {
                const role = m.classList.contains('user') ? 'user' : 'assistant';
                const bubble = m.querySelector('.bubble');
                const content = bubble ? bubble.innerText.trim() : '';
                if (content) list.push({ role, content });
            });
            return list;
        }

        // ECDH 密钥交换，返回 { sessionId, encKey, macKey }
        async function ecdhHandshake() {
            const { keyPair, pubkeyB64 } = await ClientCrypto.ecdhGenerateKeyPair();
            const resp = await api('/v1/context/key-exchange', {
                method: 'POST',
                body: JSON.stringify({ client_pubkey: pubkeyB64 })
            });
            const data = await parseJsonResponse(resp, '密钥交换服务返回异常');
            if (!resp.ok || !data.ok) throw new Error(data.detail || '密钥交换失败');
            const shared = await ClientCrypto.ecdhComputeSharedSecret(keyPair, data.server_pubkey);
            const { encKey, macKey } = await ClientCrypto.deriveKeysFromShared(shared);
            return { sessionId: data.session_id, encKey, macKey };
        }

        // 保存对话上下文
        $('saveContextBtn').onclick = async () => {
            const btn = $('saveContextBtn');
            const label = $('saveContextLabel');
            const messages = collectMessages();
            if (messages.length === 0) { showToast('当前没有可保存的对话', 'info', 2400); return; }
            if (btn.disabled) return;
            btn.disabled = true;
            btn.setAttribute('aria-busy', 'true');
            label.textContent = '加密中…';
            try {
                const context = {
                    version: 1,
                    saved_at: new Date().toISOString(),
                    conversations: messages,
                };
                const plaintext = ClientCrypto.utf8Encode(JSON.stringify(context));

                // ECDH 密钥交换
                const { sessionId, encKey, macKey } = await ecdhHandshake();

                // 打包（gzip + 分片 + AES-GCM + HMAC）
                const packed = await ClientCrypto.packContextWithKeys(plaintext, encKey, macKey);
                const archiveId = 'ctx_' + Date.now() + '_' + Math.random().toString(36).slice(2, 8);

                // init
                const initResp = await api('/v1/context/save/init', {
                    method: 'POST',
                    body: JSON.stringify({
                        archive_id: archiveId,
                        session_id: sessionId,
                        total_chunks: packed.totalChunks,
                        chunk_hmacs: packed.chunks.map(c => ClientCrypto.bytesToHex(c.hmac)),
                        file_hash: packed.fileHash,
                        header: ClientCrypto.bytesToBase64(packed.header),
                        tail: ClientCrypto.bytesToBase64(packed.tail),
                        context_name: 'default',
                    })
                });
                const initData = await parseJsonResponse(initResp, '加密存档初始化失败');
                if (!initResp.ok || !initData.ok) throw new Error(initData.detail || '初始化失败');

                // 上传分片
                for (const chunk of packed.chunks) {
                    label.textContent = `上传 ${chunk.index + 1}/${packed.totalChunks}`;
                    const cResp = await api('/v1/context/save/chunk', {
                        method: 'POST',
                        body: JSON.stringify({
                            archive_id: archiveId,
                            session_id: sessionId,
                            chunk_index: chunk.index,
                            data: ClientCrypto.bytesToBase64(chunk.data),
                        })
                    });
                    const cData = await parseJsonResponse(cResp, '分片上传失败');
                    if (!cData.ok && !cData.duplicated) throw new Error(cData.detail || `分片 ${chunk.index} 上传失败`);
                }

                // complete
                const compResp = await api('/v1/context/save/complete', {
                    method: 'POST',
                    body: JSON.stringify({
                        archive_id: archiveId,
                        session_id: sessionId,
                        context_name: 'default',
                    })
                });
                const compData = await parseJsonResponse(compResp, '完成保存失败');
                if (!compResp.ok || !compData.ok) throw new Error(compData.detail || '完成保存失败');

                label.textContent = '已保存';
                showToast('对话已加密保存到服务器', 'success', 2400);
            } catch (e) {
                console.error(e);
                showToast('保存失败：' + (e.message || '未知错误'), 'error', 4200);
            } finally {
                btn.disabled = false;
                btn.setAttribute('aria-busy', 'false');
                setTimeout(() => { if (label) label.textContent = '保存'; }, 1800);
            }
        };

        // 读取对话上下文
        $('loadContextBtn').onclick = async () => {
            const btn = $('loadContextBtn');
            const label = $('loadContextLabel');
            if (btn.disabled) return;
            btn.disabled = true;
            btn.setAttribute('aria-busy', 'true');
            label.textContent = '解密中…';
            try {
                // ECDH 密钥交换
                const { sessionId, encKey, macKey } = await ecdhHandshake();

                // 读取
                const resp = await api('/v1/context/load', {
                    method: 'POST',
                    body: JSON.stringify({ session_id: sessionId, context_name: 'default' })
                });
                const data = await parseJsonResponse(resp, '读取存档失败');
                if (!resp.ok || !data.ok) throw new Error(data.detail || '读取失败');

                // 解包
                const header = ClientCrypto.base64ToBytes(data.header);
                const chunksData = data.chunks.map(c => ClientCrypto.base64ToBytes(c));
                const tail = ClientCrypto.base64ToBytes(data.tail);

                const plaintext = await ClientCrypto.unpackContextWithKeys(
                    header, chunksData, tail, encKey, macKey
                );

                // 校验哈希
                const hashBuf = await crypto.subtle.digest('SHA-256', plaintext);
                const fileHash = ClientCrypto.bytesToHex(new Uint8Array(hashBuf));
                if (fileHash !== data.file_hash) {
                    throw new Error('文件哈希不匹配，数据可能被篡改');
                }

                const context = JSON.parse(ClientCrypto.utf8Decode(plaintext));

                // 渲染对话
                $('messageContainer').innerHTML = '';
                for (const msg of (context.conversations || [])) {
                    addMessage(msg.role === 'user' ? 'user' : 'ai', msg.content, { imported: Boolean(msg.imported) });
                }
                syncChatEmptyState();

                label.textContent = '已读取';
                showToast('已读取加密存档', 'success', 2400);
            } catch (e) {
                console.error(e);
                showToast('读取失败：' + (e.message || '未知错误'), 'error', 4200);
            } finally {
                btn.disabled = false;
                btn.setAttribute('aria-busy', 'false');
                setTimeout(() => { if (label) label.textContent = '读取'; }, 1800);
            }
        };

        // ===== 导入外部对话 =====
        const importBackdrop = $('importModalBackdrop');
        const guideBackdrop = $('importGuideBackdrop');
        const importFileInput = $('importFileInput');
        const importFileSubmit = $('importFileSubmit');
        const importLinkSubmit = $('importLinkSubmit');
        const importStatus = $('importStatus');
        const HISTORY_IMPORT_MAX_BYTES = 5 * 1024 * 1024;
        const HISTORY_IMPORT_EXTS = ['.zip', '.json', '.txt', '.md'];
        let importBusy = false;
        let importTab = 'file';
        let importReturnFocus = null;

        function isHistoryFile(file) {
            if (!file) return false;
            const name = String(file.name || '').toLowerCase();
            return HISTORY_IMPORT_EXTS.some(ext => name.endsWith(ext));
        }

        function validateHistoryFile(file) {
            if (!file) return '请先选择历史对话文件。';
            if (!isHistoryFile(file)) return '仅支持 .zip / .json / .txt / .md 文件。';
            if (file.size > HISTORY_IMPORT_MAX_BYTES) return '文件不能超过 5 MB。';
            return '';
        }

        function setImportStatus(kind, message) {
            if (!importStatus) return;
            importStatus.hidden = !message;
            importStatus.className = 'import-status' + (kind ? ` is-${kind}` : '');
            importStatus.textContent = message || '';
        }

        function setImportBusy(busy) {
            importBusy = busy;
            importFileSubmit.disabled = busy || !(importFileInput.files && importFileInput.files[0]);
            importLinkSubmit.disabled = busy;
            importFileSubmit.textContent = busy && importTab === 'file' ? '导入中…' : '导入文件';
            importLinkSubmit.textContent = busy && importTab === 'link' ? '导入中…' : '导入链接';
        }

        function setImportTab(name) {
            importTab = name === 'link' ? 'link' : 'file';
            const isFile = importTab === 'file';
            $('importTabFile').classList.toggle('is-active', isFile);
            $('importTabLink').classList.toggle('is-active', !isFile);
            $('importTabFile').setAttribute('aria-selected', String(isFile));
            $('importTabLink').setAttribute('aria-selected', String(!isFile));
            $('importPanelFile').hidden = !isFile;
            $('importPanelLink').hidden = isFile;
            $('importPanelFile').classList.toggle('is-active', isFile);
            $('importPanelLink').classList.toggle('is-active', !isFile);
            if (isFile) importTabFileFocus(); else $('importLinkInput').focus();
        }

        function importTabFileFocus() {
            const active = importTab === 'file' ? $('importTabFile') : $('importTabLink');
            if (active) active.focus();
        }

        function resetImportModal() {
            setImportStatus('', '');
            setImportTab('file');
            setImportBusy(false);
            importFileInput.value = '';
            $('importFileName').textContent = '尚未选择文件';
            $('importFileName').title = '';
            $('importLinkInput').value = '';
            importFileSubmit.disabled = true;
        }

        function openImportModal(tab) {
            importReturnFocus = document.activeElement;
            resetImportModal();
            setImportTab(tab === 'link' ? 'link' : 'file');
            importBackdrop.hidden = false;
            document.body.classList.add('modal-open');
            setTimeout(() => importTabFileFocus(), 30);
        }

        function closeImportModal() {
            if (importBusy) return;
            importBackdrop.hidden = true;
            document.body.classList.remove('modal-open');
            const target = importReturnFocus && importReturnFocus.focus ? importReturnFocus : $('importContextBtn');
            if (target) target.focus();
            importReturnFocus = null;
        }

        function showImportedNotice(data) {
            const notice = document.createElement('div');
            const title = (data && data.title) ? data.title : '导入的对话';
            const source = (data && (data.source_name || data.source_host)) ? (data.source_name || data.source_host) : '文件';
            const count = data && data.message_count ? data.message_count : 1;
            notice.className = 'import-context-notice';
            notice.innerHTML = `
                <svg class="icon icon-sm" aria-hidden="true"><use href="#i-check-circle"></use></svg>
                <span>已导入「${escapeHtml(title)}」· ${Number(count)} 条对话，来源 ${escapeHtml(source)}。已保存为当前上下文。</span>
            `;
            $('messageContainer').appendChild(notice);
            scrollMessages();
        }

        function finishImport(data) {
            const title = (data && data.title) ? data.title : '导入的对话';
            const source = (data && (data.source_name || data.source_host)) ? (data.source_name || data.source_host) : '文件';
            const count = data && data.message_count ? data.message_count : 1;
            setImportStatus('success', `已导入「${title}」· ${Number(count)} 条对话，来源 ${source}，已作为当前上下文保存。`);
            showToast('已保存为「导入的对话」', 'success', 2600);
            showImportedNotice(data || {});
            setImportBusy(false);
            setTimeout(() => {
                if (!importBusy) {
                    importBackdrop.hidden = true;
                    document.body.classList.remove('modal-open');
                }
            }, 1200);
        }

        async function submitImportLink() {
            if (importBusy) return;
            const url = $('importLinkInput').value.trim();
            if (!url) {
                setImportStatus('error', '请先粘贴分享链接。');
                $('importLinkInput').focus();
                return;
            }
            setImportStatus('', '');
            setImportBusy(true);
            try {
                const resp = await api('/v1/context/import/link', {
                    method: 'POST',
                    body: JSON.stringify({ url })
                });
                const data = await parseJsonResponse(resp, '导入链接失败');
                if (!resp.ok || data.code !== 0) {
                    throw new Error(data.msg || data.detail || '导入链接失败');
                }
                finishImport(data.data || {});
            } catch (e) {
                setImportStatus('error', e.message || '导入失败，请稍后重试。');
                showToast(e.message || '导入失败', 'error', 4200);
            } finally {
                if (importBackdrop.hidden) setImportBusy(false);
                else setImportBusy(false);
            }
        }

        async function submitImportFile() {
            if (importBusy) return;
            const file = importFileInput.files && importFileInput.files[0];
            const validationError = validateHistoryFile(file);
            if (validationError) {
                setImportStatus('error', validationError);
                if (!file) importFileInput.focus();
                return;
            }
            setImportStatus('', '');
            setImportBusy(true);
            try {
                const form = new FormData();
                form.append('file', file, file.name);
                const resp = await api('/v1/context/import/history', { method: 'POST', body: form });
                const data = await parseJsonResponse(resp, '导入历史对话失败');
                if (!resp.ok || data.code !== 0) {
                    throw new Error(data.msg || data.detail || '导入历史对话失败');
                }
                finishImport(data.data || {});
            } catch (e) {
                setImportStatus('error', e.message || '导入失败，请稍后重试。');
                showToast(e.message || '导入失败', 'error', 4200);
            } finally {
                setImportBusy(false);
            }
        }

        $('importContextBtn').onclick = () => openImportModal('file');
        const importHistoryBtn = $('importHistoryBtn');
        if (importHistoryBtn) importHistoryBtn.onclick = () => openImportModal('file');
        $('importModalClose').onclick = closeImportModal;

        function openImportGuide() { if (guideBackdrop) guideBackdrop.hidden = false; }
        function closeImportGuide() { if (guideBackdrop) guideBackdrop.hidden = true; }
        const importGuideBtn = $('importGuideBtn');
        if (importGuideBtn) importGuideBtn.onclick = openImportGuide;
        const importGuideClose = $('importGuideClose');
        if (importGuideClose) importGuideClose.onclick = closeImportGuide;
        if (guideBackdrop) guideBackdrop.addEventListener('click', (e) => {
            if (e.target === guideBackdrop) closeImportGuide();
        });
        $('importTabFile').onclick = () => setImportTab('file');
        $('importTabLink').onclick = () => setImportTab('link');
        $('importLinkSubmit').onclick = submitImportLink;
        $('importFileSubmit').onclick = submitImportFile;
        importFileInput.onchange = () => {
            const file = importFileInput.files && importFileInput.files[0];
            $('importFileName').textContent = file
                ? `${truncateFileName(file.name, 32)} · ${(file.size / 1024).toFixed(1)} KB`
                : '尚未选择文件';
            $('importFileName').title = file ? file.name : '';
            const validationError = file ? validateHistoryFile(file) : '';
            importFileSubmit.disabled = !file || Boolean(validationError);
            if (validationError) {
                setImportStatus('error', validationError);
            } else {
                setImportStatus('', '');
            }
        };
        $('importLinkInput').addEventListener('keydown', (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                submitImportLink();
            }
        });
        importBackdrop.addEventListener('click', (e) => {
            if (e.target === importBackdrop) closeImportModal();
        });
        document.addEventListener('keydown', (e) => {
            if (e.key !== 'Escape') return;
            if (guideBackdrop && !guideBackdrop.hidden) { closeImportGuide(); return; }
            if (!importBackdrop.hidden) closeImportModal();
        });
        const importDrop = $('importDrop');
        ['dragenter', 'dragover'].forEach((eventName) => {
            importDrop.addEventListener(eventName, (e) => {
                e.preventDefault();
                importDrop.classList.add('is-dragover');
            });
        });
        ['dragleave', 'drop'].forEach((eventName) => {
            importDrop.addEventListener(eventName, (e) => {
                e.preventDefault();
                importDrop.classList.remove('is-dragover');
            });
        });
        importDrop.addEventListener('drop', (e) => {
            if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
                importFileInput.files = e.dataTransfer.files;
                importFileInput.onchange();
            }
        });

        // ===== 画图 =====
        $('drawBack').onclick = () => showView('view-modes');

        // ===== Python 计算器 =====
        $('calcBack').onclick = () => showView('view-modes');
        const calcExprEl = $('calcExpr');
        const calcResultEl = $('calcResult');
        const calcHistoryEl = $('calcHistory');
        let calcBuffer = '';   // 当前表达式缓冲（Python 语法）
        let calcHistory = [];  // 历史 [{expr, result}]

        function renderCalc() {
            // 显示用户按的按键原文（更直观），并同步 CSS 高亮
            const shown = calcBuffer || '0';
            calcExprEl.textContent = shown;
            // 表达式过长时滚到最右侧（scrollLeft 而非 scrollTop）
            calcExprEl.scrollLeft = calcExprEl.scrollWidth;
        }
        function setCalcResult(text, cls) {
            calcResultEl.textContent = text;
            calcResultEl.className = 'calc-result' + (cls ? ' ' + cls : '');
        }
        function renderCalcHistory() {
            if (calcHistory.length === 0) {
                calcHistoryEl.innerHTML = '<div class="calc-history-empty">历史记录将显示在这里</div>';
                return;
            }
            calcHistoryEl.innerHTML = calcHistory.map(function(h, i){
                return '<div class="calc-history-item" data-i="' + i + '">' +
                    '<div class="hi-expr">' + escapeHtml(h.expr) + '</div>' +
                    '<div class="hi-result">= ' + escapeHtml(h.result) + '</div>' +
                '</div>';
            }).join('');
            calcHistoryEl.querySelectorAll('.calc-history-item').forEach(function(item){
                item.onclick = function() {
                    var idx = +item.dataset.i;
                    calcBuffer = calcHistory[idx].expr;
                    setCalcResult('= ' + calcHistory[idx].result);
                    renderCalc();
                };
            });
        }

        // 把用户输入的计算表达式补全为合法 Python 表达式
        function normalizeCalcExpr(raw) {
            let s = raw.trim();
            if (!s) return s;
            // 1) 视觉符号归一化：× → *，÷ → /，− → -，^ → **，π → pi
            s = s.replace(/×/g, '*').replace(/÷/g, '/')
                  .replace(/−/g, '-').replace(/\^/g, '**')
                  .replace(/π/g, 'pi');
            // 2) 数字与常量/函数/左括号之间自动插入乘号：5pi → 5*pi, 5( → 5*(, 5sqrt( → 5*sqrt(, 5) → 5)*
            s = s.replace(/(\d)(\s*)(pi|e|tau|inf|nan|[a-z_]+\(|\()/g, '$1*$2$3');
            // 3) 右括号与数字/常量/函数/左括号之间插入乘号：)5 → )*5, )pi → )*pi, )sqrt( → )*sqrt(, )( → )*(
            s = s.replace(/\)(\s*)(\d|pi|e|tau|inf|nan|[a-z_]+\(|\()/g, ')*$1$2');
            // 4) 常量与数字/常量/函数/左括号之间插入乘号：pi5 → pi*5, pi( → pi*(, pisqrt( → pi*sqrt(
            s = s.replace(/\b(pi|e|tau|inf|nan)(\s*)(\d|\(|pi|e|tau|inf|nan|[a-z_]+\()/g, '$1*$2$3');
            // 5) 自动补全未闭合的左括号
            const opens = (s.match(/\(/g) || []).length;
            const closes = (s.match(/\)/g) || []).length;
            if (opens > closes) s += ')'.repeat(opens - closes);
            // 6) 末尾若是运算符或左括号，去掉
            s = s.replace(/[+\-*/.(]\s*$/, '');
            return s;
        }

        let calcBusy = false;
        async function evalCalc() {
            if (calcBusy || !calcBuffer.trim()) return;
            const userInput = calcBuffer;
            const normalized = normalizeCalcExpr(userInput);
            if (!normalized) { setCalcResult('表达式为空', 'error'); return; }

            // 纠错通知：归一化后的表达式与用户输入不同 → toast 提示
            if (normalized !== userInput.trim()) {
                showToast('已自动纠错: ' + userInput + ' → ' + normalized, 'info', 4000);
            }

            calcBusy = true;
            try {
                await _callCalc(normalized, false, userInput);
            } finally {
                calcBusy = false;
            }
        }

        async function _callCalc(exprToSend, confirmBig, originalInput) {
            setCalcResult(confirmBig ? '后台计算中（可能耗时）…' : '计算中…', 'loading');
            try {
                const resp = await api('/v1/calc', {
                    method: 'POST',
                    body: JSON.stringify({ expression: exprToSend, confirm_big: confirmBig })
                });
                const data = await parseJsonResponse(resp, '计算服务返回异常');
                // 超大数确认：后端返回 need_confirm=true
                if (resp.ok && data.need_confirm) {
                    setCalcResult('= 待确认', 'loading');
                    showAppModal({
                        title: '超大数计算确认',
                        message: (data.warning || '该计算可能耗时较长') + '\n\n' + (data.detail || ''),
                        icon: 'warning',
                        confirmText: '确认计算',
                        cancelText: '取消',
                        danger: false,
                        onConfirm: async () => {
                            await _callCalc(exprToSend, true, originalInput);
                        },
                        onCancel: () => { setCalcResult('= 已取消', 'loading'); }
                    });
                    return;
                }
                if (resp.ok && data.ok) {
                    setCalcResult('= ' + data.result);
                    if (data.truncated) {
                        showToast('结果超大已截断显示前 5000 位', 'warning', 5000);
                    }
                    calcHistory.unshift({ expr: originalInput, result: data.result });
                    if (calcHistory.length > 50) calcHistory = calcHistory.slice(0, 50);
                    renderCalcHistory();
                    // 计算成功后清空 buffer，把结果作为新起点（按运算符接续）
                    calcBuffer = '';
                } else {
                    // 计算错误 → 询问是否清零
                    const errMsg = data.detail || '计算失败';
                    setCalcResult(errMsg, 'error');
                    showAppModal({
                        title: '计算出错',
                        message: errMsg + '\n\n是否清零表达式？',
                        icon: 'error',
                        confirmText: '清零',
                        cancelText: '继续编辑',
                        danger: true,
                        onConfirm: () => {
                            calcBuffer = '';
                            setCalcResult('=');
                            renderCalc();
                            showToast('已清零', 'success', 1500);
                        },
                        onCancel: () => { /* 保留 buffer 让用户继续编辑 */ }
                    });
                }
            } catch (e) {
                const errMsg = '网络错误: ' + e.message;
                setCalcResult(errMsg, 'error');
                showAppModal({
                    title: '网络错误',
                    message: errMsg + '\n\n是否清零表达式？',
                    icon: 'error',
                    confirmText: '清零',
                    cancelText: '继续编辑',
                    danger: true,
                    onConfirm: () => {
                        calcBuffer = '';
                        setCalcResult('=');
                        renderCalc();
                    }
                });
            }
        }

        function handleCalcKey(k) {
            // 清空
            if (k === 'C') {
                calcBuffer = '';
                setCalcResult('=');
                renderCalc();
                return;
            }
            // 退格
            if (k === 'BACK') {
                calcBuffer = calcBuffer.slice(0, -1);
                renderCalc();
                return;
            }
            // 相反数（给整个表达式加负号，按一次开再按一次关）
            if (k === 'NEG') {
                if (!calcBuffer) {
                    calcBuffer = '-';
                } else if (calcBuffer.startsWith('-(') && calcBuffer.endsWith(')')) {
                    // 已是 -(expr) 形式，去掉外层
                    calcBuffer = calcBuffer.slice(2, -1);
                } else {
                    // 包成 -(expr)
                    calcBuffer = '-(' + calcBuffer + ')';
                }
                renderCalc();
                return;
            }
            // 等于：触发计算
            if (k === '=') {
                evalCalc();
                return;
            }
            // 运算符不能开头（除了负号）
            if ('+-*/'.includes(k) && !calcBuffer && k !== '-') return;
            // 防止连续两个运算符（替换前一个）
            const last = calcBuffer.slice(-1);
            if ('+-*/'.includes(k) && '+-*/'.includes(last)) {
                calcBuffer = calcBuffer.slice(0, -1) + k;
            } else {
                calcBuffer += k;
            }
            renderCalc();
        }

        // 绑定所有按键（用 pointerdown 反馈更快，避免 300ms 延迟）
        document.querySelectorAll('#calcKeys .ck').forEach(function(btn){
            // 用 click 兼容性好，但加 active 视觉反馈
            btn.addEventListener('click', function(e){
                e.preventDefault();
                handleCalcKey(btn.dataset.k);
            });
        });

        // 清空历史
        $('calcClearHist').onclick = function() {
            calcHistory = [];
            renderCalcHistory();
        };

        // 物理键盘支持（仅在计算器视图激活时）
        document.addEventListener('keydown', function(e){
            var calcView = $('view-calculator');
            if (!calcView || !calcView.classList.contains('active')) return;
            var tag = (e.target.tagName || '').toLowerCase();
            if (tag === 'input' || tag === 'textarea') return;
            var k = e.key;
            if (/[0-9.()]/.test(k)) { e.preventDefault(); handleCalcKey(k); }
            else if (k === '+') { e.preventDefault(); handleCalcKey('+'); }
            else if (k === '-') { e.preventDefault(); handleCalcKey('-'); }
            else if (k === '*') { e.preventDefault(); handleCalcKey('*'); }
            else if (k === '/') { e.preventDefault(); handleCalcKey('/'); }
            else if (k === 'Enter' || k === '=') { e.preventDefault(); handleCalcKey('='); }
            else if (k === 'Escape') { e.preventDefault(); handleCalcKey('C'); }
            else if (k === 'Backspace') { e.preventDefault(); handleCalcKey('BACK'); }
            else if (k === 'p' || k === 'P') { e.preventDefault(); handleCalcKey('pi'); }
        });

        renderCalc();
        renderCalcHistory();
        let drawBusy = false;
        async function sendDraw() {
            if (drawBusy) return;
            const text = $('drawInput').value.trim();
            if (!text) return;
            drawBusy = true;
            $('drawInput').value = '';
            $('drawBtn').disabled = true;
            $('drawBtn').setAttribute('aria-busy', 'true');
            $('drawEmpty').style.display = 'none';

            const [w, h] = $('drawSize').value.split('x').map(Number);
            const model = $('drawModel').value;
            const modelLabel = ($('drawModel').selectedOptions[0] || {}).textContent || model;
            let provider = 'auto';
            if (model === 'flux') provider = 'pollinations';
            else if (model.startsWith('agnes')) provider = 'agnes';
            else provider = 'qwen';

            const t0 = Date.now();
            const card = document.createElement('div');
            card.className = 'draw-card';
            card.innerHTML = `
                <div class="draw-loading">
                    <div class="spin-wrap"><div class="spin"></div></div>
                    <div class="loader-text">正在绘制…</div>
                    <div class="loader-sub">${w}×${h} · ${escapeHtml(modelLabel)}</div>
                    <div class="loader-sub draw-timer">0.0s</div>
                </div>
                <div class="info">${escapeHtml(text)}</div>`;
            $('drawGrid').prepend(card);

            // 计时器
            const timerEl = card.querySelector('.draw-timer');
            const timerId = setInterval(() => {
                if (timerEl) timerEl.textContent = `${((Date.now() - t0) / 1000).toFixed(1)}s`;
            }, 200);

            // 120s 超时
            const controller = new AbortController();
            const timeoutId = setTimeout(() => controller.abort(), 120000);

            try {
                const resp = await api('/v1/draw', {
                    method: 'POST',
                    body: JSON.stringify({ prompt: text, width: w, height: h, model, provider }),
                    signal: controller.signal,
                });
                clearTimeout(timeoutId);

                if (resp.ok) {
                    // 先看 content-type，正确判断是不是图片
                    const ct = resp.headers.get('content-type') || '';
                    const elapsed = ((Date.now() - t0) / 1000).toFixed(1);

                    if (ct.startsWith('image/')) {
                        const blob = await resp.blob();
                        const url = URL.createObjectURL(blob);
                        const img = document.createElement('img');
                        img.loading = 'lazy';
                        img.src = url;
                        img.alt = text;
                        img.title = '点击下载图片';
                        img.onclick = () => { const a = document.createElement('a'); a.href = url; a.download = `draw_${Date.now()}.jpg`; a.click(); };
                        const info = document.createElement('div');
                        info.className = 'info';
                        info.textContent = text;
                        const meta = document.createElement('div');
                        meta.className = 'draw-meta';
                        meta.textContent = `生成用时 ${elapsed}s · ${blob.size >= 1024 * 1024 ? (blob.size / 1024 / 1024).toFixed(1) + 'MB' : Math.round(blob.size / 1024) + 'KB'}`;
                        card.innerHTML = '';
                        card.appendChild(img);
                        card.appendChild(info);
                        card.appendChild(meta);
                        api('/v1/client/log', { method: 'POST', body: JSON.stringify({ action: 'draw_success', detail: `${text.slice(0, 60)} | ${elapsed}s`, level: 'success' }) }).catch(() => {});
                    } else {
                        // 后端返回了错误 JSON（虽然 200）
                        const err = await parseJsonResponse(resp, '返回格式异常');
                        showDrawError(card, err.detail || err.message || '返回内容不是图片');
                    }
                } else {
                    // 非 200，读错误 JSON
                    let detail = `请求失败（HTTP ${resp.status}）`;
                    try {
                        const err = await parseJsonResponse(resp);
                        detail = err.detail || err.message || detail;
                    } catch (e) {
                        detail = e.message || detail;
                    }
                    showDrawError(card, detail);
                    api('/v1/client/log', { method: 'POST', body: JSON.stringify({ action: 'draw_fail', detail, level: 'error' }) }).catch(() => {});
                }
            } catch (e) {
                if (e.name === 'AbortError') showDrawError(card, '请求超时（超过 120 秒），请重试或换用其他模型');
                else showDrawError(card, e.message || '网络错误');
            } finally {
                clearInterval(timerId);
                clearTimeout(timeoutId);
                drawBusy = false;
                $('drawBtn').disabled = false;
                $('drawBtn').setAttribute('aria-busy', 'false');
            }
        }

        function showDrawError(card, msg) {
            const promptText = card.querySelector('.info') ? card.querySelector('.info').textContent : '';
            card.innerHTML = `<div class="draw-error">
                <div class="err-icon">${iconSvg('i-error', 'icon icon-lg')}</div>
                <div>生成失败</div>
                <div class="err-detail">${escapeHtml(msg)}</div>
            </div>${promptText ? `<div class="info">${escapeHtml(promptText)}</div>` : ''}`;
        }
        $('drawBtn').onclick = sendDraw;
        $('drawInput').addEventListener('keydown', e => {
            if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); sendDraw(); }
        });

        // ===== 初始化 =====
        const OFFLINE_HTML_URL = '/offline.html';

        async function checkBackendOrFallback() {
            // 后端重启时给一次重试机会，避免瞬时失败直接跳到离线页
            for (let attempt = 0; attempt < 2; attempt++) {
                try {
                    const resp = await fetch('/health', { cache: 'no-store', signal: AbortSignal.timeout(4000) });
                    if (resp.ok) return true;
                } catch (e) {
                    console.warn('后端健康检查失败:', e);
                }
                if (attempt === 0) await new Promise(resolve => setTimeout(resolve, 600));
            }

            try {
                if (window.location.protocol !== 'file:') {
                    window.location.replace(OFFLINE_HTML_URL);
                }
            } catch (e) {
                console.warn('跳转到离线页失败:', e);
            }
            return false;
        }

        async function restoreSessionFromCookie() {
            // SSO 浏览器会话是 HttpOnly Cookie，前端读不到，只能同源静默换一张 JWT。
            try {
                const resp = await fetch('/v1/sso/session-token', {
                    method: 'POST',
                    credentials: 'same-origin',
                    cache: 'no-store',
                    signal: AbortSignal.timeout(2500)
                });
                if (!resp.ok) return false;
                const data = await resp.json();
                if (!data.token || !data.username) return false;
                setToken(data.token);
                localStorage.setItem(USER_KEY, data.username);
                renderUserIdentity(data);
                return true;
            } catch (e) {
                console.warn('会话 Cookie 自动恢复失败:', e);
                return false;
            }
        }

        async function initApp() {
            initChatSidebarResizer();
            // 有本地 token 时先直接进入，不再等 /health / window.load；
            // token 放后台校验，避免已登录用户刷新时先看到登录页。
            if (getToken()) {
                enterApp();
                const identity = await identityReady;
                if (identity.ok) {
                    checkBackendOrFallback().catch(() => {});
                    return;
                }
                if (!identity.unauthorized) {
                    // 网络暂时不可用：保留应用壳，后续健康检查会走离线页。
                    checkBackendOrFallback().catch(() => {});
                    return;
                }
                clearToken();
            }

            // 没有本地 token：先用长效 SSO Cookie 静默恢复，成功则同样无感进入。
            if (await restoreSessionFromCookie()) {
                enterApp();
                checkBackendOrFallback().catch(() => {});
                return;
            }

            revealBoot();
            showView('view-login');
            initQuickUnlock();
            checkBackendOrFallback().catch(() => {});
        }

        // 不能等 window.load：Puter.js 等外网脚本可能拖住 load 数秒，
        // 这正是刷新时先看到登录页的直接原因。DOM 一就绪就开始判定登录态。
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', initApp, { once: true });
        } else {
            window.setTimeout(initApp, 0);
        }

        // ===== 移动端抽屉（导航 / 对话设置） =====
        let drawerState = null;
        let drawerTrigger = null;

        function setDrawerExpanded(expanded) {
            ['navMenuBtn', 'chatMenuBtn'].forEach(id => {
                const btn = $(id);
                if (btn) btn.setAttribute('aria-expanded', expanded ? 'true' : 'false');
            });
        }

        function openDrawer(title, node) {
            const drawer = $('appDrawer');
            const slot = $('appDrawerSlot');
            if (!drawer || !slot) return;
            if (drawerState) closeDrawer();
            drawerTrigger = document.activeElement;
            if (node && node.parentNode) {
                drawerState = { node, parent: node.parentNode, next: node.nextSibling };
                slot.innerHTML = '';
                slot.appendChild(node);
            } else {
                slot.innerHTML = '';
            }
            $('appDrawerTitle').textContent = title || '菜单';
            drawer.dataset.open = 'true';
            drawer.setAttribute('aria-hidden', 'false');
            $('appDrawerBackdrop').classList.add('active');
            setDrawerExpanded(true);
            setTimeout(() => $('appDrawerClose').focus(), 60);
        }

        function closeDrawer() {
            const drawer = $('appDrawer');
            if (!drawer) return;
            if (drawerState) {
                const { node, parent, next } = drawerState;
                try {
                    parent.insertBefore(node, next && next.parentNode === parent ? next : null);
                } catch (e) { /* 节点可能已被移除 */ }
                drawerState = null;
            }
            drawer.dataset.open = 'false';
            drawer.setAttribute('aria-hidden', 'true');
            $('appDrawerBackdrop').classList.remove('active');
            setDrawerExpanded(false);
            if (drawerTrigger && typeof drawerTrigger.focus === 'function') {
                try { drawerTrigger.focus(); } catch (e) {}
            }
            drawerTrigger = null;
        }

        $('appDrawerClose').onclick = closeDrawer;
        $('appDrawerBackdrop').onclick = closeDrawer;
        $('navMenuBtn').onclick = () => openDrawer('账号与入口', document.querySelector('#view-modes .top-actions'));
        $('chatMenuBtn').onclick = () => openDrawer('对话设置', document.querySelector('#view-chat .toggles'));

        // 桌面宽度下自动收起抽屉
        const drawerMedia = window.matchMedia('(min-width: 901px)');
        const onDrawerMediaChange = event => { if (event.matches) closeDrawer(); };
        if (drawerMedia.addEventListener) drawerMedia.addEventListener('change', onDrawerMediaChange);
        else if (drawerMedia.addListener) drawerMedia.addListener(onDrawerMediaChange);

        // 统一 Escape：先关弹窗，再关抽屉，最后关 Python AI 面板
        document.addEventListener('keydown', event => {
            if (event.key !== 'Escape') return;
            const backdrop = $('appModalBackdrop');
            if (backdrop && backdrop.classList.contains('active')) { closeAppModal(); return; }
            const drawer = $('appDrawer');
            if (drawer && drawer.dataset.open === 'true') { closeDrawer(); return; }
            const aiPanel = $('pythonAiPanel');
            if (aiPanel && !aiPanel.hidden) { closePythonAiPanel(); }
        });

        // marked 配置
        if (window.marked) {
            marked.setOptions({ breaks: true, gfm: true });
        }

        // ============================================================
        // 自定义 UI 组件：Toast / 确认弹窗 / 广播弹窗（不借助浏览器 alert）
        // ============================================================
        // 确保容器存在
        (function ensureContainers() {
            if (!$('appToastStack')) {
                const t = document.createElement('div');
                t.id = 'appToastStack'; t.className = 'app-toast-stack';
                document.body.appendChild(t);
            }
            if (!$('appBroadcastStack')) {
                const b = document.createElement('div');
                b.id = 'appBroadcastStack'; b.className = 'app-broadcast-stack';
                document.body.appendChild(b);
            }
            if (!$('appModalBackdrop')) {
                const m = document.createElement('div');
                m.id = 'appModalBackdrop'; m.className = 'app-modal-backdrop';
                m.innerHTML = `
                    <div class="app-modal" role="dialog" aria-modal="true" aria-labelledby="modalTitle">
                        <div class="modal-icon info" id="modalIcon">${iconSvg('i-info')}</div>
                        <div class="modal-title" id="modalTitle">提示</div>
                        <div class="modal-msg" id="modalMsg"></div>
                        <input type="text" id="modalInput" class="modal-input" style="display:none;" autocomplete="off" />
                        <div class="modal-btns" id="modalBtns"></div>
                    </div>`;
                document.body.appendChild(m);
                m.addEventListener('click', (e) => {
                    if (e.target === m && m.dataset.backdropClose === '1') closeAppModal();
                });
            }
        })();

        const TOAST_ICONS = { success: 'i-check-circle', warning: 'i-warning', error: 'i-error', info: 'i-info' };

        function showToast(message, type = 'info', duration = 2500) {
            const stack = $('appToastStack');
            if (!stack) return;
            const item = document.createElement('div');
            item.className = 'toast-item toast-' + type;
            item.setAttribute('role', 'status');
            item.innerHTML = '<span class="toast-icon">' + iconSvg(TOAST_ICONS[type] || 'i-info', 'icon icon-sm') + '</span>' +
                '<span class="toast-msg"></span>' +
                '<span class="toast-close" title="关闭" role="button" tabindex="0">' + iconSvg('i-close', 'icon icon-sm') + '</span>';
            item.querySelector('.toast-msg').textContent = message;
            const closeBtn = item.querySelector('.toast-close');
            closeBtn.onclick = () => item.remove();
            closeBtn.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); item.remove(); } };
            stack.appendChild(item);
            if (duration > 0) setTimeout(() => {
                if (item.parentElement) {
                    item.style.opacity = '0';
                    item.style.transform = 'translateY(-6px)';
                    setTimeout(() => item.remove(), 250);
                }
            }, duration);
        }

        // 语音模块（voice.js）独立加载，复用主站的 Toast 样式与图标
        window.NexusToast = showToast;

        function setModalIcon(kind) {
            const el = $('modalIcon');
            if (!el) return;
            const map = { info: 'i-info', warning: 'i-warning', error: 'i-error', key: 'i-key' };
            el.className = 'modal-icon ' + (kind === 'key' ? 'info' : kind);
            el.innerHTML = iconSvg(map[kind] || 'i-info');
        }

        let _modalCallback = null;
        let _modalLastFocus = null;
        function showAppModal({ title, message, icon = 'info', confirmText = '确定', cancelText = '取消', danger = false, onConfirm = null, onCancel = null, backdropClose = false }) {
            const m = $('appModalBackdrop');
            if (!m) return;
            _modalLastFocus = document.activeElement;
            setModalIcon(icon);
            $('modalTitle').textContent = title || '提示';
            $('modalMsg').textContent = message || '';
            // 隐藏输入框（普通 modal 模式）
            const input = $('modalInput');
            if (input) { input.style.display = 'none'; input.value = ''; }
            const btns = $('modalBtns');
            btns.innerHTML = '';
            if (cancelText) {
                const cb = document.createElement('button');
                cb.type = 'button';
                cb.className = 'modal-btn btn-cancel';
                cb.textContent = cancelText;
                cb.onclick = () => { closeAppModal(); if (onCancel) onCancel(); };
                btns.appendChild(cb);
            }
            const ob = document.createElement('button');
            ob.type = 'button';
            ob.className = 'modal-btn ' + (danger ? 'btn-danger' : 'btn-confirm');
            ob.textContent = confirmText;
            ob.onclick = () => { closeAppModal(); if (onConfirm) onConfirm(); };
            btns.appendChild(ob);
            m.dataset.backdropClose = backdropClose ? '1' : '0';
            m.classList.add('active');
            _modalCallback = { onConfirm, onCancel };
            setTimeout(() => ob.focus(), 30);
        }
        // 带输入框的弹窗（替代浏览器 prompt()，移动端友好）
        function showAppPrompt({ title, message = '', placeholder = '', defaultValue = '', confirmText = '确定', cancelText = '取消', onConfirm = null, onCancel = null, backdropClose = false }) {
            const m = $('appModalBackdrop');
            if (!m) return;
            _modalLastFocus = document.activeElement;
            setModalIcon('key');
            $('modalTitle').textContent = title || '请输入';
            $('modalMsg').textContent = message;
            const input = $('modalInput');
            if (input) {
                input.style.display = 'block';
                input.placeholder = placeholder;
                input.value = defaultValue;
                // Enter 键提交
                input.onkeydown = (e) => {
                    if (e.key === 'Enter') {
                        const v = input.value.trim();
                        closeAppModal();
                        if (onConfirm) onConfirm(v);
                    } else if (e.key === 'Escape') {
                        closeAppModal();
                        if (onCancel) onCancel();
                    }
                };
            }
            const btns = $('modalBtns');
            btns.innerHTML = '';
            if (cancelText) {
                const cb = document.createElement('button');
                cb.className = 'modal-btn btn-cancel';
                cb.textContent = cancelText;
                cb.onclick = () => { closeAppModal(); if (onCancel) onCancel(); };
                btns.appendChild(cb);
            }
            const ob = document.createElement('button');
            ob.className = 'modal-btn btn-confirm';
            ob.textContent = confirmText;
            ob.onclick = () => {
                const v = input ? input.value.trim() : '';
                closeAppModal();
                if (onConfirm) onConfirm(v);
            };
            btns.appendChild(ob);
            m.dataset.backdropClose = backdropClose ? '1' : '0';
            m.classList.add('active');
            // 自动聚焦输入框
            setTimeout(() => { if (input) input.focus(); }, 50);
        }
        function closeAppModal() {
            const m = $('appModalBackdrop');
            if (m) m.classList.remove('active');
            _modalCallback = null;
            if (_modalLastFocus && typeof _modalLastFocus.focus === 'function') {
                try { _modalLastFocus.focus(); } catch (e) {}
            }
            _modalLastFocus = null;
        }

        const BC_ICONS = { info: 'i-info', warning: 'i-warning', error: 'i-error' };
        function showBroadcast(message, level = 'info', sender = '', target = '全体') {
            const stack = $('appBroadcastStack');
            if (!stack) return;
            const item = document.createElement('div');
            item.className = 'app-broadcast bc-' + level;
            item.setAttribute('role', 'alert');
            const time = new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
            item.innerHTML = `
                <div class="bc-icon">${iconSvg(BC_ICONS[level] || 'i-info', 'icon icon-sm')}</div>
                <div class="bc-body">
                    <div class="bc-title">来自 ${escapeHtml(sender || '管理员')} · ${escapeHtml(target)} · ${time}</div>
                    <div class="bc-msg"></div>
                </div>
                <div class="bc-close" title="关闭" role="button" tabindex="0">${iconSvg('i-close', 'icon icon-sm')}</div>`;
            item.querySelector('.bc-msg').textContent = message;
            const closeBtn = item.querySelector('.bc-close');
            closeBtn.onclick = () => item.remove();
            closeBtn.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); item.remove(); } };
            stack.appendChild(item);
            // 警告和错误不会自动消失，需要手动关闭；info 5 秒后自动消失
            if (level === 'info') {
                setTimeout(() => {
                    if (item.parentElement) {
                        item.style.opacity = '0';
                        setTimeout(() => item.remove(), 300);
                    }
                }, 5000);
            }
        }

        // ============================================================
        // 广播 SSE 订阅
        // ============================================================
        function startBroadcastStream() {
    const token = getToken();
    if (!token) return;

    // 如果之前有正在运行的连接，先中断它
    if (window._broadcastAbort) {
        try { window._broadcastAbort.abort(); } catch (e) {}
    }
    
    const abortController = new AbortController();
    window._broadcastAbort = abortController;

    fetch('/v1/broadcast/subscribe', {
        method: 'GET',
        headers: {
            'Authorization': 'Bearer ' + token, // 把 Token 藏在 Header 里
            'Accept': 'text/event-stream'
        },
        signal: abortController.signal
    }).then(response => {
        if (!response.ok) throw new Error('HTTP status ' + response.status);
        
        const reader = response.body.getReader();
        const decoder = new TextDecoder('utf-8');
        let buffer = '';

        function read() {
            reader.read().then(({ done, value }) => {
                if (done) {
                    console.log('[broadcast] 连接关闭，3秒后重连');
                    setTimeout(startBroadcastStream, 3000);
                    return;
                }
                
                buffer += decoder.decode(value, { stream: true });
                
                // 按空行划分 SSE 事件块
                let index;
                while ((index = buffer.indexOf('\n\n')) !== -1) {
                    const chunk = buffer.slice(0, index);
                    buffer = buffer.slice(index + 2);
                    
                    let eventType = 'message';
                    let dataStr = '';
                    
                    const lines = chunk.split('\n');
                    for (const line of lines) {
                        if (line.startsWith('event: ')) eventType = line.slice(7).trim();
                        else if (line.startsWith('data: ')) dataStr = line.slice(6).trim();
                    }
                    
                    if (eventType === 'hello') {
                        console.log('[broadcast] 订阅成功', dataStr);
                    } else if (eventType === 'broadcast') {
                        try {
                            const d = JSON.parse(dataStr);
                            // 这里保留了你截图里原来的处理逻辑
                            showBroadcast(d.message, d.level || 'info', d.sender || '管理员', d.target || '全体');
                        } catch (err) { console.warn('广播解析失败', err); }
                    }
                }
                read(); // 继续读取下一块数据
            }).catch(err => {
                if (err.name === 'AbortError') return;
                console.warn('[broadcast] 连接异常，3秒后重连', err);
                setTimeout(startBroadcastStream, 3000);
            });
        }
        read();

    }).catch(err => {
        if (err.name === 'AbortError') return;
        console.warn('广播订阅初始化失败', err);
        setTimeout(startBroadcastStream, 3000);
    });
}

function stopBroadcastStream() {
    if (window._broadcastAbort) {
        try { window._broadcastAbort.abort(); } catch (e) {}
        window._broadcastAbort = null;
    }
}
    
        window.startBroadcastStream = startBroadcastStream;
        window.stopBroadcastStream = stopBroadcastStream;

        // ===== 微信登录 =====
        // 微信内：绿色按钮直跳授权端点（同标签页，回调页自带 3 秒回首页兜底）。
        // 微信外：电脑端展示二维码，手机微信扫码走同一套网页授权，电脑端轮询取票。
        // STRICT_UA_ONLY 改回 true 即恢复「非微信一律隐藏」的旧规则。
        (function initWechatLogin() {
            const STRICT_UA_ONLY = false;
            const box = $('wechatLogin');
            const btn = $('wechatLoginBtn');
            const hint = $('wechatHint');
            const copyBtn = $('wechatCopyLink');
            const qrBox = $('wechatQr');
            const qrCanvas = $('wechatQrCanvas');
            const qrRefresh = $('wechatQrRefresh');
            if (!box || !btn || !window.UxGuard) return;
            const consent = $('loginPrivacyConsent');
            const allowed = () => !consent || consent.checked;
            const mode = window.UxGuard.wechatLoginMode(
                navigator.userAgent,
                new URLSearchParams(window.location.search),
                STRICT_UA_ONLY,
                navigator.maxTouchPoints || 0
            );
            if (!mode.visible) return;
            const mobileRedirect = mode.primary && mode.reason === 'mobile';
            if (mobileRedirect) {
                btn.style.display = '';
                const label = btn.querySelector('span');
                if (label) label.textContent = '跳转到微信登录';
                btn.setAttribute('aria-label', '跳转到微信登录');
                if (hint) {
                    hint.textContent = '微信外部浏览器可能拦截授权；若提示“请在微信客户端打开链接”，请复制本页链接到微信里打开。';
                    hint.hidden = false;
                }
                if (copyBtn) {
                    copyBtn.hidden = false;
                    copyBtn.onclick = async () => {
                        const link = window.location.href;
                        try {
                            if (!navigator.clipboard || !navigator.clipboard.writeText) throw new Error('no clipboard');
                            await navigator.clipboard.writeText(link);
                            showToast('链接已复制，请到微信里打开', 'success', 3000);
                        } catch (e) {
                            window.prompt('复制下面的链接到微信里打开', link);
                        }
                    };
                }
            }
            box.hidden = !allowed();
            if (mode.primary) {
                btn.disabled = !allowed();
                if (consent) {
                    consent.addEventListener('change', () => {
                        box.hidden = !allowed();
                        btn.disabled = !allowed();
                    });
                }
                btn.addEventListener('click', () => {
                    if (!allowed()) return;
                    window.location.href = window.UxGuard.WECHAT_AUTHORIZE_PATH;
                });
                return;
            }
            // 非微信浏览器：隐藏绿色按钮，改成扫码区（.wechat-button 有 display:flex，
            // 只设 hidden 属性压不住，必须改 style）。
            btn.style.display = 'none';
            if (hint) hint.hidden = true;
            if (!qrBox || !qrCanvas) return;
            qrBox.hidden = !allowed();

            let pollTimer = null;
            let qrGeneration = 0;   // 每次刷新自增，让旧轮询自行退出

            function stopPolling() {
                if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
            }

            function fail(message) {
                stopPolling();
                qrCanvas.innerHTML = '';
                qrCanvas.classList.remove('is-loading');
                qrRefresh.hidden = false;
                qrRefresh.textContent = message;
            }

            function ensureQrLib() {
                if (typeof window.qrcode === 'function') return Promise.resolve();
                if (window.__qrLibPromise) return window.__qrLibPromise;
                window.__qrLibPromise = new Promise((resolve, reject) => {
                    const script = document.createElement('script');
                    script.src = 'vendor/qrcode-generator.js';
                    script.onload = () => {
                        if (typeof window.qrcode === 'function') resolve();
                        else reject(new Error('二维码组件加载失败'));
                    };
                    script.onerror = () => {
                        window.__qrLibPromise = null;
                        reject(new Error('二维码组件加载失败'));
                    };
                    document.head.appendChild(script);
                });
                return window.__qrLibPromise;
            }

            function renderQr(text) {
                const qr = window.qrcode(0, 'M');
                qr.addData(text);
                qr.make();
                qrCanvas.innerHTML = qr.createSvgTag({ cellSize: 4, margin: 1, alt: '微信扫码登录' });
            }

            function poll(ticket, generation, deadline) {
                if (generation !== qrGeneration) return;
                fetch('/v1/auth/wechat/qr/poll?ticket=' + encodeURIComponent(ticket), {
                    credentials: 'same-origin', cache: 'no-store'
                }).then((resp) => resp.json()).then((data) => {
                    if (generation !== qrGeneration) return;
                    if (data && data.status === 'ok' && data.token) {
                        stopPolling();
                        setToken(data.token);
                        localStorage.setItem(USER_KEY, data.username || '用户');
                        enterApp();
                        return;
                    }
                    if ((data && data.status === 'expired') || Date.now() > deadline) {
                        fail('二维码已过期，点此刷新');
                        return;
                    }
                    pollTimer = setTimeout(() => poll(ticket, generation, deadline), 2000);
                }).catch(() => {
                    if (generation !== qrGeneration) return;
                    if (Date.now() > deadline) { fail('网络异常，点此重试'); return; }
                    pollTimer = setTimeout(() => poll(ticket, generation, deadline), 2500);
                });
            }

            async function startQr() {
                if (!allowed()) return;
                stopPolling();
                qrGeneration += 1;
                const generation = qrGeneration;
                qrRefresh.hidden = true;
                qrCanvas.innerHTML = '';
                qrCanvas.classList.add('is-loading');
                try {
                    // 二维码组件与取票并行加载，避免串行等待把“生成中”拖长。
                    const libPromise = ensureQrLib();
                    const resp = await fetch('/v1/auth/wechat/qr/ticket', {
                        credentials: 'same-origin', cache: 'no-store'
                    });
                    const data = await resp.json().catch(() => ({}));
                    if (!resp.ok || !data || !data.ticket) {
                        throw new Error((data && data.message) || '二维码获取失败');
                    }
                    await libPromise;
                    if (generation !== qrGeneration) return;
                    renderQr(data.scan_url);
                    qrCanvas.classList.remove('is-loading');
                    const deadline = Date.now() + (data.expires_in || 300) * 1000;
                    pollTimer = setTimeout(() => poll(data.ticket, generation, deadline), 1500);
                } catch (e) {
                    fail((e && e.message ? e.message : '二维码获取失败') + '，点此重试');
                }
            }

            let qrStarted = false;
            function syncQr() {
                const ok = allowed();
                box.hidden = !ok;
                if (!ok) {
                    qrStarted = false;
                    qrGeneration += 1;
                    stopPolling();
                    qrBox.hidden = true;
                    return;
                }
                qrBox.hidden = false;
                if (!qrStarted) {
                    qrStarted = true;
                    startQr();
                }
            }

            if (consent) consent.addEventListener('change', syncQr);
            qrRefresh.addEventListener('click', () => { if (allowed()) startQr(); });
            syncQr();
        })();
    


/* ===== 设置中心入口 & 语音播报 ===== */

// 浏览器内置朗读：后端 /v1/audio/tts 未就绪时的兜底。
// 浏览器不支持或没有中文语音时静默跳过，不打断聊天。
function speakWithBrowser(text) {
    try {
        if (!('speechSynthesis' in window)) return;
        const plain = String(text || '')
            .replace(/```[\s\S]*?```/g, '代码块')
            .replace(/[#*_>`~]/g, '')
            .trim();
        if (!plain) return;

        // Chrome 首次调用 getVoices() 往往是空数组（语音列表异步加载），
        // 这里等到 voiceschanged 再挑中文音色，避免朗读成英文口音或不发声。
        const speakNow = (voices) => {
            try {
                window.speechSynthesis.cancel();
                const utterance = new SpeechSynthesisUtterance(plain.slice(0, 4000));
                utterance.lang = 'zh-CN';
                utterance.rate = 1.02;
                const zh = (voices || []).find(v => /^zh|Chinese/i.test(v.lang + v.name));
                if (zh) utterance.voice = zh;
                window.speechSynthesis.speak(utterance);
            } catch (e) {
                /* 朗读失败不影响聊天 */
            }
        };

        const voices = window.speechSynthesis.getVoices();
        if (voices && voices.length) {
            speakNow(voices);
            return;
        }
        let done = false;
        const once = () => {
            if (done) return;
            done = true;
            window.speechSynthesis.removeEventListener('voiceschanged', once);
            speakNow(window.speechSynthesis.getVoices());
        };
        window.speechSynthesis.addEventListener('voiceschanged', once);
        // 300ms 兜底：某些浏览器不触发 voiceschanged，但也别让播报无限等待
        setTimeout(once, 300);
    } catch (e) {
        /* 朗读失败不影响聊天 */
    }
}

// 统一朗读入口：优先走后端 TTS（voice.js），接口不可用时自动退回浏览器朗读。
function speakText(text) {
    if (window.NexusVoice && typeof window.NexusVoice.speak === 'function') {
        window.NexusVoice.speak(text);
        return;
    }
    speakWithBrowser(text);
}
window.NexusBrowserTTS = speakWithBrowser;

(function setupUserMenu() {
    const root = $('userMenu');
    const trigger = $('userMenuBtn');
    const pop = $('userMenuPop');
    if (!root || !trigger || !pop) return;

    const setOpen = (open) => {
        root.setAttribute('data-open', open ? 'true' : 'false');
        trigger.setAttribute('aria-expanded', open ? 'true' : 'false');
        pop.hidden = !open;
    };

    trigger.addEventListener('click', (event) => {
        event.stopPropagation();
        setOpen(pop.hidden);
    });
    document.addEventListener('click', (event) => {
        if (!root.contains(event.target)) setOpen(false);
    });
    document.addEventListener('keydown', (event) => {
        if (event.key === 'Escape') setOpen(false);
    });

    // 退出登录复用标题栏按钮的处理逻辑，避免写两套
    $('menuLogout').addEventListener('click', () => {
        setOpen(false);
        const btn = $('logoutBtn');
        if (btn) btn.click();
    });
})();
