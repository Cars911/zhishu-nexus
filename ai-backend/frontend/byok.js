/* BYOK（Bring Your Own Key）本机存储。
 *
 * API Key 不写明文：用 Web Crypto AES-256-GCM 加密后写入 localStorage；
 * 解密用的随机 256-bit 密钥也只存在本机 localStorage（不是账号密码），
 * 因此只能防「一眼看到明文」，不能替代浏览器/XSS 防护。聊天请求时 Key
 * 只会临时放进 X-User-Api-Key 请求头，平台不落库、不写日志。
 */
(function (global) {
    'use strict';

    const STORE_KEY = 'nexus.byok.v1';
    const DEK_KEY = 'nexus.byok.dek.v1';
    const AAD = new TextEncoder().encode('nexus.byok.v1');
    const DEFAULTS = Object.freeze({ baseUrl: '', apiKey: '', model: '' });

    let cache = null;
    let loading = null;

    function storage() {
        try {
            return global.localStorage || null;
        } catch (e) {
            return null;
        }
    }

    function bytesToBase64(bytes) {
        let binary = '';
        for (let i = 0; i < bytes.length; i += 1) {
            binary += String.fromCharCode(bytes[i]);
        }
        return global.btoa(binary);
    }

    function base64ToBytes(text) {
        const binary = global.atob(text);
        const bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; i += 1) {
            bytes[i] = binary.charCodeAt(i);
        }
        return bytes;
    }

    function subtle() {
        const c = global.crypto || (typeof globalThis !== 'undefined' ? globalThis.crypto : null);
        if (!c || !c.subtle) throw new Error('当前浏览器不支持 Web Crypto，无法加密保存');
        return c;
    }

    async function deviceKey() {
        const store = storage();
        if (!store) throw new Error('浏览器禁止了 localStorage');
        let raw = store.getItem(DEK_KEY);
        if (!raw) {
            const bytes = subtle().getRandomValues(new Uint8Array(32));
            raw = bytesToBase64(bytes);
            store.setItem(DEK_KEY, raw);
        }
        return subtle().subtle.importKey(
            'raw',
            base64ToBytes(raw),
            { name: 'AES-GCM' },
            false,
            ['encrypt', 'decrypt']
        );
    }

    async function encrypt(value) {
        const key = await deviceKey();
        const iv = subtle().getRandomValues(new Uint8Array(12));
        const plaintext = new TextEncoder().encode(JSON.stringify(value));
        const ciphertext = await subtle().subtle.encrypt(
            { name: 'AES-GCM', iv, additionalData: AAD },
            key,
            plaintext
        );
        return JSON.stringify({
            v: 1,
            alg: 'AES-256-GCM',
            iv: bytesToBase64(iv),
            data: bytesToBase64(new Uint8Array(ciphertext))
        });
    }

    async function decrypt(raw) {
        const wrapper = JSON.parse(raw);
        if (!wrapper || wrapper.v !== 1 || !wrapper.iv || !wrapper.data) {
            throw new Error('BYOK 存储格式无效');
        }
        const key = await deviceKey();
        const plaintext = await subtle().subtle.decrypt(
            {
                name: 'AES-GCM',
                iv: base64ToBytes(wrapper.iv),
                additionalData: AAD
            },
            key,
            base64ToBytes(wrapper.data)
        );
        const value = JSON.parse(new TextDecoder().decode(plaintext));
        return sanitize(value);
    }

    function sanitize(value) {
        const source = value && typeof value === 'object' ? value : {};
        return {
            baseUrl: typeof source.baseUrl === 'string' ? source.baseUrl.trim() : '',
            apiKey: typeof source.apiKey === 'string' ? source.apiKey.trim() : '',
            model: typeof source.model === 'string' ? source.model.trim() : ''
        };
    }

    async function load() {
        if (cache) return cache;
        if (loading) return loading;
        loading = (async () => {
            const store = storage();
            const raw = store ? store.getItem(STORE_KEY) : null;
            if (!raw) {
                cache = Object.assign({}, DEFAULTS);
                return cache;
            }
            try {
                cache = await decrypt(raw);
            } catch (e) {
                // 解密失败（换浏览器 / 数据损坏 / 手动改过 localStorage）时
                // 安静回落为空，不让设置页整页崩掉。
                cache = Object.assign({}, DEFAULTS);
            }
            return cache;
        })();
        try {
            return await loading;
        } finally {
            loading = null;
        }
    }

    async function save(config) {
        const value = sanitize(config);
        if (!value.apiKey) {
            throw new Error('API Key 不能为空');
        }
        const store = storage();
        if (!store) throw new Error('浏览器禁止了 localStorage');
        store.setItem(STORE_KEY, await encrypt(value));
        cache = value;
        try {
            global.dispatchEvent(new CustomEvent('nexus:byok', { detail: { configured: true } }));
        } catch (e) { /* 老浏览器忽略 */ }
        return value;
    }

    async function clear() {
        const store = storage();
        if (store) {
            store.removeItem(STORE_KEY);
            store.removeItem(DEK_KEY);
        }
        cache = Object.assign({}, DEFAULTS);
        try {
            global.dispatchEvent(new CustomEvent('nexus:byok', { detail: { configured: false } }));
        } catch (e) { /* 老浏览器忽略 */ }
    }

    async function headersFor(path) {
        const clean = String(path || '').split('?')[0];
        if (!/^\/v1\/chat(?:\/stream|\/completions)?$/.test(clean)) return {};
        const value = await load();
        if (!value.apiKey) return {};
        const headers = { 'X-User-Api-Key': value.apiKey };
        if (value.baseUrl) headers['X-User-Base-Url'] = value.baseUrl;
        if (value.model) headers['X-User-Api-Model'] = value.model;
        return headers;
    }

    async function isConfigured() {
        return !!(await load()).apiKey;
    }

    function hasKeySync() {
        return !!(cache && cache.apiKey);
    }

    global.NexusByok = {
        KEY: STORE_KEY,
        DEFAULTS,
        load,
        save,
        clear,
        headersFor,
        isConfigured,
        hasKeySync
    };

    // node --test 里 require 这一份做纯逻辑单测；浏览器里 module 不存在，跳过。
    if (typeof module === 'object' && module.exports) {
        module.exports = global.NexusByok;
    }
})(typeof window !== 'undefined' ? window : globalThis);
