import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import {
  Search, RefreshCw, ArrowLeft, ArrowRight, Filter, RotateCcw,
  AlertTriangle, CheckCircle, XCircle, Info,
} from 'lucide-react';
import { adminLogs } from '../lib/api';
import './Logs.css';

interface LogItem {
  id: string | number;
  user_id: string;
  action: string;
  detail: string;
  level: string;
  created_at_str: string;
  ip?: string;
}

interface LogResp {
  total: number;
  logs: LogItem[];
}

const PAGE_SIZE = 25;
// 一次拉足够多，前端分页（api.ts 暂未支持 offset）
const FETCH_LIMIT = 500;

const ACTION_OPTIONS = ['', 'login', 'chat', 'draw', 'api', 'error'];
const LEVEL_OPTIONS = ['', 'info', 'success', 'warning', 'error'];

const LEVEL_META: Record<string, { badge: string; icon: typeof Info }> = {
  info: { badge: 'badge-neutral', icon: Info },
  success: { badge: 'badge-success', icon: CheckCircle },
  warning: { badge: 'badge-warning', icon: AlertTriangle },
  error: { badge: 'badge-danger', icon: XCircle },
};

const truncate = (s: string, n = 80) => {
  if (!s) return '-';
  return s.length > n ? `${s.slice(0, n)}…` : s;
};

export default function Logs() {
  const [searchParams, setSearchParams] = useSearchParams();

  const uid = searchParams.get('uid') ?? '';
  const action = searchParams.get('action') ?? '';
  const level = searchParams.get('level') ?? '';
  const pageParam = Number(searchParams.get('page') ?? 1);
  const page = Number.isFinite(pageParam) && pageParam > 0 ? pageParam : 1;

  const [draftUid, setDraftUid] = useState(uid);
  const [logs, setLogs] = useState<LogItem[]>([]);
  const [serverTotal, setServerTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [autoRefresh, setAutoRefresh] = useState(false);
  const [lastRefresh, setLastRefresh] = useState<Date | null>(null);
  const inFlight = useRef(false);

  // URL 中的用户 ID 被外部重置时同步输入框
  useEffect(() => {
    setDraftUid(uid);
  }, [uid]);

  const loadLogs = useCallback(async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setLoading(true);
    setError(null);
    try {
      const resp: LogResp = await adminLogs(uid, action, level, FETCH_LIMIT);
      setLogs(resp?.logs ?? []);
      setServerTotal(resp?.total ?? resp?.logs?.length ?? 0);
      setLastRefresh(new Date());
    } catch {
      setError('日志加载失败，请确认后端服务可用后重试');
    } finally {
      inFlight.current = false;
      setLoading(false);
    }
  }, [uid, action, level]);

  useEffect(() => {
    loadLogs();
  }, [loadLogs]);

  // 自动刷新（15 秒）
  useEffect(() => {
    if (!autoRefresh) return;
    const timer = window.setInterval(loadLogs, 15_000);
    return () => window.clearInterval(timer);
  }, [autoRefresh, loadLogs]);

  const pageData = useMemo(() => {
    const start = (page - 1) * PAGE_SIZE;
    return logs.slice(start, start + PAGE_SIZE);
  }, [logs, page]);

  const totalForPagination = serverTotal > 0 ? Math.min(serverTotal, logs.length) : logs.length;
  const totalPages = Math.max(1, Math.ceil(totalForPagination / PAGE_SIZE));
  const activeFilters = [uid, action, level].filter(Boolean).length;

  const applyQuery = (nextUid: string) => {
    const params = new URLSearchParams();
    const name = nextUid.trim();
    if (name) params.set('uid', name);
    if (action) params.set('action', action);
    if (level) params.set('level', level);
    params.set('page', '1');
    setSearchParams(params);
  };

  const handleQuery = (event: React.FormEvent) => {
    event.preventDefault();
    applyQuery(draftUid);
  };

  const handleReset = () => {
    setDraftUid('');
    setSearchParams({ page: '1' });
  };

  const handleFilterChange = (key: 'action' | 'level', value: string) => {
    const next = new URLSearchParams(searchParams);
    if (value) next.set(key, value);
    else next.delete(key);
    next.set('page', '1');
    setSearchParams(next);
  };

  const gotoPage = (nextPage: number) => {
    const next = new URLSearchParams(searchParams);
    next.set('page', String(nextPage));
    setSearchParams(next);
  };

  return (
    <div className="page logs-page">
      <div className="page-head">
        <div className="page-head-main">
          <h1 className="page-title">系统日志</h1>
          <p className="page-sub">
            {lastRefresh ? `最后更新 ${lastRefresh.toLocaleTimeString('zh-CN', { hour12: false })}` : '按用户、动作与级别筛选操作日志'}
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
          <button type="button" className="btn" onClick={loadLogs} disabled={loading}>
            <RefreshCw size={14} className={loading ? 'spin' : ''} aria-hidden="true" />
            刷新
          </button>
        </div>
      </div>

      <form className="panel logs-filter" onSubmit={handleQuery} role="search" aria-label="日志筛选">
        <div className="logs-filter-fields">
          <div className="field logs-filter-uid">
            <label className="field-label" htmlFor="logs-uid">用户 ID</label>
            <div className="search-field">
              <Search size={14} aria-hidden="true" />
              <input
                id="logs-uid"
                type="search"
                className="input"
                placeholder="按用户 ID 筛选"
                value={draftUid}
                onChange={(e) => setDraftUid(e.target.value)}
              />
            </div>
          </div>

          <div className="field">
            <label className="field-label" htmlFor="logs-action">动作</label>
            <div className="logs-select-wrap">
              <Filter size={13} aria-hidden="true" />
              <select
                id="logs-action"
                className="select"
                value={action}
                onChange={(e) => handleFilterChange('action', e.target.value)}
              >
                {ACTION_OPTIONS.map((option) => (
                  <option key={option} value={option}>{option || '全部动作'}</option>
                ))}
              </select>
            </div>
          </div>

          <div className="field">
            <label className="field-label" htmlFor="logs-level">级别</label>
            <div className="logs-select-wrap">
              <Filter size={13} aria-hidden="true" />
              <select
                id="logs-level"
                className="select"
                value={level}
                onChange={(e) => handleFilterChange('level', e.target.value)}
              >
                {LEVEL_OPTIONS.map((option) => (
                  <option key={option} value={option}>{option || '全部级别'}</option>
                ))}
              </select>
            </div>
          </div>
        </div>

        <div className="logs-filter-actions">
          <span className="logs-filter-count">
            {activeFilters > 0 ? `${activeFilters} 个筛选条件` : '未筛选'}
          </span>
          <button type="submit" className="btn btn-primary" disabled={loading}>查询</button>
          <button type="button" className="btn" onClick={handleReset} disabled={loading}>
            <RotateCcw size={13} aria-hidden="true" />
            重置
          </button>
        </div>
      </form>

      {error && (
        <div className="notice notice-danger" role="alert">
          <AlertTriangle size={16} aria-hidden="true" />
          <span>{error}</span>
          <button type="button" className="state-retry" onClick={loadLogs}>点击重试</button>
        </div>
      )}

      <section className="panel">
        <div className="panel-head">
          <h2 className="panel-title">日志明细</h2>
          <span className="panel-meta">
            共 {serverTotal || logs.length} 条 · 显示第 {(page - 1) * PAGE_SIZE + 1}–{Math.min(page * PAGE_SIZE, logs.length)} 条
          </span>
        </div>

        <div className="data-wrap">
          <table className="data-table logs-table">
            <thead>
              <tr>
                <th scope="col">时间</th>
                <th scope="col">用户</th>
                <th scope="col">级别</th>
                <th scope="col">动作</th>
                <th scope="col">详情</th>
                <th scope="col">IP</th>
              </tr>
            </thead>
            <tbody>
              {loading && logs.length === 0 ? (
                <tr>
                  <td colSpan={6}>
                    <div className="state">
                      <RefreshCw size={17} className="spin" aria-hidden="true" />
                      正在加载日志…
                    </div>
                  </td>
                </tr>
              ) : logs.length === 0 ? (
                <tr>
                  <td colSpan={6}>
                    <div className="state">
                      <Info size={18} aria-hidden="true" />
                      暂无符合条件的日志
                    </div>
                  </td>
                </tr>
              ) : (
                pageData.map((log) => {
                  const lv = (log.level || 'info').toLowerCase();
                  const meta = LEVEL_META[lv] || LEVEL_META.info;
                  const LevelIcon = meta.icon;
                  return (
                    <tr key={log.id}>
                      <td className="mono cell-nowrap" data-label="时间">{log.created_at_str}</td>
                      <td className="cell-strong" data-label="用户">{log.user_id || '-'}</td>
                      <td data-label="级别">
                        <span className={`badge ${meta.badge}`}>
                          <LevelIcon size={11} aria-hidden="true" />
                          {(log.level || 'info').toUpperCase()}
                        </span>
                      </td>
                      <td className="mono" data-label="动作">{log.action || '-'}</td>
                      <td className="logs-detail" title={log.detail || ''} data-label="详情">
                        {truncate(log.detail)}
                      </td>
                      <td className="mono cell-nowrap" data-label="IP">{log.ip || '-'}</td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        <div className="logs-pager">
          <span className="panel-meta">第 {page} / {totalPages} 页</span>
          <div className="logs-pager-btns">
            <button
              type="button"
              className="btn btn-sm"
              disabled={page <= 1 || loading}
              onClick={() => gotoPage(page - 1)}
            >
              <ArrowLeft size={13} aria-hidden="true" />
              上一页
            </button>
            <button
              type="button"
              className="btn btn-sm"
              disabled={page >= totalPages || loading}
              onClick={() => gotoPage(page + 1)}
            >
              下一页
              <ArrowRight size={13} aria-hidden="true" />
            </button>
          </div>
        </div>
      </section>
    </div>
  );
}
