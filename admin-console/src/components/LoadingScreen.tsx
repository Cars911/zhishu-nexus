const CSS = `
.radar-loading {
  position: fixed;
  inset: 0;
  z-index: 9999;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 26px;
  background: #ffffff;
  color: #1e293b;
  font-family: var(--font-sans);
}
.radar-stage {
  position: relative;
  width: 220px;
  height: 220px;
  animation: radar-breathe 3.4s ease-in-out infinite;
}
.radar-orbits {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  overflow: visible;
}
.radar-ring {
  fill: none;
  stroke: #cbd5e1;
  stroke-width: 1;
}
.radar-orbit {
  transform-box: view-box;
  transform-origin: center;
}
.radar-orbit ellipse {
  fill: none;
  stroke: #67e8f9;
  stroke-width: 1.7;
  stroke-linecap: round;
}
.radar-orbit-a { animation: radar-spin 9s linear infinite; }
.radar-orbit-b { animation: radar-spin 13s linear infinite reverse; }
.radar-orbit-c { animation: radar-spin 17s linear infinite; }
.radar-plane {
  position: absolute;
  left: 50%;
  top: 50%;
  width: 48px;
  height: 48px;
  fill: none;
  stroke: #1e293b;
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
  animation: radar-float 2.6s ease-in-out infinite;
}
.radar-caption {
  margin: 0;
  font-size: 12px;
  letter-spacing: .14em;
  color: #64748b;
  animation: radar-caption-pulse 2.4s ease-in-out infinite;
}
@keyframes radar-spin { to { transform: rotate(360deg); } }
@keyframes radar-breathe {
  0%, 100% { transform: scale(1); opacity: .86; }
  50% { transform: scale(1.045); opacity: 1; }
}
@keyframes radar-float {
  0%, 100% { transform: translate(-50%, -50%) scale(1); opacity: .85; }
  50% { transform: translate(-50%, -55%) scale(1.06); opacity: 1; }
}
@keyframes radar-caption-pulse {
  0%, 100% { opacity: .55; }
  50% { opacity: 1; }
}
@media (prefers-reduced-motion: reduce) {
  .radar-stage, .radar-plane, .radar-caption, .radar-orbit { animation: none; }
  .radar-plane { transform: translate(-50%, -50%); opacity: 1; }
  .radar-caption { opacity: 1; }
}
`;

/** 仪表盘首屏加载态：纯 CSS/SVG 的雷达扫描 + 线条飞机，全屏覆盖。 */
export default function LoadingScreen() {
  return (
    <div className="radar-loading" role="status" aria-live="polite" aria-busy="true">
      <style>{CSS}</style>
      <div className="radar-stage" aria-hidden="true">
        <svg className="radar-orbits" viewBox="0 0 260 260">
          <circle className="radar-ring" cx="130" cy="130" r="52" strokeDasharray="3 8" />
          <circle className="radar-ring" cx="130" cy="130" r="86" strokeDasharray="2 10" />
          <circle className="radar-ring" cx="130" cy="130" r="120" strokeDasharray="2 12" />

          <g className="radar-orbit radar-orbit-a">
            <ellipse cx="130" cy="130" rx="118" ry="46" strokeDasharray="6 12" />
          </g>
          <g className="radar-orbit radar-orbit-b">
            <ellipse
              cx="130" cy="130" rx="118" ry="46"
              transform="rotate(60 130 130)" strokeDasharray="4 10"
            />
          </g>
          <g className="radar-orbit radar-orbit-c">
            <ellipse
              cx="130" cy="130" rx="118" ry="46"
              transform="rotate(120 130 130)" strokeDasharray="8 14"
            />
          </g>
        </svg>

        <svg className="radar-plane" viewBox="0 0 64 64">
          <path d="M32 5C33.6 5 34.5 7.5 34.5 12L34.5 27L57 39L57 43L34.5 37L34.5 50L40 55L40 58L32 55.5L24 58L24 55L29.5 50L29.5 37L7 43L7 39L29.5 27L29.5 12C29.5 7.5 30.4 5 32 5Z" />
        </svg>
      </div>
      <p className="radar-caption">正在加载仪表板...</p>
    </div>
  );
}
