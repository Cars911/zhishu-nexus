import { useState, useEffect, useCallback } from 'react';
import type { CSSProperties, ReactNode } from 'react';
import './Minesweeper.css';

interface Cell {
  mine: boolean;
  revealed: boolean;
  flagged: boolean;
  adjacent: number;
  /** 触雷（导致失败）的那个雷格，用于高亮 */
  triggered: boolean;
}

interface Difficulty {
  id: string;
  name: string;
  rows: number;
  cols: number;
  mines: number;
}

const DIFFICULTIES: Difficulty[] = [
  { id: 'beginner', name: '初级', rows: 9, cols: 9, mines: 10 },
  { id: 'intermediate', name: '中级', rows: 16, cols: 16, mines: 40 },
  { id: 'expert', name: '高级', rows: 16, cols: 30, mines: 99 },
];

type GameStatus = 'ready' | 'playing' | 'won' | 'lost';

const FlagIcon = () => (
  <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M6 21V4h11l-2 3 2 3H6" />
  </svg>
);

const BombIcon = () => (
  <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <circle cx="11" cy="13" r="6" />
    <path d="M16 8l3-3M19 5l1.5-1.5M16 11l-2 2" />
  </svg>
);

type FaceMood = 'smile' | 'cool' | 'dead';
const FaceIcon = ({ mood }: { mood: FaceMood }) => {
  if (mood === 'cool') {
    return (
      <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <circle cx="12" cy="12" r="9" />
        <path d="M8 10h3M13 10h3" />
        <path d="M8 15h8" />
      </svg>
    );
  }
  if (mood === 'dead') {
    return (
      <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <circle cx="12" cy="12" r="9" />
        <path d="M8 8l2 2M10 8l-2 2M14 8l2 2M16 8l-2 2" />
        <path d="M8 16h8" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="9" />
      <circle cx="9" cy="10" r="0.8" fill="currentColor" stroke="none" />
      <circle cx="15" cy="10" r="0.8" fill="currentColor" stroke="none" />
      <path d="M8 15a4 4 0 0 0 8 0" />
    </svg>
  );
};

const NEIGHBOR_OFFSETS: ReadonlyArray<readonly [number, number]> = [
  [-1, -1], [-1, 0], [-1, 1],
  [0, -1], [0, 1],
  [1, -1], [1, 0], [1, 1],
];

function neighbors(r: number, c: number, rows: number, cols: number): Array<[number, number]> {
  const out: Array<[number, number]> = [];
  for (const [dr, dc] of NEIGHBOR_OFFSETS) {
    const nr = r + dr;
    const nc = c + dc;
    if (nr >= 0 && nr < rows && nc >= 0 && nc < cols) out.push([nr, nc]);
  }
  return out;
}

/** 首次点击安全区：点击格及其 8 邻居都不能布雷 */
function safeZone(r: number, c: number, rows: number, cols: number): Set<number> {
  const safe = new Set<number>();
  safe.add(r * cols + c);
  for (const [nr, nc] of neighbors(r, c, rows, cols)) {
    safe.add(nr * cols + nc);
  }
  return safe;
}

function createEmptyBoard(rows: number, cols: number): Cell[][] {
  return Array.from({ length: rows }, () =>
    Array.from({ length: cols }, () => ({
      mine: false,
      revealed: false,
      flagged: false,
      adjacent: 0,
      triggered: false,
    })),
  );
}

function placeMines(board: Cell[][], rows: number, cols: number, mines: number, safe: Set<number>): void {
  const total = rows * cols;
  let placed = 0;
  while (placed < mines) {
    const idx = Math.floor(Math.random() * total);
    if (safe.has(idx)) continue;
    const r = Math.floor(idx / cols);
    const c = idx % cols;
    if (board[r][c].mine) continue;
    board[r][c].mine = true;
    placed += 1;
  }
  for (let r = 0; r < rows; r += 1) {
    for (let c = 0; c < cols; c += 1) {
      if (board[r][c].mine) continue;
      let count = 0;
      for (const [nr, nc] of neighbors(r, c, rows, cols)) {
        if (board[nr][nc].mine) count += 1;
      }
      board[r][c].adjacent = count;
    }
  }
}

/** 揭示一格；踩雷返回 true。0 邻格会洪水填充其连通区域及边界。 */
function revealCell(board: Cell[][], rows: number, cols: number, sr: number, sc: number): boolean {
  const start = board[sr][sc];
  if (start.revealed || start.flagged) return false;
  if (start.mine) {
    start.revealed = true;
    start.triggered = true;
    return true;
  }
  const stack: Array<[number, number]> = [[sr, sc]];
  while (stack.length > 0) {
    const [r, c] = stack.pop() as [number, number];
    const cell = board[r][c];
    if (cell.revealed || cell.flagged || cell.mine) continue;
    cell.revealed = true;
    if (cell.adjacent === 0) {
      for (const [nr, nc] of neighbors(r, c, rows, cols)) {
        if (!board[nr][nc].revealed && !board[nr][nc].flagged) {
          stack.push([nr, nc]);
        }
      }
    }
  }
  return false;
}

function isWin(board: Cell[][], rows: number, cols: number, mines: number): boolean {
  const total = rows * cols;
  let revealedNonMine = 0;
  for (let r = 0; r < rows; r += 1) {
    for (let c = 0; c < cols; c += 1) {
      if (board[r][c].revealed && !board[r][c].mine) revealedNonMine += 1;
    }
  }
  return revealedNonMine === total - mines;
}

function pad3(n: number): string {
  const clamped = Math.max(0, Math.min(999, n));
  return clamped.toString().padStart(3, '0');
}

const NUMBER_COLORS: Record<number, string> = {
  1: '#2563eb',
  2: '#16a34a',
  3: '#dc2626',
  4: '#1e3a8a',
  5: '#b91c1c',
  6: '#0891b2',
  7: '#111827',
  8: '#6b7280',
};

export default function Minesweeper(props: { onExit?: () => void }) {
  const [diffId, setDiffId] = useState<string>('beginner');
  const current = DIFFICULTIES.find((d) => d.id === diffId) ?? DIFFICULTIES[0];

  const [board, setBoard] = useState<Cell[][]>(() => createEmptyBoard(current.rows, current.cols));
  const [status, setStatus] = useState<GameStatus>('ready');
  const [time, setTime] = useState<number>(0);

  const reset = useCallback(() => {
    setBoard(createEmptyBoard(current.rows, current.cols));
    setStatus('ready');
    setTime(0);
  }, [current.rows, current.cols]);

  // 切换难度 / 首次挂载时重置棋盘（StrictMode 下可能执行两次，但重置是幂等的）
  useEffect(() => {
    reset();
  }, [reset]);

  // 计时器：仅在进行中时计数，结束时停止并清理
  useEffect(() => {
    if (status !== 'playing') return;
    const id = window.setInterval(() => setTime((t) => t + 1), 1000);
    return () => window.clearInterval(id);
  }, [status]);

  const handleReveal = (r: number, c: number): void => {
    if (status === 'won' || status === 'lost') return;
    const target = board[r][c];
    if (target.revealed || target.flagged) return;

    const working = board.map((row) => row.map((cell) => ({ ...cell })));
    let firstClick = false;

    if (status === 'ready') {
      const safe = safeZone(r, c, current.rows, current.cols);
      placeMines(working, current.rows, current.cols, current.mines, safe);
      firstClick = true;
    }

    const hitMine = revealCell(working, current.rows, current.cols, r, c);

    if (hitMine) {
      for (const row of working) {
        for (const cell of row) {
          if (cell.mine) cell.revealed = true;
        }
      }
      setBoard(working);
      setStatus('lost');
    } else if (isWin(working, current.rows, current.cols, current.mines)) {
      // 胜利时把所有雷标记为旗，作为视觉奖励
      for (const row of working) {
        for (const cell of row) {
          if (cell.mine) cell.flagged = true;
        }
      }
      setBoard(working);
      setStatus('won');
    } else {
      setBoard(working);
      if (firstClick) setStatus('playing');
    }
  };

  const toggleFlag = (r: number, c: number): void => {
    if (status === 'won' || status === 'lost') return;
    if (board[r][c].revealed) return;
    setBoard((prev) =>
      prev.map((row, ri) =>
        row.map((cell, ci) =>
          ri === r && ci === c ? { ...cell, flagged: !cell.flagged } : cell,
        ),
      ),
    );
  };

  const handleDifficultyChange = (id: string): void => {
    setDiffId(id);
  };

  const flagsPlaced = board.reduce(
    (acc, row) => acc + row.reduce((s, cell) => s + (cell.flagged ? 1 : 0), 0),
    0,
  );
  const mineCounter = current.mines - flagsPlaced;

  const face: Record<GameStatus, ReactNode> = {
    ready: <FaceIcon mood="smile" />,
    playing: <FaceIcon mood="smile" />,
    won: <FaceIcon mood="cool" />,
    lost: <FaceIcon mood="dead" />,
  };

  const boardStyle: CSSProperties = {
    gridTemplateColumns: `repeat(${current.cols}, var(--cell-size, 30px))`,
  };

  return (
    <div className="ms-root">
      <div className="ms-topbar">
        <button type="button" className="ms-back" onClick={() => props.onExit?.()}>
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M15 18l-6-6 6-6" />
          </svg>
          返回
        </button>
      </div>

      <div className="ms-panel">
        <div className="ms-controls">
          <div className="ms-selectors" role="group" aria-label="难度选择">
            {DIFFICULTIES.map((d) => (
              <button
                type="button"
                key={d.id}
                className={`ms-diff${d.id === diffId ? ' is-active' : ''}`}
                onClick={() => handleDifficultyChange(d.id)}
              >
                {d.name}
              </button>
            ))}
          </div>

          <button type="button" className="ms-restart" onClick={reset}>
            重新开始
          </button>
        </div>

        <div className="ms-hud">
          <span className="ms-counter ms-counter--mines" aria-label="剩余地雷数">
            <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <circle cx="11" cy="14" r="6" />
              <path d="M15.5 9.5 20 5M18 3.5h2.5V6" />
            </svg>
            {pad3(mineCounter)}
          </span>

          <button
            type="button"
            className={`ms-face ms-face--${status}`}
            onClick={reset}
            aria-label="重新开始"
          >
            {face[status]}
          </button>

          <span className="ms-counter ms-counter--time" aria-label="用时">
            <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <circle cx="12" cy="12" r="9" />
              <path d="M12 7v5l3 2" />
            </svg>
            {pad3(time)}
          </span>
        </div>

        <div className="ms-stage" role="grid" aria-label={`${current.name} 扫雷棋盘`}>
          <div className="ms-board" style={boardStyle}>
            {board.map((row, r) =>
              row.map((cell, c) => {
                const classes = ['ms-cell'];
                if (cell.revealed) classes.push('is-revealed');
                if (cell.triggered) classes.push('is-triggered');
                if (cell.flagged && !cell.revealed) classes.push('is-flagged');
                const content: ReactNode = !cell.revealed
                  ? cell.flagged
                    ? <FlagIcon />
                    : ''
                  : cell.mine
                    ? <BombIcon />
                    : cell.adjacent > 0
                      ? String(cell.adjacent)
                      : '';
                const numStyle: CSSProperties =
                  cell.revealed && !cell.mine && cell.adjacent > 0
                    ? { color: NUMBER_COLORS[cell.adjacent] }
                    : {};
                return (
                  <button
                    type="button"
                    key={`${r}-${c}`}
                    className={classes.join(' ')}
                    style={numStyle}
                    disabled={status === 'won' || status === 'lost'}
                    aria-label={`行${r + 1}列${c + 1}${cell.flagged ? ' 已插旗' : cell.revealed ? (cell.mine ? ' 地雷' : ` 数字${cell.adjacent}`) : ' 未揭开'}`}
                    onClick={() => handleReveal(r, c)}
                    onContextMenu={(e) => {
                      e.preventDefault();
                      toggleFlag(r, c);
                    }}
                  >
                    {content}
                  </button>
                );
              }),
            )}
          </div>
        </div>

        <p className="ms-tip">
          左键揭开 · 右键插旗 · 首次点击保证安全
        </p>
      </div>
    </div>
  );
}
