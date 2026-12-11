import { useState } from 'react';
import Snake from './Snake';
import Game2048 from './Game2048';
import Minesweeper from './Minesweeper';
import SubwaySurfers from './SubwaySurfers';
import './GamesHub.css';

/**
 * 游戏专区总入口（骨架）。
 * - 暂不接入主路由：由主代理在 Step 3 统一挂载到 /games。
 * - 内部通过状态切换展示子游戏，不依赖额外路由，降低与公共路由文件的耦合。
 * - 子游戏组件约定：默认导出，接收可选 props { onExit?: () => void }，自行渲染返回按钮。
 */

type GameId = 'snake' | '2048' | 'minesweeper' | 'subway';

interface GameMeta {
  id: GameId;
  name: string;
  desc: string;
  accent: string;
  icon: React.ReactNode;
  component: React.ComponentType<{ onExit?: () => void }>;
}

/* 内联 SVG 图标，避免依赖图标库的导出名，保证构建稳定 */
const SnakeGlyph = (
  <svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M3 12c3 0 3-5 6-5s3 10 6 10 3-5 6-5" />
    <circle cx="19.5" cy="7" r="1.4" fill="currentColor" stroke="none" />
  </svg>
);
const GridGlyph = (
  <svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <rect x="3" y="3" width="18" height="18" rx="3" />
    <path d="M9 3v18M15 3v18M3 9h18M3 15h18" />
  </svg>
);
const BombGlyph = (
  <svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <circle cx="11" cy="14" r="6" />
    <path d="M15.5 9.5 20 5M18 3.5h2.5V6" />
  </svg>
);

const SubwayGlyph = (
  <svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <rect x="5" y="3" width="14" height="14" rx="4" />
    <path d="M5 11h14" />
    <circle cx="9" cy="17.5" r="1.6" fill="currentColor" stroke="none" />
    <circle cx="15" cy="17.5" r="1.6" fill="currentColor" stroke="none" />
    <path d="M8 14h8" />
  </svg>
);

const GAMES: GameMeta[] = [
  {
    id: 'snake',
    name: '贪吃蛇',
    desc: '霓虹赛道上的经典追逐',
    accent: '#22d3ee',
    icon: SnakeGlyph,
    // 由子代理实现；此处仅在挂载前占位，避免骨架引用未创建模块导致构建失败
    component: Snake,
  },
  {
    id: '2048',
    name: '2048',
    desc: '合并数字，冲击 2048',
    accent: '#f59e0b',
    icon: GridGlyph,
    component: Game2048,
  },
  {
    id: 'minesweeper',
    name: '扫雷',
    desc: '逻辑推理，避开地雷',
    accent: '#ef4444',
    icon: BombGlyph,
    component: Minesweeper,
  },
  {
    id: 'subway',
    name: '地铁跑酷',
    desc: '无限跑道，闪避列车',
    accent: '#a78bfa',
    icon: SubwayGlyph,
    component: SubwaySurfers,
  },
];

export default function GamesHub() {
  const [selected, setSelected] = useState<GameId | null>(null);
  const active = GAMES.find((g) => g.id === selected) ?? null;

  if (active) {
    const ActiveGame = active.component;
    return (
      <section className="games-hub" aria-label="游戏专区">
        <div className="game-stage">
          <div className="game-stage-head">
            <button
              type="button"
              className="btn btn-quiet game-back"
              onClick={() => setSelected(null)}
            >
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M15 18l-6-6 6-6" />
              </svg>
              返回游戏专区
            </button>
            <span className="game-stage-title" style={{ color: active.accent }}>{active.name}</span>
          </div>
          <div className="game-stage-body" style={{ ['--accent' as string]: active.accent } as React.CSSProperties}>
            <ActiveGame onExit={() => setSelected(null)} />
          </div>
        </div>
      </section>
    );
  }

  return (
    <section className="games-hub" aria-label="游戏专区">
      <div className="games-hub-inner">
        <header className="games-hub-head">
          <span className="games-hub-kicker">
            <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M6 12h4l2-3 2 6 2-3h4" />
              <rect x="2" y="6" width="20" height="12" rx="6" />
            </svg>
            游戏专区
          </span>
          <h1 className="games-hub-title">挑一个，放松一下</h1>
          <p className="games-hub-sub">纯前端小游戏，无需后端，随时开玩。</p>
        </header>

        <div className="games-grid">
          {GAMES.map((g) => (
            <button
              type="button"
              key={g.id}
              className="game-card"
              onClick={() => setSelected(g.id)}
              style={{ ['--accent' as string]: g.accent } as React.CSSProperties}
            >
              <span className="game-card-icon" aria-hidden="true">{g.icon}</span>
              <span className="game-card-name">{g.name}</span>
              <span className="game-card-desc">{g.desc}</span>
              <span className="game-card-cta">开始游戏 →</span>
            </button>
          ))}
        </div>
      </div>
    </section>
  );
}
