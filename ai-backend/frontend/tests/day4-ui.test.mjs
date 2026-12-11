/* Day 4 门面与健壮性契约：SEO/OG、骨架屏、空状态、错误边界、主题过渡。
   node --test tests/day4-ui.test.mjs */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { Script } from 'node:vm';

const frontend = join(dirname(fileURLToPath(import.meta.url)), '..');
const read = (name) => readFileSync(join(frontend, name), 'utf8');

const index = read('index.html');
const appJs = read('app.js');
const settingsJs = read('settings.js');
const refineCss = read('ui-refine.css');
const errorJs = read('app-error.js');

test('SEO Meta：description / keywords / canonical 齐备', () => {
  assert.match(index, /<meta name="description" content="[^"]+">/);
  assert.match(index, /<meta name="keywords" content="[^"]+">/);
  assert.match(index, /<meta name="author" content="宸华科技（个人工作室）">/);
  assert.match(index, /<link rel="canonical" href="https:\/\/zhishu\.owo\.lat\/">/);
});

test('社交卡片 OG：type/title/description/url/image，图片为绝对公网路径', () => {
  assert.match(index, /<meta property="og:type" content="website">/);
  assert.match(index, /<meta property="og:title" content="[^"]+">/);
  assert.match(index, /<meta property="og:description" content="[^"]+">/);
  assert.match(index, /<meta property="og:url" content="https:\/\/zhishu\.owo\.lat\/">/);
  assert.match(index, /<meta property="og:image" content="https:\/\/zhishu\.owo\.lat\/icon-256\.png">/);
});

test('骨架屏：流动光效占位块样式与关键帧', () => {
  assert.match(refineCss, /\.nx-skeleton\s*\{/);
  assert.match(refineCss, /@keyframes nx-skeleton-shimmer/);
  assert.match(refineCss, /\.nx-skeleton-line/);
  assert.match(refineCss, /\.nx-skeleton-avatar/);
});

test('空状态：聊天空态欢迎语 + 图标，列表空态提示', () => {
  assert.match(appJs, /function syncChatEmptyState/);
  assert.match(appJs, /CHAT_EMPTY_HTML/);
  assert.match(appJs, /欢迎来到智枢/);
  assert.match(appJs, /#i-spark/);
  assert.match(settingsJs, /nx-empty-list/);
  assert.match(settingsJs, /暂无已绑定的安全设备/);
});

test('AI 回复占位先渲染骨架屏，首帧文字到达后解除 busy', () => {
  assert.match(appJs, /bubble\.setAttribute\('aria-busy', 'true'\)/);
  assert.match(appJs, /nx-skeleton-group/);
  assert.match(appJs, /bubble\.removeAttribute\('aria-busy'\)/);
});

test('错误边界：规定文案、网络/JSON 失败拦截、自包含可执行', () => {
  assert.match(errorJs, /系统开小差了，请刷新页面重试/);
  assert.match(errorJs, /window\.addEventListener\('error'/);
  assert.match(errorJs, /unhandledrejection/);
  assert.match(errorJs, /looksLikeJson/);
  assert.match(errorJs, /JSON\.parse\(text\)/);
  assert.match(errorJs, /network:/);
  assert.doesNotThrow(() => new Script(errorJs));
});

test('主题切换：背景色 / 文字色 0.4s ease 平滑过渡，减弱动效时关闭', () => {
  assert.match(refineCss, /transition: background-color 0\.4s ease, color 0\.4s ease;/);
  assert.match(refineCss, /prefers-reduced-motion: reduce/);
});
