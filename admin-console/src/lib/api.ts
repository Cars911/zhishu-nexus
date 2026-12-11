// 使用同源代理，走 vite.config.ts 的 /v1 转发到 8000
// 这样 5174 页面请求 /v1/* 时浏览器认为是同源，绕过 CORS
export const API_BASE = '';
export const PROJECT_ERROR_MESSAGE = '项目有错误，请联系管理员';

// ================== Token ==================
const TOKEN_KEY = 'ai_gateway_token';
const USERNAME_KEY = 'ai_gateway_username';

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}
export function setToken(token: string) {
  localStorage.setItem(TOKEN_KEY, token);
}
export function clearToken() {
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(USERNAME_KEY);
}
export function isLoggedIn(): boolean {
  return !!getToken();
}

const recentErrorReports = new Map<string, number>();

export function reportClientError(error: unknown, source = 'admin-console') {
  const message = error instanceof Error ? error.message : String(error);
  const signature = `${source}:${message}`;
  const now = Date.now();
  if (now - (recentErrorReports.get(signature) || 0) < 5000) return;
  recentErrorReports.set(signature, now);
  window.dispatchEvent(new CustomEvent('ai-project-error'));

  let token: string | null = null;
  try { token = getToken(); } catch { /* Browser storage may be unavailable. */ }
  void fetch(`${API_BASE}/v1/client/error`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify({ message, stack: error instanceof Error ? error.stack || '' : '', source }),
    keepalive: true,
  }).catch(() => undefined);
}

// Session 失效时通知 AuthContext 清除登录态
function notifyAuthExpired() {
  clearToken();
  window.dispatchEvent(new CustomEvent('ai-auth-expired'));
}

// ================== 工具 ==================
async function monitoredFetch(url: string, options: RequestInit, source: string): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(url, options);
  } catch (error) {
    reportClientError(error, source);
    throw new Error(PROJECT_ERROR_MESSAGE);
  }
  if (response.status === 401) {
    notifyAuthExpired();
  }
  if (response.status >= 500) {
    const payload = await response.clone().json().catch(() => ({}));
    reportClientError(new Error(payload.detail || `HTTP ${response.status}`), source);
    throw new Error(PROJECT_ERROR_MESSAGE);
  }
  return response;
}

async function authFetch(url: string, options: RequestInit = {}): Promise<Response> {
  const token = getToken();
  const headers = {
    ...((options.headers as Record<string, string>) || {}),
    'Content-Type': 'application/json',
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  };
  return monitoredFetch(`${API_BASE}${url}`, { ...options, headers }, `request:${url}`);
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
async function readJson(response: Response): Promise<any> {
  try {
    return await response.json();
  } catch {
    return {};
  }
}

// ================== 认证 ==================
export interface LoginResult {
  ok?: boolean;
  message?: string;
  token?: string;
  username?: string;
  retry_after?: number | string | null;
}

interface LoginGatewayClient {
  loginWithGateway(
    clientId: string,
    gatewayBaseUrl: string,
  ): Promise<LoginResult>;
}

declare global {
  interface Window {
    LoginGateway?: LoginGatewayClient;
  }
}

// 默认同源：client.js 与登录弹窗都走 Vite 的 /login-gateway 代理，
// 避免本地 5174 直接请求 TLS 8000 时证书不受信、Secure Cookie 不落地。
const LOGIN_GATEWAY_URL = import.meta.env.VITE_LOGIN_GATEWAY_URL || window.location.origin;

let loginGatewayPromise: Promise<LoginGatewayClient> | null = null;

async function loadLoginGatewayClient(): Promise<LoginGatewayClient> {
  if (window.LoginGateway) return window.LoginGateway;
  const scriptUrl = `${LOGIN_GATEWAY_URL.replace(/\/+$/, '')}/login-gateway/client.js`;
  await new Promise<void>((resolve, reject) => {
    const script = document.createElement('script');
    script.src = scriptUrl;
    script.onload = () => resolve();
    script.onerror = () => reject(new Error('无法加载统一登录网关客户端'));
    document.head.appendChild(script);
  });
  if (!window.LoginGateway) throw new Error('统一登录网关客户端未正确初始化');
  return window.LoginGateway;
}

export function preloadLoginGateway(): Promise<LoginGatewayClient> {
  if (window.LoginGateway) return Promise.resolve(window.LoginGateway);
  if (!loginGatewayPromise) {
    loginGatewayPromise = loadLoginGatewayClient().catch((error) => {
      loginGatewayPromise = null;
      throw error;
    });
  }
  return loginGatewayPromise;
}

export function loginWithGateway(clientId: string): Promise<LoginResult> {
  // 已预加载时同步进入 client.js 的 window.open，保住点击产生的用户手势；
  // 只有首次未加载时才等待脚本（届时页面会提示允许弹窗）。
  if (window.LoginGateway) {
    return window.LoginGateway.loginWithGateway(clientId, LOGIN_GATEWAY_URL);
  }
  return preloadLoginGateway().then((gateway) =>
    gateway.loginWithGateway(clientId, LOGIN_GATEWAY_URL)
  );
}

/**
 * 登录需要滑动验证 slide_token，管理员额外传 adminCode。
 */
export async function login(
  username: string,
  password: string,
  adminCode = '',
  slideToken = '',
): Promise<LoginResult> {
  const body = {
    username,
    password,
    admin_code: adminCode,
    slide_token: slideToken,
  };

  const res = await monitoredFetch(`${API_BASE}/v1/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }, 'auth:login');

  if (res.status === 429) {
    const payload = await readJson(res);
    const header = res.headers.get('Retry-After');
    return {
      ok: false,
      message: payload.message || '登录尝试过于频繁，请稍后再试',
      retry_after: payload.retry_after ?? header,
    };
  }

  if (!res.ok) {
    return { ok: false, message: `登录请求失败（HTTP ${res.status}）` };
  }

  return readJson(res);
}

export async function adminConsoleLogin(
  username: string,
  password: string,
  adminCode = '',
): Promise<LoginResult> {
  const res = await monitoredFetch(`${API_BASE}/v1/admin/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password, admin_code: adminCode }),
  }, 'auth:admin-console-login');

  if (res.status === 429) {
    const payload = await readJson(res);
    const header = res.headers.get('Retry-After');
    return {
      ok: false,
      message: payload.message || '登录尝试过于频繁，请稍后再试',
      retry_after: payload.retry_after ?? header,
    };
  }
  if (!res.ok) {
    return { ok: false, message: `登录请求失败（HTTP ${res.status}）` };
  }
  return readJson(res);
}

export async function register(
  username: string, password: string, email: string,
  slideToken: string,
) {
  const res = await monitoredFetch(`${API_BASE}/v1/auth/register`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password, email, slide_token: slideToken }),
  }, 'auth:register');
  return readJson(res);
}

export async function getMe() {
  const res = await authFetch('/v1/auth/me');
  if (!res.ok) return null;
  return readJson(res);
}

// ================== 业务 ==================
export async function detectIntent(message: string) {
  const res = await authFetch('/v1/intent', {
    method: 'POST',
    body: JSON.stringify({ message }),
  });
  return readJson(res);
}
export async function searchMap(query: string) {
  const res = await authFetch('/v1/map', {
    method: 'POST',
    body: JSON.stringify({ query }),
  });
  return readJson(res);
}
export async function searchWeb(query: string) {
  const res = await authFetch('/v1/search', {
    method: 'POST',
    body: JSON.stringify({ query, limit: 5 }),
  });
  return readJson(res);
}
export async function fetchHealth() {
  try {
    const res = await fetch(`${API_BASE}/health`);
    if (!res.ok) return null;
    return await res.json();
  } catch { return null; }
}

export async function sendChat(message: string, mode: string = 'role') {
  const res = await authFetch('/v1/chat', {
    method: 'POST',
    body: JSON.stringify({ message, mode, user_id: 'admin' }),
  });
  return readJson(res);
}

export async function generateImage(prompt: string) {
  const res = await authFetch('/v1/draw', {
    method: 'POST',
    body: JSON.stringify({ prompt, width: 1024, height: 1024, provider: 'agnes' }),
  });
  if (!res.ok) {
    const payload = await readJson(res);
    throw new Error(payload.detail || payload.message || `图片生成失败（HTTP ${res.status}）`);
  }
  return res.blob();
}

export async function generateEssay(topic: string, style: string = '议论文', length: number = 600) {
  const res = await authFetch('/v1/essay/generate', {
    method: 'POST',
    body: JSON.stringify({ topic, style, length }),
  });
  return readJson(res);
}

// ================== 管理后台 ==================
export async function adminUsers() {
  const res = await authFetch('/v1/admin/users');
  return readJson(res);
}

export interface RecruitmentApplication {
  id: number;
  name: string;
  department: string;
  status: 'new' | 'reviewed';
  created_at: number;
}

export async function adminRecruitmentApplications(limit = 200, offset = 0) {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  const res = await authFetch(`/v1/admin/recruitment/applications?${params}`);
  if (!res.ok) throw new Error(`招聘报名加载失败（HTTP ${res.status}）`);
  return readJson(res) as Promise<{
    ok: boolean;
    applications: RecruitmentApplication[];
    total: number;
    new_count: number;
  }>;
}

export async function updateRecruitmentApplicationStatus(id: number, status: 'new' | 'reviewed') {
  const res = await authFetch(`/v1/admin/recruitment/applications/${id}`, {
    method: 'PATCH',
    body: JSON.stringify({ status }),
  });
  if (!res.ok) throw new Error(`更新报名状态失败（HTTP ${res.status}）`);
  return readJson(res);
}

export async function adminChatStats() {
  const res = await authFetch('/v1/admin/chat-stats');
  return readJson(res);
}

export async function adminChatHistory(user_id: string, limit = 50, offset = 0, keyword = '') {
  const params = new URLSearchParams({ user_id, limit: String(limit), offset: String(offset) });
  if (keyword) params.set('keyword', keyword);
  const res = await authFetch(`/v1/admin/chat-history?${params}`);
  return readJson(res);
}

export async function adminDeleteChatHistory(user_id: string) {
  const res = await authFetch(`/v1/admin/chat-history?user_id=${encodeURIComponent(user_id)}`, { method: 'DELETE' });
  return readJson(res);
}

export async function adminLogs(user_id = '', action = '', level = '', limit = 100) {
  const params = new URLSearchParams({ limit: String(limit) });
  if (user_id) params.set('user_id', user_id);
  if (action) params.set('action', action);
  if (level) params.set('level', level);
  const res = await authFetch(`/v1/admin/logs?${params}`);
  return readJson(res);
}

export async function realtimeStats() {
  const res = await authFetch('/v1/stats/realtime');
  return readJson(res);
}

// ================== 广播 ==================
export async function sendBroadcast(
  message: string,
  target: string = 'all',
  level: 'info' | 'warning' | 'error' = 'info',
) {
  const res = await authFetch('/v1/admin/broadcast', {
    method: 'POST',
    body: JSON.stringify({ message, target, level }),
  });
  return readJson(res);
}

// ================== 客户端日志上报 ==================
export async function clientLog(action: string, detail = '', level: 'info' | 'success' | 'warning' | 'error' = 'info') {
  const res = await authFetch('/v1/client/log', {
    method: 'POST',
    body: JSON.stringify({ action, detail, level }),
  });
  return readJson(res);
}

// ================== 网络安全分区 ==================
export interface SecurityCheck {
  id: string;
  label: string;
  status: 'pass' | 'warn' | 'fail';
  detail: string;
}

export interface SecurityPosture {
  headers_enabled: boolean;
  csp_report_only: boolean;
  cors_origins: string[];
  cors_wildcard: boolean;
  cors_methods: string[];
  docs_enabled: boolean;
  tls: boolean;
  jwt_expire_hours: number;
  password_min_length: number;
  admin_password_min_length: number;
  password_requires_letter_and_digit: boolean;
  account_lockout: { max_fails: number; window_seconds: number; duration_seconds: number };
  login_rate_limit: { window_seconds: number; max_attempts: number };
  admin_code_configured: boolean;
  jwt_secret_configured: boolean;
  audit_log_enabled: boolean;
}

export interface SecurityOverview {
  ok: boolean;
  posture: SecurityPosture;
  checks: SecurityCheck[];
  score: number;
}

export interface SecurityEvent {
  ts: number;
  iso: string;
  category: string;
  action: string;
  detail: string;
  username: string;
  ip: string;
  severity: string;
}

export async function adminSecurityOverview(): Promise<SecurityOverview> {
  const res = await authFetch('/v1/admin/security/overview');
  if (!res.ok) throw new Error(`安全态势加载失败（HTTP ${res.status}）`);
  return readJson(res);
}

export async function adminSecurityEvents(opts: {
  category?: string;
  severity?: string;
  limit?: number;
  offset?: number;
} = {}): Promise<{ ok: boolean; total: number; events: SecurityEvent[] }> {
  const params = new URLSearchParams();
  if (opts.category) params.set('category', opts.category);
  if (opts.severity) params.set('severity', opts.severity);
  if (opts.limit != null) params.set('limit', String(opts.limit));
  if (opts.offset != null) params.set('offset', String(opts.offset));
  const query = params.toString();
  const res = await authFetch(`/v1/admin/security/events${query ? `?${query}` : ''}`);
  if (!res.ok) throw new Error(`安全事件加载失败（HTTP ${res.status}）`);
  return readJson(res);
}

export async function adminSecurityClearEvents(): Promise<{ ok: boolean; cleared: number }> {
  const res = await authFetch('/v1/admin/security/events/clear', { method: 'POST' });
  if (!res.ok) throw new Error(`清空安全事件失败（HTTP ${res.status}）`);
  return readJson(res);
}
