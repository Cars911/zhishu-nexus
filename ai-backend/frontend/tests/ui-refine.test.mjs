/* 聊天界面精修层契约测试。
   node --test tests/ui-refine.test.mjs */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const frontend = join(dirname(fileURLToPath(import.meta.url)), '..');
const read = name => readFileSync(join(frontend, name), 'utf8');

const index = read('index.html');
const app = read('app.js');
const css = read('ui-refine.css');

test('精修层加载在既有样式之后，聊天 DOM 接线完整', () => {
  assert.match(index, /ui-refine\.css\?v=\d+/);
  assert.ok(index.indexOf('copilot.css') < index.indexOf('ui-refine.css'));
  assert.ok(index.indexOf('ui-refine.css') < index.indexOf('app.js?v='));
  assert.match(index, /id="chatSidebarResizer"/);
  assert.match(index, /id="jumpLatest"/);
  assert.match(index, /id="chatDragMask"/);
});

test('极简单层边框、防孤字、暗色字重与数字对齐', () => {
  assert.match(css, /html\[data-theme="dark"\] body\s*\{[^}]*font-weight: 300;/s);
  assert.match(css, /font-variant-numeric: tabular-nums/);
  assert.match(css, /text-wrap: pretty/);
  assert.match(css, /\.chat-header::after\s*\{[^}]*display: none;/s);
  assert.match(css, /\.chat-sidebar\s*\{[^}]*box-shadow: inset 0 0 0 1px var\(--border-light\);/s);
});

test('流式逐字、双击点赞、输入双环与 Toast 2.5 秒', () => {
  assert.match(css, /\.stream-char\s*\{[^}]*filter: blur\(2px\);/s);
  assert.match(css, /@keyframes msg-like-pop/);
  assert.match(css, /\.chat-layout \.input-area textarea:focus/);
  assert.match(css, /0 0 0 7px var\(--brand-soft\)/);
  assert.match(app, /function wrapStreamChars/);
  assert.match(app, /wrapStreamChars\(bubble, delta\)/);
  assert.match(app, /function attachMessageActions/);
  assert.match(app, /showToast\(message, type = 'info', duration = 2500\)/);
});

test('输入法防误发、滚动跟随、文件名截断与侧栏拖拽已接入', () => {
  assert.match(app, /function installImeEnterGuard/);
  assert.match(app, /installImeEnterGuard\(\$\('promptInput'\), sendMessage\)/);
  assert.match(app, /compositionEndedAt/);
  assert.match(app, /function createChatScrollController/);
  assert.match(app, /distance\(\) <= THRESHOLD/);
  assert.match(app, /function initChatSidebarResizer/);
  assert.match(app, /is-sidebar-collapsed/);
  assert.match(app, /truncateFileName\(file\.name, 32\)/);
});
