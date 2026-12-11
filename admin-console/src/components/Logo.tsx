interface LogoProps {
  /** 图标边长，数字按 px 处理，也可传 '2rem' 等 CSS 长度 */
  size?: number | string;
  className?: string;
  /** 无障碍标签，同时作为 SVG <title> */
  title?: string;
}

/**
 * 原子 Logo：深蓝灰圆角底板 + 三条交错的浅青椭圆轨道 + 中心实心核 + 三颗电子。
 * 与 public/favicon.svg、ai-backend/frontend/favicon.svg 保持同一套几何。
 */
export default function Logo({ size = 32, className, title = '智枢' }: LogoProps) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      width={size}
      height={size}
      viewBox="0 0 512 512"
      className={className}
      role="img"
      aria-label={title}
    >
      <title>{title}</title>
      <rect x="0" y="0" width="512" height="512" rx="112" fill="#1e293b" />
      <g fill="none" stroke="#67e8f9" strokeWidth="13" strokeLinecap="round" strokeLinejoin="round">
        <ellipse cx="256" cy="256" rx="184" ry="74" />
        <ellipse cx="256" cy="256" rx="184" ry="74" transform="rotate(60 256 256)" />
        <ellipse cx="256" cy="256" rx="184" ry="74" transform="rotate(120 256 256)" />
      </g>
      <circle cx="256" cy="256" r="24" fill="#67e8f9" />
      <g fill="#67e8f9" stroke="#1e293b" strokeWidth="6">
        <circle cx="440" cy="256" r="18" />
        <circle cx="164" cy="97" r="18" />
        <circle cx="164" cy="415" r="18" />
      </g>
    </svg>
  );
}
