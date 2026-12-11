import { useEffect, useState } from 'react';
import { useNavigate, Link, useLocation } from 'react-router-dom';
import {
  Bot, ArrowRight, Loader2, ShieldCheck, Activity, Database, AlertCircle,
} from 'lucide-react';
import { loginWithGateway, preloadLoginGateway, PROJECT_ERROR_MESSAGE } from '../lib/api';
import { useAuth } from '../contexts/AuthContext';
import './Auth.css';

interface LocationState {
  from?: { pathname?: string };
}

export default function Login() {
  const navigate = useNavigate();
  const location = useLocation();
  const { login } = useAuth();

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  // 提前加载统一登录客户端：点击登录时 window.open 必须仍处于用户手势内，
  // 否则 Edge/Chrome 会把登录弹窗判为“非用户触发”并拦截。
  useEffect(() => {
    void preloadLoginGateway().catch(() => undefined);
  }, []);

  const from = (location.state as LocationState | null)?.from?.pathname || '/';

  const handleLogin = async () => {
    setError('');
    setLoading(true);
    try {
      const result = await loginWithGateway('admin-console');
      if (result.ok && result.token) {
        await login(result.token);
        navigate(from, { replace: true });
        return;
      }

      setError(result.message || '登录失败，请检查账号信息');
    } catch (err) {
      if (err instanceof Error && err.message === PROJECT_ERROR_MESSAGE) {
        setError('后端服务不可用，请确认网关已启动后重试');
      } else if (err instanceof Error && err.message) {
        setError(err.message);
      } else {
        setError('网络错误，请检查后端服务是否启动');
      }
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="auth-page">
      <div className="auth-shell">
        <aside className="auth-brand">
          <div className="auth-brand-top">
            <span className="auth-mark" aria-hidden="true">
              <Bot size={19} />
            </span>
            <span className="auth-wordmark">
              智枢 <em>管理控制台</em>
            </span>
          </div>

          <div className="auth-brand-body">
            <p className="eyebrow">Admin Console</p>
            <h1 className="auth-headline">
              把每一次对话，
              <br />
              收进一处可观测的界面。
            </h1>
            <p className="auth-lede">
              会话记录、系统日志、实时事件与数据表，统一在一套工作台里查看和管理。
            </p>

            <ul className="auth-features">
              <li>
                <Activity size={16} aria-hidden="true" />
                <span>
                  <strong>实时事件流</strong>
                  SSE 推送登录、对话与错误事件
                </span>
              </li>
              <li>
                <Database size={16} aria-hidden="true" />
                <span>
                  <strong>数据可追溯</strong>
                  对话与日志按用户检索、翻页
                </span>
              </li>
              <li>
                <ShieldCheck size={16} aria-hidden="true" />
                <span>
                  <strong>仅限管理员</strong>
                  管理员账号需额外验证码
                </span>
              </li>
            </ul>
          </div>

          <p className="auth-brand-foot">AI Gateway · 内部工具</p>
        </aside>

        <main className="auth-main">
          <div className="auth-card">
            <div className="auth-head">
              <h2 className="auth-title">登录</h2>
              <p className="auth-subtitle">使用管理员账号进入控制台</p>
            </div>

            {error && (
              <div className="auth-alert" role="alert">
                <AlertCircle size={16} aria-hidden="true" />
                <span>{error}</span>
              </div>
            )}

            <div className="auth-form">
              <p className="field-hint">账号密码、管理员验证码和安全验证由统一登录网关处理。</p>
              <button
                type="button"
                className="btn btn-primary auth-submit"
                onClick={() => void handleLogin()}
                disabled={loading}
              >
                {loading ? (
                  <>
                    <Loader2 size={17} className="spin" aria-hidden="true" />
                    登录中…
                  </>
                ) : (
                  <>
                    登录
                    <ArrowRight size={17} aria-hidden="true" />
                  </>
                )}
              </button>
            </div>

            <p className="auth-foot">
              还没有账号？
              <Link to="/register">注册普通账号</Link>
            </p>
          </div>
        </main>
      </div>
    </div>
  );
}
