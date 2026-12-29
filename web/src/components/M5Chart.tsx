import type { M5Bar } from '../types/api';

function niceStep(span: number, n: number): number {
  const raw = Math.max(span, 1e-6) / Math.max(1, n);
  const p = Math.pow(10, Math.floor(Math.log10(raw)));
  const r = raw / p;
  return (r <= 1 ? 1 : r <= 2 ? 2 : r <= 2.5 ? 2.5 : r <= 5 ? 5 : 10) * p;
}

export function M5Chart({
  bars,
  prevClose,
  hangPrice,
}: {
  bars: M5Bar[];
  prevClose?: number | null;
  hangPrice?: number | null;
}) {
  const validBars = (bars || []).filter(
    (b) => Number.isFinite(b.o) && Number.isFinite(b.h) && Number.isFinite(b.l) && Number.isFinite(b.c),
  );
  if (!validBars.length) {
    return <div className="py-6 text-center text-[12px] text-muted">无有效 5min K 线</div>;
  }
  const vals = validBars.flatMap((b) => [b.h, b.l, b.c, b.o]);

  const UP = 'var(--up)';
  const DOWN = 'var(--down)';
  const pc = prevClose != null && Number(prevClose) > 0 ? Number(prevClose) : null;
  const hang = hangPrice != null && Number(hangPrice) > 0 ? Number(hangPrice) : null;

  const W = 560;
  const H = 264;
  const PL = 46;
  const PR = 48;
  const PT = 22;
  const PB = 22;
  const vh = 42;
  const gap = 8;
  const priceH = H - PT - PB - vh - gap;

  let hi = Math.max(...vals);
  let lo = Math.min(...vals);
  const span0 = Math.max(hi - lo, hi * 0.003);
  const showPc = pc != null && lo - pc <= span0 * 1.6 && pc - hi <= span0 * 0.6;
  if (showPc && pc != null) {
    hi = Math.max(hi, pc);
    lo = Math.min(lo, pc);
  }
  const pad = Math.max((hi - lo) * 0.12, hi * 0.001);
  hi += pad;
  lo -= pad;

  const x = (i: number) => PL + ((W - PL - PR) * (i + 0.5)) / validBars.length;
  const y = (v: number) => PT + (priceH * (hi - v)) / (hi - lo);
  const maxV = Math.max(...validBars.map((b) => b.v || 0), 1);
  const vbase = PT + priceH + gap + vh;

  const pctOf = (v: number) => (pc ? (v / pc - 1) * 100 : null);
  const pctTxt = (v: number) => {
    const p = pctOf(v);
    return p == null ? '' : `${p > 0 ? '+' : ''}${p.toFixed(2)}%`;
  };
  const pctCol = (v: number) => {
    const p = pctOf(v);
    return p == null ? 'var(--muted)' : p > 0 ? UP : p < 0 ? DOWN : 'var(--muted)';
  };
  const vTxt = (v?: number) => {
    const n = Number(v) || 0;
    return n >= 1e4 ? `${(n / 1e4).toFixed(2)}万手` : `${Math.round(n)}手`;
  };

  let step = niceStep(hi - lo, 5);
  let ticks: number[] = [];
  const buildTicks = () => {
    ticks = [];
    for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) ticks.push(v);
  };
  buildTicks();
  for (let g = 0; ticks.length > 7 && g < 4; g++) {
    step *= 2;
    buildTicks();
  }

  let hiI = 0;
  let loI = 0;
  validBars.forEach((b, i) => {
    if (b.h > validBars[hiI].h) hiI = i;
    if (b.l < validBars[loI].l) loI = i;
  });

  const di = validBars.findIndex((b) => b.time >= '10:00');
  const cw = Math.max(3, ((W - PL - PR) / validBars.length) * 0.6);

  const legendItems: { color: string; text: string; dash: string }[] = [];
  if (showPc && pc != null) legendItems.push({ color: 'var(--muted)', text: `昨收 ${pc.toFixed(2)}`, dash: '6 3' });
  if (hang != null) legendItems.push({ color: 'var(--warn)', text: `挂单 ${hang.toFixed(2)}`, dash: '3 3' });
  legendItems.push({ color: 'var(--accent)', text: '10:00 决策', dash: '3 3' });

  let lgX = PL + 2;
  const legendNodes = legendItems.map((it) => {
    const curX = lgX;
    lgX += 18 + it.text.length * 6.2 + 12;
    return (
      <g key={it.text}>
        <line x1={curX} y1={11} x2={curX + 11} y2={11} stroke={it.color} strokeWidth={1.4} strokeDasharray={it.dash} />
        <text x={curX + 15} y={14} fontSize={9} fill={it.color}>
          {it.text}
        </text>
      </g>
    );
  });

  const renderTag = (text: string, tx: number, ty: number, anchor: 'start' | 'middle' | 'end', color: string) => {
    const w = text.length * 5.6 + 6;
    const rx = anchor === 'end' ? tx - w : anchor === 'middle' ? tx - w / 2 : tx;
    return (
      <g>
        <rect x={rx} y={ty - 8.6} width={w} height={11} rx={2} fill="var(--panel)" opacity={0.9} />
        <text x={tx} y={ty} textAnchor={anchor} fontSize={9} fontWeight={600} fill={color}>
          {text}
        </text>
      </g>
    );
  };

  return (
    <div className="w-full overflow-x-auto">
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-auto min-w-[420px] select-none" preserveAspectRatio="xMidYMid meet">
        {legendNodes}
        <text x={W - PR} y={14} textAnchor="end" fontSize={8.5} fill="var(--muted)">
          右轴 较昨收
        </text>

        {ticks.map((v) => {
          const gy = y(v);
          const pt = pctTxt(v);
          return (
            <g key={v}>
              <line x1={PL} y1={gy} x2={W - PR} y2={gy} stroke="var(--line)" strokeWidth={0.6} strokeDasharray="2 4" />
              <text x={PL - 6} y={gy + 3.2} textAnchor="end" fontSize={9.5} fill="var(--muted)">
                {v.toFixed(2)}
              </text>
              {pt && (
                <text x={W - PR + 6} y={gy + 3.2} fontSize={9.5} fill={pctCol(v)}>
                  {pt}
                </text>
              )}
            </g>
          );
        })}

        {showPc && pc != null && (
          <line x1={PL} y1={y(pc)} x2={W - PR} y2={y(pc)} stroke="var(--muted)" strokeWidth={1} strokeDasharray="6 3" opacity={0.9} />
        )}

        {hang != null &&
          (() => {
            const hy = y(hang);
            if (hy >= PT - 1 && hy <= PT + priceH + 1) {
              return (
                <>
                  <line x1={PL} y1={hy} x2={W - PR} y2={hy} stroke="var(--warn)" strokeWidth={1} strokeDasharray="3 3" opacity={0.9} />
                  {renderTag(`挂单 ${hang.toFixed(2)}`, W - PR - 4, hy - 4, 'end', 'var(--warn)')}
                </>
              );
            }
            return renderTag(
              `挂单 ${hang.toFixed(2)} 在区间${hy < PT - 1 ? '上方' : '下方'}`,
              W - PR - 4,
              hy < PT - 1 ? PT + 9 : PT + priceH - 3,
              'end',
              'var(--warn)',
            );
          })()}

        <line x1={PL} y1={PT + priceH + gap} x2={W - PR} y2={PT + priceH + gap} stroke="var(--line)" strokeWidth={0.6} />

        {validBars.map((b, i) => {
          const cx = x(i);
          const up = b.c >= b.o;
          const col = up ? UP : DOWN;
          const bh = (vh * (b.v || 0)) / maxV;
          const tip = `${b.time}  开${b.o.toFixed(2)} 收${b.c.toFixed(2)} 高${b.h.toFixed(2)} 低${b.l.toFixed(2)}\n涨跌 ${pctTxt(b.c) || '—'}  量 ${vTxt(b.v)}`;
          return (
            <g key={`${b.time}-${i}`}>
              <title>{tip}</title>
              <line x1={cx} y1={y(b.h)} x2={cx} y2={y(b.l)} stroke={col} strokeWidth={0.9} />
              <rect
                x={cx - cw / 2}
                y={Math.min(y(b.o), y(b.c))}
                width={cw}
                height={Math.max(1, Math.abs(y(b.o) - y(b.c)))}
                fill={up ? col : 'transparent'}
                stroke={col}
                strokeWidth={0.9}
              />
              <rect x={cx - cw / 2} y={vbase - bh} width={cw} height={bh} fill={col} opacity={0.55} />
              {(i % 6 === 0 || i === validBars.length - 1) && (
                <text x={cx} y={H - 5} textAnchor="middle" fontSize={9} fill="var(--muted)">
                  {b.time}
                </text>
              )}
            </g>
          );
        })}

        <text x={PL - 6} y={vbase - 2} textAnchor="end" fontSize={8.5} fill="var(--muted)" opacity={0.75}>
          量
        </text>

        {y(validBars[hiI].h) > PT + 13 && renderTag(validBars[hiI].h.toFixed(2), x(hiI), y(validBars[hiI].h) - 4, 'middle', pctCol(validBars[hiI].h))}
        {y(validBars[loI].l) < PT + priceH - 12 && renderTag(validBars[loI].l.toFixed(2), x(loI), y(validBars[loI].l) + 10, 'middle', pctCol(validBars[loI].l))}

        {di >= 0 &&
          (() => {
            const db = validBars[di];
            const txt = `${db.time} ${db.c.toFixed(2)} ${pctTxt(db.c)}`;
            const toRight = x(di) + 6 + txt.length * 6 < W - PR;
            return (
              <>
                <line x1={x(di)} y1={PT} x2={x(di)} y2={vbase} stroke="var(--accent)" strokeWidth={1} strokeDasharray="3 3" />
                {renderTag(txt, x(di) + (toRight ? 4 : -4), PT + 9, toRight ? 'start' : 'end', 'var(--accent)')}
              </>
            );
          })()}
      </svg>
    </div>
  );
}
