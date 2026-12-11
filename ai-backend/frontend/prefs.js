/* 全站偏好：默认模型 / 深度思考 / 语音播报 / 手势控制。
 * 存在 localStorage，聊天请求直接读它，所以改完立刻生效，不需要刷新页面。 */
(function () {
    'use strict';

    const KEY = 'nexus.prefs.v1';
    const DEFAULTS = {
        model: 'auto',          // auto | deepseek | meituan
        deepThinking: false,    // 是否请求 reasoning 内容并展开思考面板
        tts: false,             // 回答结束后是否朗读
        gesture: false          // 手势控制（占位，后端未提供能力）
    };
    const MODELS = [
        { value: 'auto', label: '自动（按线路容灾选择）' },
        { value: 'deepseek', label: 'DeepSeek' },
        { value: 'meituan', label: '美团 LongCat' }
    ];

    function load() {
        let stored = {};
        try {
            const raw = localStorage.getItem(KEY);
            stored = raw ? JSON.parse(raw) : {};
        } catch (e) {
            stored = {};
        }
        const next = Object.assign({}, DEFAULTS);
        Object.keys(DEFAULTS).forEach(function (key) {
            if (stored && Object.prototype.hasOwnProperty.call(stored, key)) {
                next[key] = typeof DEFAULTS[key] === 'boolean' ? !!stored[key] : stored[key];
            }
        });
        if (!MODELS.some(function (m) { return m.value === next.model; })) {
            next.model = DEFAULTS.model;
        }
        return next;
    }

    function save(patch) {
        const next = Object.assign(load(), patch || {});
        try {
            localStorage.setItem(KEY, JSON.stringify(next));
        } catch (e) { /* 隐私模式忽略 */ }
        try {
            window.dispatchEvent(new CustomEvent('nexus:prefs', { detail: next }));
        } catch (e) { /* 老浏览器没有 CustomEvent 构造函数 */ }
        return next;
    }

    function reset() {
        try { localStorage.removeItem(KEY); } catch (e) { /* 忽略 */ }
        return Object.assign({}, DEFAULTS);
    }

    window.NexusPrefs = { KEY, DEFAULTS, MODELS, load, save, reset };

    // node --test 里 require 这一份做纯逻辑单测；浏览器里 module 不存在，跳过。
    if (typeof module === 'object' && module.exports) {
        module.exports = window.NexusPrefs;
    }
})();
