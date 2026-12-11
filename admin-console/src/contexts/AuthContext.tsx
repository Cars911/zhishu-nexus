import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { getToken, clearToken, getMe, setToken, PROJECT_ERROR_MESSAGE } from '../lib/api';

interface AuthUser {
  username: string;
  email?: string;
  role: string;
  created_at?: string;
}

interface AuthContextType {
  user: AuthUser | null;
  loading: boolean;
  authUnavailable: boolean;
  isAuthenticated: boolean;
  isAdmin: boolean;
  login: (token: string) => Promise<void>;
  logout: () => void;
  refresh: () => Promise<void>;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [loading, setLoading] = useState(true);
  const [authUnavailable, setAuthUnavailable] = useState(false);
  const bootstrapped = useRef(false);
  const retryInFlight = useRef(false);

  // 验证 token 有效性并拉取用户信息（含 role）
  const refresh = useCallback(async () => {
    const token = getToken();
    if (!token) {
      setUser(null);
      setAuthUnavailable(false);
      setLoading(false);
      return;
    }
    try {
      const me = await getMe();
      if (me && me.username) {
        setUser({
          username: me.username,
          email: me.email,
          role: me.role || 'user',
          created_at: me.created_at,
        });
        setAuthUnavailable(false);
      } else {
        // token 无效或过期
        clearToken();
        setUser(null);
        setAuthUnavailable(false);
      }
    } catch (error) {
      if (error instanceof Error && error.message === PROJECT_ERROR_MESSAGE) {
        // The saved token cannot be verified until the backend is reachable again.
        setUser(null);
        setAuthUnavailable(true);
      } else {
        clearToken();
        setUser(null);
        setAuthUnavailable(false);
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!authUnavailable || !getToken()) return undefined;
    const timer = window.setInterval(() => {
      if (retryInFlight.current) return;
      retryInFlight.current = true;
      void refresh().finally(() => {
        retryInFlight.current = false;
      });
    }, 5000);
    return () => window.clearInterval(timer);
  }, [authUnavailable, refresh]);

  // 应用启动时验证一次（StrictMode 下也只会请求一次）
  useEffect(() => {
    if (bootstrapped.current) return;
    bootstrapped.current = true;
    void refresh();
  }, [refresh]);

  // 任意接口返回 401 时，api 层会广播该事件
  useEffect(() => {
    const handleExpired = () => {
      setUser(null);
      setAuthUnavailable(false);
      setLoading(false);
    };
    window.addEventListener('ai-auth-expired', handleExpired);
    return () => window.removeEventListener('ai-auth-expired', handleExpired);
  }, []);

  const login = useCallback(async (token: string) => {
    setToken(token);
    await refresh();
  }, [refresh]);

  const logout = useCallback(() => {
    clearToken();
    localStorage.removeItem('ai_gateway_username');
    setUser(null);
    setLoading(false);
  }, []);

  return (
    <AuthContext.Provider
      value={{
        user,
        loading,
        authUnavailable,
        isAuthenticated: !!user,
        isAdmin: user?.role === 'admin',
        login,
        logout,
        refresh,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth 必须在 AuthProvider 内使用');
  return ctx;
}
