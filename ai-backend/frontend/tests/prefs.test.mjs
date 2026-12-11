/* prefs.js 纯逻辑单测：node --test tests/prefs.test.mjs
 * 浏览器里它挂在 window.NexusPrefs；这里造一个最小 window/localStorage 再 require。 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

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

function loadPrefs() {
  globalThis.window = { localStorage: makeStorage(), dispatchEvent() {} };
  globalThis.localStorage = globalThis.window.localStorage;
  const modulePath = require.resolve('../prefs.js');
  delete require.cache[modulePath];
  return require('../prefs.js');
}

test('没有存储时返回默认值', () => {
  const P = loadPrefs();
  const prefs = P.load();
  assert.deepEqual(prefs, { model: 'auto', deepThinking: false, tts: false, gesture: false });
});

test('save 会与默认值合并，并落盘到 localStorage', () => {
  const P = loadPrefs();
  const next = P.save({ deepThinking: true });
  assert.equal(next.deepThinking, true);
  assert.equal(next.model, 'auto');
  assert.equal(JSON.parse(localStorage.getItem(P.KEY)).deepThinking, true);
});

test('多次 save 是累加的，不是覆盖整份', () => {
  const P = loadPrefs();
  P.save({ tts: true });
  P.save({ model: 'deepseek' });
  const prefs = P.load();
  assert.equal(prefs.tts, true);
  assert.equal(prefs.model, 'deepseek');
});

test('未知模型值回落 auto（防止旧版本残留脏值）', () => {
  const P = loadPrefs();
  localStorage.setItem(P.KEY, JSON.stringify({ model: 'gpt-9-ultra' }));
  assert.equal(P.load().model, 'auto');
});

test('布尔字段被强制成 true/false', () => {
  const P = loadPrefs();
  localStorage.setItem(P.KEY, JSON.stringify({ deepThinking: 1, tts: 'yes', gesture: 0 }));
  const prefs = P.load();
  assert.equal(prefs.deepThinking, true);
  assert.equal(prefs.tts, true);
  assert.equal(prefs.gesture, false);
});

test('存储损坏时安静回落到默认值', () => {
  const P = loadPrefs();
  localStorage.setItem(P.KEY, '{ this is not json');
  assert.deepEqual(P.load(), P.DEFAULTS);
});

test('reset 清掉键并返回默认值', () => {
  const P = loadPrefs();
  P.save({ model: 'meituan', tts: true });
  const prefs = P.reset();
  assert.deepEqual(prefs, P.DEFAULTS);
  assert.equal(localStorage.getItem(P.KEY), null);
});

test('save 会派发 nexus:prefs 事件（主站页面即时生效依赖它）', () => {
  const P = loadPrefs();
  const seen = [];
  globalThis.window.dispatchEvent = (event) => seen.push(event && event.detail);
  P.save({ model: 'deepseek' });
  assert.equal(seen.length, 1);
  assert.equal(seen[0].model, 'deepseek');
});
