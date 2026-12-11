import { useEffect, useRef, useState } from 'react';
import './Snake.css';

const GRID = 20; // cells per side
const CELL_COUNT = GRID * GRID;
const TICK_MS = 110; // movement speed
const BEST_KEY = 'snake_best';

type Vec = { x: number; y: number };

function randomFreeCell(snake: Vec[]): Vec {
  const occupied = new Set(snake.map((s) => s.y * GRID + s.x));
  let cell: Vec;
  do {
    const idx = Math.floor(Math.random() * CELL_COUNT);
    cell = { x: idx % GRID, y: Math.floor(idx / GRID) };
  } while (occupied.has(cell.y * GRID + cell.x));
  return cell;
}

function roundRect(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number,
): void {
  const rr = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + rr, y);
  ctx.arcTo(x + w, y, x + w, y + h, rr);
  ctx.arcTo(x + w, y + h, x, y + h, rr);
  ctx.arcTo(x, y + h, x, y, rr);
  ctx.arcTo(x, y, x + w, y, rr);
  ctx.closePath();
}

function drawGlowCell(
  ctx: CanvasRenderingContext2D,
  px: number,
  py: number,
  cell: number,
  color: string,
): void {
  const pad = cell * 0.08;
  ctx.save();
  ctx.shadowColor = color;
  ctx.shadowBlur = cell * 0.6;
  ctx.fillStyle = color;
  roundRect(ctx, px + pad, py + pad, cell - pad * 2, cell - pad * 2, cell * 0.2);
  ctx.fill();
  ctx.restore();
}

export default function Snake(props: { onExit?: () => void }) {
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  const [score, setScore] = useState(0);
  const [best, setBest] = useState<number>(() => {
    const v = Number(localStorage.getItem(BEST_KEY));
    return Number.isFinite(v) && v > 0 ? v : 0;
  });
  const [gameOver, setGameOver] = useState(false);
  const [runId, setRunId] = useState(0);

  // Mutable game state kept in refs so the loop never depends on stale closures.
  const snakeRef = useRef<Vec[]>([]);
  const dirRef = useRef<Vec>({ x: 1, y: 0 });
  const nextDirRef = useRef<Vec>({ x: 1, y: 0 });
  const foodRef = useRef<Vec>({ x: 10, y: 10 });
  const scoreRef = useRef(0);
  const overRef = useRef(false);

  useEffect(() => {
    const canvas = canvasRef.current;
    const wrap = wrapRef.current;
    if (!canvas || !wrap) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    // Fresh state for this run.
    const startSnake: Vec[] = [
      { x: 8, y: 10 },
      { x: 7, y: 10 },
      { x: 6, y: 10 },
    ];
    snakeRef.current = startSnake;
    dirRef.current = { x: 1, y: 0 };
    nextDirRef.current = { x: 1, y: 0 };
    scoreRef.current = 0;
    overRef.current = false;
    foodRef.current = randomFreeCell(startSnake);
    setScore(0);
    setGameOver(false);

    let size = wrap.clientWidth;

    const setupCanvas = () => {
      const dpr = window.devicePixelRatio || 1;
      size = wrap.clientWidth;
      canvas.width = Math.round(size * dpr);
      canvas.height = Math.round(size * dpr);
      canvas.style.width = `${size}px`;
      canvas.style.height = `${size}px`;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };

    const render = () => {
      const cell = size / GRID;
      ctx.fillStyle = '#05060f';
      ctx.fillRect(0, 0, size, size);

      // Neon grid lines.
      ctx.strokeStyle = 'rgba(34,211,238,0.08)';
      ctx.lineWidth = 1;
      for (let i = 1; i < GRID; i++) {
        ctx.beginPath();
        ctx.moveTo(i * cell, 0);
        ctx.lineTo(i * cell, size);
        ctx.stroke();
        ctx.beginPath();
        ctx.moveTo(0, i * cell);
        ctx.lineTo(size, i * cell);
        ctx.stroke();
      }

      // Food (magenta glow).
      const f = foodRef.current;
      drawGlowCell(ctx, f.x * cell, f.y * cell, cell, '#f0abfc');

      // Snake: head cyan fading to magenta tail.
      const snake = snakeRef.current;
      const last = Math.max(snake.length - 1, 1);
      snake.forEach((s, i) => {
        const hue = 185 + (i / last) * 105;
        drawGlowCell(ctx, s.x * cell, s.y * cell, cell, `hsl(${hue}, 100%, 62%)`);
      });
    };

    const endGame = () => {
      overRef.current = true;
      if (scoreRef.current > best) {
        setBest(scoreRef.current);
        localStorage.setItem(BEST_KEY, String(scoreRef.current));
      }
      setGameOver(true);
      window.clearInterval(intervalId);
    };

    const tick = () => {
      if (overRef.current) return;
      const snake = snakeRef.current;
      dirRef.current = nextDirRef.current;
      const head = snake[0];
      const nx = head.x + dirRef.current.x;
      const ny = head.y + dirRef.current.y;

      if (nx < 0 || ny < 0 || nx >= GRID || ny >= GRID) {
        endGame();
        return;
      }

      const willEat = nx === foodRef.current.x && ny === foodRef.current.y;
      const body = willEat ? snake : snake.slice(0, -1);
      if (body.some((s) => s.x === nx && s.y === ny)) {
        endGame();
        return;
      }

      const newSnake = [{ x: nx, y: ny }, ...snake];
      if (willEat) {
        scoreRef.current += 10;
        setScore(scoreRef.current);
        foodRef.current = randomFreeCell(newSnake);
        if (scoreRef.current > best) {
          setBest(scoreRef.current);
          localStorage.setItem(BEST_KEY, String(scoreRef.current));
        }
      } else {
        newSnake.pop();
      }
      snakeRef.current = newSnake;
      render();
    };

    const onKey = (e: KeyboardEvent) => {
      const k = e.key.toLowerCase();
      let nd: Vec | null = null;
      if (k === 'arrowup' || k === 'w') nd = { x: 0, y: -1 };
      else if (k === 'arrowdown' || k === 's') nd = { x: 0, y: 1 };
      else if (k === 'arrowleft' || k === 'a') nd = { x: -1, y: 0 };
      else if (k === 'arrowright' || k === 'd') nd = { x: 1, y: 0 };
      if (!nd) return;
      e.preventDefault(); // stop page scroll
      // Prevent 180° reversal.
      if (nd.x === -dirRef.current.x && nd.y === -dirRef.current.y) return;
      nextDirRef.current = nd;
    };

    setupCanvas();
    render();
    const intervalId = window.setInterval(tick, TICK_MS);
    window.addEventListener('keydown', onKey);
    const ro = new ResizeObserver(() => {
      setupCanvas();
      render();
    });
    ro.observe(wrap);

    return () => {
      window.clearInterval(intervalId);
      window.removeEventListener('keydown', onKey);
      ro.disconnect();
    };
    // runId retriggers a clean restart on demand.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId]);

  const restart = () => setRunId((r) => r + 1);

  return (
    <div className="snake-root">
      <div className="snake-bar">
        <button type="button" className="snake-btn" onClick={() => props.onExit?.()}>
          返回
        </button>
        <h1 className="snake-title">贪吃蛇</h1>
        <div className="snake-scores">
          <span>
            分数 <b>{score}</b>
          </span>
          <span>
            最高 <b>{best}</b>
          </span>
        </div>
      </div>

      <div className="snake-stage" ref={wrapRef}>
        <canvas ref={canvasRef} className="snake-canvas" />
        {gameOver && (
          <div className="snake-overlay">
            <h2>游戏结束</h2>
            <div className="snake-final">本局分数：{score} · 最高：{best}</div>
            <button type="button" className="snake-btn snake-restart" onClick={restart}>
              重新开始
            </button>
          </div>
        )}
      </div>

      <p className="snake-hint">方向键 / WASD 控制 · 吃到霓虹食物得分 · 撞墙或撞到自己即结束</p>
    </div>
  );
}
