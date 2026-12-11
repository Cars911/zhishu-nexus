/* 极客百宝箱「手势测试」面板的静态契约。
   真摄像头/MediaPipe 只有在用户点击后才会启动；这里锁住文案、入口、
   历史 API 行为和隐私/释放摄像头的约束。
   node --test tests/gesture-panel.test.mjs */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const frontend = join(dirname(fileURLToPath(import.meta.url)), '..');
const read = (name) => readFileSync(join(frontend, name), 'utf8');

const html = read('index.html');
const panelJs = read('gesture-test.js');
const gestureJs = read('gesture.js');
const css = read('app.css');

test('极客百宝箱有手势测试入口与默认收起的面板', () => {
    assert.match(html, /id="geekGestureCard"[\s\S]{0,500}aria-controls="geekGesturePanel"/);
    assert.match(html, /id="geekGesturePanel"[\s\S]{0,120}\bhidden\b/);
    assert.match(html, /id="geekGestureStart"[\s\S]{0,200}开启测试/);
    assert.match(html, /id="geekGestureStop"[\s\S]{0,200}关闭并释放/);
    assert.match(html, /gesture-test\.js\?v=1/);
});

test('界面标明授权与纯前端本地算力测试', () => {
    assert.match(html, /需授权摄像头，目前为纯前端本地算力测试/);
    assert.match(html, /视频帧只在本机 Canvas 中处理，不会上传服务器/);
    assert.match(html, /MediaPipe Hands · CDN/);
});

test('左挥 window.history.back，右挥 history.forward', () => {
    assert.match(html, /window\.history\.back\(\)/);
    assert.match(html, /history\.forward\(\)/);
    assert.match(panelJs, /window\.history\.back\(\)/);
    assert.match(panelJs, /window\.history\.forward\(\)/);
});

test('MediaPipe Hands 只从 CDN 懒加载，面板自身不请求后端', () => {
    assert.match(gestureJs, /cdn\.jsdelivr\.net\/npm\/@mediapipe\/hands/);
    assert.match(panelJs, /\/gesture\.js/);
    assert.match(panelJs, /new global\.NexusGesture\.GestureController/);
    assert.doesNotMatch(panelJs, /fetch\(|XMLHttpRequest|\/v1\/|WebSocket/);
});

test('摄像头只在「开启测试」路径申请，失败有可执行的中文提示', () => {
    const beforeStart = panelJs.slice(0, panelJs.indexOf('async function startCamera'));
    assert.doesNotMatch(beforeStart, /getUserMedia\(/);
    assert.match(panelJs, /navigator\.mediaDevices\.getUserMedia/);
    assert.match(panelJs, /摄像头授权未通过/);
    assert.match(panelJs, /没有找到可用的摄像头/);
    assert.match(panelJs, /MediaPipe Hands 模型加载失败/);
    assert.match(panelJs, /检查摄像头权限与设备连接后重试/);
});

test('关闭、切走页面和隐藏标签页都会释放摄像头', () => {
    assert.match(panelJs, /function stopCamera\(\)[\s\S]{0,500}state\.controller\.stop\(\)/);
    assert.match(panelJs, /visibilitychange[\s\S]{0,200}document\.hidden/);
    assert.match(panelJs, /pagehide/);
    assert.match(panelJs, /view-geek/);
});

test('面板样式沿用极客主题变量并有 reduced-motion 兜底', () => {
    for (const selector of [
        '.geek-gesture-panel',
        '.geek-gesture-stage',
        '.geek-gesture-placeholder',
        '.geek-gesture-error',
        '.geek-gesture-status',
    ]) {
        assert.ok(css.includes(selector), selector);
    }
    assert.match(css, /@media \(prefers-reduced-motion: reduce\)[\s\S]{0,400}\.geek-gesture-panel/);
});
