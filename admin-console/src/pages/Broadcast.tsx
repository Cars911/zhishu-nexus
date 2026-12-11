import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Send, Users, RefreshCw, AlertTriangle, CheckCircle,
  Info, AlertCircle, Clock,
} from 'lucide-react';
import { sendBroadcast, adminChatStats, adminLogs } from '../lib/api';
import './Broadcast.css';

interface UserStat {
  user_id: string;
  msg_count: number;
  last_active: string;
}

interface LogItem {
  id: string | number;
  user_id: string;
  action: string;
  detail: string;
  level: string;
  created_at_str: string;
}

type Level = 'info' | 'warning' | 'error';

interface SendResult {
  target: string;
  delivered: number;
  onlineUsers: number;
}

const LEVEL_META: Record<Level, { label: string; description: string; badge: string; icon: typeof Info }> = {
  info: { label: '普通通知', description: '5 秒后自动消失', badge: 'badge-brand', icon: Info },
  warning: { label: '警告提醒', description: '需用户手动关闭', badge: 'badge-warning', icon: AlertTriangle },
  error: { label: '紧急错误', description: '需用户手动关闭', badge: 'badge-danger', icon: AlertCircle },
};

const MAX_LEN = 1000;
const USER_PREVIEW = 12;

const asString = (value: unknown, fallback = '') => (
  typeof value === 'string' && value.trim() ? value : fallback
);

export default function Broadcast() {
  const [message, setMessage] = useState('');
  const [target, setTarget] = useState('all');
  const [level, setLevel] = useState<Level>('info');
  const [sending, setSending] = useState(false);
  const [result, setResult] = useState<SendResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [users, setUsers] = useState<UserStat[]>([]);
  const [logs, setLogs] = useState<LogItem[]>([]);
  const [loadingMeta, setLoadingMeta] = useState(true);
  const [metaError, setMetaError] = useState(false);
  const bootRef = useRef(false);

  const loadMeta = useCallback(async () => {
    setLoadingMeta(true);
    setMetaError(false);
    try {
      const [stats, logResp] = await Promise.allSettled([
        adminChatStats(),
        adminLogs('', 'broadcast', '', 20),
      ]);
      setUsers(stats.status === 'fulfilled' ? (stats.value?.stats ?? []) : []);
      setLogs(logResp.status === 'fulfilled' ? (logResp.value?.logs ?? []) : []);
      if (stats.status === 'rejected' && logResp.status === 'rejected') {
        setMetaError(true);
      }
    } finally {
      setLoadingMeta(false);
    }
  }, []);

  useEffect(() => {
    if (bootRef.current) return;
    bootRef.current = true;
    void loadMeta();
  }, [loadMeta]);

  const handleSend = async () => {
    const content = message.trim();
    if (!content || sending) return;
    setSending(true);
    setError(null);
    setResult(null);
    try {
      const resp = await sendBroadcast(content, target, level);
      if (resp?.ok) {
        setResult({
          target: asString(resp.target, target),
          delivered: Number(resp.delivered ?? 0),
          onlineUsers: Number(resp.online_users ?? 0),
        });
        setMessage('');
        await loadMeta();
      } else {
        setError(asString(resp?.detail) || asString(resp?.message) || '发送失败');
      }
    } catch {
      setError('网络异常，广播发送失败');
    } finally {
      setSending(false);
    }
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
      event.preventDefault();
      void handleSend();
    }
  };

  const targetLabel = target === 'all' ? '全体用户' : target;

  return (
    <div className="page bc-page">
      <div className="page-head">
        <div className="page-head-main">
          <h1 className="page-title">广播发送</h1>
          <p className="page-sub">
            向全体或指定用户推送站内通知 · 普通级别自动消失，警告与错误需手动关闭
          </p>
        </div>
        <div className="page-actions">
          <button type="button" className="btn" onClick={loadMeta} disabled={loadingMeta}>
            <RefreshCw size={14} className={loadingMeta ? 'spin' : ''} aria-hidden="true" />
            刷新数据
          </button>
        </div>
      </div>

      <div className="bc-grid">
        <section className="panel bc-form" aria-label="编辑广播">
          <div className="panel-head">
            <h2 className="panel-title"><Send size={15} aria-hidden="true" /> 编辑广播</h2>
            <span className="panel-meta">Ctrl / ⌘ + Enter 发送</span>
          </div>

          <div className="panel-body bc-form-body">
            <div className="field">
              <div className="bc-label-row">
                <label className="field-label" htmlFor="bc-message">广播内容</label>
                <span className="panel-meta">{message.length} / {MAX_LEN}</span>
              </div>
              <textarea
                id="bc-message"
                className="textarea bc-textarea"
                placeholder="输入要广播的内容…"
                value={message}
                onChange={(e) => setMessage(e.target.value.slice(0, MAX_LEN))}
                onKeyDown={handleKeyDown}
                rows={7}
                maxLength={MAX_LEN}
              />
            </div>

            <div className="bc-row">
              <div className="field">
                <label className="field-label" htmlFor="bc-target">目标用户</label>
                <select
                  id="bc-target"
                  className="select"
                  value={target}
                  onChange={(e) => setTarget(e.target.value)}
                >
                  <option value="all">全体用户</option>
                  {users.map((user) => (
                    <option key={user.user_id} value={user.user_id}>{user.user_id}</option>
                  ))}
                </select>
              </div>

              <fieldset className="field bc-level-field">
                <legend className="field-label">通知级别</legend>
                <div className="bc-level-options">
                  {(Object.keys(LEVEL_META) as Level[]).map((item) => {
                    const meta = LEVEL_META[item];
                    const Icon = meta.icon;
                    return (
                      <label
                        key={item}
                        className={`bc-level-option${level === item ? ' active' : ''}`}
                      >
                        <input
                          type="radio"
                          name="bc-level"
                          value={item}
                          checked={level === item}
                          onChange={() => setLevel(item)}
                        />
                        <Icon size={14} aria-hidden="true" />
                        <span>{meta.label}</span>
                      </label>
                    );
                  })}
                </div>
              </fieldset>
            </div>

            <div className="bc-preview">
              <span className={`badge ${LEVEL_META[level].badge}`}>
                {LEVEL_META[level].label}
              </span>
              <span className="bc-preview-text">将发送给 {targetLabel}</span>
              <span className="bc-preview-hint">{LEVEL_META[level].description}</span>
            </div>

            <button
              type="button"
              className="btn btn-primary bc-send"
              onClick={handleSend}
              disabled={!message.trim() || sending}
            >
              {sending ? <RefreshCw size={15} className="spin" aria-hidden="true" /> : <Send size={15} aria-hidden="true" />}
              {sending ? '发送中…' : `发送${LEVEL_META[level].label}`}
            </button>

            {error && (
              <div className="notice notice-danger" role="alert">
                <AlertTriangle size={15} aria-hidden="true" />
                <span>{error}</span>
              </div>
            )}
            {result && (
              <div className="notice notice-success" role="status">
                <CheckCircle size={15} aria-hidden="true" />
                <span>
                  已发送给 {result.target === 'all' ? '全体用户' : result.target}，
                  {result.delivered > 0 ? `${result.delivered} 人已收到` : '当前无人在线'}
                  （在线 {result.onlineUsers}）
                </span>
              </div>
            )}
          </div>
        </section>

        <aside className="panel bc-side" aria-label="活跃用户与最近广播">
          <div className="panel-head">
            <h2 className="panel-title"><Users size={15} aria-hidden="true" /> 活跃用户</h2>
            <span className="panel-meta">{users.length} 人</span>
          </div>

          {metaError && (
            <div className="notice notice-warning bc-side-notice">
              <AlertTriangle size={14} aria-hidden="true" />
              <span>辅助数据加载失败，可直接编辑广播内容</span>
            </div>
          )}

          <div className="bc-user-list">
            {loadingMeta && users.length === 0 && <div className="state">加载中…</div>}
            {!loadingMeta && users.length === 0 && <div className="state">暂无活跃用户</div>}
            {users.slice(0, USER_PREVIEW).map((user) => (
              <button
                type="button"
                key={user.user_id}
                className={`bc-user${target === user.user_id ? ' active' : ''}`}
                onClick={() => setTarget(user.user_id)}
                aria-pressed={target === user.user_id}
                title={`选择目标用户：${user.user_id}`}
              >
                <span className="bc-user-dot" aria-hidden="true" />
                <span className="bc-user-name">{user.user_id}</span>
                <span className="bc-user-meta mono">{user.msg_count} 条</span>
              </button>
            ))}
            {users.length > USER_PREVIEW && (
              <p className="bc-more">另有 {users.length - USER_PREVIEW} 位用户，可在目标下拉中选择</p>
            )}
          </div>

          <div className="panel-head bc-side-head">
            <h2 className="panel-title"><Clock size={15} aria-hidden="true" /> 最近广播</h2>
            <span className="panel-meta">{logs.length} 条</span>
          </div>

          <div className="bc-log-list">
            {logs.length === 0 ? (
              <div className="state">暂无广播记录</div>
            ) : (
              logs.map((log) => {
                const matched = (log.detail || '').match(/target=([^,]+),\s*level=([^,]+),\s*msg=(.*)/);
                const logLevel = (matched ? matched[2] : (log.level || 'info')) as Level;
                const meta = LEVEL_META[logLevel] ?? LEVEL_META.info;
                const Icon = meta.icon;
                return (
                  <div className="bc-log" key={log.id}>
                    <Icon size={13} className={`bc-log-icon ${logLevel}`} aria-hidden="true" />
                    <div className="bc-log-body">
                      <p className="bc-log-msg" title={matched ? matched[3] : log.detail}>
                        {matched ? matched[3] : (log.detail || '-')}
                      </p>
                      <p className="bc-log-meta">
                        {log.created_at_str} · 目标 {matched ? matched[1] : '-'} · 由 {log.user_id}
                      </p>
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </aside>
      </div>
    </div>
  );
}
