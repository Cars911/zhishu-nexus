/* 设置中心逻辑：个人资料 / 账号与安全 / AI 偏好 / 交互与实验。
 * 全部原生 JS；偏好类改动 onchange 立即写 localStorage，只有头像需要点「保存头像」。 */
(function () {
    'use strict';

    const TOKEN_KEY = 'ai_gateway_token';
    const USER_KEY = 'ai_gateway_user';
    const CUSTOM_MENU_KEY = 'custom_context_menu';
    const $ = (id) => document.getElementById(id);

    const token = localStorage.getItem(TOKEN_KEY);
    if (!token) {
        location.replace('/');
        return;
    }

    let profile = { username: '', uid: '', nickname: '', avatar_url: '', display_name: '' };
    let pendingAvatarFile = null;
    const profileChannel = typeof BroadcastChannel === 'function'
        ? new BroadcastChannel('nexus-profile') : null;

    function broadcastProfileUpdate() {
        if (profile.username) localStorage.setItem(USER_KEY, profile.username);
        if (profile.nickname) localStorage.setItem('nexus.nickname', profile.nickname);
        else localStorage.removeItem('nexus.nickname');
        localStorage.setItem('nexus.profile.rev', String(Date.now()));
        if (profileChannel) profileChannel.postMessage({ type: 'profile' });
    }

    // ---------------------------------------------------------------- 通用

    let toastTimer = null;
    function toast(message, kind) {
        const node = $('toast');
        node.textContent = message;
        node.className = 'toast show' + (kind ? ' ' + kind : '');
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => { node.className = 'toast'; }, 2600);
    }

    async function api(path, options) {
        const opts = Object.assign({ headers: {} }, options || {});
        opts.headers = Object.assign({ Authorization: 'Bearer ' + token }, opts.headers || {});
        if (opts.body && !opts.headers['Content-Type'] && !(opts.body instanceof FormData)) {
            opts.headers['Content-Type'] = 'application/json';
        }
        const resp = await fetch(path, opts);
        if (resp.status === 401) {
            localStorage.removeItem(TOKEN_KEY);
            location.replace('/');
            throw new Error('登录已失效');
        }
        return resp;
    }

    async function readDetail(resp, fallback) {
        try {
            const data = await resp.json();
            if (data && data.detail) return String(data.detail);
        } catch (e) { /* 非 JSON */ }
        return fallback || ('请求失败（' + resp.status + '）');
    }

    // 用 UID 派生一个稳定的几何渐变头像（不联网、每次打开都一样）
    function uidHash(uid) {
        let h = 2166136261;
        const text = String(uid || 'NX');
        for (let i = 0; i < text.length; i += 1) {
            h ^= text.charCodeAt(i);
            h = Math.imul(h, 16777619);
        }
        return Math.abs(h);
    }

    function defaultAvatarSvg(uid, seedText) {
        const h = uidHash(uid);
        const hue1 = h % 360;
        const hue2 = (hue1 + 48 + (h % 40)) % 360;
        const rotate = (h >> 5) % 360;
        const initial = String(seedText || 'N').replace(/[<>&"'`]/g, '').slice(0, 1).toUpperCase() || 'N';
        const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96">
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="hsl(${hue1},78%,58%)"/><stop offset="1" stop-color="hsl(${hue2},72%,42%)"/></linearGradient></defs>
<rect width="96" height="96" fill="url(#g)"/>
<g transform="rotate(${rotate} 48 48)" opacity=".28" fill="#fff">
<rect x="18" y="18" width="26" height="26" rx="6"/><rect x="52" y="42" width="26" height="26" rx="6"/></g>
<text x="48" y="60" text-anchor="middle" font-family="Inter, system-ui, sans-serif" font-size="40" font-weight="700" fill="#fff" opacity=".92">${initial}</text>
</svg>`;
        return 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
    }

    function renderAvatar() {
        const box = $('avatarPreview');
        if (profile.avatar_url) {
            box.innerHTML = '<img alt="当前头像" src="' + profile.avatar_url.replace(/"/g, '&quot;') + '">';
        } else {
            const src = defaultAvatarSvg(profile.uid, profile.display_name || profile.username);
            box.innerHTML = '<img alt="默认头像" src="' + src + '">';
        }
    }

    function renderProfile() {
        $('usernameLabel').textContent = profile.username || '—';
        $('uidValue').textContent = profile.uid || '—';
        $('nicknameInput').value = profile.nickname || '';
        $('nicknameInput').placeholder = profile.username ? ('默认：' + profile.username) : '给自己起个名字';
        renderAvatar();
        document.title = (profile.display_name || '设置中心') + ' · 设置 · 智枢';
    }

    async function loadProfile() {
        const resp = await api('/v1/user/profile');
        if (!resp.ok) {
            toast(await readDetail(resp, '读取资料失败'), 'error');
            return;
        }
        profile = await resp.json();
        if (profile.username) localStorage.setItem(USER_KEY, profile.username);
        renderProfile();
    }

    // ---------------------------------------------------------------- 个人资料

    $('nicknameSave').addEventListener('click', async () => {
        const nickname = $('nicknameInput').value.trim();
        const resp = await api('/v1/user/profile', {
            method: 'POST',
            body: JSON.stringify({ nickname: nickname })
        });
        if (!resp.ok) {
            toast(await readDetail(resp, '昵称没保存成功'), 'error');
            return;
        }
        const body = await resp.json();
        profile = Object.assign(profile, body.profile || body);
        renderProfile();
        broadcastProfileUpdate();
        toast('昵称已更新', 'ok');
    });

    $('avatarInput').addEventListener('change', (event) => {
        const file = event.target.files && event.target.files[0];
        if (!file) return;
        if (file.size > 2 * 1024 * 1024) {
            toast('图片超过 2MB，先压一下再传', 'error');
            event.target.value = '';
            return;
        }
        pendingAvatarFile = file;
        const pick = $('avatarPickLabel');
        if (pick) pick.textContent = file.name.length > 14 ? file.name.slice(0, 12) + '…' : file.name;
        const url = URL.createObjectURL(file);
        $('avatarPreview').innerHTML = '<img alt="待保存头像" src="' + url + '">';
        toast('预览中，点「保存头像」才会上传');
    });

    $('avatarSave').addEventListener('click', async () => {
        if (!pendingAvatarFile) {
            toast('先选一张图片');
            return;
        }
        const form = new FormData();
        form.append('file', pendingAvatarFile);
        const button = $('avatarSave');
        button.disabled = true;
        try {
            const resp = await api('/v1/user/avatar', { method: 'POST', body: form });
            if (!resp.ok) {
                toast(await readDetail(resp, '头像上传失败'), 'error');
                return;
            }
            const body = await resp.json();
            profile = Object.assign(profile, body.profile || body);
            pendingAvatarFile = null;
            $('avatarInput').value = '';
            const pick = $('avatarPickLabel');
            if (pick) pick.textContent = '选择图片';
            renderProfile();
            broadcastProfileUpdate();
            toast('头像已更新', 'ok');
        } finally {
            button.disabled = false;
        }
    });

    // ---------------------------------------------------------------- 账号与安全

    $('uidCopy').addEventListener('click', async () => {
        const text = profile.uid || '';
        if (!text) return;
        try {
            if (navigator.clipboard && window.isSecureContext) {
                await navigator.clipboard.writeText(text);
                toast('UID 已复制', 'ok');
                return;
            }
            throw new Error('no clipboard');
        } catch (e) {
            const range = document.createRange();
            const node = $('uidValue');
            range.selectNodeContents(node);
            const sel = window.getSelection();
            sel.removeAllRanges();
            sel.addRange(range);
            const ok = document.execCommand && document.execCommand('copy');
            sel.removeAllRanges();
            toast(ok ? 'UID 已复制' : '复制被浏览器拦了，已选中 UID，请手动复制', ok ? 'ok' : 'error');
        }
    });

    $('passwordSave').addEventListener('click', async () => {
        const oldPassword = $('oldPassword').value;
        const next = $('newPassword').value;
        const confirm = $('confirmPassword').value;

        if (!oldPassword || !next) { toast('当前密码和新密码都要填', 'error'); return; }
        if (next !== confirm) { toast('两次输入的新密码不一致', 'error'); return; }
        if (next.length < 10) { toast('新密码至少 10 位', 'error'); return; }
        if (!/[A-Za-z]/.test(next) || !/\d/.test(next)) { toast('新密码要同时包含字母和数字', 'error'); return; }
        if (next === oldPassword) { toast('新密码不能和旧密码一样', 'error'); return; }

        const button = $('passwordSave');
        button.disabled = true;
        try {
            const resp = await api('/v1/auth/password', {
                method: 'POST',
                body: JSON.stringify({ old_password: oldPassword, new_password: next })
            });
            if (!resp.ok) {
                toast(await readDetail(resp, '密码没改成功'), 'error');
                return;
            }
            $('oldPassword').value = '';
            $('newPassword').value = '';
            $('confirmPassword').value = '';
            toast('密码已修改，正在退出登录…', 'ok');
            setTimeout(() => {
                localStorage.removeItem(TOKEN_KEY);
                localStorage.removeItem(USER_KEY);
                location.replace('/');
            }, 1400);
        } finally {
            button.disabled = false;
        }
    });

    // ---------------------------------------------------------------- AI 偏好

    function isCustomContextMenuEnabled() {
        try { return localStorage.getItem(CUSTOM_MENU_KEY) !== 'false'; } catch (e) { return true; }
    }

    function renderPrefs() {
        const prefs = window.NexusPrefs.load();
        const select = $('modelSelect');
        select.innerHTML = '';
        window.NexusPrefs.MODELS.forEach((item) => {
            const option = document.createElement('option');
            option.value = item.value;
            option.textContent = item.label;
            select.appendChild(option);
        });
        select.value = prefs.model;
        $('deepThinkingToggle').checked = !!prefs.deepThinking;
        $('ttsToggle').checked = !!prefs.tts;
        $('gestureToggle').checked = !!prefs.gesture;
    }

    $('modelSelect').addEventListener('change', (event) => {
        window.NexusPrefs.save({ model: event.target.value });
        toast('默认模型已更新', 'ok');
    });
    $('deepThinkingToggle').addEventListener('change', (event) => {
        window.NexusPrefs.save({ deepThinking: event.target.checked });
        toast(event.target.checked ? '已开启深度思考' : '已关闭深度思考', 'ok');
    });
    $('ttsToggle').addEventListener('change', (event) => {
        window.NexusPrefs.save({ tts: event.target.checked });
        toast(event.target.checked ? '已开启语音播报' : '已关闭语音播报', 'ok');
    });
    // 手势控制：这里只记偏好；摄像头只有用户再点开演示页并按「开启」才会启动
    $('gestureToggle').addEventListener('change', (event) => {
        window.NexusPrefs.save({ gesture: event.target.checked });
        toast(
            event.target.checked
                ? '手势控制已就绪：点「打开手势演示」后再按一次开启'
                : '已关闭手势控制',
            'ok'
        );
    });

    // 智枢专属右键菜单：只控制 PC 端右键；移动端长按始终走自定义菜单
    const customMenuToggle = $('customContextMenuToggle');
    function renderCustomMenuToggle() {
        if (customMenuToggle) customMenuToggle.checked = isCustomContextMenuEnabled();
    }
    if (customMenuToggle) {
        renderCustomMenuToggle();
        customMenuToggle.addEventListener('change', (event) => {
            try { localStorage.setItem(CUSTOM_MENU_KEY, event.target.checked ? 'true' : 'false'); }
            catch (e) { /* 隐私模式下写入失败，本次会话仍按开关状态执行 */ }
            toast(
                event.target.checked
                    ? '已启用智枢专属右键菜单'
                    : '已恢复浏览器默认右键菜单',
                'ok'
            );
        });
        window.addEventListener('storage', (event) => {
            if (event.key === CUSTOM_MENU_KEY) renderCustomMenuToggle();
        });
    }

    // ---------------------------------------------------------------- 实验性虚拟机
    // 高危开关：必须阅读红色遮罩警告、勾选「我同意」，并等待 5 秒倒计时。
    const VM_KEY = 'nexus.vm.experimental.v1';
    const VM_COUNTDOWN_SECONDS = 5;
    let vmCountdownTimer = null;
    let vmDeadline = 0;
    let vmRemaining = VM_COUNTDOWN_SECONDS;
    let vmLastFocus = null;
    let vmFocusTimer = null;

    function vmEnabled() {
        try { return localStorage.getItem(VM_KEY) === '1'; } catch (e) { return false; }
    }

    function persistVm(enabled) {
        try {
            if (enabled) localStorage.setItem(VM_KEY, '1');
            else localStorage.removeItem(VM_KEY);
        } catch (e) { /* 存储不可用时只保留当前会话状态 */ }
    }

    function renderVm() {
        const toggle = $('vmToggle');
        if (!toggle) return;
        const enabled = vmEnabled();
        toggle.checked = enabled;
        const state = $('vmState');
        if (state) {
            state.textContent = enabled ? '已开启' : '未开启';
            state.classList.toggle('is-on', enabled);
        }
    }

    function vmConfirmState() {
        const confirm = $('vmGateConfirm');
        const consent = $('vmConsent');
        if (!confirm || !consent) return;
        confirm.disabled = vmRemaining > 0 || !consent.checked;
        confirm.textContent = vmRemaining > 0 ? ('确认开启（' + vmRemaining + 's）') : '确认开启';
    }

    function stopVmCountdown() {
        if (vmCountdownTimer) {
            clearInterval(vmCountdownTimer);
            vmCountdownTimer = null;
        }
    }

    function startVmCountdown() {
        stopVmCountdown();
        vmRemaining = VM_COUNTDOWN_SECONDS;
        vmDeadline = Date.now() + VM_COUNTDOWN_SECONDS * 1000;
        vmConfirmState();
        // 用绝对截止时间而不是逐秒自减：标签页被浏览器节流时也不会提前放行。
        vmCountdownTimer = setInterval(() => {
            vmRemaining = Math.max(0, Math.ceil((vmDeadline - Date.now()) / 1000));
            if (vmRemaining <= 0) {
                vmRemaining = 0;
                stopVmCountdown();
            }
            vmConfirmState();
        }, 200);
    }

    function closeVmGate() {
        const gate = $('vmGate');
        if (!gate || gate.hidden) return;
        stopVmCountdown();
        if (vmFocusTimer) {
            clearTimeout(vmFocusTimer);
            vmFocusTimer = null;
        }
        gate.hidden = true;
        document.body.classList.remove('vm-lock');
        renderVm();
        if (vmLastFocus && typeof vmLastFocus.focus === 'function') {
            vmLastFocus.focus();
        }
        vmLastFocus = null;
    }

    function openVmGate() {
        const gate = $('vmGate');
        if (!gate) return;
        vmLastFocus = document.activeElement;
        $('vmConsent').checked = false;
        gate.hidden = false;
        document.body.classList.add('vm-lock');
        startVmCountdown();
        // 留出一次渲染时间，把焦点送到关闭按钮，避免误触确认。
        if (vmFocusTimer) clearTimeout(vmFocusTimer);
        vmFocusTimer = setTimeout(() => {
            vmFocusTimer = null;
            if (gate.hidden) return;
            const close = $('vmGateClose');
            if (close) close.focus();
        }, 0);
    }

    const vmToggle = $('vmToggle');
    if (vmToggle) {
        vmToggle.addEventListener('change', (event) => {
            if (event.target.checked) {
                // 先恢复视觉状态，只有确认后才真正落库；避免开关看起来已生效。
                event.target.checked = vmEnabled();
                openVmGate();
                return;
            }
            persistVm(false);
            renderVm();
            toast('实验性虚拟机模块已关闭', 'ok');
        });
    }

    const vmConsent = $('vmConsent');
    if (vmConsent) vmConsent.addEventListener('change', vmConfirmState);

    const vmConfirm = $('vmGateConfirm');
    if (vmConfirm) {
        vmConfirm.addEventListener('click', () => {
            if (vmRemaining > 0 || !$('vmConsent').checked) return;
            persistVm(true);
            renderVm();
            closeVmGate();
            toast('实验性虚拟机模块已开启，请谨慎使用', 'ok');
        });
    }

    const vmCancel = $('vmGateCancel');
    if (vmCancel) vmCancel.addEventListener('click', closeVmGate);
    const vmClose = $('vmGateClose');
    if (vmClose) vmClose.addEventListener('click', closeVmGate);

    const vmGate = $('vmGate');
    if (vmGate) {
        vmGate.addEventListener('click', (event) => {
            if (event.target === vmGate) closeVmGate();
        });
        document.addEventListener('keydown', (event) => {
            if (vmGate.hidden) return;
            if (event.key === 'Escape') {
                event.preventDefault();
                closeVmGate();
            }
        });
    }
    document.addEventListener('storage', (event) => {
        if (event.key === VM_KEY) renderVm();
    });
    renderVm();

    // ---------------------------------------------------------------- BYOK

    const byok = window.NexusByok;
    const byokState = $('byokState');
    const byokKeyInput = $('byokKey');
    const byokReveal = $('byokReveal');

    function setByokState(text, kind) {
        if (!byokState) return;
        byokState.textContent = text;
        byokState.classList.toggle('ok', kind === 'ok');
        byokState.classList.toggle('bad', kind === 'bad');
    }

    async function renderByok() {
        if (!byok) {
            setByokState('当前浏览器不支持加密存储', 'bad');
            return;
        }
        try {
            const config = await byok.load();
            $('byokBase').value = config.baseUrl || '';
            byokKeyInput.value = config.apiKey || '';
            $('byokModel').value = config.model || '';
            setByokState(config.apiKey ? '已加密保存在本机' : '未配置', config.apiKey ? 'ok' : '');
        } catch (err) {
            setByokState('读取本机配置失败，请重试', 'bad');
        }
    }

    if (byokReveal) {
        byokReveal.addEventListener('click', () => {
            const hidden = byokKeyInput.type === 'password';
            byokKeyInput.type = hidden ? 'text' : 'password';
            byokReveal.textContent = hidden ? '隐藏' : '显示';
            byokReveal.setAttribute('aria-label', hidden ? '隐藏 API Key' : '显示 API Key');
        });
    }

    if ($('byokSave')) {
        $('byokSave').addEventListener('click', async () => {
            const baseUrl = $('byokBase').value.trim();
            const apiKey = byokKeyInput.value.trim();
            const model = $('byokModel').value.trim();
            if (!byok) {
                setByokState('当前浏览器不支持加密存储', 'bad');
                return;
            }
            if (!apiKey) {
                setByokState('请先填写 API Key', 'bad');
                byokKeyInput.focus();
                return;
            }
            if (baseUrl && !/^https:\/\//i.test(baseUrl)) {
                setByokState('API Base URL 必须是 https:// 公网地址', 'bad');
                $('byokBase').focus();
                return;
            }
            const button = $('byokSave');
            button.disabled = true;
            try {
                await byok.save({ baseUrl, apiKey, model });
                await renderByok();
                toast('API Key 已加密保存到本机', 'ok');
            } catch (err) {
                setByokState(err && err.message ? err.message : '保存失败', 'bad');
            } finally {
                button.disabled = false;
            }
        });
    }

    if ($('byokClear')) {
        $('byokClear').addEventListener('click', async () => {
            if (!byok) return;
            try {
                await byok.clear();
                $('byokBase').value = '';
                byokKeyInput.value = '';
                $('byokModel').value = '';
                byokKeyInput.type = 'password';
                byokReveal.textContent = '显示';
                setByokState('已清除本机 Key', '');
                toast('本机 Key 已清除，已回到平台免费通道', 'ok');
            } catch (err) {
                setByokState('清除失败，请重试', 'bad');
            }
        });
    }

    renderByok().catch(() => {});

    // ---------------------------------------------------------------- BYOK 教程弹窗

    const tutorial = $('byokTutorial');
    const tutorialTrigger = $('byokTutorialBtn');
    const tutorialGo = $('byokTutorialGo');
    let tutorialLastFocus = null;

    function tutorialFocusable() {
        if (!tutorial) return [];
        return Array.prototype.slice.call(tutorial.querySelectorAll(
            'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
        )).filter((node) => node.offsetParent !== null);
    }

    function openByokTutorial() {
        if (!tutorial || !tutorial.hidden) return;
        tutorialLastFocus = document.activeElement;
        tutorial.hidden = false;
        document.body.classList.add('byok-tutorial-open');
        const close = tutorial.querySelector('.byok-tutorial__close');
        if (close) close.focus({ preventScroll: true });
    }

    function closeByokTutorial(restoreFocus) {
        if (!tutorial || tutorial.hidden) return;
        tutorial.hidden = true;
        document.body.classList.remove('byok-tutorial-open');
        if (restoreFocus !== false && tutorialLastFocus && typeof tutorialLastFocus.focus === 'function') {
            tutorialLastFocus.focus({ preventScroll: true });
        }
        tutorialLastFocus = null;
    }

    if (tutorial && tutorialTrigger) {
        tutorialTrigger.addEventListener('click', openByokTutorial);
        tutorial.addEventListener('click', (event) => {
            if (event.target.closest('[data-byok-close]')) {
                closeByokTutorial();
                return;
            }
            if (event.target === tutorial) closeByokTutorial();
        });
        document.addEventListener('keydown', (event) => {
            if (tutorial.hidden) return;
            if (event.key === 'Escape') {
                event.preventDefault();
                closeByokTutorial();
                return;
            }
            if (event.key !== 'Tab') return;
            const items = tutorialFocusable();
            if (!items.length) {
                event.preventDefault();
                return;
            }
            const first = items[0];
            const last = items[items.length - 1];
            if (!tutorial.contains(document.activeElement)) {
                event.preventDefault();
                first.focus();
                return;
            }
            if (event.shiftKey && document.activeElement === first) {
                event.preventDefault();
                last.focus();
            } else if (!event.shiftKey && document.activeElement === last) {
                event.preventDefault();
                first.focus();
            }
        });
    }

    if (tutorialGo && tutorial) {
        tutorialGo.addEventListener('click', () => {
            closeByokTutorial(false);
            setTimeout(() => {
                if (!tutorial.hidden) return;
                if (byokKeyInput) {
                    byokKeyInput.focus();
                    byokKeyInput.scrollIntoView({ block: 'center', behavior: 'smooth' });
                }
            }, 0);
        });
    }

    // ---------------------------------------------------------------- 数据

    $('exportPrefs').addEventListener('click', () => {
        const payload = {
            exported_at: new Date().toISOString(),
            prefs: window.NexusPrefs.load(),
            profile: { uid: profile.uid, username: profile.username, nickname: profile.nickname }
        };
        const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = 'zhishu-prefs.json';
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        toast('偏好已导出', 'ok');
    });

    // 服务器数据导出：对话 / 长期记忆 / 人设状态，只含当前账号。
    // 文件名由后端 Content-Disposition 给出；读不到时回落到日期命名。
    $('exportData').addEventListener('click', async () => {
        const button = $('exportData');
        button.disabled = true;
        toast('正在整理你的数据…');
        try {
            const resp = await api('/v1/data/export');
            if (!resp.ok) {
                toast(await readDetail(resp, '导出失败（' + resp.status + '）'), 'error');
                return;
            }
            const blob = await resp.blob();
            const disposition = resp.headers.get('Content-Disposition') || '';
            const matched = /filename="?([^";]+)"?/.exec(disposition);
            const filename = (matched && matched[1]) || ('zhishu-data-' + new Date().toISOString().slice(0, 10) + '.json');
            const url = URL.createObjectURL(blob);
            const link = document.createElement('a');
            link.href = url;
            link.download = filename;
            document.body.appendChild(link);
            link.click();
            link.remove();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
            toast('数据已导出：' + filename, 'ok');
        } catch (e) {
            toast(e && e.message ? e.message : '导出时网络中断，请重试', 'error');
        } finally {
            button.disabled = false;
        }
    });

    $('clearChats').addEventListener('click', () => {
        const prefixes = ['ai_gateway_chat', 'nexus.chat', 'ai_gateway_python_onboard_'];
        let removed = 0;
        Object.keys(localStorage).forEach((key) => {
            if (prefixes.some((prefix) => key.indexOf(prefix) === 0)) {
                localStorage.removeItem(key);
                removed += 1;
            }
        });
        toast(removed ? ('已清理 ' + removed + ' 项本地缓存') : '本地没有需要清理的缓存', 'ok');
    });

    $('resetPrefs').addEventListener('click', () => {
        window.NexusPrefs.reset();
        persistVm(false);
        renderVm();
        renderPrefs();
        toast('偏好已恢复默认', 'ok');
    });

    $('logoutBtn').addEventListener('click', () => {
        localStorage.removeItem(TOKEN_KEY);
        localStorage.removeItem(USER_KEY);
        location.replace('/');
    });

    // ---------------------------------------------------------------- 分区高亮

    const links = Array.prototype.slice.call(document.querySelectorAll('.rail a'));
    function markActive(id) {
        links.forEach((link) => {
            link.classList.toggle('active', link.getAttribute('data-section') === id);
        });
    }
    if ('IntersectionObserver' in window) {
        const observer = new IntersectionObserver((entries) => {
            entries.forEach((entry) => {
                if (entry.isIntersecting) markActive(entry.target.id);
            });
        }, { rootMargin: '-40% 0px -55% 0px' });
        ['profile', 'security', 'ai', 'byok', 'data'].forEach((id) => {
            const node = $(id);
            if (node) observer.observe(node);
        });
    }

    // 暴露少量内部函数，方便前端用例做静态/行为断言
    window.NexusSettings = {
        defaultAvatarSvg: defaultAvatarSvg,
        uidHash: uidHash,
        renderPrefs: renderPrefs,
        renderByok: renderByok,
        getProfile: () => profile
    };

    renderPrefs();
    loadProfile().catch((err) => toast(err && err.message ? err.message : '读取资料失败', 'error'));

    /* ===== 快速解锁（PIN）===== */
    (function bindPin() {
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
    
        const el = {
            state: document.getElementById('pinState'),
            value: document.getElementById('pinValue'),
            password: document.getElementById('pinPassword'),
            save: document.getElementById('pinSave'),
            clear: document.getElementById('pinClear'),
            msg: document.getElementById('pinMsg'),
        };
        if (!el.save) return;
    
        function say(text, ok) {
            el.msg.textContent = text || '';
            el.msg.style.color = ok ? '' : '#ff6b6b';
        }
    
        async function refresh() {
            try {
                const who = (profile && profile.username) || localStorage.getItem(USER_KEY) || '';
                const resp = await api(`/v1/auth/pin/status?username=${encodeURIComponent(who)}&device_id=${encodeURIComponent(deviceId())}`);
                const info = await resp.json();
                const on = info.enabled && info.usable;
                el.state.textContent = !info.enabled ? '未设置' : (on ? '已启用（本机）' : '已启用（其它设备）');
                el.state.classList.toggle('on', on);
                if (info.locked_until && info.locked_until * 1000 > Date.now()) {
                    say('PIN 已锁定，请稍后再试或直接用密码登录', false);
                }
            } catch (e) {
                el.state.textContent = '状态未知';
            }
        }
    
        el.save.addEventListener('click', async () => {
            const pin = (el.value.value || '').trim();
            const password = el.password.value || '';
            if (!/^\d{6}$/.test(pin)) return say('PIN 必须是 6 位数字', false);
            if (!password) return say('请输入主密码确认', false);
            el.save.disabled = true;
            try {
                const resp = await api('/v1/auth/pin', {
                    method: 'POST',
                    body: JSON.stringify({ password, pin, device_id: deviceId() }),
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok) return say(data.detail || '设置失败', false);
                el.value.value = '';
                el.password.value = '';
                say('已设置：下次打开登录页可以直接用 PIN 解锁', true);
                refresh();
            } catch (e) {
                say('网络异常，设置失败', false);
            } finally {
                el.save.disabled = false;
            }
        });
    
        el.clear.addEventListener('click', async () => {
            const password = el.password.value || '';
            if (!password) return say('请输入主密码确认', false);
            el.clear.disabled = true;
            try {
                const resp = await api('/v1/auth/pin', {
                    method: 'DELETE',
                    body: JSON.stringify({ password }),
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok) return say(data.detail || '关闭失败', false);
                el.password.value = '';
                say('PIN 已关闭', true);
                refresh();
            } catch (e) {
                say('网络异常，关闭失败', false);
            } finally {
                el.clear.disabled = false;
            }
        });
    
        refresh();
    })();

    /* ===== 生物识别（WebAuthn / Passkey）===== */
    (async function bindBiometric() {
        const el = {
            row: document.getElementById('bioRow'),
            block: document.getElementById('bioBlock'),
            state: document.getElementById('bioState'),
            label: document.getElementById('bioLabel'),
            add: document.getElementById('bioAdd'),
            list: document.getElementById('bioList'),
            msg: document.getElementById('bioMsg'),
        };
        if (!el.add) return;
        // 浏览器不支持 WebAuthn，或这台设备没有可用的平台认证器时直接藏起来，
        // 不留一个点了只会报错的按钮（手机没有指纹 / 面容录入时很常见）。
        if (!window.isSecureContext || !window.PublicKeyCredential || !navigator.credentials) return;
        if (typeof window.PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable !== 'function') return;
        try {
            if (!(await window.PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable())) return;
        } catch (e) {
            return;
        }
        el.row.hidden = false;
        el.block.hidden = false;

        function say(text, ok) {
            el.msg.textContent = text || '';
            el.msg.style.color = ok ? '' : '#ff6b6b';
        }

        function toBytes(value) {
            const raw = atob((value || '').replace(/-/g, '+').replace(/_/g, '/'));
            const out = new Uint8Array(raw.length);
            for (let i = 0; i < raw.length; i += 1) out[i] = raw.charCodeAt(i);
            return out;
        }

        function toB64Url(buffer) {
            const bytes = new Uint8Array(buffer);
            let text = '';
            for (let i = 0; i < bytes.length; i += 1) text += String.fromCharCode(bytes[i]);
            return btoa(text).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
        }

        async function refresh() {
            try {
                const resp = await api('/v1/auth/webauthn/credentials');
                const data = await resp.json();
                const items = (data && data.items) || [];
                el.state.textContent = items.length ? `已注册 ${items.length} 台` : '未注册';
                el.state.classList.toggle('on', items.length > 0);
                el.list.innerHTML = '';
                items.forEach((item) => {
                    const li = document.createElement('li');
                    const left = document.createElement('div');
                    const name = document.createElement('div');
                    name.textContent = item.label || '指纹/面容';
                    const meta = document.createElement('div');
                    meta.className = 'bio-meta';
                    meta.textContent = `${item.rp_id} · ${item.last_used_at ? '上次使用 ' + item.last_used_at.slice(0, 16).replace('T', ' ') : '还没用过'}`;
                    left.appendChild(name);
                    left.appendChild(meta);
                    const del = document.createElement('button');
                    del.type = 'button';
                    del.className = 'btn btn-ghost btn-compact';
                    del.textContent = '删除';
                    del.addEventListener('click', async () => {
                        del.disabled = true;
                        try {
                            const resp2 = await api(`/v1/auth/webauthn/credentials/${encodeURIComponent(item.credential_id)}`, { method: 'DELETE' });
                            if (!resp2.ok) {
                                const err = await resp2.json().catch(() => ({}));
                                return say(err.detail || '删除失败', false);
                            }
                            say('已删除这台设备的指纹', true);
                            refresh();
                        } catch (e) {
                            say('网络异常，删除失败', false);
                        } finally {
                            del.disabled = false;
                        }
                    });
                    li.appendChild(left);
                    li.appendChild(del);
                    el.list.appendChild(li);
                });
                if (!items.length) {
                    const empty = document.createElement('li');
                    empty.className = 'nx-empty-list';
                    empty.textContent = '暂无已绑定的安全设备';
                    el.list.appendChild(empty);
                }
            } catch (e) {
                el.state.textContent = '状态未知';
            }
        }

        el.add.addEventListener('click', async () => {
            el.add.disabled = true;
            try {
                const resp = await api('/v1/auth/webauthn/register/options', { method: 'POST' });
                const options = await resp.json();
                if (!resp.ok) return say(options.detail || '无法开始注册', false);

                const publicKey = {
                    challenge: toBytes(options.challenge),
                    rp: { id: options.rp.id, name: options.rp.name },
                    user: {
                        id: toBytes(options.user.id),
                        name: options.user.name,
                        displayName: options.user.displayName || options.user.name,
                    },
                    pubKeyCredParams: options.pubKeyCredParams,
                    timeout: options.timeout,
                    attestation: options.attestation || 'none',
                    authenticatorSelection: options.authenticatorSelection,
                };
                if (options.excludeCredentials && options.excludeCredentials.length) {
                    publicKey.excludeCredentials = options.excludeCredentials.map((item) => ({
                        type: item.type,
                        id: toBytes(item.id),
                    }));
                }

                let credential;
                try {
                    credential = await navigator.credentials.create({ publicKey });
                } catch (e) {
                    const name = (e && e.name) || '';
                    if (name === 'NotAllowedError') return say('你取消了，或者这台设备没有可用的指纹/面容', false);
                    if (name === 'SecurityError') return say('这个域名不允许注册指纹（自签证书或 IP 访问时会这样）', false);
                    if (name === 'NotSupportedError' || name === 'InvalidStateError') {
                        return say('这台设备没有可用的指纹/面容，无法注册', false);
                    }
                    return say('系统没有完成注册：' + (name || '未知错误'), false);
                }
                if (!credential) return say('系统没有返回凭据', false);

                const verify = await api('/v1/auth/webauthn/register/verify', {
                    method: 'POST',
                    body: JSON.stringify({
                        client_data_json: toB64Url(credential.response.clientDataJSON),
                        attestation_object: toB64Url(credential.response.attestationObject),
                        label: (el.label.value || '').trim(),
                    }),
                });
                const data = await verify.json().catch(() => ({}));
                if (!verify.ok) return say(data.detail || '注册失败', false);
                el.label.value = '';
                say('注册成功：下次登录可以用指纹/面容解锁', true);
                refresh();
            } catch (e) {
                say('网络异常，注册失败', false);
            } finally {
                el.add.disabled = false;
            }
        });

        refresh();
    })();
})();
