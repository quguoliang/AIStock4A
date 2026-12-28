import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Loader2, Maximize2, Minimize2 } from 'lucide-react';
import { apiFetch } from '../lib/api';
import { calcBOLL, calcKDJ, calcMA, calcMACD, calcRSI, type IndicatorType } from '../lib/indicators';
import { fmtNum, fmtPct } from '../lib/format';
import { useTheme } from '../context/ThemeContext';
import { EChart, type EChartsOption } from './EChart';
import type { IntradayResponse, KlineData } from '../types/api';

type PeriodKey = 'day' | 'week' | 'month' | 'year' | 'intraday';
type FqKey = 'qfq' | 'bfq' | 'hfq';

export interface PriceLine {
  price: number;
  label: string;
  color: string;
  dashed?: boolean;
}

const MA_PERIODS: Record<'day' | 'week' | 'month' | 'year', number[]> = {
  day: [30, 60, 120, 250],
  week: [5, 10, 20, 60],
  month: [3, 6, 12, 24],
  year: [3, 5],
};

const MA_KEYS = ['ma30', 'ma60', 'ma120', 'ma250'] as const;

export function KlineChart({
  code,
  name,
  height = 380,
  allowIntraday = true,
  allowFq = true,
  priceLines = [],
}: {
  code: string;
  name?: string;
  height?: number;
  allowIntraday?: boolean;
  allowFq?: boolean;
  priceLines?: PriceLine[];
}) {
  const { theme } = useTheme();
  const isSector = /^pt/i.test(code);
  const canIntraday = allowIntraday && !isSector;
  const canMultiPeriod = !isSector;
  const canFq = allowFq && !isSector;

  const [period, setPeriod] = useState<PeriodKey>('day');
  const [fq, setFq] = useState<FqKey>('qfq');
  const [indicator, setIndicator] = useState<IndicatorType>('VOL');
  const [hiddenMa, setHiddenMa] = useState<Set<string>>(() => new Set());
  const [fullscreen, setFullscreen] = useState(false);

  useEffect(() => {
    if ((!canIntraday && period === 'intraday') || (!canMultiPeriod && period !== 'day' && period !== 'intraday')) {
      setPeriod('day');
    }
  }, [canIntraday, canMultiPeriod, period]);

  const klineQ = useQuery({
    queryKey: ['kline', code, period, fq],
    queryFn: () =>
      apiFetch<KlineData>(
        `/api/chart/${encodeURIComponent(code)}?period=${period}&fq=${fq}`,
      ),
    enabled: Boolean(code) && period !== 'intraday',
    staleTime: 120_000,
  });

  const intradayQ = useQuery({
    queryKey: ['intraday', code],
    queryFn: () => apiFetch<IntradayResponse>(`/api/intraday/${encodeURIComponent(code)}?days=1`),
    enabled: Boolean(code) && period === 'intraday',
    staleTime: 30_000,
  });

  const toggleMa = (k: string) => {
    setHiddenMa((prev) => {
      const next = new Set(prev);
      if (next.has(k)) next.delete(k);
      else next.add(k);
      return next;
    });
  };

  const option: EChartsOption | null = useMemo(() => {
    const isDark = theme === 'dark';
    const upColor = isDark ? '#df5b48' : '#b42318';
    const downColor = isDark ? '#3da377' : '#126b48';
    const axisColor = isDark ? '#8b8476' : '#6f695d';
    const splitColor = isDark ? 'rgba(238,233,222,0.06)' : '#e7e2d6';
    const lineColor = isDark ? '#2c2923' : '#dad4c6';
    const maColors = isDark
      ? ['#d89a3c', '#7fb2c7', '#b692d4', '#8b8476']
      : ['#9a5b13', '#1d4e63', '#6b468c', '#6f695d'];

    if (period === 'intraday') {
      const idata = intradayQ.data;
      const pts = idata?.points || [];
      if (!pts.length) return null;
      const pc = idata?.prev_close;
      const ptTimes = pts.map((p) => p.hm ?? p.time ?? (p.t ? p.t.slice(11, 16) : ''));
      const ptPrices = pts.map((p) => p.p ?? p.price ?? null);
      const ptVols = pts.map((p) => p.v ?? p.vol ?? 0);
      return {
        animation: false,
        backgroundColor: 'transparent',
        tooltip: {
          trigger: 'axis',
          backgroundColor: isDark ? 'rgba(14,16,22,0.96)' : 'rgba(255,255,255,0.98)',
          borderColor: lineColor,
          textStyle: { color: isDark ? '#f8fafc' : '#0f172a', fontSize: 12 },
        },
        grid: [
          { left: 54, right: 18, top: 18, height: '58%' },
          { left: 54, right: 18, top: '76%', height: '16%' },
        ],
        xAxis: [
          {
            type: 'category',
            data: ptTimes,
            axisLine: { lineStyle: { color: lineColor } },
            axisLabel: { show: false },
          },
          {
            type: 'category',
            gridIndex: 1,
            data: ptTimes,
            axisLine: { lineStyle: { color: lineColor } },
            axisLabel: { color: axisColor, fontSize: 10, hideOverlap: true },
          },
        ],
        yAxis: [
          {
            type: 'value',
            scale: true,
            axisLabel: { color: axisColor, fontSize: 10.5 },
            splitLine: { lineStyle: { color: splitColor } },
          },
          {
            type: 'value',
            gridIndex: 1,
            axisLabel: { show: false },
            splitLine: { show: false },
          },
        ],
        series: [
          {
            name: '分时',
            type: 'line',
            showSymbol: false,
            lineStyle: { width: 1.8, color: isDark ? '#7fb2c7' : '#1d4e63' },
            areaStyle: {
              color: isDark ? 'rgba(127,178,199,0.12)' : 'rgba(29,78,99,0.08)',
            },
            data: ptPrices,
            markLine: pc
              ? {
                  symbol: 'none',
                  silent: true,
                  lineStyle: { color: axisColor, type: 'dashed', width: 1 },
                  label: { formatter: `昨收 ${pc.toFixed(2)}`, color: axisColor, fontSize: 10 },
                  data: [{ yAxis: pc }],
                }
              : undefined,
          },
          {
            name: '均价',
            type: 'line',
            showSymbol: false,
            lineStyle: { width: 1.2, color: '#f59e0b', type: 'dashed' },
            data: pts.map((p) => p.avg ?? null),
          },
          {
            name: '成交量',
            type: 'bar',
            xAxisIndex: 1,
            yAxisIndex: 1,
            data: ptVols.map((v, i) => {
              const cur = ptPrices[i];
              const prev = i > 0 ? ptPrices[i - 1] : null;
              return {
                value: v,
                itemStyle: {
                  color: cur != null && prev != null && cur < prev ? downColor : upColor,
                  opacity: 0.65,
                },
              };
            }),
          },
        ],
      };
    }

    const d = klineQ.data;
    if (!d || !d.dates?.length) return null;

    // Close-only sector chart fallback
    if (d.chart_type === 'close' && d.close?.length) {
      return {
        animation: false,
        backgroundColor: 'transparent',
        grid: { left: 54, right: 18, top: 18, bottom: 28 },
        tooltip: {
          trigger: 'axis',
          backgroundColor: isDark ? 'rgba(14,16,22,0.96)' : 'rgba(255,255,255,0.98)',
          borderColor: lineColor,
          textStyle: { color: isDark ? '#f8fafc' : '#0f172a', fontSize: 12 },
        },
        xAxis: {
          type: 'category',
          data: d.dates,
          axisLine: { lineStyle: { color: lineColor } },
          axisLabel: { color: axisColor, fontSize: 10.5 },
        },
        yAxis: {
          type: 'value',
          scale: true,
          axisLabel: { color: axisColor, fontSize: 10.5 },
          splitLine: { lineStyle: { color: splitColor } },
        },
        series: [
          {
            name: '收盘',
            type: 'line',
            showSymbol: false,
            lineStyle: { width: 2, color: isDark ? '#60a5fa' : '#1d4ed8' },
            data: d.close,
          },
        ],
      };
    }

    const bars = d.bars || [];
    if (!bars.length) return null;

    const closes = bars.map((b) => b[1]);
    const vols = d.volumes?.length ? d.volumes : bars.map((b) => b[4] || 0);
    const total = d.dates.length;
    const zoomStart = Math.max(0, Math.round((1 - 110 / Math.max(1, total)) * 100));

    const pKey = period as 'day' | 'week' | 'month' | 'year';
    const maLens = MA_PERIODS[pKey] || MA_PERIODS.day;

    const mainSeries: Record<string, unknown>[] = [
      {
        name: 'K线',
        type: 'candlestick',
        data: bars.map((b) => [b[0], b[1], b[2], b[3]]),
        itemStyle: {
          color: upColor,
          color0: downColor,
          borderColor: upColor,
          borderColor0: downColor,
        },
        markLine: priceLines.length
          ? {
              symbol: 'none',
              silent: true,
              data: (() => {
                const highs = bars.map((b) => b[3]);
                const lows = bars.map((b) => b[2]);
                const span = Math.max(1e-6, Math.max(...highs) - Math.min(...lows));
                const sorted = [...priceLines].sort((a, b) => b.price - a.price);
                return sorted.map((pl, idx) => {
                  const prev = idx > 0 ? sorted[idx - 1] : null;
                  const next = idx < sorted.length - 1 ? sorted[idx + 1] : null;
                  const closeAbove = prev != null && prev.price - pl.price < span * 0.065;
                  const closeBelow = next != null && pl.price - next.price < span * 0.065;
                  const dy = closeAbove && !closeBelow ? 7 : !closeAbove && closeBelow ? -6 : closeAbove && closeBelow ? 1 : 0;
                  return {
                    yAxis: pl.price,
                    lineStyle: {
                      color: pl.color,
                      width: 1.4,
                      type: pl.dashed ? 'dashed' : 'solid',
                    },
                    label: {
                      formatter: pl.label,
                      color: pl.color,
                      fontSize: 10,
                      position: 'end',
                      distance: 4,
                      offset: [0, dy],
                      backgroundColor: isDark ? 'rgba(18,18,16,0.92)' : 'rgba(246,243,236,0.94)',
                      padding: [1, 4],
                      borderRadius: 2,
                    },
                  };
                });
              })(),
            }
          : undefined,
      },
    ];

    if (indicator === 'BOLL') {
      const boll = calcBOLL(closes);
      mainSeries.push(
        { name: 'BOLL中', type: 'line', showSymbol: false, lineStyle: { width: 1.2, color: maColors[0] }, data: boll.MID },
        { name: 'BOLL上', type: 'line', showSymbol: false, lineStyle: { width: 1.1, color: maColors[1], type: 'dashed' }, data: boll.UP },
        { name: 'BOLL下', type: 'line', showSymbol: false, lineStyle: { width: 1.1, color: maColors[2], type: 'dashed' }, data: boll.LOW },
      );
    } else {
      maLens.forEach((len, idx) => {
        const key = MA_KEYS[idx];
        if (!key || hiddenMa.has(key)) return;
        const arr = (d[key] && d[key]!.length === total ? d[key] : calcMA(closes, len)) as (number | null)[];
        mainSeries.push({
          name: `MA${len}`,
          type: 'line',
          showSymbol: false,
          lineStyle: { width: 1.2, color: maColors[idx] },
          data: arr,
        });
      });
    }

    const subSeries: Record<string, unknown>[] = [];
    if (indicator === 'MACD') {
      const m = calcMACD(closes);
      subSeries.push(
        {
          name: 'MACD',
          type: 'bar',
          xAxisIndex: 1,
          yAxisIndex: 1,
          data: m.MACD.map((v) => ({
            value: +v.toFixed(3),
            itemStyle: { color: v >= 0 ? upColor : downColor, opacity: 0.7 },
          })),
        },
        { name: 'DIF', type: 'line', xAxisIndex: 1, yAxisIndex: 1, showSymbol: false, lineStyle: { width: 1.2, color: maColors[0] }, data: m.DIF.map((v) => +v.toFixed(3)) },
        { name: 'DEA', type: 'line', xAxisIndex: 1, yAxisIndex: 1, showSymbol: false, lineStyle: { width: 1.2, color: maColors[1] }, data: m.DEA.map((v) => +v.toFixed(3)) },
      );
    } else if (indicator === 'KDJ') {
      const kdj = calcKDJ(bars);
      subSeries.push(
        { name: 'K', type: 'line', xAxisIndex: 1, yAxisIndex: 1, showSymbol: false, lineStyle: { width: 1.2, color: maColors[0] }, data: kdj.K.map((v) => (v == null ? null : +v.toFixed(2))) },
        { name: 'D', type: 'line', xAxisIndex: 1, yAxisIndex: 1, showSymbol: false, lineStyle: { width: 1.2, color: maColors[1] }, data: kdj.D.map((v) => (v == null ? null : +v.toFixed(2))) },
        { name: 'J', type: 'line', xAxisIndex: 1, yAxisIndex: 1, showSymbol: false, lineStyle: { width: 1.2, color: maColors[2] }, data: kdj.J.map((v) => (v == null ? null : +v.toFixed(2))) },
      );
    } else if (indicator === 'RSI') {
      const rsi = calcRSI(closes);
      subSeries.push(
        { name: 'RSI6', type: 'line', xAxisIndex: 1, yAxisIndex: 1, showSymbol: false, lineStyle: { width: 1.2, color: maColors[0] }, data: rsi.RSI6.map((v) => (v == null ? null : +v.toFixed(2))) },
        { name: 'RSI12', type: 'line', xAxisIndex: 1, yAxisIndex: 1, showSymbol: false, lineStyle: { width: 1.2, color: maColors[1] }, data: rsi.RSI12.map((v) => (v == null ? null : +v.toFixed(2))) },
        { name: 'RSI24', type: 'line', xAxisIndex: 1, yAxisIndex: 1, showSymbol: false, lineStyle: { width: 1.2, color: maColors[2] }, data: rsi.RSI24.map((v) => (v == null ? null : +v.toFixed(2))) },
      );
    } else {
      subSeries.push({
        name: '成交量',
        type: 'bar',
        xAxisIndex: 1,
        yAxisIndex: 1,
        data: vols.map((v, i) => ({
          value: v || 0,
          itemStyle: {
            color: bars[i][1] >= bars[i][0] ? upColor : downColor,
            opacity: 0.65,
          },
        })),
      });
    }

    return {
      animation: false,
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'cross' },
        backgroundColor: isDark ? 'rgba(14,16,22,0.96)' : 'rgba(255,255,255,0.98)',
        borderColor: lineColor,
        textStyle: { color: isDark ? '#f8fafc' : '#0f172a', fontSize: 12 },
      },
      grid: [
        { left: 54, right: priceLines.length ? 94 : 16, top: 14, height: '54%' },
        { left: 54, right: priceLines.length ? 94 : 16, top: '72%', height: '14%' },
      ],
      xAxis: [
        {
          type: 'category',
          data: d.dates,
          axisLine: { lineStyle: { color: lineColor } },
          axisLabel: { show: false },
          boundaryGap: true,
        },
        {
          type: 'category',
          gridIndex: 1,
          data: d.dates,
          axisLine: { lineStyle: { color: lineColor } },
          axisLabel: { color: axisColor, fontSize: 10, hideOverlap: true },
          boundaryGap: true,
        },
      ],
      yAxis: [
        {
          type: 'value',
          scale: true,
          axisLabel: { color: axisColor, fontSize: 10.5 },
          splitLine: { lineStyle: { color: splitColor } },
        },
        {
          type: 'value',
          gridIndex: 1,
          scale: true,
          splitNumber: 2,
          axisLabel: { show: false },
          splitLine: { show: false },
        },
      ],
      dataZoom: [
        { type: 'inside', xAxisIndex: [0, 1], start: zoomStart, end: 100 },
        {
          type: 'slider',
          xAxisIndex: [0, 1],
          bottom: 2,
          height: 16,
          start: zoomStart,
          end: 100,
          borderColor: lineColor,
          fillerColor: isDark ? 'rgba(96,165,250,0.16)' : 'rgba(29,78,216,0.10)',
          textStyle: { color: axisColor, fontSize: 10 },
        },
      ],
      series: [...mainSeries, ...subSeries],
    };
  }, [klineQ.data, intradayQ.data, period, indicator, hiddenMa, priceLines, theme]);

  const activeData = klineQ.data;
  const lastBar = activeData?.bars?.length ? activeData.bars[activeData.bars.length - 1] : null;
  const prevBar = activeData?.bars && activeData.bars.length > 1 ? activeData.bars[activeData.bars.length - 2] : null;
  const lastChg = lastBar && prevBar && prevBar[1] > 0 ? ((lastBar[1] / prevBar[1] - 1) * 100) : null;
  const pKey = (period === 'intraday' ? 'day' : period) as 'day' | 'week' | 'month' | 'year';
  const maLens = MA_PERIODS[pKey];
  const loading = period === 'intraday' ? intradayQ.isLoading : klineQ.isLoading;
  const errObj = period === 'intraday' ? intradayQ.error : klineQ.error;

  const content = (
    <div className="space-y-2">
      {/* Controls Bar */}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 border-b border-tdline pb-2 text-[12px]">
        <div className="inline-flex items-center gap-2.5">
          {(
            [
              ['day', '日K'],
              ...(canMultiPeriod
                ? ([
                    ['week', '周K'],
                    ['month', '月K'],
                    ['year', '年K'],
                  ] as const)
                : []),
              ...(canIntraday ? ([['intraday', '分时']] as const) : []),
            ] as const
          ).map(([k, lbl]) => (
            <button
              key={k}
              type="button"
              onClick={() => setPeriod(k)}
              className={`border-b-[1.5px] pb-0.5 text-[12px] transition-colors ${
                period === k
                  ? 'border-ink font-semibold text-ink'
                  : 'border-transparent text-muted hover:text-ink'
              }`}
            >
              {lbl}
            </button>
          ))}
        </div>

        {canFq && period !== 'intraday' && (
          <div className="inline-flex items-center gap-2 border-l border-line pl-3">
            {(
              [
                ['qfq', '前复权'],
                ['bfq', '不复权'],
                ['hfq', '后复权'],
              ] as const
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                onClick={() => setFq(k)}
                className={`text-[11.5px] transition-colors ${
                  fq === k ? 'font-semibold text-ink underline underline-offset-4' : 'text-muted hover:text-ink'
                }`}
              >
                {lbl}
              </button>
            ))}
          </div>
        )}

        {period !== 'intraday' && (
          <div className="inline-flex items-center gap-2 border-l border-line pl-3">
            {(['VOL', 'MACD', 'KDJ', 'RSI', 'BOLL'] as IndicatorType[]).map((ind) => (
              <button
                key={ind}
                type="button"
                onClick={() => setIndicator(ind)}
                className={`text-[11.5px] transition-colors ${
                  indicator === ind
                    ? 'font-semibold text-ink underline underline-offset-4'
                    : 'text-muted hover:text-ink'
                }`}
              >
                {ind}
              </button>
            ))}
          </div>
        )}

        <button
          type="button"
          onClick={() => setFullscreen((v) => !v)}
          title={fullscreen ? '退出全屏' : '全屏看图'}
          className="editorial-btn ml-auto inline-flex h-6 items-center gap-1 border border-line px-2 text-[11px] text-metric hover:border-ink hover:text-ink"
        >
          {fullscreen ? <Minimize2 className="h-3 w-3" /> : <Maximize2 className="h-3 w-3" />}
          <span>{fullscreen ? '退出' : '全屏'}</span>
        </button>
      </div>

      {/* Latest Bar & MA Legend */}
      {period !== 'intraday' && lastBar && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11.5px] text-muted">
          <span className="font-semibold text-ink">
            {activeData?.dates[activeData.dates.length - 1]}
          </span>
          <span>
            开 <b className="text-ink">{fmtNum(lastBar[0], 2)}</b>
          </span>
          <span>
            高 <b className="text-ink">{fmtNum(lastBar[3], 2)}</b>
          </span>
          <span>
            低 <b className="text-ink">{fmtNum(lastBar[2], 2)}</b>
          </span>
          <span>
            收 <b className="text-ink">{fmtNum(lastBar[1], 2)}</b>
          </span>
          {lastChg != null && (
            <span className={`font-semibold ${lastChg > 0 ? 'text-up' : lastChg < 0 ? 'text-down' : ''}`}>
              {fmtPct(lastChg)}
            </span>
          )}
          {indicator !== 'BOLL' && (
            <div className="ml-auto flex flex-wrap items-center gap-1.5">
              {maLens.map((len, idx) => {
                const key = MA_KEYS[idx];
                if (!key) return null;
                const on = !hiddenMa.has(key);
                return (
                  <button
                    key={key}
                    type="button"
                    onClick={() => toggleMa(key)}
                    className={`rounded px-1.5 py-0.5 text-[11px] font-medium border ${
                      on ? 'border-line bg-panel2 text-ink' : 'border-transparent text-muted opacity-50 line-through'
                    }`}
                  >
                    MA{len}
                  </button>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* Chart Canvas */}
      {loading ? (
        <div
          className="flex items-center justify-center gap-2 border border-tdline bg-panel2/30 text-[12.5px] text-muted"
          style={{ height: fullscreen ? 'calc(100dvh - 150px)' : height }}
        >
          <Loader2 className="h-4 w-4 animate-spin" />
          <span>正在加载 {name || code} 图表数据…</span>
        </div>
      ) : errObj ? (
        <div
          className="flex flex-col items-center justify-center gap-1 rounded-xl border border-tdline bg-panel2/40 px-4 text-center text-[12.5px] text-muted"
          style={{ height: fullscreen ? 'calc(100dvh - 150px)' : Math.min(height, 260) }}
        >
          <div className="font-semibold text-ink">暂无可用图表数据</div>
          <div>{errObj instanceof Error ? errObj.message : '加载失败'}</div>
        </div>
      ) : option ? (
        <EChart
          option={option}
          style={{ height: fullscreen ? 'calc(100dvh - 150px)' : height }}
        />
      ) : (
        <div
          className="flex items-center justify-center rounded-xl border border-tdline bg-panel2/40 text-[12.5px] text-muted"
          style={{ height: Math.min(height, 240) }}
        >
          该标的暂无历史 K 线快照
        </div>
      )}
    </div>
  );

  if (fullscreen) {
    return (
      <div className="fixed inset-0 z-[145] flex flex-col bg-panel p-4 md:p-6">
        <div className="mb-3 flex items-center justify-between border-b border-line pb-2.5">
          <div className="font-display text-[16px] font-bold text-ink">
            {name || code} <span className="ml-1.5 text-[12.5px] font-normal text-muted">{code}</span>
          </div>
          <button
            type="button"
            onClick={() => setFullscreen(false)}
            className="rounded-lg border border-line bg-panel2 px-3 py-1 text-[12px] font-medium text-ink"
          >
            关闭全屏
          </button>
        </div>
        <div className="flex-1 min-h-0">{content}</div>
      </div>
    );
  }

  return content;
}
