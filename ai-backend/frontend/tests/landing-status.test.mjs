/* 门户页实时服务状态静态契约测试。 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const landing = join(dirname(fileURLToPath(import.meta.url)), '..', 'landing');
const html = readFileSync(join(landing, 'index.html'), 'utf8');
const js = readFileSync(join(landing, 'landing-status.js'), 'utf8');

test('门户状态：DOM、脚本与初始占位', () => {
    assert.match(html, /id="serviceStatusPill"[^>]*data-tone="pending"/);
    assert.match(html, /id="serviceStatusText">正在检查服务状态/);
    assert.match(html, /src="\.\/landing-status\.js\?v=1"/);
    assert.ok(!html.includes('所有服务运行正常'), '不应再把硬编码正常文案当作实时状态');
});

test('门户状态：真实探测 /health 并区分正常、异常、不可达', () => {
    assert.match(js, /fetch\('/);
    assert.match(js, /\/health/);
    assert.match(js, /payload\.status === 'ok'/);
    assert.match(js, /setState\('warn'/);
    assert.match(js, /setState\('down'/);
    assert.match(js, /AbortController/);
    assert.match(js, /60000/);
    assert.match(js, /visibilitychange/);
    assert.match(js, /cache: 'no-store'/);
});

test('门户状态：四种色调均有样式', () => {
    for (const tone of ['pending', 'ok', 'warn', 'down']) {
        assert.match(html, new RegExp(`status-pill[data-tone="${tone}"]`));
    }
});
