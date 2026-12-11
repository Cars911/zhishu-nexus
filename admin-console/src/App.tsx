import { lazy, Suspense, useEffect, useState } from 'react';
import { BrowserRouter, Routes, Route, useLocation, Navigate } from 'react-router-dom';
import { Loader2 } from 'lucide-react';
import Sidebar from './components/Sidebar';
import Header from './components/Header';
import ProtectedRoute from './components/ProtectedRoute';
import { AuthProvider, useAuth } from './contexts/AuthContext';
import './App.css';

const Dashboard = lazy(() => import('./pages/Dashboard'));
const Conversations = lazy(() => import('./pages/Conversations'));
const ApiTester = lazy(() => import('./pages/ApiTester'));
const Logs = lazy(() => import('./pages/Logs'));
const Settings = lazy(() => import('./pages/Settings'));
const Login = lazy(() => import('./pages/Login'));
const Register = lazy(() => import('./pages/Register'));
const Database = lazy(() => import('./pages/Database'));
const Realtime = lazy(() => import('./pages/Realtime'));
const Broadcast = lazy(() => import('./pages/Broadcast'));
const Recruitment = lazy(() => import('./pages/Recruitment'));
const GamesHub = lazy(() => import('./pages/games/GamesHub'));
const Security = lazy(() => import('./pages/Security'));

const pageTitles: Record<string, string> = {
  '/': '仪表盘',
  '/conversations': '对话管理',
  '/api-tester': '接口测试',
  '/logs': '系统日志',
  '/database': '数据浏览器',
  '/realtime': '实时监控',
  '/broadcast': '广播发送',
  '/recruitment': '招聘报名',
  '/settings': '系统设置',
  '/games': '游戏专区',
  '/security': '网络安全',
};

function PageLoading({ label = '正在加载页面…' }: { label?: string }) {
  return (
    <div className="page-loading" role="status" aria-live="polite">
      <Loader2 size={18} className="spin" aria-hidden="true" />
      {label}
    </div>
  );
}

function AppLayout() {
  const location = useLocation();
  const [navOpen, setNavOpen] = useState(false);
  const title = pageTitles[location.pathname] || '管理控制台';

  useEffect(() => {
    document.title = `${title} · 智枢控制台`;
  }, [title]);

  // 抽屉打开时锁定内容区滚动
  useEffect(() => {
    document.body.classList.toggle('nav-open', navOpen);
    return () => document.body.classList.remove('nav-open');
  }, [navOpen]);

  return (
    <div className="app-shell">
      <a className="skip-link" href="#main-content">跳到主要内容</a>

      <Sidebar open={navOpen} onClose={() => setNavOpen(false)} />
      <div
        className={`nav-overlay${navOpen ? ' open' : ''}`}
        onClick={() => setNavOpen(false)}
        aria-hidden="true"
      />

      <div className="main-shell">
        <Header
          title={title}
          navOpen={navOpen}
          onOpenNav={() => setNavOpen(true)}
        />
        <main id="main-content" className="page-scroll" tabIndex={-1}>
          <Suspense fallback={<PageLoading />}>
            <Routes>
              <Route path="/" element={<Dashboard />} />
              <Route path="/conversations" element={<Conversations />} />
              <Route path="/api-tester" element={<ApiTester />} />
              <Route path="/logs" element={<Logs />} />
              <Route path="/database" element={<Database />} />
              <Route path="/realtime" element={<Realtime />} />
              <Route path="/broadcast" element={<Broadcast />} />
              <Route path="/recruitment" element={<Recruitment />} />
              <Route path="/settings" element={<Settings />} />
              <Route path="/games" element={<GamesHub />} />
              <Route path="/security" element={<Security />} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </Suspense>
        </main>
      </div>
    </div>
  );
}

// 已登录用户访问登录/注册页时重定向到首页
function PublicOnly({ children }: { children: React.ReactNode }) {
  const { isAuthenticated, loading } = useAuth();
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
  if (isAuthenticated) {
    return <Navigate to="/" replace />;
  }
  return <>{children}</>;
}

function RootRoutes() {
  return (
    <Suspense
      fallback={
        <div className="boot-screen" role="status" aria-live="polite">
          <span className="boot-mark" aria-hidden="true">
            <Loader2 size={16} className="spin" />
          </span>
          正在加载…
        </div>
      }
    >
      <Routes>
        <Route path="/login" element={<PublicOnly><Login /></PublicOnly>} />
        <Route path="/register" element={<PublicOnly><Register /></PublicOnly>} />
        <Route
          path="/*"
          element={
            <ProtectedRoute>
              <AppLayout />
            </ProtectedRoute>
          }
        />
      </Routes>
    </Suspense>
  );
}

export default function App() {
  return (
    <AuthProvider>
      <BrowserRouter>
        <RootRoutes />
      </BrowserRouter>
    </AuthProvider>
  );
}
