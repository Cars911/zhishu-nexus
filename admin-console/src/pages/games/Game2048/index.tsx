import { useCallback, useEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import './Game2048.css';

/* ---------- types ---------- */

type Dir = 'up' | 'down' | 'left' | 'right';

interface Tile {
  id: number;
  value: number;
  row: number;
  col: number;
  prevRow: number;
  prevCol: number;
  isNew: boolean;
  merged: boolean;
  removed: boolean;
}

const SIZE = 4;
const WIN_VALUE = 2048;
const BEST_KEY = 'game2048_best';

/* ---------- helpers ---------- */

function emptyGrid(): (Tile | null)[][] {
  return Array.from({ length: SIZE }, () => Array.from({ length: SIZE }, () => null));
}

function buildGrid(tiles: Tile[]): (Tile | null)[][] {
  const grid = emptyGrid();
  for (const t of tiles) {
    if (!t.removed) grid[t.row][t.col] = t;
  }
  return grid;
}

function emptyCells(grid: (Tile | null)[][]): Array<{ r: number; c: number }> {
  const cells: Array<{ r: number; c: number }> = [];
  for (let r = 0; r < SIZE; r++) {
    for (let c = 0; c < SIZE; c++) {
      if (!grid[r][c]) cells.push({ r, c });
    }
  }
  return cells;
}

function getLines(dir: Dir): Array<Array<{ r: number; c: number }>> {
  const lines: Array<Array<{ r: number; c: number }>> = [];
  for (let i = 0; i < SIZE; i++) {
    const line: Array<{ r: number; c: number }> = [];
    for (let j = 0; j < SIZE; j++) {
      let r: number;
      let c: number;
      if (dir === 'left') { r = i; c = j; }
      else if (dir === 'right') { r = i; c = SIZE - 1 - j; }
      else if (dir === 'up') { r = j; c = i; }
      else { r = SIZE - 1 - j; c = i; }
      line.push({ r, c });
    }
    lines.push(line);
  }
  return lines;
}

interface MoveResult {
  tiles: Tile[];
  gained: number;
  moved: boolean;
  newTile: Tile | null;
}

function computeMove(input: Tile[], dir: Dir, nextId: () => number): MoveResult {
  // Snapshot previous positions for slide animation; reset transient flags.
  const working: Tile[] = input.map((t) => ({
    ...t,
    prevRow: t.row,
    prevCol: t.col,
    isNew: false,
    merged: false,
    removed: false,
  }));

  const occupied = new Map<string, Tile>();
  for (const t of working) occupied.set(`${t.row},${t.col}`, t);

  const lines = getLines(dir);
  let gained = 0;
  let moved = false;
  const survivors: Tile[] = [];
  const ghosts: Tile[] = [];

  for (const line of lines) {
    const seq: Tile[] = [];
    for (const cell of line) {
      const t = occupied.get(`${cell.r},${cell.c}`);
      if (t) seq.push(t);
    }

    const result: Tile[] = [];
    for (const t of seq) {
      const last = result[result.length - 1];
      if (last && last.value === t.value && !last.merged) {
        last.value *= 2;
        last.merged = true;
        gained += last.value;
        const target = line[result.length - 1];
        t.row = target.r;
        t.col = target.c;
        t.removed = true;
        ghosts.push(t);
        moved = true;
      } else {
        result.push(t);
      }
    }

    for (let i = 0; i < result.length; i++) {
      const cell = line[i];
      const t = result[i];
      if (t.row !== cell.r || t.col !== cell.c) moved = true;
      t.row = cell.r;
      t.col = cell.c;
      survivors.push(t);
    }
  }

  const grid = emptyGrid();
  for (const t of survivors) grid[t.row][t.col] = t;
  const empties = emptyCells(grid);
  let newTile: Tile | null = null;
  if (moved && empties.length > 0) {
    const spot = empties[Math.floor(Math.random() * empties.length)];
    newTile = {
      id: nextId(),
      value: Math.random() < 0.9 ? 2 : 4,
      row: spot.r,
      col: spot.c,
      prevRow: spot.r,
      prevCol: spot.c,
      isNew: true,
      merged: false,
      removed: false,
    };
  }

  return { tiles: [...survivors, ...ghosts], gained, moved, newTile };
}

function hasMoves(tiles: Tile[]): boolean {
  const grid = buildGrid(tiles);
  for (let r = 0; r < SIZE; r++) {
    for (let c = 0; c < SIZE; c++) {
      const t = grid[r][c];
      if (!t) return true;
      if (c + 1 < SIZE && grid[r][c + 1]?.value === t.value) return true;
      if (r + 1 < SIZE && grid[r + 1][c]?.value === t.value) return true;
    }
  }
  return false;
}

function classForValue(value: number): string {
  return value <= WIN_VALUE ? `tile-${value}` : 'tile-super';
}

function initialTiles(startId: { v: number }): Tile[] {
  const tiles: Tile[] = [];
  const empties: Array<{ r: number; c: number }> = [];
  for (let r = 0; r < SIZE; r++) {
    for (let c = 0; c < SIZE; c++) empties.push({ r, c });
  }
  for (let i = 0; i < 2; i++) {
    const idx = Math.floor(Math.random() * empties.length);
    const spot = empties.splice(idx, 1)[0];
    tiles.push({
      id: startId.v++,
      value: Math.random() < 0.9 ? 2 : 4,
      row: spot.r,
      col: spot.c,
      prevRow: spot.r,
      prevCol: spot.c,
      isNew: true,
      merged: false,
      removed: false,
    });
  }
  return tiles;
}

function loadBest(): number {
  try {
    const raw = localStorage.getItem(BEST_KEY);
    const n = raw ? Number(raw) : 0;
    return Number.isFinite(n) ? n : 0;
  } catch {
    return 0;
  }
}

/* ---------- component ---------- */

export default function Game2048(props: { onExit?: () => void }) {
  // 初始两枚方块的 id 是 1、2；下一次新方块从 3 开始，避免渲染期读 ref。
  const idRef = useRef({ v: 3 });
  const [tiles, setTiles] = useState<Tile[]>(() => initialTiles({ v: 1 }));
  const [score, setScore] = useState(0);
  const [best, setBest] = useState<number>(() => loadBest());
  const [won, setWon] = useState(false);
  const [keepPlaying, setKeepPlaying] = useState(false);
  const [gameOver, setGameOver] = useState(false);

  // Remove transient "ghost" tiles (the ones that merged away) after the slide.
  useEffect(() => {
    if (!tiles.some((t) => t.removed)) return;
    const tmr = window.setTimeout(() => {
      setTiles((ts) => (ts.some((t) => t.removed) ? ts.filter((t) => !t.removed) : ts));
    }, 160);
    return () => window.clearTimeout(tmr);
  }, [tiles]);

  const reset = () => {
    idRef.current = { v: 1 };
    setTiles(initialTiles(idRef.current));
    setScore(0);
    setWon(false);
    setKeepPlaying(false);
    setGameOver(false);
  };

  const doMove = useCallback((dir: Dir) => {
    if (gameOver) return;
    if (won && !keepPlaying) return;

    const { tiles: next, gained, moved, newTile } = computeMove(tiles, dir, () => idRef.current.v++);
    if (!moved) return;

    const finalTiles = newTile ? [...next, newTile] : next;
    setTiles(finalTiles);

    if (gained > 0) {
      const ns = score + gained;
      setScore(ns);
      if (ns > best) {
        setBest(ns);
        try {
          localStorage.setItem(BEST_KEY, String(ns));
        } catch {
          /* ignore storage errors */
        }
      }
    }

    if (!won && finalTiles.some((t) => t.value >= WIN_VALUE)) {
      setWon(true);
    }
    if (!hasMoves(finalTiles)) {
      setGameOver(true);
    }
  }, [tiles, score, best, won, keepPlaying, gameOver]);

  useEffect(() => {
    const onKey = (e: globalThis.KeyboardEvent) => {
      let dir: Dir | null = null;
      switch (e.key) {
        case 'ArrowUp':
        case 'w':
        case 'W':
          dir = 'up';
          break;
        case 'ArrowDown':
        case 's':
        case 'S':
          dir = 'down';
          break;
        case 'ArrowLeft':
        case 'a':
        case 'A':
          dir = 'left';
          break;
        case 'ArrowRight':
        case 'd':
        case 'D':
          dir = 'right';
          break;
        default:
          return;
      }
      e.preventDefault();
      doMove(dir);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [doMove]);

  const handleNewGame = () => {
    reset();
  };
  const handleKeepPlaying = () => {
    setKeepPlaying(true);
  };

  const showWin = won && !keepPlaying;

  return (
    <div className="g2048">
      <div className="g2048-top">
        <button type="button" className="g2048-back" onClick={() => props.onExit?.()}>
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M15 18l-6-6 6-6" />
          </svg>
          返回
        </button>
        <div className="g2048-title">2048</div>
        <button type="button" className="g2048-new" onClick={handleNewGame}>
          新游戏
        </button>
      </div>

      <div className="g2048-scores">
        <div className="g2048-score-box">
          <span className="g2048-score-label">得分</span>
          <span className="g2048-score-value">{score}</span>
        </div>
        <div className="g2048-score-box">
          <span className="g2048-score-label">最高</span>
          <span className="g2048-score-value">{best}</span>
        </div>
      </div>

      <p className="g2048-hint">方向键或 WASD 移动方块，相同数字合并。</p>

      <div className="g2048-board" style={{ ['--gap' as string]: '12px' } as CSSProperties}>
        <div className="g2048-grid-bg" aria-hidden="true">
          {Array.from({ length: SIZE * SIZE }, (_, i) => (
            <div className="g2048-cell" key={i} />
          ))}
        </div>

        <div className="g2048-tiles">
          {tiles.map((t) => (
            <div
              key={t.id}
              className={
                'g2048-tile' +
                (t.isNew ? ' g2048-tile-new' : '') +
                (t.merged ? ' g2048-tile-merged' : '') +
                (t.removed ? ' g2048-tile-ghost' : '')
              }
              style={{ ['--row' as string]: t.row, ['--col' as string]: t.col } as CSSProperties}
            >
              <div className={'g2048-tile-inner ' + classForValue(t.value)}>{t.value}</div>
            </div>
          ))}
        </div>

        {showWin && (
          <div className="g2048-overlay">
            <div className="g2048-overlay-card">
              <h2>你赢了！</h2>
              <div className="g2048-overlay-btns">
                <button type="button" className="g2048-btn g2048-btn-primary" onClick={handleKeepPlaying}>
                  继续
                </button>
                <button type="button" className="g2048-btn" onClick={handleNewGame}>
                  重新开始
                </button>
              </div>
            </div>
          </div>
        )}

        {gameOver && (
          <div className="g2048-overlay">
            <div className="g2048-overlay-card">
              <h2>游戏结束</h2>
              <p>最终得分 {score}</p>
              <div className="g2048-overlay-btns">
                <button type="button" className="g2048-btn g2048-btn-primary" onClick={handleNewGame}>
                  重新开始
                </button>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
