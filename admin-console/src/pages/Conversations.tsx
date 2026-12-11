import { useCallback, useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import {
  Search, Trash2, ArrowLeft, ArrowRight, UserCircle,
  Bot, Sparkles, Clock, MessageSquare, RefreshCw, AlertTriangle, CheckCircle,
} from 'lucide-react';
import {
  adminChatStats, adminChatHistory, adminDeleteChatHistory,
} from '../lib/api';
import './Conversations.css';

interface UserStat {
  user_id: string;
  msg_count: number;
  last_active: string;
}

interface ChatMsg {
  id: string | number;
  role: string;
  content: string;
  model_used: string;
  created_at_str: string;
}

interface ChatResp {
  total: number;
  messages: ChatMsg[];
}

const PAGE_SIZE = 20;

export default function Conversations() {
  // 用 searchParams 同步选中的 user_id
  const [searchParams, setSearchParams] = useSearchParams();
  const selected = searchParams.get('user') ?? '';

  // 用户列表
  const [users, setUsers] = useState<UserStat[]>([]);
  const [usersLoading, setUsersLoading] = useState(true);
  const [usersError, setUsersError] = useState<string | null>(null);

  // 搜索
  const [keyword, setKeyword] = useState('');
  const [searchInput, setSearchInput] = useState('');

  // 消息
  const [messages, setMessages] = useState<ChatMsg[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [msgsLoading, setMsgsLoading] = useState(false);
  const [msgsError, setMsgsError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  // 删除
  const [deleting, setDeleting] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [delMsg, setDelMsg] = useState<string | null>(null);

  const listRef = useRef<HTMLDivElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const toastTimer = useRef<number | undefined>(undefined);
  const bootRef = useRef(false);
  const lastRequest = useRef('');

  // 加载用户列表；autoSelect=true 时自动选中第一个用户
  const loadUsers = useCallback(async (autoSelect = false) => {
    setUsersLoading(true);
    setUsersError(null);
    try {
      const resp = await adminChatStats();
      const list: UserStat[] = resp?.stats ?? [];
      setUsers(list);
      const current = searchParams.get('user');
      if (autoSelect && list.length > 0 && (!current || !list.some((u) => u.user_id === current))) {
        setSearchParams({ user: list[0].user_id }, { replace: true });
      }
      return list;
    } catch {
      setUsersError('用户列表加载失败');
      return [] as UserStat[];
    } finally {
      setUsersLoading(false);
    }
  }, [searchParams, setSearchParams]);

  useEffect(() => {
    if (bootRef.current) return;
    bootRef.current = true;
    void loadUsers(true);
  }, [loadUsers]);

  // 加载消息
  const loadMessages = useCallback(async () => {
    if (!selected) {
      setMessages([]);
      setTotal(0);
      lastRequest.current = '';
      return;
    }
    const signature = `${selected}|${page}|${keyword}|${reloadKey}`;
    if (lastRequest.current === signature) return;
    lastRequest.current = signature;

    setMsgsLoading(true);
    setMsgsError(null);
    try {
      const offset = (page - 1) * PAGE_SIZE;
      const resp: ChatResp = await adminChatHistory(selected, PAGE_SIZE, offset, keyword);
      const list = [...(resp?.messages ?? [])].sort((a, b) => {
        const ta = new Date(a.created_at_str || 0).getTime();
        const tb = new Date(b.created_at_str || 0).getTime();
        return tb - ta;
      });
      setMessages(list);
      setTotal(resp?.total ?? 0);
    } catch {
      setMsgsError('对话加载失败，请稍后重试');
      lastRequest.current = '';
    } finally {
      setMsgsLoading(false);
    }
  }, [selected, page, keyword, reloadKey]);

  useEffect(() => {
    void loadMessages();
  }, [loadMessages]);

  // 切换用户时回到消息顶部
  useEffect(() => {
    if (listRef.current) listRef.current.scrollTop = 0;
  }, [selected]);

  // 删除弹窗：Esc 关闭 + 初始焦点 + 锁滚动
  useEffect(() => {
    if (!confirmDelete) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !deleting) setConfirmDelete(false);
    };
    document.addEventListener('keydown', onKeyDown);
    document.body.classList.add('modal-open');
    cancelRef.current?.focus();
    return () => {
      document.removeEventListener('keydown', onKeyDown);
      document.body.classList.remove('modal-open');
    };
  }, [confirmDelete, deleting]);

  useEffect(() => () => {
    if (toastTimer.current) window.clearTimeout(toastTimer.current);
  }, []);

  const showToast = (text: string) => {
    setDelMsg(text);
    if (toastTimer.current) window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setDelMsg(null), 3200);
  };

  const handleSelectUser = (uid: string) => {
    if (uid === selected) return;
    setPage(1);
    setKeyword('');
    setSearchInput('');
    setMessages([]);
    lastRequest.current = '';
    setSearchParams({ user: uid });
  };

  const handleSearch = (event: React.FormEvent) => {
    event.preventDefault();
    if (searchInput === keyword) {
      setReloadKey((k) => k + 1);
      return;
    }
    setPage(1);
    setKeyword(searchInput.trim());
  };

  const handleResetSearch = () => {
    setSearchInput('');
    setKeyword('');
    setPage(1);
  };

  const handleDeleteConfirm = async () => {
    if (!selected) return;
    setDeleting(true);
    try {
      const resp = await adminDeleteChatHistory(selected);
      if (resp?.ok) {
        const deletedUid = selected;
        setConfirmDelete(false);
        setPage(1);
        setKeyword('');
        setSearchInput('');
        setMessages([]);
        setTotal(0);
        lastRequest.current = '';
        showToast(`已删除 ${deletedUid} 的全部对话记录`);
        const list = await loadUsers(false);
        if (list.length > 0) {
          setSearchParams({ user: list[0].user_id }, { replace: true });
        } else {
          setSearchParams({}, { replace: true });
        }
      } else {
        setMsgsError(resp?.message || '删除失败');
        setConfirmDelete(false);
      }
    } catch {
      setMsgsError('删除失败，网络异常');
      setConfirmDelete(false);
    } finally {
      setDeleting(false);
    }
  };

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const currentUser = users.find((u) => u.user_id === selected);

  return (
    <div className="page conv-page">
      <div className="page-head">
        <div className="page-head-main">
          <h1 className="page-title">对话管理</h1>
          <p className="page-sub">
            {selected && currentUser
              ? <>正在查看 <b>{selected}</b> 的对话（共 {total} 条）</>
              : '选择用户后浏览其对话记录'}
          </p>
        </div>
        <div className="page-actions">
          <form className="conv-search" onSubmit={handleSearch} role="search" aria-label="搜索对话内容">
            <label className="sr-only" htmlFor="conv-search-input">搜索消息内容</label>
            <div className="search-field">
              <Search size={14} aria-hidden="true" />
              <input
                id="conv-search-input"
                type="search"
                className="input"
                placeholder="搜索消息内容"
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
              />
            </div>
            {keyword && (
              <button type="button" className="btn btn-sm btn-quiet" onClick={handleResetSearch}>
                清除
              </button>
            )}
            <button type="submit" className="btn btn-sm">搜索</button>
          </form>
          <button
            type="button"
            className="btn btn-icon"
            onClick={() => loadUsers(false)}
            aria-label="刷新用户列表"
            title="刷新用户列表"
          >
            <RefreshCw size={15} className={usersLoading ? 'spin' : ''} />
          </button>
          <button
            type="button"
            className="btn btn-danger"
            disabled={!selected || deleting}
            onClick={() => setConfirmDelete(true)}
          >
            <Trash2 size={14} aria-hidden="true" />
            删除全部
          </button>
        </div>
      </div>

      {delMsg && (
        <div className="notice notice-success" role="status" aria-live="polite">
          <CheckCircle size={15} aria-hidden="true" />
          <span>{delMsg}</span>
        </div>
      )}
      {msgsError && (
        <div className="notice notice-danger" role="alert">
          <AlertTriangle size={15} aria-hidden="true" />
          <span>{msgsError}</span>
          <button
            type="button"
            className="state-retry"
            onClick={() => {
              lastRequest.current = '';
              setReloadKey((k) => k + 1);
            }}
          >
            点击重试
          </button>
        </div>
      )}

      <div className="conv-layout">
        {/* 左：用户列表 */}
        <section className="panel conv-users" aria-label="对话用户列表">
          <div className="panel-head conv-users-head">
            <h2 className="panel-title">用户</h2>
            <span className="panel-meta">{users.length} 人</span>
          </div>

          <div className="conv-user-list">
            {usersLoading && users.length === 0 ? (
              <div className="state">
                <RefreshCw size={16} className="spin" aria-hidden="true" />
                加载中…
              </div>
            ) : usersError ? (
              <div className="state state-error">
                <AlertTriangle size={16} aria-hidden="true" />
                {usersError}
                <button type="button" className="state-retry" onClick={() => loadUsers(false)}>
                  点击重试
                </button>
              </div>
            ) : users.length === 0 ? (
              <div className="state">暂无对话用户</div>
            ) : (
              users.map((user) => {
                const active = selected === user.user_id;
                return (
                  <button
                    type="button"
                    key={user.user_id}
                    className={`conv-user${active ? ' active' : ''}`}
                    onClick={() => handleSelectUser(user.user_id)}
                    aria-pressed={active}
                  >
                    <span className="conv-user-avatar" aria-hidden="true">
                      <UserCircle size={20} />
                    </span>
                    <span className="conv-user-info">
                      <span className="conv-user-name" title={user.user_id}>{user.user_id}</span>
                      <span className="conv-user-meta">
                        <MessageSquare size={11} aria-hidden="true" />
                        {user.msg_count} 条消息
                      </span>
                      {user.last_active && (
                        <span className="conv-user-meta">
                          <Clock size={11} aria-hidden="true" />
                          {user.last_active}
                        </span>
                      )}
                    </span>
                  </button>
                );
              })
            )}
          </div>
        </section>

        {/* 右：消息 */}
        <section className="panel conv-thread" aria-label="对话内容">
          {!selected ? (
            <div className="state conv-center-empty">
              <MessageSquare size={30} aria-hidden="true" />
              <p>请选择左侧用户查看对话</p>
            </div>
          ) : (
            <>
              <div className="panel-head conv-thread-head">
                <h2 className="panel-title">
                  <UserCircle size={15} aria-hidden="true" />
                  {selected}
                </h2>
                <span className="panel-meta">
                  {msgsLoading ? '正在加载…' : `${total} 条消息`}
                  {keyword && ` · 关键词「${keyword}」`}
                </span>
              </div>

              <div className="conv-msg-list" ref={listRef}>
                {msgsLoading && messages.length === 0 ? (
                  <div className="state">
                    <RefreshCw size={18} className="spin" aria-hidden="true" />
                    正在加载对话…
                  </div>
                ) : messages.length === 0 ? (
                  <div className="state conv-center-empty">
                    <MessageSquare size={26} aria-hidden="true" />
                    <p>{keyword ? `没有包含「${keyword}」的消息` : '该用户暂无对话记录'}</p>
                  </div>
                ) : (
                  messages.map((msg) => {
                    const isUser = msg.role === 'user';
                    return (
                      <article key={msg.id} className={`conv-msg ${isUser ? 'user' : 'assistant'}`}>
                        <span className={`conv-msg-avatar ${isUser ? 'user' : 'assistant'}`} aria-hidden="true">
                          {isUser ? <UserCircle size={16} /> : <Bot size={16} />}
                        </span>
                        <div className="conv-msg-body">
                          <div className="conv-msg-meta">
                            <span className="conv-msg-role">{isUser ? '用户' : 'AI'}</span>
                            {msg.model_used && !isUser && (
                              <span className="conv-msg-model">
                                <Sparkles size={10} aria-hidden="true" />
                                {msg.model_used}
                              </span>
                            )}
                            <time className="conv-msg-time mono">{msg.created_at_str}</time>
                          </div>
                          <div className="conv-msg-bubble">{msg.content}</div>
                        </div>
                      </article>
                    );
                  })
                )}
              </div>

              {totalPages > 1 && (
                <div className="conv-pager">
                  <span className="panel-meta">第 {page} / {totalPages} 页</span>
                  <div className="conv-pager-btns">
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={page <= 1 || msgsLoading}
                      onClick={() => setPage((p) => Math.max(1, p - 1))}
                    >
                      <ArrowLeft size={13} aria-hidden="true" />
                      上一页
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={page >= totalPages || msgsLoading}
                      onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                    >
                      下一页
                      <ArrowRight size={13} aria-hidden="true" />
                    </button>
                  </div>
                </div>
              )}
            </>
          )}
        </section>
      </div>

      {/* 删除确认弹窗 */}
      {confirmDelete && (
        <div className="modal-overlay" onClick={() => !deleting && setConfirmDelete(false)}>
          <div
            className="modal-card"
            role="dialog"
            aria-modal="true"
            aria-labelledby="delete-chat-title"
            onClick={(e) => e.stopPropagation()}
          >
            <h2 className="modal-title" id="delete-chat-title">
              <Trash2 size={18} aria-hidden="true" />
              确认删除
            </h2>
            <p className="modal-body">
              确定要删除用户 <b>{selected}</b> 的全部对话记录吗？该操作不可撤销。
            </p>
            <div className="modal-actions">
              <button
                ref={cancelRef}
                type="button"
                className="btn"
                onClick={() => setConfirmDelete(false)}
                disabled={deleting}
              >
                取消
              </button>
              <button
                type="button"
                className="btn btn-danger"
                onClick={handleDeleteConfirm}
                disabled={deleting}
              >
                {deleting ? '删除中…' : '确认删除'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
