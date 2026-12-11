import { useEffect, useState } from 'react';
import { Menu, ChevronRight } from 'lucide-react';
import ThemeToggle from './ThemeToggle';
import { useAuth } from '../contexts/AuthContext';
import { fetchHealth } from '../lib/api';
import './Header.css';

interface HeaderProps {
  title: string;
  navOpen: boolean;
  onOpenNav: () => void;
}

type ServiceState = 'checking' | 'online' | 'offline';

export default function Header({ title, navOpen, onOpenNav }: HeaderProps) {
  const [now, setNow] = useState(() => new Date());
  const [service, setService] = useState<ServiceState>('checking');
  const { user } = useAuth();

  useEffect(() => {
    const tick = window.setInterval(() => setNow(new Date()), 30_000);
    return () => window.clearInterval(tick);
  }, []);

  useEffect(() => {
    let cancelled = false;
    const check = async () => {
      const health = await fetchHealth();
      if (cancelled) return;
      const status = health && typeof health.status === 'string' ? health.status.toLowerCase() : '';
      setService(status && status !== 'down' ? 'online' : 'offline');
    };
    check();
    const timer = window.setInterval(check, 60_000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, []);

  const clock = now.toLocaleTimeString('zh-CN', {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
  const initial = (user?.username || 'A').slice(0, 1).toUpperCase();
  const serviceLabel = service === 'online' ? '服务正常' : service === 'offline' ? '服务离线' : '检测中';

  return (
    <header className="topbar">
      <div className="topbar-left">
        <button
          type="button"
          className="btn btn-icon btn-quiet nav-toggle"
          onClick={onOpenNav}
          aria-label="打开导航"
          aria-controls="app-sidebar"
          aria-expanded={navOpen}
        >
          <Menu size={19} />
        </button>
        <nav className="topbar-crumb" aria-label="当前位置">
          <span>控制台</span>
          <ChevronRight size={12} aria-hidden="true" />
          <strong aria-current="page">{title}</strong>
        </nav>
      </div>

      <div className="topbar-right">
        <ThemeToggle />
        <span className={`service-chip ${service}`} title={serviceLabel}>
          <span className="status-dot" aria-hidden="true" />
          <span className="service-label">{serviceLabel}</span>
        </span>
        <time className="topbar-clock mono" dateTime={now.toISOString()}>
          {clock}
        </time>
        <div className="topbar-user">
          <span className="topbar-avatar" aria-hidden="true">{initial}</span>
          <span className="topbar-name">{user?.username || '管理员'}</span>
        </div>
      </div>
    </header>
  );
}
