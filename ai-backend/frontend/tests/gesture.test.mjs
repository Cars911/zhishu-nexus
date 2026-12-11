/**
 * SwipeDetector 的判定逻辑单测（node --test，不碰摄像头、不联网）。
 *
 * 用模拟坐标 + 模拟时间戳喂采样点，覆盖：方向、距离门槛、时长门槛、
 * 冷却、窗口滑动、手离开复位。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { SwipeDetector, DEFAULT_OPTIONS } = require('../gesture.js');

const WIDTH = 640;

/** 生成一串等时间间隔的采样点：from -> to（归一化 x）。 */
function sweep(detector, { from, to, start = 0, ms = 300, steps = 8 }) {
  let hit = null;
  for (let i = 0; i <= steps; i += 1) {
    const ratio = i / steps;
    const x = from + (to - from) * ratio;
    const res = detector.push({ x, y: 0.5, t: start + (ms * i) / steps, width: WIDTH });
    if (res) hit = res;
  }
  return hit;
}

test('默认参数：1/3 宽度、500ms、2s 冷却', () => {
  assert.equal(DEFAULT_OPTIONS.minRatio, 1 / 3);
  assert.equal(DEFAULT_OPTIONS.maxMs, 500);
  assert.equal(DEFAULT_OPTIONS.cooldownMs, 2000);
});

test('向左快速划过大半个画面 -> left', () => {
  const d = new SwipeDetector();
  const hit = sweep(d, { from: 0.85, to: 0.15, ms: 300 });
  assert.ok(hit, '应该判定为一次滑动');
  assert.equal(hit.direction, 'left');
  assert.ok(hit.duration <= 500);
  assert.ok(hit.ratio >= 1 / 3, '一旦超过 1/3 就触发，不必等划完');
});

test('向右快速划过 -> right', () => {
  const d = new SwipeDetector();
  const hit = sweep(d, { from: 0.15, to: 0.85, ms: 280 });
  assert.equal(hit && hit.direction, 'right');
});

test('位移不够（只有 10% 宽度）不触发', () => {
  const d = new SwipeDetector();
  const hit = sweep(d, { from: 0.5, to: 0.4, ms: 200 });
  assert.equal(hit, null);
});

test('慢慢挪（70% 宽度花 1400ms）不触发：速度不到 1/3 每 500ms', () => {
  const d = new SwipeDetector();
  const hit = sweep(d, { from: 0.85, to: 0.15, ms: 1400, steps: 28 });
  assert.equal(hit, null);
});

test('冷却期内第二次滑动被吃掉，2 秒后恢复', () => {
  const d = new SwipeDetector();
  const first = sweep(d, { from: 0.85, to: 0.15, start: 0, ms: 250 });
  assert.equal(first && first.direction, 'left');

  const second = sweep(d, { from: 0.15, to: 0.85, start: 600, ms: 250 });
  assert.equal(second, null, '冷却中不许连续触发');

  const third = sweep(d, { from: 0.15, to: 0.85, start: 2600, ms: 250 });
  assert.equal(third && third.direction, 'right', '冷却结束后可以再触发');
});

test('慢慢漂移不算滑动，最后突然快速滑动才算', () => {
  const d = new SwipeDetector();
  // 0~1000ms 慢慢从 0.9 漂到 0.7（位移小且慢）
  for (let i = 0; i <= 10; i += 1) {
    const res = d.push({ x: 0.9 - 0.02 * i, y: 0.5, t: 100 * i, width: WIDTH });
    assert.equal(res, null, '漂移不该触发');
  }
  // 1000~1220ms 从 0.7 快速甩到 0.2
  const hit = sweep(d, { from: 0.7, to: 0.2, start: 1000, ms: 220 });
  assert.equal(hit && hit.direction, 'left');
});

test('手离开画面：lost() 清空窗口，不会把手放下前的半程和抬起后拼起来', () => {
  const d = new SwipeDetector();
  // 先划一小半（不触发）
  for (let i = 0; i <= 3; i += 1) {
    d.push({ x: 0.8 - 0.05 * i, y: 0.5, t: 100 * i, width: WIDTH });
  }
  d.lost();
  // 手重新出现，从 0.2 快速划到 0.9：只看这一段，方向应为 right
  const hit = sweep(d, { from: 0.2, to: 0.9, start: 1000, ms: 260 });
  assert.equal(hit && hit.direction, 'right');
});

test('采样点里的非法输入被忽略', () => {
  const d = new SwipeDetector();
  assert.equal(d.push(null), null);
  assert.equal(d.push({ x: 'nope', t: 1, width: WIDTH }), null);
  assert.equal(d.push({ x: 0.5 }), null);
});

test('窗口只保留最近 500ms 的采样（内存不涨）', () => {
  const d = new SwipeDetector();
  for (let i = 0; i < 200; i += 1) {
    d.push({ x: 0.5, y: 0.5, t: i * 16, width: WIDTH });
  }
  assert.ok(d.samples.length <= 50, `采样点应被裁剪，实际 ${d.samples.length}`);
});
