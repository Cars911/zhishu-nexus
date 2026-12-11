/* mobile.js 纯函数单测 + 接线契约：零依赖，node --test tests/mobile.test.mjs */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const M = require('../mobile.js');
const frontend = join(dirname(fileURLToPath(import.meta.url)), '..');
const read = (p) => readFileSync(join(frontend, p), 'utf8');

// ---------- 1. 软键盘 / visualViewport ----------
test('iOS 键盘弹出且页面未滚动：高度收缩、inset 等于键盘高度', () => {
  const s = M.computeViewport({ innerHeight: 844, viewportHeight: 484, viewportOffsetTop: 0, baselineHeight: 844 });
  assert.equal(s.keyboardOpen, true);
  assert.equal(s.height, 484);
  assert.equal(s.inset, 360);
  assert.equal(s.offsetTop, 0);
});

test('iOS 自动滚动页面后 offsetTop 非 0：键盘仍然判定为打开', () => {
  const s = M.computeViewport({ innerHeight: 844, viewportHeight: 484, viewportOffsetTop: 360, baselineHeight: 844 });
  assert.equal(s.keyboardOpen, true);
  assert.equal(s.height, 484);
  assert.equal(s.offsetTop, 360);
  // 页面已滚到键盘上沿时，布局视口底部剩余遮挡为 0，不能把 fixed 元素再往上顶。
  assert.equal(s.inset, 0);
});

test('Android resizes-content：innerHeight 一起缩小也能判定键盘', () => {
  const s = M.computeViewport({ innerHeight: 484, viewportHeight: 484, viewportOffsetTop: 0, baselineHeight: 844 });
  assert.equal(s.keyboardOpen, true);
  assert.equal(s.height, 484);
  assert.equal(s.inset, 0);
});

test('地址栏轻微抖动（24px）不误判成键盘', () => {
  const s = M.computeViewport({ innerHeight: 844, viewportHeight: 820, baselineHeight: 844 });
  assert.equal(s.keyboardOpen, false);
  assert.equal(s.inset, 0);
});

test('键盘收起：回到基线高度且 offsetTop 归零', () => {
  const s = M.computeViewport({ innerHeight: 844, viewportHeight: 844, baselineHeight: 844 });
  assert.equal(s.keyboardOpen, false);
  assert.equal(s.height, 844);
  assert.equal(s.offsetTop, 0);
});

test('没有 visualViewport 的旧浏览器不误判键盘', () => {
  const s = M.computeViewport({ innerHeight: 800, viewportHeight: 0, viewportOffsetTop: 0 });
  assert.equal(s.keyboardOpen, false);
  assert.equal(s.height, 800);
  assert.equal(s.inset, 0);
});

test('空输入 / 非法值不抛异常', () => {
  const s = M.computeViewport({});
  assert.equal(s.keyboardOpen, false);
  assert.equal(s.height, 0);
  assert.equal(M.computeViewport().keyboardOpen, false);
});

// ---------- 2. 触摸滑动方向判定 ----------
test('快速左滑 120px 判定为 left', () => {
  assert.equal(M.classifySwipe({ dx: -120, dy: 10, duration: 260 }), 'left');
});

test('快速右滑判定为 right', () => {
  assert.equal(M.classifySwipe({ dx: 96, dy: -8, duration: 200 }), 'right');
});

test('纵向滚动不误判成滑动', () => {
  assert.equal(M.classifySwipe({ dx: 12, dy: 160, duration: 320 }), null);
});

test('斜着滑（纵向仍占优）不误判', () => {
  assert.equal(M.classifySwipe({ dx: 100, dy: 90, duration: 300 }), null);
});

test('滑动距离不够 / 持续时间过长都不触发', () => {
  assert.equal(M.classifySwipe({ dx: 30, dy: 2, duration: 200 }), null);
  assert.equal(M.classifySwipe({ dx: -140, dy: 4, duration: 1200 }), null);
});

test('自定义阈值可覆盖默认值', () => {
  assert.equal(M.classifySwipe({ dx: 40, dy: 2, duration: 200, minDistance: 32 }), 'right');
  assert.equal(M.classifySwipe({ dx: 100, dy: 2, duration: 200, maxDuration: 100 }), null);
});

// ---------- 3. 微信文件上传提示 ----------
test('微信 iOS：提示去右上角用浏览器打开', () => {
  const ua = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) MicroMessenger/8.0.49';
  const hint = M.wechatUploadHint(ua);
  assert.match(hint, /在浏览器打开/);
  assert.match(hint, /···/);
  assert.match(hint, /不支持选择本地文件/);
});

test('微信 Android：给「可能失败」的弱提示', () => {
  const ua = 'Mozilla/5.0 (Linux; Android 15) MicroMessenger/8.0.49';
  const hint = M.wechatUploadHint(ua);
  assert.match(hint, /可能无法选择文件/);
  assert.match(hint, /在浏览器打开/);
});

test('普通浏览器 / 空 UA 不显示提示', () => {
  assert.equal(M.wechatUploadHint('Mozilla/5.0 Chrome/131'), '');
  assert.equal(M.wechatUploadHint(''), '');
  assert.equal(M.wechatUploadHint(undefined), '');
});

// ---------- 4. 接线契约 ----------
const indexHtml = read('index.html');
const appCss = read('app.css');
const appJs = read('app.js');
const motionJs = read('motion.js');

test('viewport 允许键盘 resize 内容，并加载 mobile.js 于 app.js 之前', () => {
  assert.match(indexHtml, /interactive-widget=resizes-content/);
  const mobile = indexHtml.indexOf('<script src="mobile.js');
  const app = indexHtml.indexOf('<script src="app.js');
  assert.ok(mobile > -1, '缺 mobile.js script 标签');
  assert.ok(app > mobile, 'mobile.js 必须在 app.js 之前加载');
});

test('body 高度走 --app-vh，键盘打开时输入区贴键盘上沿', () => {
  assert.match(appCss, /height:\s*var\(--app-vh, 100vh\)/);
  assert.match(appCss, /@supports \(height: 100dvh\)/);
  assert.match(appCss, /body\.kb-open \.input-area/);
  assert.match(appCss, /body\.kb-open \.import-modal-backdrop/);
  assert.match(appCss, /\.wechat-upload-tip/);
});

test('mobile.js 真的监听了 visualViewport 与 focusin', () => {
  const src = read('mobile.js');
  assert.match(src, /visualViewport/);
  assert.match(src, /addEventListener\('focusin'/);
  assert.match(src, /--app-vh/);
  assert.match(src, /computeViewport/);
});

test('导入弹窗支持移动端下滑关闭，且上滑不抢内容滚动', () => {
  const src = read('mobile.js');
  assert.match(src, /importModalBackdrop/);
  assert.match(src, /if \(dy < 0\) \{ drag = null; return; \}/);
  assert.match(src, /dismiss = d\.dy > 96/);
});

test('motion.js 的翻页手势跳过代码块 / 表格 / 弹窗，抽屉头部可下拉', () => {
  assert.match(motionJs, /const INTERACTIVE = '[^']*pre,table/);
  assert.match(motionJs, /app-drawer-head/);
  assert.match(motionJs, /function startDrag/);
});

test('app.js 仍然提供 showToast，微信提示有落点', () => {
  assert.match(appJs, /function showToast\(/);
  assert.match(appCss, /\.wechat-upload-tip/);
});
