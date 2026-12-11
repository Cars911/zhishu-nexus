/* msg-menu.js 纯逻辑单测：边缘定位计算与接口暴露。 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { Script, createContext } from 'node:vm';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const frontend = join(dirname(fileURLToPath(import.meta.url)), '..');

function loadMenu() {
  const sandbox = { console, setTimeout, clearTimeout };
  sandbox.window = sandbox;
  createContext(sandbox);
  new Script(readFileSync(join(frontend, 'msg-menu.js'), 'utf8')).runInContext(sandbox);
  return sandbox.NexusMsgMenu;
}

test('msg-menu.js 暴露开关与定位接口', () => {
  const menu = loadMenu();
  assert.equal(typeof menu.open, 'function');
  assert.equal(typeof menu.close, 'function');
  assert.equal(typeof menu.__test.computePlacement, 'function');
});

test('空间充足时菜单出现在锚点右下方', () => {
  const place = loadMenu().__test.computePlacement;
  const pos = place(100, 120, 186, 292, 1280, 900);
  assert.deepEqual({ left: pos.left, top: pos.top, flipUp: pos.flipUp }, { left: 100, top: 130, flipUp: false });
});

test('贴近右边缘时向左收，绝不超出视口', () => {
  const place = loadMenu().__test.computePlacement;
  const pos = place(1278, 200, 186, 292, 1280, 900);
  assert.equal(pos.left, 1280 - 186 - 8);
  assert.ok(pos.left + 186 <= 1280);
});

test('贴近底部时向上翻转，且不越过顶部安全边距', () => {
  const place = loadMenu().__test.computePlacement;
  const bottom = place(300, 890, 186, 292, 1280, 900);
  assert.equal(bottom.flipUp, true);
  assert.ok(bottom.top + 292 <= 900);

  const top = place(300, 4, 186, 292, 1280, 900);
  assert.equal(top.top, 14);
  assert.equal(top.flipUp, false);
});

test('视口比菜单还窄时至少贴住左安全边距', () => {
  const place = loadMenu().__test.computePlacement;
  const pos = place(10, 10, 300, 200, 280, 600);
  assert.equal(pos.left, 8);
});
