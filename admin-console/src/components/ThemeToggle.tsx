import { useEffect, useState } from 'react';
import { Moon, Sun } from 'lucide-react';

type Theme = 'light' | 'dark';
const KEY = 'theme'; // 与主站 / 门户 / 登录网关共用同一个 localStorage key

function mediaQuery(): MediaQueryList | null {
  return typeof window.matchMedia === 'function'
    ? window.matchMedia('(prefers-color-scheme: dark)')
    : null;
}

function readTheme(): Theme {
  try {
    const saved = localStorage.getItem(KEY);
    if (saved === 'dark' || saved === 'light') return saved;
  } catch {
    // 隐私模式 / localStorage 被禁用时退回系统偏好
  }
  return mediaQuery()?.matches ? 'dark' : 'light';
}

/**
 * 深浅主题切换。颜色全部由 design-system/variables.css 提供，
 * 本组件只负责读写 <html data-theme> 与 localStorage，不含任何色值。
 */
export default function ThemeToggle() {
  const [theme, setTheme] = useState<Theme>(readTheme);

  useEffect(() => {
    const root = document.documentElement;
    root.setAttribute('data-theme', theme);
    root.style.colorScheme = theme;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      const bg = getComputedStyle(root).getPropertyValue('--bg-color').trim();
      if (bg) meta.setAttribute('content', bg);
    }
  }, [theme]);

  // 用户未主动选择过时，跟随系统主题变化
  useEffect(() => {
    const mq = mediaQuery();
    if (!mq) return;
    const onChange = () => {
      let saved: string | null = null;
      try {
        saved = localStorage.getItem(KEY);
      } catch {
        // ignore
      }
      if (!saved) setTheme(mq.matches ? 'dark' : 'light');
    };
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);

  const toggle = () => {
    const next: Theme = theme === 'dark' ? 'light' : 'dark';
    try {
      localStorage.setItem(KEY, next);
    } catch {
      // ignore
    }
    setTheme(next);
  };

  const label = theme === 'dark' ? '切换到浅色模式' : '切换到深色模式';

  return (
    <button
      type="button"
      className="btn btn-icon btn-quiet"
      onClick={toggle}
      aria-label={label}
      aria-pressed={theme === 'dark'}
      title={label}
    >
      {theme === 'dark' ? <Sun size={19} /> : <Moon size={19} />}
    </button>
  );
}
