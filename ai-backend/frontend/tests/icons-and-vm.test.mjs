/* 图标体系与高危虚拟机门禁的静态契约测试。
   node --test tests/icons-and-vm.test.mjs */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { Script, createContext } from 'node:vm';

const frontend = join(dirname(fileURLToPath(import.meta.url)), '..');
const repoRoot = join(frontend, '..', '..');
const read = (p) => readFileSync(p, 'utf8');

const indexHtml = read(join(frontend, 'index.html'));
const settingsHtml = read(join(frontend, 'settings.html'));
const settingsCss = read(join(frontend, 'settings.css'));
const settingsJs = read(join(frontend, 'settings.js'));

const ICON_EXT = new Set(['.html', '.js', '.mjs', '.css', '.ts', '.tsx']);
const EMOJI_RE = /[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\u{2B50}\u{2B55}\u{FE0F}\u{200D}]/u;

function walk(dir, out = []) {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    const stat = statSync(path);
    if (stat.isDirectory()) {
      if (['node_modules', 'dist', 'build', 'vendor', 'design-system', 'tests', '.git', '__pycache__'].includes(name)) continue;
      walk(path, out);
    } else if (ICON_EXT.has(path.slice(path.lastIndexOf('.')))) {
      out.push(path);
    }
  }
  return out;
}

test('全站前端源码不再包含 Emoji / 彩色符号', () => {
  const roots = [
    frontend,
    join(repoRoot, 'login-gateway'),
    join(repoRoot, 'admin-console', 'src'),
    join(repoRoot, 'admin-console', 'public'),
  ];
  const hits = [];
  for (const root of roots) {
    for (const file of walk(root)) {
      const text = read(file);
      const lines = text.split(/\r?\n/);
      lines.forEach((line, i) => {
        if (EMOJI_RE.test(line)) hits.push(`${file}:${i + 1} ${line.trim().slice(0, 120)}`);
      });
    }
  }
  assert.deepEqual(hits, [], '仍有 Emoji：\n' + hits.join('\n'));
});

test('Lucide 共享库：所有图标都显式继承 currentColor', () => {
  const sandbox = {
    window: {},
    document: { readyState: 'complete', querySelectorAll: () => [] },
    console,
  };
  const context = createContext(sandbox);
  new Script(read(join(frontend, 'lucide-icons.js'))).runInContext(context);
  const { NexusIcon, NexusIcons } = sandbox.window;
  assert.equal(typeof NexusIcon, 'function');
  assert.equal(typeof NexusIcons.hydrate, 'function');
  assert.ok(NexusIcons.names.includes('shield'));
  assert.ok(NexusIcons.names.includes('settings'));
  for (const name of NexusIcons.names) {
    const svg = NexusIcon(name, 'icon');
    assert.match(svg, /^<svg\b/, `${name} 未生成 SVG`);
    assert.match(svg, /viewBox="0 0 24 24"/, `${name} 缺少 viewBox`);
    assert.match(svg, /stroke="currentColor"/, `${name} 未继承 currentColor`);
    assert.match(svg, /fill="none"/, `${name} 缺少 fill="none"`);
    assert.ok(svg.length > 80, `${name} 路径为空`);
  }
});

test('静态 data-lucide 页面都加载共享图标库', () => {
  const pages = [
    'index.html',
    'settings.html',
    'campus-forum/index.html',
    'landing/index.html',
    'offline.html',
    'focus-clock.html',
    'gesture-demo.html',
  ];
  for (const page of pages) {
    const html = read(join(frontend, page));
    assert.match(html, /data-lucide=/, `${page} 未使用内联 Lucide`);
    assert.match(html, /lucide-icons\.js/, `${page} 未加载 lucide-icons.js`);
  }
});

test('导航语义：设置=齿轮，管理员入口不再出现在主站', () => {
  const menuSettings = indexHtml.match(/<a[^>]*id="menuSettings"[\s\S]*?<\/a>/)?.[0] || '';
  const drawer = indexHtml.match(/<a[^>]*class="app-drawer-link"[\s\S]*?<\/a>/)?.[0] || '';

  assert.doesNotMatch(indexHtml, /id="adminBtn"/, '主站顶栏不应再有管理员验证按钮');
  assert.doesNotMatch(indexHtml, /id="menuAdmin"/, '用户菜单不应再有管理员验证入口');
  for (const block of [menuSettings, drawer]) {
    assert.match(block, /#i-settings/, '设置入口必须使用齿轮');
    assert.doesNotMatch(block, /#i-shield/, '设置入口不能用盾牌');
  }
  assert.match(indexHtml, /id="i-settings"[\s\S]*?<circle cx="12" cy="12" r="3"/);
});

test('实验性虚拟机：默认隐藏、红色遮罩、我同意与 5 秒硬倒计时', () => {
  assert.match(settingsHtml, /<div class="vm-gate"[^>]*id="vmGate"[\s\S]*?hidden/);
  assert.match(settingsHtml, /<input[^>]*type="checkbox"[^>]*id="vmConsent"/);
  assert.match(settingsHtml, /id="vmGateConfirm"[^>]*disabled/);
  assert.match(settingsHtml, /我同意/);
  assert.match(settingsHtml, /id="vmToggle"/);

  assert.match(settingsCss, /#e53935/i);
  assert.match(settingsCss, /#b71c1c/i);
  assert.match(settingsCss, /#4a0000/i);
  assert.match(settingsCss, /z-index:\s*12000/);

  assert.match(settingsJs, /VM_COUNTDOWN_SECONDS\s*=\s*5/);
  assert.match(settingsJs, /confirm\.disabled\s*=\s*vmRemaining > 0 \|\| !consent\.checked/);

  const confirmBlock = settingsJs.slice(
    settingsJs.indexOf("vmConfirm.addEventListener"),
    settingsJs.indexOf("const vmCancel")
  );
  assert.ok(confirmBlock.length > 0, '未找到确认按钮绑定');
  assert.match(confirmBlock, /if \(vmRemaining > 0 \|\| !\$\('vmConsent'\)\.checked\) return;/);
  assert.match(confirmBlock, /persistVm\(true\)/);

  const resetBlock = settingsJs.slice(settingsJs.indexOf("$('resetPrefs')"));
  assert.match(resetBlock.slice(0, 400), /persistVm\(false\)/, '重置偏好必须清除虚拟机偏好');
});
