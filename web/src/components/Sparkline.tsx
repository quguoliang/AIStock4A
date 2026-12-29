import { useId } from 'react';

export function Sparkline({
  points,
  dates,
  direction,
  loading,
}: {
  points?: number[];
  dates?: string[];
  direction: 'up' | 'down' | 'flat';
  loading?: boolean;
}) {
  const gradId = useId();
  const colorClass = direction === 'up' ? 'text-up' : direction === 'down' ? 'text-down' : 'text-muted';

  if (loading) {
    return (
      <div className="flex h-[52px] w-full items-end py-1" aria-label="加载走势中">
        <div className="skel h-[38px] w-full" />
      </div>
    );
  }
  if (!points || points.length < 2) {
    return <div className="flex h-[52px] items-center justify-end text-[11.5px] text-muted">暂无走势</div>;
  }

  const low = Math.min(...points);
  const high = Math.max(...points);
  const xy = points.map((p, i) => {
    const x = ((i * 138) / (points.length - 1)).toFixed(2);
    const y = (high === low ? 26 : 48 - (44 * (p - low)) / (high - low)).toFixed(2);
    return `${x},${y}`;
  });
  const title = dates?.length
    ? `近 ${points.length} 个交易日收盘 · ${dates[0]} 至 ${dates[dates.length - 1]} · 最低 ${low} · 最高 ${high}`
    : `近 ${points.length} 个交易日收盘`;

  return (
    <div className={`h-[52px] w-full min-w-0 ${colorClass}`} role="img" aria-label={title} title={title}>
      <svg viewBox="0 0 140 54" preserveAspectRatio="none" className="h-full w-full overflow-visible">
        <defs>
          <linearGradient id={gradId} x2="0" y2="1">
            <stop stopColor="currentColor" stopOpacity="0.22" />
            <stop offset="1" stopColor="currentColor" stopOpacity="0" />
          </linearGradient>
        </defs>
        <path d={`M${xy.join(' L')} V54 H0Z`} fill={`url(#${gradId})`} />
        <polyline
          fill="none"
          stroke="currentColor"
          strokeWidth="1.8"
          vectorEffect="non-scaling-stroke"
          strokeLinejoin="round"
          strokeLinecap="round"
          points={xy.join(' ')}
        />
      </svg>
    </div>
  );
}
