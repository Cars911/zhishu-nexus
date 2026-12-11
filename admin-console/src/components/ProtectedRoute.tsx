import { Link, Navigate, useLocation } from 'react-router-dom';
import { Loader2, ShieldX } from 'lucide-react';
import { useAuth } from '../contexts/AuthContext';

interface ProtectedRouteProps {
  children: React.ReactNode;
}

export default function ProtectedRoute({ children }: ProtectedRouteProps) {
  const { isAuthenticated, isAdmin, loading, authUnavailable, refresh, logout, user } = useAuth();
  const location = useLocation();

  // 正在验证 token 时显示加载状态，避免闪烁跳转到登录页
  if (loading) {
    return (
      <div className="boot-screen" role="status" aria-live="polite">
        <span className="boot-mark" aria-hidden="true">
          <Loader2 size={16} className="spin" />
        </span>
        正在验证身份…
      </div>
    );
  }

  // 未登录 → 跳登录页，并记录来源以便登录后返回
  if (authUnavailable) {
    return (
      <div className="boot-screen" role="status" aria-live="polite">
        <p>后端暂时不可用，正在自动重试身份验证。</p>
        <button type="button" onClick={() => void refresh()}>立即重试</button>
      </div>
    );
  }

  if (!isAuthenticated) {
    return <Navigate to="/login" state={{ from: location }} replace />;
  }

  // 已登录但非管理员 → 拒绝访问
  if (!isAdmin) {
    return (
      <main className="forbidden-screen" role="alert">
        <span className="forbidden-mark" aria-hidden="true">
          <ShieldX size={24} />
        </span>
        <h1 className="forbidden-title">无权访问管理控制台</h1>
        <p className="forbidden-text">
          当前账号{user?.username ? `「${user.username}」` : ''}的角色为「{user?.role || 'user'}」。
          管理控制台仅对管理员开放，请使用管理员账号登录。
        </p>
        <div className="forbidden-actions">
          <button type="button" className="btn" onClick={logout}>
            退出并使用其他账号
          </button>
          <Link className="btn btn-primary" to="/login">返回登录页</Link>
        </div>
      </main>
    );
  }

  return <>{children}</>;
}
