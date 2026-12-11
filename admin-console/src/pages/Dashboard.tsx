import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  Activity, MessageSquare, Image, AlertTriangle, Users, RefreshCw,
  Server, Clock, Cpu, CheckCircle, XCircle, TrendingUp, ArrowUpRight,
} from 'lucide-react';
import {
  realtimeStats, adminLogs, adminChatStats, fetchHealth,
} from '../lib/api';
import LoadingScreen from '../components/LoadingScreen';
import './Dashboard.css';

const DashboardChart = lazy(() => import('./DashboardChart'));

interface RealtimeStats {
  total_messages?: number;
  today_messages?: number;
  today_draws?: number;
  today_errors?: number;
  active_users_24h?: number;
}

interface LogItem {
  id: string | number;
  user_id: string;
  action: string;
  detail: string;
  level: string;
  created_at_str: string;
}

interface ChatStatItem {
  user_id: string;
  msg_count: number;
  last_active: string;
}

interface HealthInfo {
  status?: string;
  version?: string;
}

const STAT_META: ReadonlyArray<{
  key: keyof RealtimeStats;
  label: string;
  icon: typeof MessageSquare;
  tone?: 'danger';
}> = [
  { key: 'total_messages', label: '总消息量', icon: MessageSquare },
  { key: 'today_messages', label: '今日消息', icon: Activity },
  { key: 'today_draws', label: '今日画图', icon: Image },
  { key: 'today_errors', label: '今日错误', icon: AlertTriangle, tone: 'danger' },
  { key: 'active_users_24h', label: '24h 活跃用户', icon: Users },
];

const fmt = (n?: number) => {
  if (n === undefined || n === null || Number.isNaN(n)) return '0';
  return n.toLocaleString();
};

const levelClass: Record<string, string> = {
  info: 'badge-neutral',
  success: 'badge-success',
  warning: 'badge-warning',
  error: 'badge-danger',
};

export default function Dashboard() {
  const [stats, setStats] = useState<RealtimeStats | null>(null);
  const [logs, setLogs] = useState<LogItem[]>([]);
  const [chatStats, setChatStats] = useState<ChatStatItem[]>([]);
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [lastRefresh, setLastRefresh] = useState<Date | null>(null);
  const loadInFlight = useRef(false);

  const loadAll = useCallback(async () => {
    if (loadInFlight.current) return;
    loadInFlight.current = true;
    setRefreshing(true);
    setError(null);
    try {
      const [rt, lg, cs, hh] = await Promise.allSettled([
        realtimeStats(),
        adminLogs('', '', '', 10),
        adminChatStats(),
        fetchHealth(),
      ]);

      setStats(rt.status === 'fulfilled' ? (rt.value?.stats ?? {}) : {});
      setLogs(lg.status === 'fulfilled' ? (lg.value?.logs ?? []) : []);
      setChatStats(cs.status === 'fulfilled' ? (cs.value?.stats ?? []) : []);
      setHealth(hh.status === 'fulfilled' && hh.value ? (hh.value as HealthInfo) : null);

      if ([rt, lg, cs].every((r) => r.status === 'rejected')) {
        setError('数据加载失败，请确认后端服务与登录状态后重试');
      }
      setLastRefresh(new Date());
    } catch {
      setError('加载失败，点击重试');
    } finally {
      loadInFlight.current = false;
      setIsLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    loadAll();
    // 页面不可见时跳过后台轮询，避免无谓请求；回到前台后下一轮自动恢复
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void loadAll();
    }, 30_000);
    return () => window.clearInterval(timer);
  }, [loadAll]);

  const chartData = useMemo(
    () => (chatStats ?? []).slice(0, 10).map((s) => ({ user_id: s.user_id, msg_count: s.msg_count })),
    [chatStats],
  );

  const serverOnline = !!(health?.status && String(health.status).toLowerCase() !== 'down');
  const healthTone = !health ? 'checking' : serverOnline ? 'ok' : 'bad';
  const healthLabel = !health
    ? '后端检测中'
    : serverOnline
      ? '后端正常'
      : '后端离线';
  const showSkeleton = isLoading && !stats;

  // 首屏数据请求未完成时全屏展示雷达加载页
  if (isLoading) {
    return <LoadingScreen />;
  }

  return (
    <div className="page dash-page">
      <div className="page-head">
        <div className="page-head-main">
          <h1 className="page-title">仪表盘</h1>
          <p className="page-sub">
            {lastRefresh
              ? `最后更新 ${lastRefresh.toLocaleTimeString('zh-CN', { hour12: false })} · 每 30 秒自动刷新`
              : '实时概览'}
          </p>
        </div>
        <div className="page-actions">
          <span className={`dash-health ${healthTone}`}>
            {serverOnline ? <CheckCircle size={14} aria-hidden="true" /> : <XCircle size={14} aria-hidden="true" />}
            {healthLabel}
            {health?.version && <span className="dash-health-ver mono">v{health.version}</span>}
          </span>
          <button
            type="button"
            className="btn"
            onClick={loadAll}
            disabled={refreshing}
          >
            <RefreshCw size={14} className={refreshing ? 'spin' : ''} aria-hidden="true" />
            {refreshing ? '刷新中' : '刷新'}
          </button>
        </div>
      </div>

      {error && (
        <div className="notice notice-danger" role="alert">
          <AlertTriangle size={16} aria-hidden="true" />
          <span>{error}</span>
          <button type="button" className="state-retry" onClick={loadAll}>立即重试</button>
        </div>
      )}

      <section className="dash-stats" aria-label="关键指标">
        {showSkeleton
          ? STAT_META.map((m) => (
            <div className="stat-tile" key={m.key}>
              <div className="stat-tile-top">
                <span className="skeleton" style={{ width: 64, height: 12 }} />
                <span className="skeleton" style={{ width: 30, height: 30, borderRadius: 8 }} />
              </div>
              <span className="skeleton" style={{ width: 88, height: 28, marginTop: 14 }} />
            </div>
          ))
          : STAT_META.map((m) => {
            const value = stats?.[m.key];
            const Icon = m.icon;
            return (
              <div className={`stat-tile${m.tone === 'danger' && Number(value) > 0 ? ' danger' : ''}`} key={m.key}>
                <div className="stat-tile-top">
                  <span className="stat-tile-label">{m.label}</span>
                  <span className="stat-tile-icon"><Icon size={16} aria-hidden="true" /></span>
                </div>
                <div className="stat-tile-value mono">{fmt(value)}</div>
              </div>
            );
          })}
      </section>

      <div className="dash-grid">
        <section className="panel">
          <div className="panel-head">
            <h2 className="panel-title"><Clock size={15} aria-hidden="true" /> 最近日志</h2>
            <div className="dash-panel-links">
              <span className="panel-meta">最近 {logs.length} 条</span>
              <Link to="/logs" className="dash-more">
                查看全部 <ArrowUpRight size={13} aria-hidden="true" />
              </Link>
            </div>
          </div>

          {logs.length === 0 ? (
            <div className="state">
              <Clock size={18} aria-hidden="true" />
              {isLoading ? '正在加载日志…' : '暂无日志记录'}
            </div>
          ) : (
            <div className="data-wrap">
              <table className="data-table dash-log-table">
                <thead>
                  <tr>
                    <th>时间</th>
                    <th>用户</th>
                    <th>动作</th>
                    <th>级别</th>
                    <th>详情</th>
                  </tr>
                </thead>
                <tbody>
                  {logs.map((log) => {
                    const lv = (log.level || 'info').toLowerCase();
                    return (
                      <tr key={log.id}>
                        <td className="mono cell-nowrap">{log.created_at_str}</td>
                        <td className="cell-strong">{log.user_id || '-'}</td>
                        <td className="mono">{log.action}</td>
                        <td>
                          <span className={`badge ${levelClass[lv] || 'badge-neutral'}`}>
                            {(log.level || 'info').toUpperCase()}
                          </span>
                        </td>
                        <td className="cell-clip" title={log.detail}>{log.detail || '-'}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="panel dash-chart-panel">
          <div className="panel-head">
            <h2 className="panel-title"><TrendingUp size={15} aria-hidden="true" /> 用户对话量 Top 10</h2>
            <span className="panel-meta">共 {chatStats.length} 位用户</span>
          </div>

          <div className="dash-chart-body">
            {chartData.length === 0 ? (
              <div className="state">
                <TrendingUp size={18} aria-hidden="true" />
                {isLoading ? '正在加载图表…' : '暂无对话数据'}
              </div>
            ) : (
              <Suspense fallback={<div className="state">正在加载图表…</div>}>
                <DashboardChart data={chartData} />
              </Suspense>
            )}
          </div>

          <div className="dash-health-mini">
            <div className="dash-health-item">
              <Server size={14} aria-hidden="true" />
              <span>版本</span>
              <b className="mono">{health?.version ?? '-'}</b>
            </div>
            <div className="dash-health-item">
              <Cpu size={14} aria-hidden="true" />
              <span>状态</span>
              <b className={serverOnline ? 'text-success' : health ? 'text-danger' : ''}>
                {health ? (serverOnline ? '正常' : '离线') : '检测中'}
              </b>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}
