/* ux-guard.js 纯函数单测：零依赖，node --test tests/ux-guard.test.mjs */
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const U = require('../ux-guard.js');

// ---------- 任务一：微信 UA ----------
test('微信 UA 命中（大小写不敏感）', () => {
  assert.equal(U.isWechatBrowser('Mozilla/5.0 MicroMessenger/8.0.5'), true);
  assert.equal(U.isWechatBrowser('micromessenger/7.0'), true);
});

test('普通浏览器 / 空 UA 不显示微信按钮', () => {
  assert.equal(U.isWechatBrowser('Mozilla/5.0 (Windows NT 10.0) Chrome/120'), false);
  assert.equal(U.isWechatBrowser(''), false);
  assert.equal(U.isWechatBrowser(undefined), false);
});

// ---------- 任务二：错误码 → Toast ----------
test('429 限流：带 retry_after 给出秒数', () => {
  const r = U.classifyApiError(429, { detail: '请求过于频繁，请稍后重试', error: 'rate_limit_exceeded', retry_after: 12 });
  assert.equal(r.handled, true);
  assert.equal(r.type, 'warning');
  assert.match(r.message, /请求太频繁，请 12 秒后再试/);
});

test('429 限流：retry_after 可从 Retry-After 头兜底', () => {
  const r = U.classifyApiError(429, {}, { 'Retry-After': '5' });
  assert.match(r.message, /5 秒后再试/);
  const noRetry = U.classifyApiError(429, {}, null);
  assert.equal(noRetry.message, '请求太频繁，请稍后再试');
});

test('429 Token 配额用尽用专属文案', () => {
  const r = U.classifyApiError(429, { error: 'token_quota_exceeded', detail: '今日大模型 Token 配额已用尽' });
  assert.equal(r.message, '今日使用额度已用尽，请明日再试');
});

test('400 输入安全（error 字段 / 响应头 / detail 三种形态）都能识别', () => {
  const a = U.classifyApiError(400, { error: 'input_security_violation', detail: '输入命中输入安全规则，已拒绝' });
  const b = U.classifyApiError(400, { detail: '任意文本' }, { 'X-Input-Guard': 'blocked' });
  const c = U.classifyApiError(400, { detail: '您发布的内容包含敏感词，请修改后重试' });
  [a, b, c].forEach(r => {
    assert.equal(r.handled, true);
    assert.equal(r.message, '输入内容包含违禁词，请修改后重试');
  });
});

test('400 普通业务错误保留 detail 且截断，不误报违禁词', () => {
  const r = U.classifyApiError(400, { detail: '不支持的目标语言: 火星语' });
  assert.equal(r.handled, true);
  assert.equal(r.message, '不支持的目标语言: 火星语');
  const empty = U.classifyApiError(400, {});
  assert.equal(empty.message, '请求参数有误，请检查后重试');
});

test('其它状态码不占用 Toast', () => {
  assert.equal(U.classifyApiError(401, { detail: 'x' }).handled, false);
  assert.equal(U.classifyApiError(200, {}).handled, false);
  assert.equal(U.classifyApiError(500, { detail: 'x' }).handled, false);
});

test('detail 超长被截断，Toast 不会撑爆屏幕', () => {
  const r = U.classifyApiError(400, { detail: '啊'.repeat(300) });
  assert.equal(r.message.length, 91);
});

// ---------- 任务三：SSE ----------
test('标准帧 data: + 空行，能解析 content / system_notice / done', () => {
  const s = U.createSseState();
  const events = U.parseSseChunk(
    'data: {"type":"system_notice","content":"主线路拥堵，已自动切换备用线路"}\n\n' +
    'data: {"type":"content","content":"你好"}\n\n' +
    'data: {"type":"done"}\n\n', s
  );
  assert.deepEqual(events.map(e => e.type), ['system_notice', 'content', 'done']);
  assert.match(events[0].content, /主线路拥堵/);
});

test('CRLF 行尾不会导致 JSON.parse 失败丢事件', () => {
  const s = U.createSseState();
  const events = U.parseSseChunk('data: {"type":"system_notice","content":"已切换"}\r\n\r\n', s);
  assert.equal(events.length, 1);
  assert.equal(events[0].type, 'system_notice');
});

test('标准 SSE event: 行指定 system_notice（data 内无 type）', () => {
  const s = U.createSseState();
  const events = U.parseSseChunk('event: system_notice\ndata: {"content":"已自动切换备用线路"}\n\n', s);
  assert.equal(events.length, 1);
  assert.equal(events[0].type, 'system_notice');
  assert.equal(events[0].content, '已自动切换备用线路');
});

test('一帧被拆成多个网络包也能还原', () => {
  const s = U.createSseState();
  const frame = 'data: {"type":"system_notice","content":"主线路拥堵"}\n\n';
  const first = U.parseSseChunk(frame.slice(0, 18), s);
  const second = U.parseSseChunk(frame.slice(18, 40), s);
  const third = U.parseSseChunk(frame.slice(40), s);
  assert.equal(first.length, 0);
  assert.equal(second.length, 0);
  assert.equal(third.length, 1);
  assert.equal(third[0].type, 'system_notice');
});

test('代理丢掉空行时，连续两帧不会粘连（尾帧由流结束落地）', () => {
  const s = U.createSseState();
  const events = U.parseSseChunk(
    'data: {"type":"system_notice","content":"切换"}\n' +
    'data: {"type":"content","content":"正文"}\n', s
  );
  // 没有空行 = 最后一帧尚未确认结束，流关闭时由 finalizeSse 落地
  events.push(...U.finalizeSse(s));
  assert.deepEqual(events.map(e => e.type), ['system_notice', 'content']);
});

test('坏 JSON 帧只丢自己，后续 system_notice 仍能到达', () => {
  const s = U.createSseState();
  const events = U.parseSseChunk(
    'data: {坏帧}\n\ndata: {"type":"system_notice","content":"已切换"}\n\n', s
  );
  assert.equal(events.length, 1);
  assert.equal(events[0].type, 'system_notice');
});

test('多行 data 按 SSE 标准拼成一个事件', () => {
  const s = U.createSseState();
  const events = U.parseSseChunk('data: {"type":"system_notice",\ndata: "content":"已切换"}\n\n', s);
  assert.equal(events.length, 1);
  assert.equal(events[0].content, '已切换');
});

test('[DONE] 与注释行被正确处理', () => {
  const s = U.createSseState();
  const events = U.parseSseChunk(': heartbeat\n\ndata: [DONE]\n\n', s);
  assert.equal(events.length, 1);
  assert.equal(events[0].type, 'done');
});

test('流结束的残留尾帧由 finalizeSse 落地', () => {
  const s = U.createSseState();
  U.parseSseChunk('data: {"type":"system_notice","content":"切换"}', s);
  const events = U.finalizeSse(s);
  assert.equal(events.length, 1);
  assert.equal(events[0].type, 'system_notice');
});

test('降级提示只返回纯文本，闪电图标由渲染层注入', () => {
  assert.equal(U.systemNoticeText('主线路拥堵，已自动切换备用线路'), '主线路拥堵，已自动切换备用线路');
  assert.equal(U.systemNoticeText(''), U.DEFAULT_NOTICE);
});

test('微信授权路径常量与后端路由一致', () => {
  assert.equal(U.WECHAT_AUTHORIZE_PATH, '/v1/auth/wechat/authorize');
});

// ---------- 可见性：修复「微信里也看不到按钮」的真 bug ----------
test('微信 UA + 主站 client_id=main-web 必须显示绿色可跳转按钮', () => {
  const ua = 'Mozilla/5.0 MicroMessenger/8.0.5';
  const r = U.wechatLoginMode(ua, new URLSearchParams('?client_id=main-web&state=abc'), false);
  assert.deepEqual(r, { visible: true, primary: true, mobile: false, reason: 'wechat' });
  assert.equal(U.wechatLoginMode(ua, {}, false).visible, true);
});

test('设备码 / 设备客户端授权流程仍隐藏微信按钮，保护 PKCE 换票', () => {
  const ua = 'Mozilla/5.0 MicroMessenger/8.0.5';
  ['electron', 'android', 'ios'].forEach(id => {
    const r = U.wechatLoginMode(ua, { client_id: id }, false);
    assert.equal(r.visible, false);
    assert.equal(r.reason, 'device_flow');
  });
  assert.equal(U.wechatLoginMode(ua, { user_code: 'ABCD-1234' }, false).reason, 'device_flow');
});

test('非微信浏览器：默认弱化可见（点击只提示，不跳到会失败的授权页）', () => {
  const r = U.wechatLoginMode('Mozilla/5.0 Chrome/120', {}, false);
  assert.deepEqual(r, { visible: true, primary: false, mobile: false, reason: 'preview' });
});

test('strictUaOnly=true 可一行回退到「非微信一律隐藏」旧规则', () => {
  const r = U.wechatLoginMode('Mozilla/5.0 Chrome/120', {}, true);
  assert.deepEqual(r, { visible: false, primary: false, mobile: false, reason: 'strict_ua' });
  assert.equal(U.wechatLoginMode('MicroMessenger/8.0', {}, true).primary, true);
});

test('手机/平板浏览器（非微信）：显示「跳转到微信登录」直跳，不再走二维码', () => {
  const android = 'Mozilla/5.0 (Linux; Android 15; 23013RK75C) AppleWebKit/537.36 Chrome/135.0 Mobile Safari/537.36';
  const r = U.wechatLoginMode(android, {}, false, 5);
  assert.deepEqual(r, { visible: true, primary: true, mobile: true, reason: 'mobile' });
  assert.equal(U.isMobileBrowser(android, 5), true);
  assert.equal(U.isMobileBrowser('Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) Mobile/15E148', 5), true);
});

test('iPadOS 13+ 伪装成 Macintosh 时用触点数识别为移动端', () => {
  const ipad = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15) AppleWebKit/605.1.15 Version/18.1 Safari/605.1.15';
  assert.equal(U.isMobileBrowser(ipad, 5), true);
  assert.deepEqual(
    U.wechatLoginMode(ipad, {}, false, 5),
    { visible: true, primary: true, mobile: true, reason: 'mobile' }
  );
  assert.equal(U.isMobileBrowser(ipad, 0), false);
});

test('设备码流程优先级高于手机直跳，避免破坏 PKCE 换票', () => {
  const android = 'Mozilla/5.0 (Linux; Android 15) Mobile Safari/537.36';
  const r = U.wechatLoginMode(android, { client_id: 'electron' }, false, 5);
  assert.equal(r.visible, false);
  assert.equal(r.reason, 'device_flow');
  assert.equal(r.mobile, true);
});

test('严格 UA 模式仍优先隐藏，手机也不例外', () => {
  const android = 'Mozilla/5.0 (Linux; Android 15) Mobile Safari/537.36';
  const r = U.wechatLoginMode(android, {}, true, 5);
  assert.equal(r.visible, false);
  assert.equal(r.reason, 'strict_ua');
});

test('params 支持 URLSearchParams 与普对象，空值不炸', () => {
  assert.equal(U.wechatLoginMode('MicroMessenger/8.0', null, false).visible, true);
  assert.equal(U.wechatLoginMode(undefined, undefined, false).reason, 'preview');
});


// ---------- 任务二补充：413 / 502 / 503 / 504 也要说人话 ----------
test('503 带后端中文 detail：直接展示那句 detail', () => {
  const r = U.classifyApiError(503, { detail: '模型服务繁忙，请稍后重试' }, null);
  assert.equal(r.handled, true);
  assert.equal(r.message, '模型服务繁忙，请稍后重试');
});

test('503 没有 detail：给兜底文案而不是「请求失败（503）」', () => {
  const r = U.classifyApiError(503, {}, null);
  assert.equal(r.handled, true);
  assert.equal(r.message, '服务暂时繁忙，请稍后重试');
});

test('504 超时：没有 detail 时是「请求超时」', () => {
  assert.equal(U.classifyApiError(504, {}, null).message, '请求超时，请稍后重试');
  assert.equal(
    U.classifyApiError(504, { detail: '生图超时，请稍后重试' }, null).message,
    '生图超时，请稍后重试'
  );
});

test('502 上游异常：兜底文案', () => {
  assert.equal(U.classifyApiError(502, {}, null).message, '上游服务异常，请稍后重试');
});

test('413 请求体过大：优先用 detail', () => {
  assert.equal(U.classifyApiError(413, {}, null).message, '内容太长，请缩短后再试');
  assert.equal(U.classifyApiError(413, { detail: '请求体过大' }, null).message, '请求体过大');
});

test('500 仍然不接管：内部错误不往 Toast 里塞', () => {
  assert.equal(U.classifyApiError(500, { detail: 'Traceback ...' }, null).handled, false);
});
