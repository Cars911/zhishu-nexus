import { useCallback, useEffect, useRef, useState } from 'react';
import { Radio, RefreshCw, Filter, Trash2, CheckCircle, Info, AlertTriangle, XCircle } from 'lucide-react';
import { clearToken, getToken } from '../lib/api';
import './Realtime.css';

type Level = 'success' | 'info' | 'warning' | 'error';

interface RealtimeEvent {
  id: number;
  type: string;
  level: Level;
  detail: string;
  timestamp: string;
  raw?: unknown;
}

const TYPE_OPTIONS = ['全部', 'auth', 'chat', 'draw', 'client_log', 'system'];
const LEVEL_OPTIONS: Array<{ label: string; value: Level | 'all' }> = [
  { label: '全部级别', value: 'all' },
  { label: '成功', value: 'success' },
  { label: '信息', value: 'info' },
  { label: '警告', value: 'warning' },
  { label: '错误', value: 'error' },
];

const LEVEL_META: Record<Level, { badge: string; icon: typeof Info }> = {
  success: { badge: 'badge-success', icon: CheckCircle },
  info: { badge: 'badge-brand', icon: Info },
  warning: { badge: 'badge-warning', icon: AlertTriangle },
  error: { badge: 'badge-danger', icon: XCircle },
};

type ConnState = 'connecting' | 'open' | 'closed' | 'error';

const MAX_EVENTS = 500;
const MAX_RETRIES = 5;
const STABLE_CONNECTION_MS = 30_000;
const EVENT_BOUNDARY = /\r\n\r\n|\r\r|\n\n/;

function formatDuration(ms: number): string {
  const total = Math.floor(ms / 1000);
  const seconds = total % 60;
  const minutes = Math.floor(total / 60) % 60;
  const hours = Math.floor(total / 3600);
  if (hours > 0) return `${hours}h ${minutes}m`;
  if (minutes > 0) return `${minutes}m ${seconds}s`;
  return `${seconds}s`;
}

function formatTs(raw: string | undefined): string {
  if (!raw) return '--:--:--';
  const matched = raw.match(/(\d{1,2}:\d{2}:\d{2})/);
  if (matched) return matched[1];
  const date = new Date(raw);
  if (!Number.isNaN(date.getTime())) {
    const pad = (n: number) => String(n).padStart(2, '0');
    return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
  }
  return raw;
}

function normalizeEvent(raw: string): RealtimeEvent {
  let data: unknown;
  try {
    data = JSON.parse(raw);
  } catch {
    data = { type: 'message', level: 'info', detail: raw };
  }
  const obj = (data ?? {}) as Record<string, unknown>;
  const rawLevel = String(obj.level || 'info').toLowerCase();
  const level: Level = (['success', 'info', 'warning', 'error'] as const).includes(rawLevel as Level)
    ? (rawLevel as Level)
    : 'info';
  return {
    id: Number(obj.id) || Date.now() + Math.random(),
    type: String(obj.type || obj.category || 'system'),
    level,
    detail: String(obj.detail || obj.message || (obj.data ? JSON.stringify(obj.data) : '')),
    timestamp: String(obj.timestamp || obj.created_at || new Date().toISOString()),
    raw: obj,
  };
}

export default function RealtimePage() {
  const [events, setEvents] = useState<RealtimeEvent[]>([]);
  const [connState, setConnState] = useState<ConnState>('closed');
  const [autoScroll, setAutoScroll] = useState(true);
  const [typeFilter, setTypeFilter] = useState('全部');
  const [levelFilter, setLevelFilter] = useState<Level | 'all'>('all');
  const [totalReceived, setTotalReceived] = useState(0);
  const [startTime, setStartTime] = useState<number | null>(null);
  const [elapsed, setElapsed] = useState(0);

  const abortRef = useRef<AbortController | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);
  const retryRef = useRef(0);
  const manualCloseRef = useRef(false);
  const retryTimerRef = useRef<number | undefined>(undefined);
  const startTimeRef = useRef<number | null>(null);
  const connectedAtRef = useRef<number | null>(null);
  const connectRef = useRef<() => void>(() => undefined);
  const autoScrollRef = useRef(autoScroll);

  useEffect(() => {
    autoScrollRef.current = autoScroll;
  }, [autoScroll]);

  const closeStream = useCallback(() => {
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }
  }, []);

  const scheduleReconnect = useCallback(() => {
    if (manualCloseRef.current) return;
    if (
      connectedAtRef.current !== null
      && Date.now() - connectedAtRef.current >= STABLE_CONNECTION_MS
    ) {
      retryRef.current = 0;
    }
    connectedAtRef.current = null;
    if (retryRef.current >= MAX_RETRIES) {
      setConnState('closed');
      return;
    }
    retryRef.current += 1;
    const delay = Math.min(1000 * 2 ** retryRef.current, 30_000);
    retryTimerRef.current = window.setTimeout(() => {
      if (!manualCloseRef.current) connectRef.current();
    }, delay);
  }, []);

  /**
   * 后端 SSE 只接受 Authorization Header（不接受 query token），
   * 而 EventSource 无法自定义请求头，因此这里用 fetch + ReadableStream 消费事件流。
   */
  const connect = useCallback(async () => {
    const token = getToken();
    if (!token) {
      setConnState('error');
      return;
    }

    manualCloseRef.current = false;
    if (retryTimerRef.current) {
      window.clearTimeout(retryTimerRef.current);
      retryTimerRef.current = undefined;
    }
    closeStream();
    connectedAtRef.current = null;
    setConnState('connecting');

    const controller = new AbortController();
    abortRef.current = controller;

    try {
      const response = await fetch('/v1/admin/stream', {
        headers: {
          Authorization: `Bearer ${token}`,
          Accept: 'text/event-stream',
        },
        signal: controller.signal,
      });

      if (!response.ok) {
        if (response.status === 401) {
          clearToken();
          window.dispatchEvent(new CustomEvent('ai-auth-expired'));
        }
        throw new Error(`SSE HTTP ${response.status}`);
      }

      if (abortRef.current !== controller) return;

      setConnState('open');
      connectedAtRef.current = Date.now();
      if (!startTimeRef.current) {
        const now = Date.now();
        startTimeRef.current = now;
        setStartTime(now);
      }

      const reader = response.body?.getReader();
      if (!reader) throw new Error('当前浏览器不支持流式响应');

      const decoder = new TextDecoder();
      let buffer = '';

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });

        let boundary = EVENT_BOUNDARY.exec(buffer);
        while (boundary) {
          const chunk = buffer.slice(0, boundary.index);
          buffer = buffer.slice(boundary.index + boundary[0].length);
          const payload = chunk
            .split(/\r\n|\r|\n/)
            .filter((line) => line.startsWith('data:'))
            .map((line) => line.slice(5).trimStart())
            .join('\n');
          if (payload) {
            const next = normalizeEvent(payload);
            setEvents((prev) => [next, ...prev].slice(0, MAX_EVENTS));
            setTotalReceived((count) => count + 1);
          }
          boundary = EVENT_BOUNDARY.exec(buffer);
        }
      }

      if (abortRef.current === controller && !manualCloseRef.current) {
        setConnState('error');
        scheduleReconnect();
      }
    } catch {
      if (controller.signal.aborted || manualCloseRef.current) return;
      setConnState('error');
      scheduleReconnect();
    } finally {
      if (abortRef.current === controller) abortRef.current = null;
    }
  }, [closeStream, scheduleReconnect]);

  useEffect(() => {
    connectRef.current = () => {
      void connect();
    };
    void connect();
    return () => {
      manualCloseRef.current = true;
      if (retryTimerRef.current) window.clearTimeout(retryTimerRef.current);
      closeStream();
    };
  }, [connect, closeStream]);

  useEffect(() => {
    if (autoScrollRef.current && listRef.current) {
      listRef.current.scrollTop = 0;
    }
  }, [events]);

  useEffect(() => {
    if (connState !== 'open' || !startTime) {
      setElapsed(0);
      return;
    }
    const timer = window.setInterval(() => setElapsed(Date.now() - startTime), 1000);
    return () => window.clearInterval(timer);
  }, [connState, startTime]);

  const handleReconnect = () => {
    retryRef.current = 0;
    startTimeRef.current = null;
    setStartTime(null);
    setElapsed(0);
    void connect();
  };

  const handleClear = () => {
    setEvents([]);
    setTotalReceived(0);
  };

  const filteredEvents = events.filter((event) => {
    const typeMatch = typeFilter === '全部' || event.type === typeFilter;
    const levelMatch = levelFilter === 'all' || event.level === levelFilter;
    return typeMatch && levelMatch;
  });

  const connLabel = connState === 'open'
    ? '已连接'
    : connState === 'connecting'
      ? '连接中'
      : connState === 'error'
        ? '连接异常'
        : '已断开';

  return (
    <div className="page rt-page">
      <div className="page-head">
        <div className="page-head-main">
          <h1 className="page-title">实时监控</h1>
          <p className="page-sub">
            SSE 事件流 · 已接收 <b>{totalReceived}</b> 条
            {connState === 'open' && startTime && <> · 连接时长 <b>{formatDuration(elapsed)}</b></>}
          </p>
        </div>
        <div className="page-actions">
          <button type="button" className="btn" onClick={handleReconnect}>
            <RefreshCw size={14} aria-hidden="true" />
            重新连接
          </button>
        </div>
      </div>

      <section className="panel rt-controls" aria-label="事件流控制">
        <div className="rt-conn">
          <span className={`rt-conn-dot ${connState}`} aria-hidden="true" />
          <span className="rt-conn-label">{connLabel}</span>
          <span className="rt-conn-hint">断线后自动重试（最多 {MAX_RETRIES} 次）</span>
        </div>

        <div className="rt-control-btns">
          <label className="switch">
            <input
              type="checkbox"
              checked={autoScroll}
              onChange={(e) => setAutoScroll(e.target.checked)}
            />
            <span className="switch-track" aria-hidden="true" />
            自动滚动
          </label>

          <div className="rt-select-wrap">
            <Filter size={13} aria-hidden="true" />
            <select
              className="select"
              aria-label="按事件类型筛选"
              value={typeFilter}
              onChange={(e) => setTypeFilter(e.target.value)}
            >
              {TYPE_OPTIONS.map((type) => (
                <option key={type} value={type}>{type === '全部' ? '全部类型' : type}</option>
              ))}
            </select>
          </div>

          <div className="rt-select-wrap">
            <Filter size={13} aria-hidden="true" />
            <select
              className="select"
              aria-label="按事件级别筛选"
              value={levelFilter}
              onChange={(e) => setLevelFilter(e.target.value as Level | 'all')}
            >
              {LEVEL_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>{option.label}</option>
              ))}
            </select>
          </div>

          <button type="button" className="btn" onClick={handleClear} disabled={events.length === 0}>
            <Trash2 size={13} aria-hidden="true" />
            清空
          </button>
        </div>
      </section>

      <section className="panel rt-panel" aria-label="实时事件">
        <div className="panel-head">
          <h2 className="panel-title"><Radio size={15} aria-hidden="true" /> 事件流</h2>
          <span className="panel-meta">
            显示 {filteredEvents.length} / {events.length} 条 · 最多保留 {MAX_EVENTS} 条
          </span>
        </div>

        <div className="rt-list" ref={listRef}>
          {events.length === 0 && connState === 'connecting' && (
            <div className="state">
              <RefreshCw size={18} className="spin" aria-hidden="true" />
              正在连接事件流…
            </div>
          )}

          {events.length === 0 && connState === 'error' && (
            <div className="state state-error">
              <XCircle size={18} aria-hidden="true" />
              连接失败，请检查后端服务后点击「重新连接」
            </div>
          )}

          {events.length === 0 && connState === 'closed' && (
            <div className="state">
              <Radio size={18} aria-hidden="true" />
              连接已断开
            </div>
          )}

          {events.length === 0 && connState === 'open' && (
            <div className="state">
              <Radio size={18} aria-hidden="true" />
              等待事件推送…（登录、对话、画图等操作会实时出现在这里）
            </div>
          )}

          {events.length > 0 && filteredEvents.length === 0 && (
            <div className="state">当前筛选条件下没有事件</div>
          )}

          {filteredEvents.map((event) => {
            const meta = LEVEL_META[event.level];
            const LevelIcon = meta.icon;
            return (
              <div
                className={`rt-item lv-${event.level}`}
                key={event.id}
                title={typeof event.raw === 'object' ? JSON.stringify(event.raw) : undefined}
              >
                <time className="rt-time mono">{formatTs(event.timestamp)}</time>
                <span className={`badge ${meta.badge} rt-level`}>
                  <LevelIcon size={11} aria-hidden="true" />
                  {event.level.toUpperCase()}
                </span>
                <span className="badge badge-neutral rt-type">{event.type}</span>
                <span className="rt-detail">{event.detail || '—'}</span>
              </div>
            );
          })}
        </div>

        <div className="rt-footer">
          <span>已接收 {totalReceived} 条事件</span>
          {connState === 'open' && startTime && <span>连接时长 {formatDuration(elapsed)}</span>}
          <span>当前显示 {filteredEvents.length} / {events.length}</span>
        </div>
      </section>
    </div>
  );
}
