/* ============================================================
   ux-guard.js — 智枢前端「状态联动」纯函数层（零依赖）
   ------------------------------------------------------------
   * 浏览器：挂 window.UxGuard（同步脚本，须在 app.js 之前加载）
   * Node  ：require('./ux-guard.js') 直接跑 tests/ux-guard.test.mjs
   职责：
     1. isWechatBrowser()      微信内置浏览器 UA 判定
     2. isMobileBrowser()     手机 / 平板浏览器判定（含 iPadOS 桌面 UA）
     3. classifyApiError()     429 / 400 → 优雅 Toast 文案
     4. parseSseChunk()        增量 SSE 解析（兼容 event: 行 / CRLF / 分块 / 坏帧）
     5. systemNoticeText()     线路降级提示文案
   只做纯计算，不碰 DOM、不发请求，便于测试与复用。
   ============================================================ */
(function (root, factory) {
  'use strict';
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.UxGuard = api;
})(typeof window !== 'undefined' ? window : null, function () {
  'use strict';

  var WECHAT_AUTHORIZE_PATH = '/v1/auth/wechat/authorize';
  var DEFAULT_NOTICE = '主线路拥堵，已自动切换备用线路';
  // 后端 Agent G 的 400 形态：error=input_security_violation / X-Input-Guard: blocked
  // 另兼容论坛敏感词、旧版文案与英文标签，避免只靠一种字段判断。
  var SECURITY_DETAIL_RE = /敏感词|违禁词|内容安全|输入安全|命中安全|注入|不合规|恶意|违规|profanity|injection|blocked/i;

  function isWechatBrowser(ua) {
    return /MicroMessenger/i.test(String(ua || ''));
  }

  // 手机 / 平板判定：Android、iPhone/iPad、鸿蒙、Windows Phone 直接命中；
  // iPadOS 13+ 的 Safari 会伪装成 Macintosh，因此用 maxTouchPoints>1 兜底。
  function isMobileBrowser(ua, maxTouchPoints) {
    var src = String(ua || '');
    if (/Android|iPhone|iPad|iPod|Mobile|HarmonyOS|Windows Phone/i.test(src)) return true;
    return /Macintosh/i.test(src) && Number(maxTouchPoints || 0) > 1;
  }

  function shortText(value, max) {
    var text = String(value == null ? '' : value).trim();
    return text.length > max ? text.slice(0, max) + '…' : text;
  }

  function headerValue(headers, name) {
    if (!headers) return '';
    if (typeof headers.get === 'function') {
      try { return String(headers.get(name) || ''); } catch (e) { return ''; }
    }
    var found = Object.keys(headers).filter(function (k) {
      return k.toLowerCase() === name.toLowerCase();
    })[0];
    return found ? String(headers[found] || '') : '';
  }

  /**
   * 把后端错误翻译成用户能看懂的 Toast。
   * @returns {{handled:boolean, type:string, message:string}}
   */
  function classifyApiError(status, payload, headers) {
    var body = payload && typeof payload === 'object' ? payload : {};
    var detail = shortText(body.detail || body.message || '', 90);

    if (status === 429) {
      if (body.error === 'token_quota_exceeded') {
        return { handled: true, type: 'warning', message: '今日使用额度已用尽，请明日再试' };
      }
      var retry = Number(body.retry_after || headerValue(headers, 'Retry-After') || 0);
      return {
        handled: true,
        type: 'warning',
        message: retry > 0 ? '请求太频繁，请 ' + retry + ' 秒后再试' : '请求太频繁，请稍后再试'
      };
    }

    if (status === 400) {
      var isSecurity = body.error === 'input_security_violation'
        || headerValue(headers, 'X-Input-Guard') === 'blocked'
        || SECURITY_DETAIL_RE.test(detail);
      return {
        handled: true,
        type: 'warning',
        message: isSecurity ? '输入内容包含违禁词，请修改后重试' : (detail || '请求参数有误，请检查后重试')
      };
    }

    // 413：请求体过大（后端会先排空再回，detail 是「请求体过大」）
    if (status === 413) {
      return { handled: true, type: 'warning', message: detail || '内容太长，请缩短后再试' };
    }

    // 502/503/504：上游异常、服务繁忙、超时。后端给的中文 detail 都可直接展示，
    // 没有 detail 时退回到按状态码的兜底文案（不暴露任何内部信息）。
    if (status === 502 || status === 503 || status === 504) {
      var fallback = status === 504
        ? '请求超时，请稍后重试'
        : (status === 503 ? '服务暂时繁忙，请稍后重试' : '上游服务异常，请稍后重试');
      return { handled: true, type: 'warning', message: detail || fallback };
    }

    return { handled: false, type: 'info', message: '' };
  }

  // ---------------- SSE ----------------
  // 后端 routers/chat.py::_sse 输出 `data: {json}\n\n`；
  // 但 nginx / 代理 / 未来新链路可能发 `event: system_notice` 行、CRLF、
  // 省略空行或把一帧拆成多个 TCP 包。这里统一兜住。
  function createSseState() {
    return { buffer: '', eventName: '', dataLines: [] };
  }

  function isCompleteJson(text) {
    try { JSON.parse(text); return true; } catch (e) { return false; }
  }

  function flushEvent(state, events) {
    if (!state.dataLines.length) { state.eventName = ''; return; }
    var raw = state.dataLines.join('\n');
    var name = state.eventName;
    state.dataLines = [];
    state.eventName = '';

    if (raw === '[DONE]') { events.push({ type: 'done' }); return; }
    var evt;
    try { evt = JSON.parse(raw); } catch (e) { return; } // 坏帧只丢弃自己
    if (!evt || typeof evt !== 'object' || Array.isArray(evt)) return;
    // 优先 JSON 内的 type，其次 event: 行 —— 两种协议都能落到 system_notice
    events.push(Object.assign({}, evt, { type: evt.type || evt.event || name || '' }));
  }

  /** 喂入一段 decoded 文本，返回本次能解析出的完整事件数组（可为空）。 */
  function parseSseChunk(chunk, state) {
    var st = state || createSseState();
    st.buffer += String(chunk == null ? '' : chunk);
    var events = [];
    var nl;

    while ((nl = st.buffer.indexOf('\n')) >= 0) {
      var line = st.buffer.slice(0, nl).replace(/\r$/, '');
      st.buffer = st.buffer.slice(nl + 1);

      if (line === '') { flushEvent(st, events); continue; }   // 空行 = 事件结束
      if (line.charAt(0) === ':') continue;                    // 注释 / 心跳

      var colon = line.indexOf(':');
      var field = colon < 0 ? line : line.slice(0, colon);
      var value = colon < 0 ? '' : line.slice(colon + 1);
      if (value.charAt(0) === ' ') value = value.slice(1);    // 可选空格

      if (field === 'event') {
        st.eventName = value;
      } else if (field === 'data') {
        // 代理若丢掉空行：上一帧已是完整 JSON，先落地再收新帧，避免粘连
        if (st.dataLines.length && isCompleteJson(st.dataLines.join('\n'))) {
          flushEvent(st, events);
        }
        st.dataLines.push(value);
      }
      // id / retry / 其它字段忽略
    }
    return events;
  }

  /** 流结束：把缓冲区里最后一帧（无换行 / 无空行）落地。 */
  function finalizeSse(state) {
    if (!state) return [];
    var events = [];
    var tail = state.buffer.replace(/\r$/, '').trim();
    state.buffer = '';
    if (tail.indexOf('data:') === 0) {
      var value = tail.slice(5);
      if (value.charAt(0) === ' ') value = value.slice(1);
      if (state.dataLines.length && isCompleteJson(state.dataLines.join('\n'))) {
        flushEvent(state, events);
      }
      state.dataLines.push(value);
    }
    flushEvent(state, events);
    return events;
  }

  function systemNoticeText(content, fallback) {
    return shortText(content, 120) || fallback || DEFAULT_NOTICE;
  }

  // ---------------- 微信登录可见性 ----------------
  // 历史坑：曾经「只要 URL 带 client_id 就隐藏」，而主站 PKCE 降级跳转
  // 必然带 client_id=main-web → 微信里点主站登录后按钮消失，核心路径被自己堵死。
  // 真正需要避开微信直登的只有设备码授权（electron / android / ios / user_code），
  // 那条链路要靠账密 + PKCE 换票，微信 OAuth 回调会截断它。
  var DEVICE_CLIENT_IDS = ['electron', 'android', 'ios'];

  /**
   * @param {string} ua navigator.userAgent
   * @param {URLSearchParams|object} params location.search 解析结果
   * @param {boolean} strictUaOnly true = 恢复「非微信一律隐藏」的旧规则
   * @param {number} maxTouchPoints navigator.maxTouchPoints（iPadOS 桌面 UA 兜底）
   * @returns {{visible:boolean, primary:boolean, mobile:boolean, reason:string}}
   *   primary=true 绿色按钮 + 跳授权端点；false 弱化预览 + 点击提示「请在微信内打开」
   *   mobile=true 表示手机/平板浏览器；主站据此把扫码改为「跳转到微信登录」
   */
  function wechatLoginMode(ua, params, strictUaOnly, maxTouchPoints) {
    var src = params || {};
    var get = function (key) {
      if (typeof src.get === 'function') {
        try { return String(src.get(key) || ''); } catch (e) { return ''; }
      }
      return String(src[key] || '');
    };
    var inWeChat = isWechatBrowser(ua);
    var mobile = isMobileBrowser(ua, maxTouchPoints);
    if (DEVICE_CLIENT_IDS.indexOf(get('client_id')) >= 0 || get('user_code')) {
      return { visible: false, primary: false, mobile: mobile, reason: 'device_flow' };
    }
    if (!inWeChat && strictUaOnly) {
      return { visible: false, primary: false, mobile: mobile, reason: 'strict_ua' };
    }
    if (!inWeChat && mobile) {
      return { visible: true, primary: true, mobile: true, reason: 'mobile' };
    }
    return {
      visible: true,
      primary: inWeChat,
      mobile: mobile,
      reason: inWeChat ? 'wechat' : 'preview'
    };
  }

  return {
    WECHAT_AUTHORIZE_PATH: WECHAT_AUTHORIZE_PATH,
    DEFAULT_NOTICE: DEFAULT_NOTICE,
    isWechatBrowser: isWechatBrowser,
    isMobileBrowser: isMobileBrowser,
    wechatLoginMode: wechatLoginMode,
    classifyApiError: classifyApiError,
    createSseState: createSseState,
    parseSseChunk: parseSseChunk,
    finalizeSse: finalizeSse,
    systemNoticeText: systemNoticeText
  };
});
