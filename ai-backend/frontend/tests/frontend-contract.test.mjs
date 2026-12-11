/* 前端接线契约测试：确认三个任务的挂载点没被并行改动覆盖。
   node --test tests/frontend-contract.test.mjs */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { Script, createContext } from 'node:vm';
import { createRequire } from 'node:module';

const frontend = join(dirname(fileURLToPath(import.meta.url)), '..');
const gateway = join(frontend, '..', '..', 'login-gateway');
const read = (p) => readFileSync(p, 'utf8');

const indexHtml = read(join(frontend, 'index.html'));
const appJs = read(join(frontend, 'app.js'));
const appCss = read(join(frontend, 'app.css'));
const privacyHtml = read(join(frontend, 'privacy-policy.html'));
const childrenHtml = read(join(frontend, 'children-policy.html'));
const termsHtml = read(join(frontend, 'terms.html'));
const communityHtml = read(join(frontend, 'community-guidelines.html'));
const securityHtml = read(join(frontend, 'account-security.html'));
const policyCss = read(join(frontend, 'policy.css'));
const settingsHtml = read(join(frontend, 'settings.html'));
const settingsJs = read(join(frontend, 'settings.js'));
const gwHtml = read(join(gateway, 'index.html'));
const gwJs = read(join(gateway, 'gateway.js'));
const gwCss = read(join(gateway, 'styles.css'));

// ---------- 脚本加载顺序 ----------
test('ux-guard.js 必须在 app.js 之前同步加载', () => {
  const guard = indexHtml.indexOf('<script src="ux-guard.js');
  const app = indexHtml.indexOf('<script src="app.js');
  assert.ok(guard > -1, '缺 ux-guard.js script 标签');
  assert.ok(app > guard, 'ux-guard.js 必须排在 app.js 前面');
});

// ---------- 任务一 ----------
test('主站登录页：微信块默认隐藏、带 SVG 图标、账密入口保留', () => {
  assert.match(indexHtml, /id="wechatLogin"[^>]*hidden/);
  assert.match(indexHtml, /id="wechatLoginBtn"/);
  assert.match(indexHtml, /class="wechat-icon"[\s\S]{0,200}<path fill="currentColor"/);
  assert.match(indexHtml, /id="wechatCopyLink"/);
  assert.match(appCss, /\.wechat-copy/);
  assert.match(appJs, /navigator\.clipboard\.writeText/);
  assert.match(indexHtml, /id="loginBtn"/);
  assert.match(indexHtml, /id="loginError"/);
});

test('主站：微信内绿色直跳，非微信走扫码兜底', () => {
  assert.match(appJs, /UxGuard\.wechatLoginMode\(/);
  assert.match(appJs, /window\.location\.href = window\.UxGuard\.WECHAT_AUTHORIZE_PATH/);
  assert.match(appJs, /box\.hidden = false/);
  assert.match(appJs, /btn\.style\.display = 'none'/);
  assert.match(appJs, /qrBox\.hidden = false/);
  assert.match(appJs, /\$\('wechatQr'\)/);
  assert.match(appJs, /const libPromise = ensureQrLib\(\);[\s\S]{0,300}fetch\('\/v1\/auth\/wechat\/qr\/ticket'/);
  assert.match(appJs, /await libPromise;/, '二维码组件与取票必须并行加载');
});

test('快捷解锁：退出或会话过期后保留账号提示并重新显示指纹/PIN', () => {
  // USER_KEY 只是账号提示，不是凭证；clearToken 不能再把它一起删掉。
  assert.match(appJs, /function clearToken\(\)\s*{\s*localStorage\.removeItem\(TOKEN_KEY\);\s*}/);
  assert.match(appJs, /async function initQuickUnlock\(\)\s*{[\s\S]{0,600}?initPinUnlock\(who\)[\s\S]{0,160}?initBioUnlock\(who\)/);
  assert.match(appJs, /function doLogout\(\)[\s\S]{0,220}?initQuickUnlock\(\)/);
  assert.match(appJs, /showView\('view-login'\);\s*initQuickUnlock\(\)/);
  // 账号提示被清掉时，允许手动输入用户名，继续走本机指纹 / PIN。
  assert.match(indexHtml, /id="quickSwitch"/);
  assert.match(indexHtml, /id="quickAccountInput"/);
  assert.match(appJs, /async function unlockWithOtherAccount\(\)/);
  assert.match(appCss, /\.quick-account/);
});

test('个人资料：设置页保存后主站与论坛顶栏同步昵称和头像', () => {
  const forumHtml = read(join(frontend, 'campus-forum', 'index.html'));
  // 主站：进入应用后拉取资料，昵称优先、头像图替换首字母占位。
  assert.match(appJs, /async function refreshUserIdentity\(\)/);
  assert.match(appJs, /fetch\('\/v1\/auth\/me'/);
  assert.match(appJs, /profile\.display_name \|\| profile\.nickname \|\| profile\.username/);
  assert.match(appJs, /img\.src = profile\.avatar_url/);
  assert.match(appJs, /event\.key === 'nexus\.profile\.rev'/);
  assert.match(appCss, /\.avatar img \{/);
  // 设置页：保存昵称/头像后广播一次资料版本，同源页面即时刷新。
  assert.match(settingsJs, /function broadcastProfileUpdate\(\)/);
  assert.match(settingsJs, /localStorage\.setItem\('nexus\.profile\.rev'/);
  assert.match(settingsJs, /body\.profile \|\| body/);
  assert.match(settingsJs, /broadcastProfileUpdate\(\)/);
  // 论坛：顶栏使用 display_name/nickname 与 avatar_url，而不是 username 首字母。
  assert.match(forumHtml, /payload\.display_name \|\| payload\.nickname \|\| payload\.username/);
  assert.match(forumHtml, /payload\.avatar_url/);
  assert.match(forumHtml, /new BroadcastChannel\('nexus-profile'\)/);
});

test('生物识别：显示按钮前必须注册 onclick，不能提前 return', () => {
  // 曾经在 panel.hidden=false 后误加 return true，导致按钮显示但 handler 为空。
  assert.match(appJs, /if \(getToken\(\) \|\| !info \|\| !info\.enabled \|\| !info\.options\) return false;\s*panel\.hidden = false;[\s\S]{0,300}?button\.onclick = async/);
  assert.match(appJs, /button\.onclick = async[\s\S]{0,3200}?return true;\s*}\s*\n\s*\/\/ 登录页的快捷解锁入口/);
});

test('协议体系：五个协议页互相可达，主站登录页也有入口', () => {
  const hrefs = ['/terms.html', '/privacy-policy.html', '/children-policy.html', '/community-guidelines.html', '/account-security.html'];
  for (const [name, text] of [
    ['用户协议', termsHtml],
    ['隐私政策', privacyHtml],
    ['儿童隐私政策', childrenHtml],
    ['社区公约', communityHtml],
    ['账号安全说明', securityHtml],
  ]) {
    for (const href of hrefs) assert.ok(text.includes(`href="${href}"`), `${name} 缺少 ${href}`);
  }
  assert.match(indexHtml, /href="\/community-guidelines\.html"/);
  assert.match(indexHtml, /href="\/account-security\.html"/);
  assert.match(communityHtml, /id="tree"/);
  assert.match(securityHtml, /WebAuthn/);
});

test('静态页面没有重复 HTML id', () => {
  const pages = [
    join(frontend, 'index.html'),
    join(frontend, 'campus-forum', 'index.html'),
    join(frontend, 'settings.html'),
    join(frontend, 'support.html'),
    join(frontend, 'privacy-policy.html'),
    join(frontend, 'children-policy.html'),
    join(frontend, 'terms.html'),
    join(frontend, 'community-guidelines.html'),
    join(frontend, 'account-security.html'),
    join(frontend, 'landing', 'index.html'),
    join(gateway, 'index.html'),
  ];
  for (const page of pages) {
    const text = read(page);
    const ids = [...text.matchAll(/\bid="([^"]+)"/g)].map((m) => m[1]);
    const duplicates = [...new Set(ids.filter((id, index) => ids.indexOf(id) !== index))];
    assert.deepEqual(duplicates, [], `${page} 存在重复 id：${duplicates.join(', ')}`);
  }
});

test('同频论坛：登录/注册切换按钮不再使用重复 id', () => {
  const forumHtml = read(join(frontend, 'campus-forum', 'index.html'));
  assert.doesNotMatch(forumHtml, /id="gateSwitchButton"/);
  assert.match(forumHtml, /data-gate-switch/);
  assert.match(forumHtml, /closest\('\[data-gate-switch\]'\)/);
});

test('同频论坛：热门排序使用服务端计数字段，筛选只刷新帖子', () => {
  const forumHtml = read(join(frontend, 'campus-forum', 'index.html'));
  assert.match(forumHtml, /hotScore = post => Number\(post\.like_count \|\| 0\) \+ Number\(post\.comment_count \|\| 0\) \* 2/);
  assert.doesNotMatch(forumHtml, /post\.likes/, '帖子对象没有 likes 字段，热门排序应使用 like_count');
  assert.match(forumHtml, /async function loadPosts\(\)/);
  assert.match(forumHtml, /async function loadTreeholes\(\)/);
  assert.match(forumHtml, /Promise\.all\(\[loadPosts\(\), loadTreeholes\(\)\]\)/);
});

test('同频论坛：写操作不再逐次人机验证，树洞保留分层星野', () => {
  const forumHtml = read(join(frontend, 'campus-forum', 'index.html'));
  assert.doesNotMatch(forumHtml, /slideFields|modalSlideWidget|treeSlideWidget|data-slide-widget/);
  assert.doesNotMatch(forumHtml, /slide_token: (?:captcha|treeSlideWidget)/);
  assert.match(forumHtml, /注册需要一次安全验证/);
  assert.match(forumHtml, /function formFeedback\(\)/);
  assert.match(forumHtml, /class="tree-sky"/);
  assert.match(forumHtml, /sky-aurora-a/);
  assert.match(forumHtml, /@keyframes auroraA/);
  assert.match(forumHtml, /@keyframes meteorB/);
});

test('同频论坛页脚：标注由「智枢」提供技术与服务支持', () => {
  const forumHtml = read(join(frontend, 'campus-forum', 'index.html'));
  assert.match(
    forumHtml,
    /<footer class="site-support">由<a href="\/"[^>]*>「智枢」网站<\/a>提供技术与服务支持<\/footer>/
  );
  assert.match(forumHtml, /\.site-support \{/);
  assert.match(forumHtml, /\.site-support a \{/);
});

test('登录网关：管理员验证码只在管理控制台显示', () => {
  assert.match(gwJs, /clientId === 'admin-console' && !registering && !useSession/);
  assert.match(gwJs, /!needsAdminCode/);
  assert.match(gwJs, /管理员账号请从管理控制台登录/);
});

test('网关页：账密表单保留，微信按钮改为 JS 跳转且不再内联样式', () => {
  assert.match(gwHtml, /<form id="auth-form">/);
  assert.match(gwHtml, /id="username"/);
  assert.match(gwHtml, /id="password"/);
  assert.match(gwHtml, /id="wechat-login" class="wechat-login" hidden/);
  assert.match(gwHtml, /id="wechat-login-btn"/);
  assert.match(gwHtml, /window\.location\.href = '\/v1\/auth\/wechat\/authorize'/);
  assert.doesNotMatch(gwHtml, /<a class="wechat-button"/);
  assert.doesNotMatch(gwHtml, /<style>/);
  assert.match(gwHtml, /\/MicroMessenger\/i\.test/);
});

test('网关页：加载共享 ux-guard.js，非微信弱化展示，不再按 client_id 一刀切隐藏', () => {
  assert.match(gwHtml, /<script src="\/ux-guard\.js\?v=\d+"><\/script>/);
  assert.match(gwHtml, /guard\.wechatLoginMode\(ua, params, STRICT_UA_ONLY, navigator\.maxTouchPoints \|\| 0\)/);
  assert.match(gwHtml, /var STRICT_UA_ONLY = false/);
  assert.match(gwHtml, /id="wechat-hint" class="wechat-hint" hidden/);
  assert.match(gwHtml, /window\.location\.href = '\/v1\/auth\/wechat\/authorize'/);
  assert.doesNotMatch(gwHtml, /params\.get\('client_id'\)\)/);
});

test('两处 CSS 都有绿色按钮 / 弱化态 / hidden 兜底 / 浅色降级提示框', () => {
  [appCss, gwCss].forEach((css) => {
    assert.match(css, /\.wechat-login\[hidden\] \{ display: none; \}/);
    assert.match(css, /\.wechat-login\.is-outside-wechat \.wechat-button/);
    assert.match(css, /\.wechat-hint/);
    assert.match(css, /\.wechat-button/);
    assert.match(css, /#07c160/);
  });
  assert.match(appCss, /\.system-notice/);
  assert.match(appCss, /system-notice-in/);
});

// ---------- 合规页面与登录同意门槛 ----------
test('两份协议页面存在，且覆盖必需条款', () => {
  assert.match(privacyHtml, /<h1>智枢用户隐私协议<\/h1>/);
  assert.match(privacyHtml, /OpenID/);
  assert.match(privacyHtml, /对话记录/);
  assert.match(privacyHtml, /DeepSeek/);
  assert.match(privacyHtml, /SQLite/);
  assert.match(privacyHtml, /不会出售你的个人信息/);
  assert.match(privacyHtml, /未成年人保护/);
  assert.match(privacyHtml, /免责声明/);

  assert.match(childrenHtml, /<h1>智枢儿童个人信息保护规则<\/h1>/);
  assert.match(childrenHtml, /若用户为儿童，必须在监护人的同意下使用/);
  assert.match(childrenHtml, /不会收集与服务无关的儿童个人信息/);
  assert.match(childrenHtml, /绝不会使用儿童数据做算法训练/);
  assert.match(childrenHtml, /未满 14 周岁/);
  assert.match(childrenHtml, /监护人/);
});

test('协议页有共享样式与互相跳转链接', () => {
  [privacyHtml, childrenHtml, termsHtml, communityHtml, securityHtml].forEach((html) => {
    assert.match(html, /\/policy\.css\?v=2/);
    assert.match(html, /href="\/terms\.html"/);
    assert.match(html, /href="\/privacy-policy\.html"/);
    assert.match(html, /href="\/children-policy\.html"/);
  });
  assert.match(policyCss, /--brand: #3b6df5/);
});

test('主站登录/注册：未勾选时按钮禁用，勾选后由 JS 放行', () => {
  assert.match(indexHtml, /id="loginPrivacyConsent" type="checkbox"/);
  assert.match(indexHtml, /id="regPrivacyConsent" type="checkbox"/);
  assert.match(indexHtml, /id="loginBtn" type="button" disabled/);
  assert.match(indexHtml, /id="regBtn" type="button" disabled/);
  assert.match(indexHtml, /我已阅读并同意/);
  assert.match(indexHtml, /《用户隐私协议》/);
  assert.match(indexHtml, /《儿童个人信息保护规则》/);
  assert.match(appJs, /function privacyAccepted\(/);
  assert.match(appJs, /syncPrivacyGate\('loginPrivacyConsent', 'loginBtn'\)/);
  assert.match(appJs, /syncPrivacyGate\('regPrivacyConsent', 'regBtn'\)/);
  assert.match(appJs, /busy \|\| !privacyAccepted\('loginPrivacyConsent'\)/);
  assert.match(appJs, /busy \|\| !privacyAccepted\('regPrivacyConsent'\)/);
  assert.match(appJs, /consent\.addEventListener\('change', syncQr\)/);
  assert.match(appJs, /if \(!allowed\(\)\) return;/, '微信扫码入口也必须受同意门槛控制');
});

test('统一登录网关：未勾选时提交和微信按钮禁用', () => {
  assert.match(gwHtml, /id="privacy-consent" type="checkbox"/);
  assert.match(gwHtml, /id="submit" class="primary" type="submit" disabled/);
  assert.match(gwHtml, /id="wechat-login-btn" class="wechat-button" type="button" disabled/);
  assert.match(gwHtml, /var allowed = function \(\) \{ return !consent \|\| consent\.checked; \}/);
  assert.match(gwJs, /function consentAccepted\(/);
  assert.match(gwJs, /function syncSubmitState\(/);
  assert.match(gwJs, /submit\.disabled = submitBusy \|\| !consentAccepted\(\)/);
  assert.match(gwJs, /if \(!consentAccepted\(\)\)/);
  assert.match(gwJs, /consent\.addEventListener\('change', syncSubmitState\)/);
});

test('页脚统一出现备案与协议链接行', () => {
  const line = /© 2026 宸华科技（个人工作室） \| <a href="\/terms\.html">用户协议<\/a> \| <a href="\/privacy-policy\.html">隐私政策<\/a> \| <a href="\/children-policy\.html">儿童隐私政策<\/a>/;
  [privacyHtml, childrenHtml, termsHtml, indexHtml, gwHtml].forEach((html) => {
    assert.match(html, line);
  });
  const landingHtml = read(join(frontend, 'landing', 'index.html'));
  const supportHtml = read(join(frontend, 'support.html'));
  assert.match(landingHtml, line);
  assert.match(supportHtml, line);
});

// ---------- 任务二 ----------
test('设置中心：服务器数据导出按钮接线完整', () => {
  assert.match(settingsHtml, /id="exportData"/);
  assert.match(settingsJs, /\$\('exportData'\)\.addEventListener\('click'/);
  assert.match(settingsJs, /\/v1\/data\/export/);
  assert.match(settingsJs, /Content-Disposition/);
  assert.match(settingsJs, /link\.download = filename/);
});

test('设置中心脚本语法合法', () => {
  assert.doesNotThrow(() => new Script(settingsJs));
});

test('api() 全局封装接入 429/400 Toast，且用 clone 不消费原 body', () => {
  assert.match(appJs, /await notifyApiStatus\(resp\)/);
  assert.match(appJs, /UxGuard\.classifyApiError\(resp\.status, payload, resp\.headers\)/);
  assert.match(appJs, /resp\.clone\(\)\.text\(\)/);
  assert.match(appJs, /new Set\(\[400, 413, 429, 502, 503, 504\]\)/);
  assert.match(appJs, /showToast\(verdict\.message, verdict\.type, 4200\)/);
});

test('聊天入口对已 Toast 的错误撤掉占位气泡并还原输入', () => {
  assert.match(appJs, /if \(wasApiToastHandled\(resp\)\)/);
  assert.match(appJs, /aiMsg\.remove\(\)/);
  assert.match(appJs, /input\.value = text/);
});

// ---------- 任务三 ----------
test('sendMessage 的 SSE 解析改走 UxGuard，且流结束会 flush 尾帧', () => {
  // 只检查聊天发送函数：广播订阅流另有独立解析器，不在本次改动范围
  const body = appJs.slice(
    appJs.indexOf('async function runChatStream'),
    appJs.indexOf('function collectMessages()')
  );
  assert.ok(body.length > 100, '未能定位聊天流式函数体');
  assert.match(body, /ux\.createSseState\(\)/);
  assert.match(body, /ux\.parseSseChunk\(decoder\.decode/);
  assert.match(body, /ux\.finalizeSse\(sseState\)/);
  assert.doesNotMatch(body, /line\.startsWith\('data: '\)/);
});

test('system_notice 在气泡上方渲染、用 Lucide 闪电图标、可访问且去重', () => {
  assert.match(appJs, /ux\.systemNoticeText\(evt\.content \|\| evt\.message\)/);
  assert.match(appJs, /bubbleWrap\.insertBefore\(note, bubble\)/);
  assert.match(appJs, /shownNotices\.has\(label\)/);
  assert.match(appJs, /note\.setAttribute\('role', 'status'\)/);
  assert.match(appJs, /NexusIcon\('zap'/);
});

// ---------- 语法门禁（静态前端没有打包，编译期检查必须自己做） ----------
test('app.js / ux-guard.js / 两个页面的内联脚本语法全部合法', () => {
  [appJs, read(join(frontend, 'ux-guard.js'))].forEach((code) => new Script(code));
  [indexHtml, gwHtml].forEach((html) => {
    const inline = [...html.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/g)];
    inline.forEach((m) => new Script(m[1]));
  });
});

// ---------- 真实执行网关页内联脚本（复现「按钮看不见」的报障场景） ----------
const require = createRequire(import.meta.url);
const UxGuard = require('../ux-guard.js');

function runGatewayScript(ua, search, withGuard = true, consentChecked = true) {
  const inline = [...gwHtml.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/g)]
    .map((m) => m[1]).join('\n');
  const makeEl = () => ({
    hidden: true,
    title: '',
    checked: false,
    disabled: false,
    classes: new Set(),
    handlers: {},
    classList: { add(c) { this.owner.classes.add(c); } },
    addEventListener(type, fn) { this.handlers[type] = fn; }
  });
  const els = {};
  ['wechat-login', 'wechat-login-btn', 'wechat-hint'].forEach((id) => {
    els[id] = makeEl();
    els[id].classList.owner = els[id];
  });
  els['privacy-consent'] = makeEl();
  els['privacy-consent'].checked = consentChecked;
  const ctx = {
    window: {
      UxGuard: withGuard ? UxGuard : undefined,
      location: { search, href: '' }
    },
    navigator: { userAgent: ua },
    document: { getElementById: (id) => els[id] || null },
    URLSearchParams,
    console
  };
  createContext(ctx);
  new Script(inline).runInContext(ctx);
  return { els, ctx };
}

test('普通浏览器（电脑/非微信手机）现在能看到弱化按钮，点击只提示不跳错误页', () => {
  const { els, ctx } = runGatewayScript('Mozilla/5.0 Chrome/120', '');
  assert.equal(els['wechat-login'].hidden, false, '按钮必须可见');
  assert.ok(els['wechat-login'].classes.has('is-outside-wechat'));
  els['wechat-login-btn'].handlers.click();
  assert.equal(els['wechat-hint'].hidden, false);
  assert.equal(ctx.window.location.href, '', '非微信环境不得跳到授权端点');
});

test('网关：未勾选同意时微信入口隐藏且禁用，勾选后才放行', () => {
  const { els } = runGatewayScript('Mozilla/5.0 Chrome/120', '', true, false);
  assert.equal(els['wechat-login'].hidden, true, '未勾选时微信入口不得展示');
  assert.equal(els['wechat-login-btn'].disabled, true, '未勾选时微信按钮必须禁用');
  els['privacy-consent'].checked = true;
  els['privacy-consent'].handlers.change();
  assert.equal(els['wechat-login'].hidden, false, '勾选后微信入口应恢复');
  assert.equal(els['wechat-login-btn'].disabled, false, '勾选后微信按钮应可点击');
});

test('微信内从主站跳来（client_id=main-web）现在能一键登录', () => {
  const { els, ctx } = runGatewayScript(
    'Mozilla/5.0 MicroMessenger/8.0.5',
    '?client_id=main-web&state=abc&platform=mobile'
  );
  assert.equal(els['wechat-login'].hidden, false, 'client_id=main-web 不能再挡住微信按钮');
  assert.equal(els['wechat-login'].classes.has('is-outside-wechat'), false);
  els['wechat-login-btn'].handlers.click();
  assert.equal(ctx.window.location.href, '/v1/auth/wechat/authorize');
});

test('设备码授权流程依旧隐藏按钮，PKCE 换票不受影响', () => {
  const a = runGatewayScript('Mozilla/5.0 MicroMessenger/8.0.5', '?client_id=electron&user_code=AB12');
  const b = runGatewayScript('Mozilla/5.0 Chrome/120', '?client_id=android&user_code=AB12');
  assert.equal(a.els['wechat-login'].hidden, true);
  assert.equal(b.els['wechat-login'].hidden, true);
});

// ---------- 对话分享链接 / 历史文件导入 ----------
test('对话导入弹窗：聊天侧边栏入口、双 Tab、链接提示与安全端点接线完整', () => {
  assert.match(indexHtml, /id="importContextBtn"/);
  assert.match(indexHtml, /id="chatSidebar"[\s\S]*?id="importHistoryBtn"[\s\S]*?导入对话/);
  assert.match(indexHtml, /id="importModalBackdrop"[\s\S]*?id="importTabFile"[\s\S]*?上传文件/);
  assert.match(indexHtml, /id="importTabLink"[\s\S]*?粘贴分享链接/);
  assert.match(indexHtml, /id="importLinkInput"[^>]*placeholder="支持 Kimi、DeepSeek、智谱等分享链接"/);
  assert.match(indexHtml, /id="importFileInput"[^>]*type="file"[^>]*accept="[^"]*\.zip/);
  assert.match(indexHtml, /支持 \.zip \/ \.json \/ \.txt \/ \.md，最大 5 MB/);
  assert.match(appJs, /\/v1\/context\/import\/link/);
  assert.match(appJs, /\/v1\/context\/import\/history/);
  assert.match(appCss, /\.import-modal-backdrop/);
  assert.match(appCss, /\.import-tabs/);
  assert.match(appCss, /\.chat-sidebar/);
});

test('对话导入弹窗：导出教程按钮 + 暗黑说明页接线完整', () => {
  assert.match(indexHtml, /id="importGuideBtn"/);
  assert.match(indexHtml, /查看导出教程/);
  assert.match(indexHtml, /id="importGuideBackdrop"[\s\S]*?class="guide-modal"[\s\S]*?id="importGuideClose"/);
  assert.match(indexHtml, /打开 DeepSeek \/ Kimi 网页版/);
  assert.match(indexHtml, /下载 JSON 或 Markdown/);
  assert.match(indexHtml, /回到智枢上传/);
  assert.match(appJs, /function openImportGuide\(/);
  assert.match(appJs, /function closeImportGuide\(/);
  assert.match(appJs, /guideBackdrop\.hidden = false/);
  assert.match(appCss, /\.guide-backdrop/);
  assert.match(appCss, /\.guide-modal/);
  assert.match(appCss, /\.guide-steps/);
  assert.match(appCss, /#0b1120/);
});

test('历史导入消息：气泡带“历史导入”微标签与 2% 微色阶', () => {
  assert.match(appJs, /const isImported = Boolean\(opts\.imported\)/);
  assert.match(appJs, /msg\.classList\.add\('is-imported'\)/);
  assert.match(appJs, /<span class="imported-tag"[^>]*>历史导入<\/span>/);
  assert.match(appJs, /\{ imported: Boolean\(msg\.imported\) \}/);
  assert.match(appCss, /\.imported-tag/);
  assert.match(appCss, /\.msg\.is-imported \.bubble/);
  assert.match(appCss, /color-mix\(in srgb, var\(--brand, #4d6bfe\) 2%, var\(--surface\)\)/);
});

test('ux-guard.js 加载失败时退回纯 UA 判定，不会整页报错', () => {
  const chrome = runGatewayScript('Mozilla/5.0 Chrome/120', '', false);
  const wechat = runGatewayScript('MicroMessenger/8.0', '', false);
  assert.equal(chrome.els['wechat-login'].hidden, true);
  assert.equal(wechat.els['wechat-login'].hidden, false);
  wechat.els['wechat-login-btn'].handlers.click();
  assert.equal(wechat.ctx.window.location.href, '/v1/auth/wechat/authorize');
});

// ---------- 关注 / 蓝V / 官方认证名片 ----------
test('关注系统与官方认证：内联蓝V、关注按钮、官方防伪名片', () => {
  const forum = read(join(frontend, 'campus-forum', 'index.html'));
  const userPage = read(join(frontend, 'campus-forum', 'user.html'));

  // 蓝V 是内联 SVG，带悬浮提示，不引入第三方图标库
  assert.match(forum, /const VERIFIED_SVG = '<svg/);
  assert.match(forum, /title="智枢官方认证"/);
  assert.match(forum, /function verifiedBadge\(entity\)/);
  assert.match(forum, /author_verified \|\| entity\.verified \|\| entity\.role === 'admin'/);

  // 关注按钮：匿名 / 自己 / 无 uid 一律不渲染；接口按状态切换 POST / DELETE
  assert.match(forum, /function followButton\(entity\)/);
  assert.match(forum, /if \(entity\.is_anonymous \|\| entity\.is_mine \|\| !entity\.author_uid\) return '';/);
  assert.match(forum, /data-follow="\$\{esc\(entity\.author_uid\)\}"/);
  assert.match(forum, /wasOn \? 'unfollow' : 'follow'/);
  assert.match(forum, /result\.is_following/);

  // 官方名片：毛玻璃 + 赛博青渐变边框 + 防伪水印 + 认证信息 + 极客彩蛋
  assert.match(userPage, /class="license"/);
  assert.match(userPage, /backdrop-filter: blur\(18px\) saturate\(150%\)/);
  assert.match(userPage, /linear-gradient\(135deg, #22d3ee/);
  assert.match(userPage, /className = 'watermark'|class="watermark"/);
  assert.match(userPage, /智枢 Nexus AI · 官方认证 · 盗用必究/);
  assert.match(userPage, /pointer-events: none/);
  assert.match(userPage, /NX-OFFICIAL-0001/);
  assert.match(userPage, /宸华科技（个人工作室）/);
  assert.match(userPage, /全栈自托管网关 · 数据合规认证/);
  assert.match(userPage, /nt authority/);
  assert.match(userPage, /拥有全站最高权限/);
  assert.match(userPage, /role="img" aria-label="智枢官方认证"/);
  // 官方名片也能关注（本人主页隐藏）
  assert.match(userPage, /class="follow license-follow/);
  assert.match(userPage, /\$\{payload\.is_self \? '' : `<button class="follow license-follow/);
});

// ---------- 学海导航（纯外链聚合） ----------
test('学海导航：三类资源、新标签页外链、免责声明与百宝箱入口', () => {
  const page = read(join(frontend, 'study-nav.html'));
  const index = read(join(frontend, 'index.html'));

  // 三大分类与技术指标
  assert.match(page, /官方教材 \/ 网课/);
  assert.match(page, /题库 \/ 刷题/);
  assert.match(page, /学习工具/);
  assert.match(page, /basic\.smartedu\.cn/);
  assert.match(page, /api\.xinac\.net/);
  assert.match(page, /favicon\.im/);

  // 外链一律新标签页 + noopener noreferrer
  assert.match(page, /target="_blank" rel="noopener noreferrer"/);

  // 随机学习寄语与底部免责声明
  assert.match(page, /var MOTTOS = \[/);
  assert.match(page, /本模块仅提供官方公开资源链接，不存储任何受版权保护的商业教辅资料。/);

  // 百宝箱入口指向新页面
  assert.match(index, /href="study-nav\.html"[^>]*target="_blank"[^>]*rel="noopener noreferrer"/);
  assert.match(index, /data-geek-tool="study-nav"/);
});

// ---------- 双向语音（STT / TTS） ----------
test('双向语音：麦克风入口、朗读按钮、模块顺序与安全防呆', () => {
  const voice = read(join(frontend, 'voice.js'));

  // 入口与 Lucide sprite
  assert.match(indexHtml, /id="micBtn"/);
  assert.match(indexHtml, /<symbol id="i-mic"/);
  assert.match(indexHtml, /<symbol id="i-volume"/);
  assert.match(indexHtml, /<symbol id="i-stop"/);

  // voice.js 必须先于 app.js 执行（app.js 的 speakText 直接委托给它）
  const voiceAt = indexHtml.indexOf('src="voice.js');
  const appAt = indexHtml.indexOf('src="app.js');
  assert.ok(voiceAt > -1 && voiceAt < appAt, 'voice.js 必须在 app.js 之前加载');

  // 接口、兼容性防呆与格式降级
  assert.match(voice, /\/v1\/audio\/stt/);
  assert.match(voice, /\/v1\/audio\/tts\?text=/);
  assert.match(voice, /MicroMessenger/);
  assert.match(voice, /isSecureContext/);
  assert.match(voice, /audio\/webm;codecs=opus/);
  assert.match(voice, /audio\/mp4/);
  assert.match(voice, /getUserMedia/);
  assert.match(voice, /FormData/);

  // 气泡操作栏与全局互斥
  assert.match(appJs, /class="msg-tts"/);
  assert.match(appJs, /data-tts/);
  assert.match(appJs, /NexusVoice/);
  assert.match(appJs, /window\.NexusToast = showToast/);
  assert.match(voice, /function stopPlayback/);
  assert.match(voice, /session \+= 1/);
});

// ---------- 气泡长按 / 右键菜单 ----------
test('气泡菜单：加载顺序、图标、长按与定位契约', () => {
  const menu = read(join(frontend, 'msg-menu.js'));
  const css = read(join(frontend, 'msg-menu.css'));

  assert.match(indexHtml, /href="msg-menu\.css/);
  const menuAt = indexHtml.indexOf('src="msg-menu.js');
  const appAt = indexHtml.indexOf('src="app.js');
  assert.ok(menuAt > appAt, 'msg-menu.js 必须在 app.js 之后加载');

  ['i-text-select', 'i-thumb-up', 'i-thumb-down', 'i-share'].forEach(name => {
    assert.match(indexHtml, new RegExp('<symbol id="' + name + '"'));
  });

  assert.match(menu, /LONG_PRESS = 500/);
  assert.match(menu, /'contextmenu'/);
  assert.match(menu, /'touchstart'/);
  assert.match(menu, /'touchend'/);
  assert.match(menu, /computePlacement/);
  assert.match(menu, /navigator\.clipboard\.writeText/);
  assert.match(menu, /createRange/);
  assert.match(menu, /navigator\.share/);

  assert.match(appJs, /window\.NexusChat = \{/);
  assert.match(appJs, /function regenerateMessage/);
  assert.match(appJs, /\/v1\/user\/feedback/);

  assert.match(css, /background: #333333/);
  assert.match(css, /\.msg-menu-item\.is-playing/);
  assert.match(css, /backdrop-filter/);
});

// ---------- PC 右键菜单全局开关 ----------
test('右键菜单开关：设置中心、localStorage 键与 answer-guard 联动', () => {
  const settingsHtml = read('settings.html');
  const settingsJs = read('settings.js');
  const guard = read('answer-guard.js');
  const menuJs = read('msg-menu.js');

  assert.match(settingsHtml, /id="customContextMenuToggle"/);
  assert.match(settingsHtml, /启用智枢专属右键菜单/);
  assert.match(settingsHtml, /关闭后，右键将恢复为浏览器默认菜单（方便调试或使用翻译）。/);
  assert.match(settingsHtml, /id="customContextMenuToggle"[^>]*aria-label="启用智枢专属右键菜单"[^>]*checked/);

  assert.match(settingsJs, /CUSTOM_MENU_KEY = 'custom_context_menu'/);
  assert.match(settingsJs, /localStorage\.setItem\(CUSTOM_MENU_KEY/);
  assert.match(settingsJs, /localStorage\.getItem\(CUSTOM_MENU_KEY\) !== 'false'/);

  assert.match(guard, /custom_context_menu/);
  assert.match(guard, /=== 'false'/);
  assert.match(menuJs, /custom_context_menu/);
  assert.match(menuJs, /isCustomMenuEnabled/);
  assert.match(menuJs, /var customEnabled = isCustomMenuEnabled\(\)/);
  assert.match(menuJs, /if \(!customEnabled\)/);
  assert.match(menuJs, /if \(touchRecent\) event\.preventDefault\(\)/);
});

// ---------- BYOK 保姆级申请教程 ----------
test('BYOK 教程：入口、置顶警告、官方链接与弹窗交互契约', () => {
  const settingsHtml = read('settings.html');
  const settingsJs = read('settings.js');
  const settingsCss = read('settings.css');

  // API Key 输入框右上角入口
  assert.match(settingsHtml, /id="byokTutorialBtn"[\s\S]*?aria-haspopup="dialog"[\s\S]*?aria-controls="byokTutorial"/);
  assert.match(settingsHtml, /不知道怎么申请？点我看教程/);
  assert.match(settingsHtml, /<label class="byok-label" for="byokKey">API Key<\/label>/);

  // 弹窗语义
  assert.match(settingsHtml, /id="byokTutorial"[\s\S]*?role="dialog"[\s\S]*?aria-modal="true"/);
  assert.match(settingsHtml, /id="byokTutorialTitle"/);
  assert.match(settingsHtml, /id="byokTutorialWarning"/);
  assert.match(settingsHtml, /id="byokTutorialWarningText"/);

  // 警告必须是正文第一块
  const warningAt = settingsHtml.indexOf('class="byok-warning"');
  const step1At = settingsHtml.indexOf('Step 1');
  const step2At = settingsHtml.indexOf('Step 2');
  const step3At = settingsHtml.indexOf('Step 3');
  const step4At = settingsHtml.indexOf('Step 4');
  const securityAt = settingsHtml.indexOf('防骗防盗最后防线');
  assert.ok(warningAt > -1 && warningAt < step1At, '置顶警告必须在 Step 1 之前');
  assert.ok(step1At < step2At && step2At < step3At && step3At < step4At && step4At < securityAt, '内容顺序必须为 Step 1-4 + 防骗提示');
  assert.match(settingsHtml, /智枢网站本身的免费额度永不关停/);
  assert.match(settingsHtml, /这需要你自己的真金白银（通常充值 1 块钱就能聊很久）/);
  assert.match(settingsHtml, /智枢平台不会为你承担这笔费用/);
  assert.match(settingsHtml, /API Key 就像你的银行卡密码/);

  // 真实官网 + 新标签页安全属性
  [
    ['https://open.bigmodel.cn/', '智谱 AI 开放平台'],
    ['https://cloud.siliconflow.cn/', '硅基流动 SiliconFlow'],
    ['https://platform.deepseek.com/', 'DeepSeek 开放平台'],
  ].forEach(([url, name]) => {
    const at = settingsHtml.indexOf('href="' + url + '"');
    assert.ok(at > -1, name + ' 链接必须存在');
    const tag = settingsHtml.slice(at, settingsHtml.indexOf('>', settingsHtml.indexOf('</a>', at)));
    assert.match(tag, /target="_blank"/, name + ' 必须新标签页打开');
    assert.match(tag, /rel="noopener noreferrer"/, name + ' 必须带 noopener noreferrer');
  });

  // JS：开合、锁滚动、Esc、焦点归还与焦点陷阱
  assert.match(settingsJs, /function openByokTutorial\(\)/);
  assert.match(settingsJs, /function closeByokTutorial\(restoreFocus\)/);
  assert.match(settingsJs, /classList\.add\('byok-tutorial-open'\)/);
  assert.match(settingsJs, /event\.key === 'Escape'/);
  assert.match(settingsJs, /tutorial\.querySelector\('\.byok-tutorial__close'\)/);
  assert.match(settingsJs, /close\.focus\(\{ preventScroll: true \}\)/);
  assert.match(settingsJs, /event\.key !== 'Tab'/);
  assert.match(settingsJs, /byokKeyInput\.focus\(\)/);

  // CSS：全屏遮罩、顶部不滚动、中间滚动、醒目警告
  assert.match(settingsCss, /\.byok-tutorial\s*\{[\s\S]*?position: fixed; inset: 0;[\s\S]*?backdrop-filter: blur/);
  assert.match(settingsCss, /\.byok-tutorial__shell\s*\{[\s\S]*?display: flex; flex-direction: column;[\s\S]*?overflow: hidden/);
  assert.match(settingsCss, /\.byok-tutorial__body\s*\{[\s\S]*?overflow-y: auto/);
  assert.match(settingsCss, /\.byok-warning\s*\{[\s\S]*?border-left: 5px solid #ff4d4d/);
  assert.match(settingsCss, /\.byok-warning__tag/);
});
