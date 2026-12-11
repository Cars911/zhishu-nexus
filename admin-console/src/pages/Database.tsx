import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Search, RefreshCw, ArrowLeft, ArrowRight, Lock, Unlock, AlertTriangle,
  Table2, Clock, Eye, Code, X,
} from 'lucide-react';
import { clearToken, getToken } from '../lib/api';
import './Database.css';

interface TableInfo {
  name: string;
  count: number;
}

interface QueryResp {
  columns: string[];
  rows: Record<string, unknown>[];
  total: number;
}

interface DecryptResp {
  success?: boolean;
  data?: unknown;
  message?: string;
}

const PAGE_SIZE = 25;
const MAX_CELL_LEN = 200;
const BYTE_KEYWORD = 'bytes';

const SMART_TABLES = new Set(['archives', 'conversations', 'encrypted_contexts', 'user_state', 'user_logs']);

const CATEGORY_BADGE: Record<string, string> = {
  '数据包传输': 'badge-brand',
  '补包请求': 'badge-warning',
  '普通包传输': 'badge-success',
  '服务端人设对话': 'badge-neutral',
  '未传到服务端': 'badge-danger',
  '服务端加密存档': 'badge-neutral',
  '用户人设': 'badge-brand',
  '操作日志': 'badge-neutral',
};

// 时间戳格式化（兼容秒 / 毫秒 / 已格式化字符串）
function formatUnix(ts: unknown): string {
  if (ts == null || ts === '') return '-';
  if (typeof ts === 'string' && !/^\d+$/.test(ts)) return ts;
  const n = Number(ts);
  if (!Number.isFinite(n) || n <= 0) return '-';
  const ms = n < 1e12 ? n * 1000 : n;
  const date = new Date(ms);
  if (Number.isNaN(date.getTime())) return '-';
  const pad = (x: number) => String(x).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

function getField(row: Record<string, unknown>, ...keys: string[]): unknown {
  for (const key of keys) {
    if (row[key] !== undefined) return row[key];
    const lower = key.toLowerCase();
    for (const rowKey of Object.keys(row)) {
      if (rowKey.toLowerCase() === lower) return row[rowKey];
    }
  }
  return undefined;
}

function slice(value: unknown, length: number): string {
  if (value == null) return '-';
  const text = typeof value === 'string' ? value : JSON.stringify(value);
  return text.length > length ? `${text.slice(0, length)}…` : text;
}

interface SmartRow {
  time: string;
  category: string;
  user: string;
  summary: string;
  status: string;
  raw: Record<string, unknown>;
}

function classifyRow(table: string, row: Record<string, unknown>): SmartRow | null {
  const user = String(getField(row, 'user_id', 'username') ?? '-');
  switch (table) {
    case 'archives': {
      const status = String(getField(row, 'status') ?? '');
      const total = getField(row, 'total_chunks');
      const fileHash = String(getField(row, 'file_hash') ?? '');
      let category = '数据包传输';
      let statusZh = status;
      if (status === 'uploading') {
        category = '数据包传输';
        statusZh = '传输中';
      } else if (status === 'complete') {
        category = '普通包传输';
        statusZh = '已完成';
      } else if (status === 'failed' || status === 'retry') {
        category = '补包请求';
        statusZh = '失败/补包';
      }
      return {
        time: formatUnix(getField(row, 'created_at', 'completed_at')),
        category,
        user,
        summary: `分片 ${total ?? '-'} 片 · 哈希 ${slice(fileHash, 12)}`,
        status: statusZh,
        raw: row,
      };
    }
    case 'conversations': {
      const role = String(getField(row, 'role') ?? '');
      const content = getField(row, 'content');
      const synced = getField(row, 'synced');
      const roleZh = role === 'user' ? '用户' : role === 'assistant' ? 'AI' : role === 'system' ? '系统' : role;
      const unsynced = synced === 0 || synced === '0' || synced === false;
      return {
        time: formatUnix(getField(row, 'created_at')),
        category: unsynced ? '未传到服务端' : '服务端人设对话',
        user,
        summary: `${roleZh}：${slice(content, 60)}`,
        status: unsynced ? '未同步' : '已同步',
        raw: row,
      };
    }
    case 'encrypted_contexts': {
      const ctxName = getField(row, 'context_name');
      const chunks = getField(row, 'chunk_count');
      return {
        time: formatUnix(getField(row, 'updated_at', 'created_at')),
        category: '服务端加密存档',
        user,
        summary: `上下文「${ctxName ?? 'default'}」· ${chunks ?? '?'} 片加密`,
        status: '已加密',
        raw: row,
      };
    }
    case 'user_state': {
      const persona = getField(row, 'persona');
      const settings = getField(row, 'settings');
      const hasPersona = persona != null && persona !== '';
      return {
        time: formatUnix(getField(row, 'updated_at')),
        category: '用户人设',
        user,
        summary: hasPersona ? `人设：${slice(persona, 60)}` : (settings ? `设置：${slice(settings, 60)}` : '空'),
        status: hasPersona ? '已配置' : '-',
        raw: row,
      };
    }
    case 'user_logs': {
      const action = String(getField(row, 'action') ?? '');
      const detail = getField(row, 'detail');
      const level = String(getField(row, 'level') ?? 'info');
      const actionMap: Record<string, string> = {
        login: '登录', logout: '登出', chat: '对话', draw: '画图',
        broadcast: '广播', api: '接口', error: '错误', client_log: '客户端日志',
      };
      return {
        time: formatUnix(getField(row, 'created_at')),
        category: '操作日志',
        user,
        summary: `${actionMap[action] ?? action}：${slice(detail, 60)}`,
        status: level,
        raw: row,
      };
    }
    default:
      return null;
  }
}

async function authFetch(url: string): Promise<Response> {
  const token = getToken();
  const res = await fetch(url, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (res.status === 401) {
    clearToken();
    window.dispatchEvent(new CustomEvent('ai-auth-expired'));
    throw new Error('登录已过期，请重新登录');
  }
  return res;
}

export default function DatabasePage() {
  const [tables, setTables] = useState<TableInfo[]>([]);
  const [tablesLoading, setTablesLoading] = useState(true);
  const [tablesError, setTablesError] = useState<string | null>(null);
  const [selectedTable, setSelectedTable] = useState<string | null>(null);

  const [columns, setColumns] = useState<string[]>([]);
  const [rows, setRows] = useState<Record<string, unknown>[]>([]);
  const [serverTotal, setServerTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [rowsLoading, setRowsLoading] = useState(false);
  const [rowsError, setRowsError] = useState<string | null>(null);
  const [searchKeyword, setSearchKeyword] = useState('');

  const [smartView, setSmartView] = useState(true);
  const [categoryFilter, setCategoryFilter] = useState('all');

  const [decryptOpen, setDecryptOpen] = useState(false);
  const [decryptLoading, setDecryptLoading] = useState(false);
  const [decryptResult, setDecryptResult] = useState<string | null>(null);
  const [decryptError, setDecryptError] = useState<string | null>(null);

  const bootRef = useRef(false);
  const rowRequestRef = useRef(0);

  const loadTables = useCallback(async () => {
    setTablesLoading(true);
    setTablesError(null);
    try {
      const res = await authFetch('/v1/admin/db/tables');
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      const list: TableInfo[] = Array.isArray(data) ? data : (data?.tables ?? data?.data ?? []);
      setTables(list);
      setSelectedTable((prev) => prev ?? list[0]?.name ?? null);
    } catch (error) {
      setTablesError(error instanceof Error ? error.message : '加载失败');
    } finally {
      setTablesLoading(false);
    }
  }, []);

  useEffect(() => {
    if (bootRef.current) return;
    bootRef.current = true;
    void loadTables();
  }, [loadTables]);

  const loadRows = useCallback(async () => {
    if (!selectedTable) {
      setColumns([]);
      setRows([]);
      setServerTotal(0);
      return;
    }
    const requestId = ++rowRequestRef.current;
    setRowsLoading(true);
    setRowsError(null);
    try {
      const offset = (page - 1) * PAGE_SIZE;
      const url = `/v1/admin/db/query?table=${encodeURIComponent(selectedTable)}&limit=${PAGE_SIZE}&offset=${offset}`;
      const res = await authFetch(url);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data: QueryResp = await res.json();
      if (requestId !== rowRequestRef.current) return;
      setColumns(data.columns ?? []);
      setRows(data.rows ?? []);
      setServerTotal(data.total ?? 0);
    } catch (error) {
      if (requestId !== rowRequestRef.current) return;
      setRowsError(error instanceof Error ? error.message : '查询失败');
      setColumns([]);
      setRows([]);
    } finally {
      if (requestId === rowRequestRef.current) setRowsLoading(false);
    }
  }, [selectedTable, page]);

  useEffect(() => {
    void loadRows();
  }, [loadRows]);

  const filteredRows = useMemo(() => {
    if (!searchKeyword.trim()) return rows;
    const keyword = searchKeyword.toLowerCase();
    return rows.filter((row) => Object.values(row).some((value) => {
      if (value == null) return false;
      return String(value).toLowerCase().includes(keyword);
    }));
  }, [rows, searchKeyword]);

  const isSmartTable = !!(selectedTable && SMART_TABLES.has(selectedTable) && smartView);

  const smartRows = useMemo<SmartRow[]>(() => {
    if (!isSmartTable || !selectedTable) return [];
    const list: SmartRow[] = [];
    for (const row of filteredRows) {
      const smart = classifyRow(selectedTable, row);
      if (smart) list.push(smart);
    }
    return list;
  }, [isSmartTable, selectedTable, filteredRows]);

  const categoryOptions = useMemo(() => {
    const set = new Set<string>();
    smartRows.forEach((row) => set.add(row.category));
    return Array.from(set);
  }, [smartRows]);

  const visibleSmartRows = useMemo<SmartRow[]>(() => {
    if (categoryFilter === 'all') return smartRows;
    return smartRows.filter((row) => row.category === categoryFilter);
  }, [smartRows, categoryFilter]);

  useEffect(() => {
    setCategoryFilter('all');
  }, [selectedTable]);

  const totalPages = Math.max(1, Math.ceil((serverTotal || rows.length) / PAGE_SIZE));
  const pageStart = rows.length > 0 ? (page - 1) * PAGE_SIZE + 1 : 0;
  const pageEnd = rows.length > 0 ? pageStart + rows.length - 1 : 0;
  const isEncryptTable = selectedTable?.toLowerCase().includes('encrypt') ?? false;

  const renderCell = (column: string, value: unknown) => {
    if (value == null) return <span className="db-null">NULL</span>;

    const lower = column.toLowerCase();
    if (lower.includes(BYTE_KEYWORD) || lower.includes('blob')) {
      const size = typeof value === 'string' ? value.length : JSON.stringify(value).length;
      return <span className="db-binary">[二进制 {size} 字节]</span>;
    }

    const text = typeof value === 'string' ? value : JSON.stringify(value);
    if (text.length > MAX_CELL_LEN) {
      return <span title={text}>{text.slice(0, MAX_CELL_LEN)}…</span>;
    }
    return <span title={text}>{text}</span>;
  };

  const handleDecrypt = async () => {
    if (!isEncryptTable) return;
    setDecryptOpen(true);
    setDecryptLoading(true);
    setDecryptError(null);
    setDecryptResult(null);
    try {
      const firstRow = rows[0] ?? {};
      const idValue = firstRow.id ?? firstRow.user_id;
      const url = idValue !== undefined
        ? `/v1/admin/db/decrypt-context?id=${encodeURIComponent(String(idValue))}`
        : '/v1/admin/db/decrypt-context?user_id=admin';
      const res = await authFetch(url);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data: DecryptResp = await res.json();
      setDecryptResult(JSON.stringify(data, null, 2));
    } catch (error) {
      setDecryptError(error instanceof Error ? error.message : '解密失败');
    } finally {
      setDecryptLoading(false);
    }
  };

  const selectTable = (name: string) => {
    if (name === selectedTable) return;
    setSelectedTable(name);
    setPage(1);
    setSearchKeyword('');
    setDecryptOpen(false);
  };

  return (
    <div className="page db-page">
      <div className="page-head">
        <div className="page-head-main">
          <h1 className="page-title">数据浏览器</h1>
          <p className="page-sub">查看后端 SQLite 数据表内容 · 选择左侧数据表切换视图</p>
        </div>
        <div className="page-actions">
          <button type="button" className="btn" onClick={loadTables} disabled={tablesLoading}>
            <RefreshCw size={14} className={tablesLoading ? 'spin' : ''} aria-hidden="true" />
            刷新表列表
          </button>
        </div>
      </div>

      <div className="db-body">
        <aside className="panel db-sidebar" aria-label="数据表列表">
          <div className="panel-head db-sidebar-head">
            <h2 className="panel-title"><Table2 size={14} aria-hidden="true" /> 数据表</h2>
            <span className="panel-meta">{tables.length}</span>
          </div>

          {tablesLoading && tables.length === 0 && <div className="state">加载中…</div>}
          {tablesError && (
            <div className="state state-error">
              <AlertTriangle size={15} aria-hidden="true" />
              {tablesError}
              <button type="button" className="state-retry" onClick={loadTables}>点击重试</button>
            </div>
          )}
          {!tablesLoading && !tablesError && tables.length === 0 && (
            <div className="state">暂无数据表</div>
          )}

          <ul className="db-table-list">
            {tables.map((table) => {
              const active = selectedTable === table.name;
              return (
                <li key={table.name}>
                  <button
                    type="button"
                    className={`db-table-item${active ? ' active' : ''}`}
                    onClick={() => selectTable(table.name)}
                    aria-pressed={active}
                    title={table.name}
                  >
                    <span className="db-table-name">{table.name}</span>
                    <span className="db-table-count mono">{table.count}</span>
                  </button>
                </li>
              );
            })}
          </ul>
        </aside>

        <main className="panel db-main">
          <div className="db-toolbar">
            <div className="field db-search-field">
              <label className="sr-only" htmlFor="db-search">在当前页过滤</label>
              <div className="search-field">
                <Search size={14} aria-hidden="true" />
                <input
                  id="db-search"
                  type="search"
                  className="input"
                  placeholder="当前页过滤（任意列匹配）"
                  value={searchKeyword}
                  onChange={(e) => setSearchKeyword(e.target.value)}
                />
              </div>
            </div>

            <div className="db-toolbar-right">
              {isEncryptTable && (
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={handleDecrypt}
                  disabled={decryptLoading}
                >
                  {decryptOpen ? <Unlock size={14} aria-hidden="true" /> : <Lock size={14} aria-hidden="true" />}
                  {decryptLoading ? '解密中…' : '尝试解密'}
                </button>
              )}

              {selectedTable && SMART_TABLES.has(selectedTable) && (
                <>
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => setSmartView((value) => !value)}
                    aria-pressed={smartView}
                    title="在智能视图和原始视图之间切换"
                  >
                    {smartView ? <Eye size={13} aria-hidden="true" /> : <Code size={13} aria-hidden="true" />}
                    {smartView ? '智能视图' : '原始视图'}
                  </button>

                  {smartView && (
                    <select
                      className="select db-cat-select"
                      aria-label="按分类筛选"
                      value={categoryFilter}
                      onChange={(e) => setCategoryFilter(e.target.value)}
                    >
                      <option value="all">全部分类（{smartRows.length}）</option>
                      {categoryOptions.map((category) => (
                        <option key={category} value={category}>
                          {category}（{smartRows.filter((row) => row.category === category).length}）
                        </option>
                      ))}
                    </select>
                  )}
                </>
              )}

              <button
                type="button"
                className="btn btn-icon btn-sm"
                onClick={loadRows}
                disabled={rowsLoading}
                aria-label="刷新当前表数据"
                title="刷新当前表数据"
              >
                <RefreshCw size={13} className={rowsLoading ? 'spin' : ''} />
              </button>
            </div>
          </div>

          {decryptOpen && (
            <div className="db-decrypt">
              <div className="db-decrypt-head">
                <span className="db-decrypt-title"><Unlock size={14} aria-hidden="true" /> 解密结果</span>
                <button
                  type="button"
                  className="btn btn-icon btn-sm btn-quiet"
                  onClick={() => setDecryptOpen(false)}
                  aria-label="关闭解密结果"
                >
                  <X size={14} />
                </button>
              </div>
              {decryptLoading && <div className="state">解密中…</div>}
              {decryptError && (
                <div className="state state-error">
                  <AlertTriangle size={14} aria-hidden="true" />
                  {decryptError}
                </div>
              )}
              {decryptResult && <pre className="db-decrypt-json mono">{decryptResult}</pre>}
            </div>
          )}

          <div className="db-table-wrap">
            {!selectedTable && <div className="state">请从左侧选择一个数据表</div>}

            {selectedTable && rowsLoading && rows.length === 0 && (
              <div className="state">
                <RefreshCw size={17} className="spin" aria-hidden="true" />
                正在加载数据…
              </div>
            )}

            {selectedTable && rowsError && (
              <div className="state state-error">
                <AlertTriangle size={15} aria-hidden="true" />
                {rowsError}
                <button type="button" className="state-retry" onClick={loadRows}>点击重试</button>
              </div>
            )}

            {selectedTable && !rowsLoading && !rowsError && rows.length === 0 && (
              <div className="state">表「{selectedTable}」暂无数据</div>
            )}

            {isSmartTable && visibleSmartRows.length > 0 && (
              <div className="data-wrap db-scroll">
                <table className="data-table db-table">
                  <thead>
                    <tr>
                      <th scope="col">时间</th>
                      <th scope="col">分类</th>
                      <th scope="col">用户</th>
                      <th scope="col">内容摘要</th>
                      <th scope="col">状态</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleSmartRows.map((row, index) => (
                      <tr key={index}>
                        <td className="mono cell-nowrap">
                          <Clock size={11} aria-hidden="true" /> {row.time}
                        </td>
                        <td>
                          <span className={`badge ${CATEGORY_BADGE[row.category] ?? 'badge-neutral'}`}>
                            {row.category}
                          </span>
                        </td>
                        <td className="cell-strong">{row.user}</td>
                        <td className="db-summary" title={row.summary}>{row.summary}</td>
                        <td>{row.status || '-'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {(!isSmartTable || visibleSmartRows.length === 0) && selectedTable && columns.length > 0 && (
              <div className="data-wrap db-scroll">
                <table className="data-table db-table">
                  <thead>
                    <tr>
                      {columns.map((column) => (
                        <th scope="col" key={column}>{column}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {filteredRows.map((row, index) => (
                      <tr key={index}>
                        {columns.map((column) => (
                          <td key={column}>{renderCell(column, row[column])}</td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {isSmartTable && visibleSmartRows.length === 0 && rows.length > 0 && (
              <div className="state">当前分类下没有数据</div>
            )}
          </div>

          {selectedTable && rows.length > 0 && !rowsError && (
            <div className="db-pager">
              <span className="panel-meta">
                第 {pageStart}–{pageEnd} 行 · 共 {serverTotal || rows.length} 行
                {searchKeyword && ` · 当前页过滤后 ${filteredRows.length} 行`}
              </span>
              <div className="db-pager-btns">
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={page <= 1 || rowsLoading}
                  onClick={() => setPage((value) => Math.max(1, value - 1))}
                >
                  <ArrowLeft size={13} aria-hidden="true" />
                  上一页
                </button>
                <span className="panel-meta">{page} / {totalPages}</span>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={page >= totalPages || rowsLoading}
                  onClick={() => setPage((value) => value + 1)}
                >
                  下一页
                  <ArrowRight size={13} aria-hidden="true" />
                </button>
              </div>
            </div>
          )}
        </main>
      </div>
    </div>
  );
}
