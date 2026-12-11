import { useEffect, useRef, useState } from 'react';
import { useNavigate, Link } from 'react-router-dom';
import {
  Bot, Lock, User, Mail, ArrowRight, Loader2, Eye, EyeOff, CheckCircle, AlertCircle,
} from 'lucide-react';
import { register, API_BASE } from '../lib/api';
import './Auth.css';

interface SlideWidgetHandle {
  getToken: () => string;
  reset: () => void;
  destroy: () => void;
}

interface SlideWidgetApi {
  mount: (
    host: HTMLElement,
    options: {
      apiBase: string;
      onToken: (token: string) => void;
      onReset: () => void;
    },
  ) => SlideWidgetHandle;
}

declare global {
  interface Window {
    SlideWidget?: SlideWidgetApi;
  }
}

export default function Register() {
  const navigate = useNavigate();
  const [username, setUsername] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [slideToken, setSlideToken] = useState('');
  const [captchaError, setCaptchaError] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState(false);
  const captchaHostRef = useRef<HTMLDivElement>(null);
  const captchaRef = useRef<SlideWidgetHandle | null>(null);

  useEffect(() => {
    const host = captchaHostRef.current;
    if (!host) return;
    const widget = window.SlideWidget;
    if (!widget || typeof widget.mount !== 'function') {
      setCaptchaError('安全验证控件未加载，请刷新页面重试');
      return;
    }
    try {
      captchaRef.current = widget.mount(host, {
        apiBase: API_BASE,
        onToken: (token) => {
          setSlideToken(token);
          setCaptchaError('');
        },
        onReset: () => setSlideToken(''),
      });
    } catch {
      setCaptchaError('安全验证初始化失败，请刷新页面重试');
    }
    return () => {
      captchaRef.current?.destroy();
      captchaRef.current = null;
    };
  }, []);

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    setError('');

    if (!username.trim() || !password || !confirmPassword) {
      setError('请填写用户名与密码');
      return;
    }
    if (username.trim().length < 3) {
      setError('用户名至少需要 3 个字符');
      return;
    }
    if (password.length < 10) {
      setError('密码至少需要 10 位，并包含字母和数字');
      return;
    }
    if (password !== confirmPassword) {
      setError('两次输入的密码不一致');
      return;
    }
    if (!slideToken) {
      setError('请完成滑动验证');
      return;
    }

    setLoading(true);
    try {
      const result = await register(username.trim(), password, email.trim(), slideToken);
      if (result.ok) {
        setSuccess(true);
        captchaRef.current?.reset();
        window.setTimeout(() => navigate('/login'), 2000);
      } else {
        setError(result.message || '注册失败');
        captchaRef.current?.reset();
      }
    } catch {
      setError('网络错误，请检查后端服务是否启动');
      captchaRef.current?.reset();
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
              创建账号，
              <br />
              开始管理你的智枢。
            </h1>
            <p className="auth-lede">
              普通账号可注册使用；管理控制台页面需要管理员账号与 16 位验证码。
            </p>
          </div>

          <p className="auth-brand-foot">AI Gateway · 内部工具</p>
        </aside>

        <main className="auth-main">
          {success ? (
            <div className="auth-card auth-success" role="status" aria-live="polite">
              <CheckCircle size={40} aria-hidden="true" />
              <h2 className="auth-title">注册成功</h2>
              <p className="auth-subtitle">即将跳转到登录页面…</p>
            </div>
          ) : (
            <div className="auth-card">
              <div className="auth-head">
                <h2 className="auth-title">创建账号</h2>
                <p className="auth-subtitle">注册一个普通账号</p>
              </div>

              {error && (
                <div className="auth-alert" role="alert">
                  <AlertCircle size={16} aria-hidden="true" />
                  <span>{error}</span>
                </div>
              )}

              <form className="auth-form" onSubmit={handleSubmit} noValidate>
                <div className="field">
                  <label className="field-label" htmlFor="reg-username">
                    用户名 <span className="required">*</span>
                  </label>
                  <div className="auth-input-wrap">
                    <User size={16} aria-hidden="true" />
                    <input
                      id="reg-username"
                      type="text"
                      className="input auth-input"
                      placeholder="3–24 位字母、数字、下划线"
                      value={username}
                      onChange={(e) => setUsername(e.target.value)}
                      autoComplete="username"
                    />
                  </div>
                </div>

                <div className="field">
                  <label className="field-label" htmlFor="reg-email">邮箱（可选）</label>
                  <div className="auth-input-wrap">
                    <Mail size={16} aria-hidden="true" />
                    <input
                      id="reg-email"
                      type="email"
                      className="input auth-input"
                      placeholder="your@email.com"
                      value={email}
                      onChange={(e) => setEmail(e.target.value)}
                      autoComplete="email"
                    />
                  </div>
                </div>

                <div className="field">
                  <label className="field-label" htmlFor="reg-password">
                    密码 <span className="required">*</span>
                  </label>
                  <div className="auth-input-wrap">
                    <Lock size={16} aria-hidden="true" />
                    <input
                      id="reg-password"
                      type={showPassword ? 'text' : 'password'}
                      className="input auth-input"
                      placeholder="至少 10 位，含字母和数字"
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      autoComplete="new-password"
                    />
                    <button
                      type="button"
                      className="auth-eye"
                      onClick={() => setShowPassword((v) => !v)}
                      aria-label={showPassword ? '隐藏密码' : '显示密码'}
                      aria-pressed={showPassword}
                    >
                      {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
                    </button>
                  </div>
                </div>

                <div className="field">
                  <label className="field-label" htmlFor="reg-confirm">
                    确认密码 <span className="required">*</span>
                  </label>
                  <div className="auth-input-wrap">
                    <Lock size={16} aria-hidden="true" />
                    <input
                      id="reg-confirm"
                      type={showPassword ? 'text' : 'password'}
                      className="input auth-input"
                      placeholder="再次输入密码"
                      value={confirmPassword}
                      onChange={(e) => setConfirmPassword(e.target.value)}
                      autoComplete="new-password"
                    />
                  </div>
                </div>

                <div className="field">
                  <span className="field-label" id="slide-label">
                    安全验证 <span className="required">*</span>
                  </span>
                  <div role="group" aria-labelledby="slide-label">
                    <div ref={captchaHostRef} />
                    {captchaError && (
                      <p className="field-hint" role="alert">{captchaError}</p>
                    )}
                  </div>
                </div>

                <button
                  type="submit"
                  className="btn btn-primary auth-submit"
                  disabled={loading}
                  aria-busy={loading}
                >
                  {loading ? (
                    <>
                      <Loader2 size={17} className="spin" aria-hidden="true" />
                      注册中…
                    </>
                  ) : (
                    <>
                      注册
                      <ArrowRight size={17} aria-hidden="true" />
                    </>
                  )}
                </button>
              </form>

              <p className="auth-foot">
                已有账号？
                <Link to="/login">返回登录</Link>
              </p>
            </div>
          )}
        </main>
      </div>
    </div>
  );
}
