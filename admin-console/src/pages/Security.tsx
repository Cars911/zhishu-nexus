import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Shield, RefreshCw, Filter, RotateCcw, AlertTriangle, CheckCircle, XCircle,
  Info, Trash2, Lock,
} from 'lucide-react';
import {
  adminSecurityOverview,
  adminSecurityClearEvents,
  adminSecurityEvents,
  type SecurityCheck,
  type SecurityEvent,
  type SecurityOverview,
} from '../lib/api';
import './Security.css';

const CATEGORY_OPTIONS = ['', 'auth', 'rate_limit', 'admin'];
const SEVERITY_OPTIONS = ['', 'info', 'notice', 'warning', 'error', 'critical'];

type CheckStatus = 'pass' | 'warn' | 'fail';
const STATUS_META: Record<CheckStatus, { icon: typeof Info; cls: string; label: string }> = {
  pass: { icon: CheckCircle, cls: 'badge-success', label: '良好' },
  warn: { icon: AlertTriangle, cls: 'badge-warning', label: '注意' },
  fail: { icon: XCircle, cls: 'badge-danger', label: '风险' },
};

const SEVERITY_BADGE: Record<string, string> = {
  info: 'badge-neutral',
  notice: 'badge-neutral',
  warning: 'badge-warning',
  error: 'badge-danger',
  critical: 'badge-danger',
};

const scoreTone = (score: number): string => {
  if (score >= 80) return 'tone-good';
  if (score >= 60) return 'tone-warn';
  return 'tone-bad';
};

const fmtDuration = (seconds: number): string => {
  if (seconds < 60) return `${seconds} 秒`;
  return `${Math.round(seconds / 60)} 分钟`;
};

export default function Security() {
  const [overview, setOverview] = useState<SecurityOverview | null>(null);
  const [events, setEvents] = useState<SecurityEvent[]>([]);
  const [total, setTotal] = useState(0);
  const [loadingOv, setLoadingOv] = useState(true);
  const [loadingEv, setLoadingEv] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [category, setCategory] = useState('');
  const [severity, setSeverity] = useState('');
  const [autoRefresh, setAutoRefresh] = useState(false);
  const [lastRefresh, setLastRefresh] = useState<Date | null>(null);
  const [clearing, setClearing] = useState(false);
  const inFlight = useRef(false);

  const loadOverview = useCallback(async () => {
    try {
      const ov = await adminSecurityOverview();
      setOverview(ov);
      setError(null);
    } catch {
      setError('安全态势加载失败，请确认后端服务可用后重试');
    } finally {
      setLoadingOv(false);
    }
  }, []);

  const loadEvents = useCallback(async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setLoadingEv(true);
    try {
      const resp = await adminSecurityEvents({ category, severity, limit: 200, offset: 0 });
      setEvents(resp.events ?? []);
      setTotal(resp.total ?? 0);
      setLastRefresh(new Date());
      setError(null);
    } catch {
      setError('安全事件加载失败，请确认后端服务可用后重试');
    } finally {
      inFlight.current = false;
      setLoadingEv(false);
    }
  }, [category, severity]);

  useEffect(() => {
    loadOverview();
    loadEvents();
  }, [loadOverview, loadEvents]);

  useEffect(() => {
    if (!autoRefresh) return;
    const timer = window.setInterval(loadEvents, 15_000);
    return () => window.clearInterval(timer);
  }, [autoRefresh, loadEvents]);

  const handleClear = async () => {
    if (!window.confirm('确定清空全部安全审计日志？此操作不可撤销。')) return;
    setClearing(true);
    try {
      await adminSecurityClearEvents();
      await loadEvents();
    } catch {
      setError('清空失败，请重试');
    } finally {
      setClearing(false);
    }
  };

  const posture = overview?.posture;
  const checks: SecurityCheck[] = overview?.checks ?? [];

  return (
    <div className="page security-page">
      <div className="page-head">
        <div className="page-head-main">
          <h1 className="page-title">网络安全</h1>
          <p className="page-sub">
            网关层安全态势与实时安全事件审计
            {lastRefresh && ` · 最后更新 ${lastRefresh.toLocaleTimeString('zh-CN', { hour12: false })}`}
            {autoRefresh && <span className="logs-live"> · 自动刷新中（15s）</span>}
          </p>
        </div>
        <div className="page-actions">
          <label className="switch">
            <input
              type="checkbox"
              checked={autoRefresh}
              onChange={(e) => setAutoRefresh(e.target.checked)}
            />
            <span className="switch-track" aria-hidden="true" />
            自动刷新
          </label>
          <button type="button" className="btn" onClick={() => { loadOverview(); loadEvents(); }} disabled={loadingOv || loadingEv}>
            <RefreshCw size={14} className={(loadingOv || loadingEv) ? 'spin' : ''} aria-hidden="true" />
            刷新
          </button>
        </div>
      </div>

      {error && (
        <div className="notice notice-danger" role="alert">
          <AlertTriangle size={16} aria-hidden="true" />
          <span>{error}</span>
          <button type="button" className="state-retry" onClick={() => { loadOverview(); loadEvents(); }}>点击重试</button>
        </div>
      )}

      {/* 评分 + 关键指标 */}
      <section className="panel security-score-panel">
        <div className={`security-gauge ${scoreTone(overview?.score ?? 0)}`}>
          <span className="security-gauge-value">{overview ? overview.score : '—'}</span>
          <span className="security-gauge-label">安全评分</span>
        </div>
        <div className="security-metrics">
          {posture ? (
            <>
              <div className="metric">
                <span className="metric-label"><Lock size={13} aria-hidden="true" /> 传输加密</span>
                <span className={`metric-value ${posture.tls ? 'good' : 'warn'}`}>{posture.tls ? 'HTTPS' : 'HTTP'}</span>
              </div>
              <div className="metric">
                <span className="metric-label">API 文档</span>
                <span className={`metric-value ${posture.docs_enabled ? 'warn' : 'good'}`}>{posture.docs_enabled ? '已暴露' : '已关闭'}</span>
              </div>
              <div className="metric">
                <span className="metric-label">CORS 来源</span>
                <span className={`metric-value ${posture.cors_wildcard ? 'bad' : 'good'}`}>{posture.cors_wildcard ? '任意(*)' : '白名单'}</span>
              </div>
              <div className="metric">
                <span className="metric-label">账户锁定</span>
                <span className="metric-value good">{posture.account_lockout.max_fails}次/{fmtDuration(posture.account_lockout.window_seconds)}</span>
              </div>
              <div className="metric">
                <span className="metric-label">密码强度</span>
                <span className="metric-value good">≥{posture.password_min_length}位</span>
              </div>
              <div className="metric">
                <span className="metric-label">安全审计</span>
                <span className="metric-value good">{posture.audit_log_enabled ? '开启' : '关闭'}</span>
              </div>
            </>
          ) : (
            <div className="state"><RefreshCw size={17} className="spin" aria-hidden="true" /> 正在加载态势…</div>
          )}
        </div>
      </section>

      {/* 检查项明细 */}
      <section className="panel">
        <div className="panel-head">
          <h2 className="panel-title">安全配置检查</h2>
          <span className="panel-meta">{checks.length ? `${checks.length} 项` : '—'}</span>
        </div>
        <div className="security-checks-grid">
          {checks.length === 0 && (
            <div className="state"><Info size={18} aria-hidden="true" /> 暂无检查项</div>
          )}
          {checks.map((check) => {
            const meta = STATUS_META[check.status as CheckStatus] ?? STATUS_META.warn;
            const Icon = meta.icon;
            return (
              <div key={check.id} className={`security-check-card status-${check.status}`}>
                <div className="security-check-head">
                  <span className="security-check-label">{check.label}</span>
                  <span className={`badge ${meta.cls}`}>
                    <Icon size={11} aria-hidden="true" />
                    {meta.label}
                  </span>
                </div>
                <p className="security-check-detail">{check.detail}</p>
              </div>
            );
          })}
        </div>
      </section>

      {/* 安全事件审计 */}
      <section className="panel">
        <div className="panel-head">
          <h2 className="panel-title">安全事件审计</h2>
          <span className="panel-meta">共 {total || events.length} 条</span>
        </div>

        <div className="security-filter">
          <div className="logs-select-wrap">
            <Filter size={13} aria-hidden="true" />
            <select className="select" value={category} onChange={(e) => setCategory(e.target.value)} aria-label="按类别筛选">
              {CATEGORY_OPTIONS.map((o) => (
                <option key={o} value={o}>{o || '全部类别'}</option>
              ))}
            </select>
          </div>
          <div className="logs-select-wrap">
            <Filter size={13} aria-hidden="true" />
            <select className="select" value={severity} onChange={(e) => setSeverity(e.target.value)} aria-label="按级别筛选">
              {SEVERITY_OPTIONS.map((o) => (
                <option key={o} value={o}>{o || '全部级别'}</option>
              ))}
            </select>
          </div>
          <button type="button" className="btn" onClick={() => { setCategory(''); setSeverity(''); }} disabled={loadingEv}>
            <RotateCcw size={13} aria-hidden="true" />
            重置
          </button>
          <button type="button" className="btn btn-danger-ghost" onClick={handleClear} disabled={clearing || events.length === 0}>
            <Trash2 size={13} aria-hidden="true" />
            清空日志
          </button>
        </div>

        <div className="data-wrap">
          <table className="data-table security-table">
            <thead>
              <tr>
                <th scope="col">时间</th>
                <th scope="col">级别</th>
                <th scope="col">类别</th>
                <th scope="col">动作</th>
                <th scope="col">详情</th>
                <th scope="col">用户</th>
                <th scope="col">IP</th>
              </tr>
            </thead>
            <tbody>
              {loadingEv && events.length === 0 ? (
                <tr><td colSpan={7}><div className="state"><RefreshCw size={17} className="spin" aria-hidden="true" /> 正在加载事件…</div></td></tr>
              ) : events.length === 0 ? (
                <tr><td colSpan={7}><div className="state"><Shield size={18} aria-hidden="true" /> 暂无安全事件</div></td></tr>
              ) : (
                events.map((ev, i) => {
                  const sev = (ev.severity || 'info').toLowerCase();
                  const badge = SEVERITY_BADGE[sev] || 'badge-neutral';
                  return (
                    <tr key={`${ev.ts}-${i}`}>
                      <td className="mono cell-nowrap" data-label="时间">{ev.iso}</td>
                      <td data-label="级别">
                        <span className={`badge ${badge}`}>{(ev.severity || 'info').toUpperCase()}</span>
                      </td>
                      <td className="mono" data-label="类别">{ev.category || '-'}</td>
                      <td className="mono" data-label="动作">{ev.action || '-'}</td>
                      <td className="logs-detail" title={ev.detail || ''} data-label="详情">{ev.detail || '-'}</td>
                      <td className="cell-strong" data-label="用户">{ev.username || '-'}</td>
                      <td className="mono cell-nowrap" data-label="IP">{ev.ip || '-'}</td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
