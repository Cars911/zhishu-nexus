/* Copilot 侧边栏静态契约测试。
   node --test tests/copilot-ui.test.mjs */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const frontend = join(dirname(fileURLToPath(import.meta.url)), '..');
const read = (name) => readFileSync(join(frontend, name), 'utf8');

const indexHtml = read('index.html');
const copilotHtml = indexHtml.slice(indexHtml.indexOf('id="copilotPanel"'));
const copilotJs = read('copilot.js');
const copilotCss = read('copilot.css');
const appJs = read('app.js');

test('Copilot 侧边栏：DOM、图标库与原生脚本已接入', () => {
    assert.match(indexHtml, /<aside[^>]*id="copilotPanel"/);
    assert.match(indexHtml, /id="copilotMessages"/);
    assert.match(indexHtml, /id="copilotApproval"[^>]*hidden/);
    assert.match(indexHtml, /id="copilotApprove"/);
    assert.match(indexHtml, /id="copilotReject"/);
    assert.match(indexHtml, /id="copilotInput"/);
    assert.match(indexHtml, /id="copilotStop"/);
    assert.match(indexHtml, /copilot\.css\?v=6/);
    assert.match(indexHtml, /app\.js\?v=\d+/);
    assert.match(indexHtml, /copilot\.js\?v=6/);
    assert.ok(indexHtml.indexOf('copilot.js') > indexHtml.indexOf('app.js'), 'copilot.js 必须在 app.js 之后');
    assert.match(copilotHtml, /data-lucide="sparkles"/);
    assert.match(copilotHtml, /data-lucide="shield"/);
    assert.match(copilotHtml, /data-lucide="send"/);
    assert.match(copilotHtml, /data-lucide="square"/);
    assert.match(appJs, /NexusCopilot\.onViewChange\(id\)/, 'showView 必须同步侧边栏登录态');
    assert.match(copilotJs, /function closeAppDrawer/, '从移动端抽屉打开时必须先收起抽屉');
    assert.match(copilotJs, /appDrawerBackdrop/);
    assert.match(copilotJs, /function togglePanel/, '顶部入口必须支持再次点击关闭');
    assert.match(copilotJs, /topBtns\.forEach\([\s\S]*?addEventListener\('click', togglePanel\)/, '顶部按钮应绑定 togglePanel');
});

test('主站 HTML 的 script 标签成对，没有多余的结束标签', () => {
    const openCount = (indexHtml.match(/<script\b/g) || []).length;
    const closeCount = (indexHtml.match(/<\/script>/g) || []).length;
    assert.equal(closeCount, openCount, '每个 script 开始标签必须对应一个结束标签');
    assert.doesNotMatch(indexHtml, /<\/script>\s*<\/script>/, '不允许连续出现多余的 </script>');
});

test('Copilot SSE：fetch 流式读取、Authorization 头与 approval_required 事件', () => {
    assert.match(copilotJs, /const STREAM_URL = '\/v1\/agent\/copilot'/);
    assert.match(copilotJs, /fetch\(STREAM_URL/);
    assert.match(copilotJs, /Authorization': 'Bearer ' \+ token/);
    assert.match(copilotJs, /Accept': 'text\/event-stream'/);
    assert.match(copilotJs, /resp\.body\.getReader\(\)/);
    assert.match(copilotJs, /TextDecoder\('utf-8'\)/);
    assert.match(copilotJs, /case 'approval_required'/);
    assert.match(copilotJs, /showApproval\(evt\)/);
    assert.match(copilotJs, /evt\.task_id/);
    assert.match(copilotJs, /case 'error':[\s\S]*?state\.sawSummary = true/, 'error 事件应视为服务端已终止');
});

test('高危审批：同意唤醒、拒绝中止、关闭面板也清理', () => {
    assert.match(copilotJs, /const APPROVE_URL = '\/v1\/agent\/copilot\/approve'/);
    assert.match(copilotJs, /approval_required/);
    assert.match(copilotJs, /task_id: approval\.taskId/);
    assert.match(copilotJs, /approved: !!approved/);
    assert.match(copilotJs, /state\.controller\.abort\(\)/);
    assert.match(copilotJs, /function rejectCurrent/);
    const rejectBlock = copilotJs.slice(copilotJs.indexOf('async function rejectCurrent'), copilotJs.indexOf('function stopCurrent'));
    assert.match(rejectBlock, /postDecision\(false, true\)/, '拒绝必须先发请求再 abort');
    assert.match(rejectBlock, /stopCurrent\('已拒绝高危操作，任务已中止。'\)/);
    assert.match(copilotJs, /function stopCurrent/);
    assert.match(copilotJs, /function closePanel/);
    assert.match(copilotJs, /postDecision\(false, true\)/);
    assert.match(copilotJs, /state\.approval/);
    assert.match(copilotJs, /window\.NexusCopilot/);
});

test('高危审批：红底警告遮罩、标题文案与拒绝/同意按钮', () => {
    assert.match(indexHtml, /data-lucide="triangle-alert"[\s\S]*?AI 请求执行高危操作：<span id="copilotApprovalTool">工具<\/span>，是否授权？/);
    assert.match(indexHtml, /id="copilotReject"[^>]*>拒绝</);
    assert.match(indexHtml, /id="copilotApprove"[^>]*>同意</);
    assert.match(copilotCss, /\.copilot-approval[\s\S]*?rgba\(229, 57, 53/);
    assert.match(copilotCss, /#e53935/i);
});

test('Copilot 样式：右侧面板、移动端全屏与红色审批按钮', () => {
    assert.match(copilotCss, /\.copilot-panel[\s\S]*?position:\s*fixed/);
    assert.match(copilotCss, /width:\s*420px/);
    assert.match(copilotCss, /@media \(max-width: 980px\)/);
    assert.match(copilotCss, /\.copilot-approval[\s\S]*?position:\s*absolute/);
    assert.match(copilotCss, /\.copilot-btn-approve[\s\S]*?#e53935/i);
    assert.match(copilotCss, /\.copilot-launcher\[hidden\][\s\S]*?display:\s*none/);
    assert.match(copilotCss, /prefers-reduced-motion: reduce/);
    assert.match(copilotCss, /\.copilot-launcher[\s\S]*?position:\s*fixed/);
    assert.match(copilotCss, /@media \(min-width: 901px\)[\s\S]*?\.copilot-launcher[\s\S]*?display:\s*none/, '桌面端隐藏悬浮入口，避免遮挡工作台');
    assert.match(copilotCss, /@media \(max-width: 900px\)[\s\S]*?width:\s*46px/, '移动端收成圆形图标，减少遮挡');
});

