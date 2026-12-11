/* 智枢 · 双向语音交互（STT 语音输入 / TTS 语音播报）
 *
 * 设计约束：
 * 1. 纯原生，无第三方库；所有图标走 index.html 的 sprite（Lucide 路径）。
 * 2. STT：MediaRecorder -> /v1/audio/stt(FormData) -> 只回填输入框，不自动发送。
 * 3. TTS：/v1/audio/tts?text=... -> Blob -> Audio；全局同时只允许一条在播。
 * 4. 后端接口不可用时，TTS 自动退回浏览器 speechSynthesis，STT 给出明确提示。
 */
(function () {
    'use strict';

    var win = typeof window !== 'undefined' ? window : globalThis;
    var doc = typeof document !== 'undefined' ? document : null;
    var nav = typeof navigator !== 'undefined' ? navigator : { userAgent: '' };

    var TOKEN_KEY = 'ai_gateway_token';
    var MAX_RECORD_MS = 60000;      // 单次录音上限，防止忘关麦克风
    var MIN_BLOB_BYTES = 900;       // 低于这个体积基本是误触
    var TTS_CHUNK_CHARS = 300;      // 单次 GET 的文本上限，长回答自动分段
    var TTS_TOTAL_CHARS = 4000;     // 自动朗读的总字数上限

    /* ------------------------------------------------------------------ */
    /* 小工具                                                              */
    /* ------------------------------------------------------------------ */

    function readToken() {
        try { return win.localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { return ''; }
    }

    function toast(message, type, duration) {
        if (typeof win.NexusToast === 'function') {
            win.NexusToast(message, type || 'info', duration || 2800);
            return;
        }
        // app.js 还没就绪时的兜底：不打断主流程
        try { console.info('[voice]', message); } catch (e) { /* 忽略 */ }
    }

    function iconSvg(id, cls) {
        return '<svg class="' + (cls || 'icon icon-sm') + '" aria-hidden="true"><use href="#' + id + '"></use></svg>';
    }

    function isSecureEnv() {
        if (win.isSecureContext) return true;
        var host = String((win.location && win.location.hostname) || '');
        return host === 'localhost' || host === '127.0.0.1' || host === '[::1]' || host === '::1';
    }

    function isWeChat() {
        return /MicroMessenger/i.test(String(nav.userAgent || ''));
    }

    function micSupported() {
        return Boolean(nav.mediaDevices && nav.mediaDevices.getUserMedia && win.MediaRecorder);
    }

    function pickMimeType() {
        var candidates = [
            'audio/webm;codecs=opus',
            'audio/webm',
            'audio/mp4',
            'audio/ogg;codecs=opus'
        ];
        if (!win.MediaRecorder || typeof win.MediaRecorder.isTypeSupported !== 'function') return '';
        for (var i = 0; i < candidates.length; i += 1) {
            if (win.MediaRecorder.isTypeSupported(candidates[i])) return candidates[i];
        }
        return '';
    }

    /* ------------------------------------------------------------------ */
    /* 模块一：STT 语音输入                                                */
    /* ------------------------------------------------------------------ */

    var micBtn = null;
    var recorder = null;
    var micStream = null;
    var chunks = [];
    var autoStopTimer = 0;
    var micBusy = false;

    function setMicUi(state) {
        if (!micBtn) return;
        var use = micBtn.querySelector('use');
        micBtn.classList.toggle('is-recording', state === 'recording');
        micBtn.classList.toggle('is-busy', state === 'busy');
        micBtn.setAttribute('aria-pressed', String(state === 'recording'));
        micBtn.setAttribute('aria-label', state === 'recording' ? '停止录音' : (state === 'busy' ? '正在识别语音' : '语音输入'));
        micBtn.title = state === 'recording' ? '停止录音' : (state === 'busy' ? '正在识别语音' : '语音输入');
        if (use) {
            if (state === 'busy') use.setAttribute('href', '#i-refresh');
            else use.setAttribute('href', state === 'recording' ? '#i-stop' : '#i-mic');
        }
    }

    function releaseStream() {
        if (micStream) {
            micStream.getTracks().forEach(function (track) {
                try { track.stop(); } catch (e) { /* 忽略 */ }
            });
            micStream = null;
        }
    }

    function resetRecording() {
        if (autoStopTimer) {
            win.clearTimeout(autoStopTimer);
            autoStopTimer = 0;
        }
        chunks = [];
        recorder = null;
        releaseStream();
    }

    function stopRecording() {
        try {
            if (recorder && recorder.state !== 'inactive') recorder.stop();
        } catch (e) {
            resetRecording();
            setMicUi('idle');
        }
    }

    function appendTranscript(text) {
        var input = doc && doc.getElementById('promptInput');
        if (!input) return;
        var current = input.value || '';
        var glue = current && !/\s$/.test(current) ? ' ' : '';
        input.value = current + glue + text;
        try {
            input.dispatchEvent(new Event('input', { bubbles: true }));
            input.focus();
            input.setSelectionRange(input.value.length, input.value.length);
        } catch (e) { /* 忽略 */ }
    }

    function sttErrorMessage(status, payload) {
        var detail = payload && (payload.detail || payload.message);
        if (status === 401 || status === 403) return '登录已失效，请刷新页面后重新登录';
        if (status === 413) return '录音文件过大，请缩短后重试';
        if (status === 415) return '当前录音格式不被识别，请更换浏览器';
        if (status === 429) return '语音识别排队中，请稍后再试';
        if (status === 404 || status === 501 || status === 503) return '语音识别服务暂未配置，请联系管理员';
        return detail || '语音识别失败，请重试';
    }

    async function uploadRecording(blob, ext) {
        var form = new FormData();
        form.append('file', blob, 'voice.' + ext);
        form.append('language', 'zh');
        var headers = {};
        var token = readToken();
        if (token) headers.Authorization = 'Bearer ' + token;

        var resp;
        try {
            resp = await win.fetch('/v1/audio/stt', { method: 'POST', headers: headers, body: form });
        } catch (e) {
            throw new Error('网络异常，语音上传失败');
        }
        var payload = null;
        try { payload = await resp.json(); } catch (e) { payload = null; }
        if (!resp.ok) throw new Error(sttErrorMessage(resp.status, payload));
        var text = payload && (payload.text || (payload.data && payload.data.text) || (payload.result && payload.result.text) || payload.transcript);
        if (!text || !String(text).trim()) throw new Error('没有识别到有效语音，请靠近麦克风重试');
        return String(text).trim();
    }

    async function handleRecorded(blob, ext) {
        if (!blob || blob.size < MIN_BLOB_BYTES) {
            toast('录音太短了，按住说话多讲一句再试', 'warning');
            setMicUi('idle');
            return;
        }
        micBusy = true;
        setMicUi('busy');
        try {
            var text = await uploadRecording(blob, ext);
            appendTranscript(text);
            toast('已转成文字，确认后发送', 'success', 2200);
        } catch (e) {
            toast((e && e.message) || '语音识别失败，请重试', 'error', 3200);
        } finally {
            micBusy = false;
            setMicUi('idle');
        }
    }

    async function startRecording() {
        var mime = pickMimeType();
        var options = mime ? { mimeType: mime } : undefined;
        micStream = await nav.mediaDevices.getUserMedia({
            audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true }
        });
        recorder = new win.MediaRecorder(micStream, options);
        chunks = [];

        recorder.addEventListener('dataavailable', function (event) {
            if (event.data && event.data.size > 0) chunks.push(event.data);
        });

        recorder.addEventListener('stop', function () {
            var type = (recorder && recorder.mimeType) || mime || 'audio/webm';
            var blob = new Blob(chunks, { type: type });
            var ext = /mp4/.test(type) ? 'mp4' : (/ogg/.test(type) ? 'ogg' : 'webm');
            resetRecording();
            handleRecorded(blob, ext);
        });

        recorder.addEventListener('error', function () {
            toast('录音过程中出错，请重试', 'error');
            resetRecording();
            setMicUi('idle');
        });

        recorder.start(250);
        micBusy = false;
        setMicUi('recording');
        autoStopTimer = win.setTimeout(function () {
            toast('单次录音最长 60 秒，已自动停止', 'info');
            stopRecording();
        }, MAX_RECORD_MS);
    }

    async function onMicClick(event) {
        if (event) event.preventDefault();
        if (micBusy) return;

        if (isWeChat()) {
            toast('请点击右上角在外部浏览器打开以使用语音', 'warning', 3600);
            return;
        }
        if (!isSecureEnv()) {
            toast('语音输入需要 HTTPS 环境，请改用 https 访问', 'warning', 3400);
            return;
        }
        if (!micSupported()) {
            toast('当前浏览器不支持录音，请更换 Chrome / Edge / Safari', 'warning', 3200);
            return;
        }
        if (recorder && recorder.state === 'recording') {
            stopRecording();
            return;
        }

        micBusy = true;
        try {
            await startRecording();
        } catch (e) {
            micBusy = false;
            resetRecording();
            setMicUi('idle');
            var name = e && e.name;
            if (name === 'NotAllowedError' || name === 'SecurityError') {
                toast('麦克风权限被拒绝，请在浏览器设置中允许后重试', 'warning', 3600);
            } else if (name === 'NotFoundError' || name === 'DevicesNotFoundError') {
                toast('没有检测到麦克风设备', 'warning', 3000);
            } else if (name === 'NotReadableError') {
                toast('麦克风被其他应用占用，请关闭后重试', 'warning', 3200);
            } else {
                toast('麦克风启动失败，请重试', 'error', 3000);
            }
        }
    }

    /* ------------------------------------------------------------------ */
    /* 模块二：TTS 语音播报                                                */
    /* ------------------------------------------------------------------ */

    var audio = null;
    var currentBtn = null;
    var session = 0;
    var playing = false;
    var pendingResolve = null;

    function setBtnState(btn, state) {
        if (!btn) return;
        btn.classList.toggle('is-loading', state === 'loading');
        btn.classList.toggle('is-playing', state === 'playing');
        btn.setAttribute('aria-pressed', String(state === 'playing'));
        btn.setAttribute('aria-label', state === 'playing' ? '停止朗读' : '朗读这条回答');
        btn.title = state === 'playing' ? '停止朗读' : '朗读这条回答';
        var use = btn.querySelector('use');
        if (use) use.setAttribute('href', state === 'playing' ? '#i-stop' : (state === 'loading' ? '#i-refresh' : '#i-volume'));
        var label = btn.querySelector('span');
        if (label) label.textContent = state === 'playing' ? '停止' : '朗读';
    }

    function stopPlayback() {
        session += 1;
        playing = false;
        if (pendingResolve) {
            var done = pendingResolve;
            pendingResolve = null;
            done();
        }
        if (audio) {
            try {
                audio.pause();
                audio.removeAttribute('src');
                audio.load();
            } catch (e) { /* 忽略 */ }
            audio = null;
        }
        try {
            if (win.speechSynthesis) win.speechSynthesis.cancel();
        } catch (e) { /* 忽略 */ }
        if (currentBtn) setBtnState(currentBtn, 'idle');
        currentBtn = null;
    }

    function splitText(text) {
        var clean = String(text || '').replace(/\s+/g, ' ').trim();
        if (!clean) return [];
        var pieces = clean.match(/[^。！？!?；;，,\n]+[。！？!?；;，,]?/g) || [clean];
        var parts = [];
        var buffer = '';
        pieces.forEach(function (piece) {
            var seg = piece.trim();
            if (!seg) return;
            while (seg.length > TTS_CHUNK_CHARS) {
                if (buffer) { parts.push(buffer); buffer = ''; }
                parts.push(seg.slice(0, TTS_CHUNK_CHARS));
                seg = seg.slice(TTS_CHUNK_CHARS);
            }
            if ((buffer + seg).length > TTS_CHUNK_CHARS) {
                parts.push(buffer);
                buffer = seg;
            } else {
                buffer += seg;
            }
        });
        if (buffer) parts.push(buffer);
        return parts.filter(function (p) { return p.trim().length > 0; });
    }

    function extractSpeakable(bubble) {
        if (!bubble) return '';
        var clone = bubble.cloneNode(true);
        // 剔除思考过程、代码块、行内代码、图标、操作栏与联网卡片
        var drop = clone.querySelectorAll('.think-box, pre, code, svg, .msg-actions, .web-results, .msg-tts, [data-no-tts]');
        Array.prototype.forEach.call(drop, function (node) { node.remove(); });
        return String(clone.textContent || '')
            .replace(/\s+/g, ' ')
            .replace(/\s+([，。！？；：、,.!?;:])/g, '$1')
            .trim();
    }

    function unavailable(status) {
        var err = new Error('tts-unavailable');
        err.code = 'unavailable';
        err.status = status;
        return err;
    }

    async function fetchSpeech(text) {
        var headers = {};
        var token = readToken();
        if (token) headers.Authorization = 'Bearer ' + token;
        var url = '/v1/audio/tts?text=' + encodeURIComponent(text);
        var resp;
        try {
            resp = await win.fetch(url, { method: 'GET', headers: headers });
        } catch (e) {
            var netErr = new Error('tts-network');
            netErr.code = 'network';
            throw netErr;
        }
        if (!resp.ok) {
            if ([404, 405, 501, 503].indexOf(resp.status) !== -1) throw unavailable(resp.status);
            var detail = '';
            try { detail = (await resp.json()).detail || ''; } catch (e) { detail = ''; }
            var err = new Error(detail || '语音合成失败');
            err.code = 'http';
            err.status = resp.status;
            throw err;
        }
        var type = resp.headers.get('content-type') || '';
        if (type.indexOf('audio') === -1) throw unavailable(resp.status);
        return resp.blob();
    }

    function playBlob(blob, mySession) {
        return new Promise(function (resolve, reject) {
            var url = URL.createObjectURL(blob);
            var node = new Audio(url);
            var settled = false;
            function finish(fn) {
                if (settled) return;
                settled = true;
                pendingResolve = null;
                fn();
            }
            audio = node;
            pendingResolve = function () { finish(function () { URL.revokeObjectURL(url); resolve(); }); };
            node.addEventListener('ended', function () {
                finish(function () { URL.revokeObjectURL(url); resolve(); });
            });
            node.addEventListener('pause', function () {
                // 被全局互斥掐断时不会触发 ended，这里兜住等待中的协程
                if (mySession !== session) finish(function () { URL.revokeObjectURL(url); resolve(); });
            });
            node.addEventListener('error', function () {
                finish(function () { URL.revokeObjectURL(url); reject(new Error('音频播放失败')); });
            });
            node.play().then(function () {
                if (mySession !== session) { try { node.pause(); } catch (e) { /* 忽略 */ } return; }
                playing = true;
                if (currentBtn) setBtnState(currentBtn, 'playing');
            }).catch(function (e) {
                finish(function () { URL.revokeObjectURL(url); reject(e); });
            });
        });
    }

    function fallbackToBrowser(text) {
        if (typeof win.NexusBrowserTTS === 'function') {
            win.NexusBrowserTTS(text);
            return true;
        }
        return false;
    }

    async function speak(text, btn, manual) {
        var content = String(text || '').trim();
        if (!content) {
            if (manual) toast('这条回答没有可朗读的文字', 'info');
            return;
        }
        stopPlayback();                 // 全局互斥：先掐掉上一段
        var my = session;
        currentBtn = btn || null;
        if (btn) setBtnState(btn, 'loading');

        var chunks = splitText(content.slice(0, TTS_TOTAL_CHARS));
        try {
            for (var i = 0; i < chunks.length; i += 1) {
                if (my !== session) return;
                var blob = await fetchSpeech(chunks[i]);
                if (my !== session) return;
                await playBlob(blob, my);
                if (my !== session) return;
            }
            if (my !== session) return;
            playing = false;
            if (btn) setBtnState(btn, 'idle');
            currentBtn = null;
        } catch (e) {
            if (my !== session) return;
            playing = false;
            if (btn) setBtnState(btn, 'idle');
            currentBtn = null;
            if (e && e.code === 'unavailable') {
                if (fallbackToBrowser(content)) {
                    if (manual) toast('语音服务未接入，已切换浏览器朗读', 'info');
                } else if (manual) {
                    toast('语音合成服务暂未配置', 'warning');
                }
                return;
            }
            if (manual) toast((e && e.message) || '朗读失败，请重试', 'error', 3000);
        }
    }

    function onTtsClick(event) {
        var target = event.target;
        var btn = target && target.closest ? target.closest('[data-tts]') : null;
        if (!btn) return;
        event.preventDefault();
        event.stopPropagation();

        if (currentBtn === btn && (playing || btn.classList.contains('is-loading'))) {
            stopPlayback();
            return;
        }
        var msg = btn.closest('.msg');
        var bubble = msg && msg.querySelector('.bubble');
        if (!bubble) return;
        var text = extractSpeakable(bubble);
        speak(text, btn, true);
    }

    /* ------------------------------------------------------------------ */
    /* 初始化                                                              */
    /* ------------------------------------------------------------------ */

    var FULL_PLACEHOLDER = '输入消息，Enter 发送，Shift+Enter 换行';
    var COMPACT_PLACEHOLDER = '输入消息…';

    // 窄屏下麦克风会挤占输入框宽度，长占位文案会折行被裁切，这里切换为短文案。
    function syncInputPlaceholder() {
        var input = doc.getElementById('promptInput');
        if (!input) return;
        var narrow = (win.innerWidth || 0) <= 480;
        var next = narrow ? COMPACT_PLACEHOLDER : FULL_PLACEHOLDER;
        if (input.getAttribute('placeholder') !== next) input.setAttribute('placeholder', next);
    }

    function init() {
        if (!doc) return;
        micBtn = doc.getElementById('micBtn');
        if (micBtn) micBtn.addEventListener('click', onMicClick);
        doc.addEventListener('click', onTtsClick, true);
        doc.addEventListener('visibilitychange', function () {
            if (doc.hidden && recorder && recorder.state === 'recording') stopRecording();
        });
        syncInputPlaceholder();
        win.addEventListener('resize', syncInputPlaceholder);
    }

    if (doc) {
        if (doc.readyState === 'loading') doc.addEventListener('DOMContentLoaded', init);
        else init();
    }

    var api = {
        speak: function (text, btn) { return speak(text, btn, false); },
        speakManual: function (text, btn) { return speak(text, btn, true); },
        playTTS: function (text, btn) { return speak(text, btn, true); },
        stop: stopPlayback,
        extractSpeakable: extractSpeakable,
        micSupported: micSupported,
        isSecureEnv: isSecureEnv,
        isWeChat: isWeChat,
        pickMimeType: pickMimeType,
        __test: { splitText: splitText, TOKEN_KEY: TOKEN_KEY, TTS_CHUNK_CHARS: TTS_CHUNK_CHARS }
    };

    win.NexusVoice = api;
    if (typeof module === 'object' && module.exports) module.exports = api;
})();
