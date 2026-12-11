import { useEffect, useRef, useState } from 'react';
import './SubwaySurfers.css';

const LANES = 3;
const BEST_KEY = 'subway_best';
const JUMP_DUR = 0.62;
const ROLL_DUR = 0.5;

type ObstacleType = 'barrier' | 'train' | 'beam' | 'coin';
interface Obstacle {
  id: number;
  lane: number; // 0,1,2
  z: number; // 0 远 -> 1 玩家所在平面
  type: ObstacleType;
  checked: boolean;
}

type Phase = 'ready' | 'run' | 'over';

function lerp(a: number, b: number, t: number): number {
  return a + (b - a) * t;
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

export default function SubwaySurfers(props: { onExit?: () => void }) {
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  const [score, setScore] = useState(0);
  const [best, setBest] = useState<number>(() => {
    const v = Number(localStorage.getItem(BEST_KEY));
    return Number.isFinite(v) && v > 0 ? v : 0;
  });
  const [phase, setPhase] = useState<Phase>('ready');
  const [runId, setRunId] = useState(0);

  // 可变游戏状态放在 ref，避免循环引用到过期闭包
  const laneTargetRef = useRef(1);
  const laneVisualRef = useRef(1);
  const jumpTRef = useRef(JUMP_DUR); // >= DUR 表示未在跳
  const rollTRef = useRef(ROLL_DUR); // >= DUR 表示未在滑铲
  const obstaclesRef = useRef<Obstacle[]>([]);
  const speedRef = useRef(0.55);
  const distRef = useRef(0);
  const coinsRef = useRef(0);
  const spawnTimerRef = useRef(0);
  const overRef = useRef(false);
  const phaseRef = useRef<Phase>('ready');
  const idSeqRef = useRef(0);
  const runPhaseRef = useRef(0); // 跑步上下摆动相位
  const lastScoreRef = useRef(0);

  phaseRef.current = phase;

  useEffect(() => {
    const canvas = canvasRef.current;
    const wrap = wrapRef.current;
    if (!canvas || !wrap) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    let W = wrap.clientWidth || 1;
    let H = wrap.clientHeight || 1;

    const setupCanvas = () => {
      const dpr = window.devicePixelRatio || 1;
      W = wrap.clientWidth || 1;
      H = wrap.clientHeight || 1;
      canvas.width = Math.max(1, Math.round(W * dpr));
      canvas.height = Math.max(1, Math.round(H * dpr));
      canvas.style.width = `${W}px`;
      canvas.style.height = `${H}px`;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };

    // 伪 3D 投影：lane(0..2, 可为小数) + z(0远..1近) -> 屏幕坐标
    const proj = (lane: number, z: number) => {
      const yHor = H * 0.3;
      const yGnd = H * 0.92;
      const nearX = [W * 0.22, W * 0.5, W * 0.78];
      const farX = [W * 0.43, W * 0.5, W * 0.57];
      const l = Math.max(0, Math.min(LANES - 1, lane));
      const li = Math.floor(l);
      const hi = Math.min(LANES - 1, li + 1);
      const f = l - li;
      const nx = lerp(nearX[li], nearX[hi], f);
      const fx = lerp(farX[li], farX[hi], f);
      const x = lerp(fx, nx, z);
      const y = lerp(yHor, yGnd, z);
      const scale = lerp(0.28, 1.0, z);
      return { x, y, scale };
    };

    const isJumping = () => jumpTRef.current < JUMP_DUR;
    const isRolling = () => rollTRef.current < ROLL_DUR;

    const reset = () => {
      laneTargetRef.current = 1;
      laneVisualRef.current = 1;
      jumpTRef.current = JUMP_DUR;
      rollTRef.current = ROLL_DUR;
      obstaclesRef.current = [];
      speedRef.current = 0.55;
      distRef.current = 0;
      coinsRef.current = 0;
      spawnTimerRef.current = 0.6;
      overRef.current = false;
      runPhaseRef.current = 0;
      lastScoreRef.current = 0;
      setScore(0);
    };

    const spawnWave = () => {
      // 随机封 1~2 条轨道，至少留 1 条空轨道保证可生还
      const order = [0, 1, 2].sort(() => Math.random() - 0.5);
      const blockCount = Math.random() < 0.45 ? 2 : 1;
      const types: ObstacleType[] = ['barrier', 'train', 'beam'];
      order.slice(0, blockCount).forEach((lane) => {
        const type = types[Math.floor(Math.random() * types.length)];
        obstaclesRef.current.push({ id: idSeqRef.current++, lane, z: 0.02, type, checked: false });
      });
      // 空轨道里随机撒金币
      order.slice(blockCount).forEach((lane) => {
        if (Math.random() < 0.6) {
          obstaclesRef.current.push({ id: idSeqRef.current++, lane, z: 0.02, type: 'coin', checked: false });
        }
      });
    };

    const endGame = () => {
      overRef.current = true;
      const finalScore = Math.floor(distRef.current) + coinsRef.current * 5;
      if (finalScore > best) {
        setBest(finalScore);
        localStorage.setItem(BEST_KEY, String(finalScore));
      }
      setScore(finalScore);
      setPhase('over');
    };

    const update = (dt: number) => {
      speedRef.current = Math.min(1.5, speedRef.current + dt * 0.02);
      const sp = speedRef.current;
      laneVisualRef.current += (laneTargetRef.current - laneVisualRef.current) * Math.min(1, dt * 12);
      if (isJumping()) jumpTRef.current += dt;
      if (isRolling()) rollTRef.current += dt;
      runPhaseRef.current += dt * 10;
      distRef.current += sp * dt * 12;

      spawnTimerRef.current -= dt;
      if (spawnTimerRef.current <= 0) {
        spawnWave();
        spawnTimerRef.current = Math.max(0.55, 1.15 - distRef.current * 0.0008);
      }

      const obs = obstaclesRef.current;
      for (let i = obs.length - 1; i >= 0; i--) {
        const o = obs[i];
        const prevZ = o.z;
        o.z += sp * dt;
        if (!o.checked && prevZ < 1 && o.z >= 1) {
          o.checked = true;
          if (o.type === 'coin') {
            if (Math.abs(laneVisualRef.current - o.lane) < 0.6) coinsRef.current += 1;
          } else if (Math.abs(laneVisualRef.current - o.lane) < 0.6) {
            if (o.type === 'train') endGame();
            else if (o.type === 'barrier' && !isJumping()) endGame();
            else if (o.type === 'beam' && !isRolling()) endGame();
          }
        }
        if (o.z > 1.15) obs.splice(i, 1);
      }

      const newScore = Math.floor(distRef.current) + coinsRef.current * 5;
      if (newScore !== lastScoreRef.current) {
        lastScoreRef.current = newScore;
        setScore(newScore);
      }
    };

    const drawBackground = () => {
      const g = ctx.createLinearGradient(0, 0, 0, H);
      g.addColorStop(0, '#0b1026');
      g.addColorStop(0.45, '#1a1140');
      g.addColorStop(1, '#2a1a4a');
      ctx.fillStyle = g;
      ctx.fillRect(0, 0, W, H);
      const sx = W / 2;
      const sy = H * 0.22;
      const rg = ctx.createRadialGradient(sx, sy, 4, sx, sy, H * 0.3);
      rg.addColorStop(0, 'rgba(255,120,200,0.5)');
      rg.addColorStop(1, 'rgba(255,120,200,0)');
      ctx.fillStyle = rg;
      ctx.fillRect(0, 0, W, H);
    };

    const drawTrack = () => {
      const yHor = H * 0.3;
      const yGnd = H * 0.92;
      const fl = proj(0, 0).x;
      const fr = proj(2, 0).x;
      const nl = proj(0, 1).x;
      const nr = proj(2, 1).x;
      ctx.fillStyle = '#0e1430';
      ctx.beginPath();
      ctx.moveTo(fl, yHor);
      ctx.lineTo(fr, yHor);
      ctx.lineTo(nr, yGnd);
      ctx.lineTo(nl, yGnd);
      ctx.closePath();
      ctx.fill();

      ctx.strokeStyle = 'rgba(34,211,238,0.7)';
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(fl, yHor);
      ctx.lineTo(nl, yGnd);
      ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(fr, yHor);
      ctx.lineTo(nr, yGnd);
      ctx.stroke();

      ctx.strokeStyle = 'rgba(120,140,255,0.25)';
      ctx.lineWidth = 1;
      for (const div of [0.5, 1.5]) {
        const a = proj(div, 0);
        const b = proj(div, 1);
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
        ctx.stroke();
      }

      ctx.strokeStyle = 'rgba(120,140,255,0.16)';
      const off = (distRef.current * 0.5) % 1;
      for (let k = 0; k < 12; k++) {
        const z = (k / 12 + off) % 1;
        const a = proj(0, z);
        const b = proj(2, z);
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
        ctx.stroke();
      }
    };

    const drawObstacle = (o: Obstacle) => {
      const p = proj(o.lane, o.z);
      const s = p.scale;
      const baseY = p.y;
      if (o.type === 'coin') {
        const r = 10 * s + 4;
        ctx.save();
        ctx.shadowColor = '#fbbf24';
        ctx.shadowBlur = 12 * s;
        ctx.fillStyle = '#fbbf24';
        ctx.beginPath();
        ctx.arc(p.x, baseY - 18 * s, r, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
        return;
      }
      if (o.type === 'barrier') {
        const w = 46 * s;
        const h = 26 * s;
        ctx.save();
        ctx.shadowColor = '#fb923c';
        ctx.shadowBlur = 14 * s;
        ctx.fillStyle = '#fb923c';
        ctx.fillRect(p.x - w / 2, baseY - h, w, h);
        ctx.restore();
      } else if (o.type === 'train') {
        const w = 56 * s;
        const h = 120 * s;
        ctx.save();
        ctx.shadowColor = '#f43f5e';
        ctx.shadowBlur = 16 * s;
        ctx.fillStyle = '#f43f5e';
        ctx.fillRect(p.x - w / 2, baseY - h, w, h);
        ctx.fillStyle = 'rgba(255,255,255,0.15)';
        ctx.fillRect(p.x - w / 2, baseY - h, w, h * 0.12);
        ctx.restore();
      } else if (o.type === 'beam') {
        const w = 60 * s;
        const h = 12 * s;
        const yb = baseY - 96 * s;
        ctx.save();
        ctx.shadowColor = '#fde047';
        ctx.shadowBlur = 14 * s;
        ctx.fillStyle = '#fde047';
        ctx.fillRect(p.x - w / 2, yb, w, h);
        ctx.restore();
        ctx.strokeStyle = 'rgba(253,224,71,0.5)';
        ctx.lineWidth = 3 * s;
        ctx.beginPath();
        ctx.moveTo(p.x - w / 2, yb);
        ctx.lineTo(p.x - w / 2, baseY);
        ctx.stroke();
        ctx.beginPath();
        ctx.moveTo(p.x + w / 2, yb);
        ctx.lineTo(p.x + w / 2, baseY);
        ctx.stroke();
      }
    };

    const drawPlayer = () => {
      const p = proj(laneVisualRef.current, 1);
      const s = p.scale;
      let yOff = 0;
      if (isJumping()) {
        const t = jumpTRef.current / JUMP_DUR;
        yOff = -Math.sin(Math.PI * t) * (H * 0.16);
      }
      const bob = !isJumping() && !isRolling() ? Math.sin(runPhaseRef.current) * 4 : 0;
      const baseY = p.y + yOff + bob;

      ctx.save();
      ctx.fillStyle = 'rgba(0,0,0,0.35)';
      ctx.beginPath();
      ctx.ellipse(p.x, p.y + 6, 22 * s, 7 * s, 0, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();

      const bw = 30 * s;
      const bh = isRolling() ? 22 * s : 52 * s;
      const topY = baseY - bh;
      ctx.save();
      ctx.shadowColor = '#22d3ee';
      ctx.shadowBlur = 18 * s;
      const grad = ctx.createLinearGradient(p.x, topY, p.x, baseY);
      grad.addColorStop(0, '#67e8f9');
      grad.addColorStop(1, '#0ea5e9');
      ctx.fillStyle = grad;
      roundRect(ctx, p.x - bw / 2, topY, bw, bh, 10 * s);
      ctx.fill();
      if (!isRolling()) {
        ctx.fillStyle = '#e0f2fe';
        ctx.beginPath();
        ctx.arc(p.x, topY - 12 * s, 12 * s, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.restore();
    };

    const render = () => {
      drawBackground();
      drawTrack();
      const obs = [...obstaclesRef.current].sort((a, b) => a.z - b.z);
      obs.forEach(drawObstacle);
      drawPlayer();
    };

    const onKey = (e: KeyboardEvent) => {
      const k = e.key.toLowerCase();
      if (phaseRef.current !== 'run') {
        if (k === 'enter' || k === ' ') {
          e.preventDefault();
          restart();
        }
        return;
      }
      if (k === 'arrowleft' || k === 'a') {
        laneTargetRef.current = Math.max(0, laneTargetRef.current - 1);
        e.preventDefault();
      } else if (k === 'arrowright' || k === 'd') {
        laneTargetRef.current = Math.min(LANES - 1, laneTargetRef.current + 1);
        e.preventDefault();
      } else if (k === 'arrowup' || k === 'w' || k === ' ') {
        if (!isJumping()) jumpTRef.current = 0;
        e.preventDefault();
      } else if (k === 'arrowdown' || k === 's') {
        if (!isRolling()) rollTRef.current = 0;
        e.preventDefault();
      }
    };

    setupCanvas();
    reset();
    render();

    let raf = 0;
    let last = performance.now();
    const loop = (t: number) => {
      const dt = Math.min(0.05, (t - last) / 1000);
      last = t;
      if (phaseRef.current === 'run' && !overRef.current) update(dt);
      render();
      raf = requestAnimationFrame(loop);
    };
    raf = requestAnimationFrame(loop);
    window.addEventListener('keydown', onKey);
    const ro = new ResizeObserver(() => {
      setupCanvas();
      render();
    });
    ro.observe(wrap);

    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener('keydown', onKey);
      ro.disconnect();
    };
    // runId 变化即重开一局（含 StrictMode 双调用安全）
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId]);

  const restart = () => {
    setPhase('run');
    setRunId((r) => r + 1);
  };

  return (
    <div className="subway-root">
      <div className="subway-bar">
        <button type="button" className="subway-btn" onClick={() => props.onExit?.()}>
          返回
        </button>
        <h1 className="subway-title">地铁跑酷</h1>
        <div className="subway-scores">
          <span>
            分数 <b>{score}</b>
          </span>
          <span>
            最高 <b>{best}</b>
          </span>
        </div>
      </div>

      <div className="subway-stage" ref={wrapRef}>
        <canvas ref={canvasRef} className="subway-canvas" />
        {phase === 'ready' && (
          <div className="subway-overlay">
            <div className="subway-panel">
              <h2>地铁跑酷</h2>
              <p>← → / A D 切换轨道 · ↑ / 空格 跳跃 · ↓ 滑铲</p>
              <p>躲开列车与障碍，吃金币冲高分！</p>
              <button type="button" className="subway-play" onClick={restart}>
                开始游戏
              </button>
            </div>
          </div>
        )}
        {phase === 'over' && (
          <div className="subway-overlay">
            <div className="subway-panel">
              <h2>游戏结束</h2>
              <p>
                本局得分 <b>{score}</b>
              </p>
              <p>
                历史最高 <b>{best}</b>
              </p>
              <button type="button" className="subway-play" onClick={restart}>
                再来一局
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
