/* byok.js：本机 AES-GCM 加密存储与聊天请求头单测 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { webcrypto } from 'node:crypto';

const require = createRequire(import.meta.url);

function makeStorage() {
  const map = new Map();
  return {
    getItem: (key) => (map.has(key) ? map.get(key) : null),
    setItem: (key, value) => map.set(key, String(value)),
    removeItem: (key) => map.delete(key),
    clear: () => map.clear(),
    get length() { return map.size; },
    key: (i) => Array.from(map.keys())[i] ?? null
  };
}

function loadByok() {
  const storage = makeStorage();
  globalThis.window = {
    localStorage: storage,
    crypto: webcrypto,
    btoa: (binary) => Buffer.from(binary, 'binary').toString('base64'),
    atob: (text) => Buffer.from(text, 'base64').toString('binary'),
    dispatchEvent() {}
  };
  globalThis.localStorage = storage;
  globalThis.CustomEvent = class CustomEvent {
    constructor(type, options = {}) {
      this.type = type;
      this.detail = options.detail;
    }
  };
  const modulePath = require.resolve('../byok.js');
  delete require.cache[modulePath];
  return require('../byok.js');
}

test('未配置时返回空值且不发 BYOK 头', async () => {
  const B = loadByok();
  const value = await B.load();
  assert.deepEqual(value, { baseUrl: '', apiKey: '', model: '' });
  assert.equal(await B.isConfigured(value), false);
  assert.equal(B.hasKeySync(), false);
  assert.deepEqual(await B.headersFor('/v1/chat'), {});
  assert.deepEqual(await B.headersFor('/v1/user/profile'), {});
});

test('save 使用 AES-GCM 加密，localStorage 不出现明文 Key', async () => {
  const B = loadByok();
  const saved = await B.save({
    baseUrl: 'https://api.deepseek.com/v1',
    apiKey: 'sk-test-secret',
    model: 'deepseek-chat'
  });

  assert.equal(saved.apiKey, 'sk-test-secret');
  assert.equal(saved.baseUrl, 'https://api.deepseek.com/v1');
  assert.equal(saved.model, 'deepseek-chat');
  assert.equal(await B.isConfigured(saved), true);
  assert.equal(B.hasKeySync(), true);

  const raw = localStorage.getItem('nexus.byok.v1');
  assert.ok(raw);
  assert.equal(raw.includes('sk-test-secret'), false);
  const envelope = JSON.parse(raw);
  assert.equal(envelope.v, 1);
  assert.equal(envelope.alg, 'AES-256-GCM');
  assert.ok(envelope.iv);
  assert.ok(envelope.data);
  assert.ok(localStorage.getItem('nexus.byok.dek.v1'));
});

test('load 能解密回原值，并对聊天接口生成正确的请求头', async () => {
  const B = loadByok();
  await B.save({
    baseUrl: 'https://api.deepseek.com/v1',
    apiKey: 'sk-test-secret',
    model: 'deepseek-chat'
  });
  const loaded = await B.load();
  assert.equal(loaded.apiKey, 'sk-test-secret');
  assert.equal(loaded.model, 'deepseek-chat');

  assert.deepEqual(await B.headersFor('/v1/chat'), {
    'X-User-Api-Key': 'sk-test-secret',
    'X-User-Base-Url': 'https://api.deepseek.com/v1',
    'X-User-Api-Model': 'deepseek-chat'
  });
  assert.deepEqual(await B.headersFor('/v1/chat/stream'), {
    'X-User-Api-Key': 'sk-test-secret',
    'X-User-Base-Url': 'https://api.deepseek.com/v1',
    'X-User-Api-Model': 'deepseek-chat'
  });
  assert.deepEqual(await B.headersFor('/v1/images/generations'), {});
});

test('只填 Key 时不发 Base/Model 头，沿用平台上游', async () => {
  const B = loadByok();
  await B.save({ baseUrl: '', apiKey: 'sk-only', model: '' });
  assert.deepEqual(await B.headersFor('/v1/chat'), { 'X-User-Api-Key': 'sk-only' });
});

test('clear 删除密文与设备密钥并通知页面', async () => {
  const B = loadByok();
  await B.save({ baseUrl: '', apiKey: 'sk-test-secret', model: '' });
  await B.clear();
  assert.equal(localStorage.getItem('nexus.byok.v1'), null);
  assert.equal(localStorage.getItem('nexus.byok.dek.v1'), null);
  assert.equal(await B.isConfigured(await B.load()), false);
  assert.equal(B.hasKeySync(), false);
  assert.deepEqual(await B.headersFor('/v1/chat'), {});
});
