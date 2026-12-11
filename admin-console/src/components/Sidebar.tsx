import { useEffect, useRef } from 'react';
import { NavLink, useNavigate } from 'react-router-dom';
import {
  LayoutDashboard, MessageSquare, Terminal, ScrollText, Settings,
  Bot, LogOut, Database, Radio, Megaphone, X, ClipboardList, Gamepad2, Shield,
} from 'lucide-react';
import { useAuth } from '../contexts/AuthContext';
import './Sidebar.css';

interface SidebarProps {
  open: boolean;
  onClose: () => void;
}

const navGroups = [
  {
    label: '概览',
    items: [{ to: '/', label: '仪表盘', icon: LayoutDashboard }],
  },
  {
    label: '内容',
    items: [
      { to: '/conversations', label: '对话管理', icon: MessageSquare },
      { to: '/broadcast', label: '广播发送', icon: Megaphone },
      { to: '/recruitment', label: '招聘报名', icon: ClipboardList },
    ],
  },
  {
    label: '运维',
    items: [
      { to: '/logs', label: '系统日志', icon: ScrollText },
      { to: '/realtime', label: '实时监控', icon: Radio },
      { to: '/database', label: '数据浏览器', icon: Database },
      { to: '/api-tester', label: '接口测试', icon: Terminal },
    ],
  },
  {
    label: '安全',
    items: [{ to: '/security', label: '网络安全', icon: Shield }],
  },
  {
    label: '系统',
    items: [{ to: '/settings', label: '系统设置', icon: Settings }],
  },
  {
    label: '娱乐',
    items: [{ to: '/games', label: '游戏专区', icon: Gamepad2 }],
  },
];

export default function Sidebar({ open, onClose }: SidebarProps) {
  const navigate = useNavigate();
  const closeRef = useRef<HTMLButtonElement>(null);
  const { logout, user } = useAuth();

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKeyDown);
    closeRef.current?.focus();
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  const handleLogout = () => {
    onClose();
    logout();
    navigate('/login', { replace: true });
  };

  const initial = (user?.username || 'A').slice(0, 1).toUpperCase();

  return (
    <aside
      id="app-sidebar"
      className={`sidebar${open ? ' open' : ''}`}
      aria-label="侧边导航"
    >
      <div className="sidebar-head">
        <div className="sidebar-brand">
          <span className="brand-mark">
            <Bot size={18} />
          </span>
          <span className="brand-text">
            <strong>智枢</strong>
            <small>管理控制台</small>
          </span>
        </div>
        <button
          ref={closeRef}
          type="button"
          className="btn btn-icon btn-quiet sidebar-close"
          onClick={onClose}
          aria-label="关闭导航"
        >
          <X size={18} />
        </button>
      </div>

      <nav className="sidebar-nav" aria-label="主导航">
        {navGroups.map((group) => (
          <div className="nav-group" key={group.label}>
            <p className="nav-group-label">{group.label}</p>
            {group.items.map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.to === '/'}
                className={({ isActive }) => `nav-item${isActive ? ' active' : ''}`}
                onClick={onClose}
              >
                <item.icon size={18} aria-hidden="true" />
                <span>{item.label}</span>
              </NavLink>
            ))}
          </div>
        ))}
      </nav>

      <div className="sidebar-foot">
        <div className="side-user">
          <span className="side-avatar" aria-hidden="true">{initial}</span>
          <span className="side-user-text">
            <strong>{user?.username || '管理员'}</strong>
            <small>{user?.role === 'admin' ? '管理员' : user?.role || '成员'}</small>
          </span>
        </div>
        <button type="button" className="logout-btn" onClick={handleLogout}>
          <LogOut size={16} aria-hidden="true" />
          <span>退出登录</span>
        </button>
      </div>
    </aside>
  );
}
