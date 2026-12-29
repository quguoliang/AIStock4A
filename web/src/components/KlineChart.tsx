import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Maximize2, Minimize2 } from 'lucide-react';
import { apiFetch } from '../lib/api';
import { calcBOLL, calcKDJ, calcMA, calcMACD, calcRSI, type IndicatorType } from '../lib/indicators';
import { fmtNum, fmtPct } from '../lib/format';
import { useTheme } from '../context/ThemeContext';
import { EChart, type EChartsOption } from './EChart';
import { ChartSkeleton } from './ui';
import {
  buildChartQueryUrl,
  readLiveBarPref,
  shouldAutoRefreshLive,
  shouldRequestLiveBar,
  writeLiveBarPref,
} from '../lib/klineLive';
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
  const [liveBar, setLiveBar] = useState<boolean>(() => readLiveBarPref());
  const [indicator, setIndicator] = useState<IndicatorType>('VOL');
  const [hiddenMa, setHiddenMa] = useState<Set<string>>(() => new Set());
  const [fullscreen, setFullscreen] = useState(false);

  useEffect(() => {
    if ((!canIntraday && period === 'intraday') || (!canMultiPeriod && period !== 'day' && period !== 'intraday')) {
      setPeriod('day');
    }
  }, [canIntraday, canMultiPeriod, period]);

  const wantLive = shouldRequestLiveBar({ code, period, fq, liveBar });

  const klineQ = useQuery({
    queryKey: ['kline', code, period, fq, wantLive ? 1 : 0],
    queryFn: () => apiFetch<KlineData>(buildChartQueryUrl(code, period, fq, wantLive)),
    enabled: Boolean(code) && period !== 'intraday',
    staleTime: wantLive ? 0 : 120_000,
    placeholderData: (prev, prevQuery) =>
      prevQuery?.queryKey?.[1] === code ? prev : undefined,
  });

  const intradayQ = useQuery({
    queryKey: ['intraday', code],
    queryFn: () => apiFetch<IntradayResponse>(`/api/intraday/${encodeURIComponent(code)}?days=1`),
    enabled: Boolean(code) && period === 'intraday',
    staleTime: 30_000,
    placeholderData: (prev, prevQuery) =>
      prevQuery?.queryKey?.[1] === code ? prev : undefined,
  });

  const autoRefresh = shouldAutoRefreshLive({
    wantLive,
    tradingHours: klineQ.data?.trading_hours,
    sessionState: klineQ.data?.session_state,
  });

  useEffect(() => {
    if (!autoRefresh) return;
    const timer = setInterval(() => {
      void klineQ.refetch();
    }, 30_000);
    return () => clearInterval(timer);
  }, [autoRefresh, code, period, fq, klineQ.refetch]);

  const toggleLiveBar = () => {
    const next = !liveBar;
    setLiveBar(next);
    writeLiveBarPref(next);
  };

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
    const upColor = isDark ? '#ef6c59' : '#b42318';
    const downColor = isDark ? '#4ab888' : '#126b48';
    const accentColor = isDark ? '#8ec2d8' : '#1d4e63';
    const warnColor = isDark ? '#e6aa4c' : '#9a5b13';
    const axisColor = isDark ? '#a8a090' : '#5d574c';
    const splitColor = isDark ? 'rgba(243,239,230,0.07)' : '#e9e4d9';
    const lineColor = isDark ? '#25231e' : '#ddd7c9';
    const panelBg = isDark ? '#161613' : '#faf8f2';
    const textColor = isDark ? '#f3efe6' : '#161512';
    const maColors = isDark
      ? ['#e6aa4c', '#8ec2d8', '#b692d4', '#a8a090']
      : ['#9a5b13', '#1d4e63', '#6b468c', '#5d574c'];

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
          backgroundColor: panelBg,
          borderColor: lineColor,
          borderWidth: 1,
          textStyle: { color: textColor, fontSize: 12 },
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
            axisLabel: { color: axisColor, fontSize: 11, hideOverlap: true },
          },
        ],
        yAxis: [
          {
            type: 'value',
            scale: true,
            axisLabel: { color: axisColor, fontSize: 11 },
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
            lineStyle: { width: 1.8, color: accentColor },
            areaStyle: {
              color: isDark ? 'rgba(142,194,216,0.12)' : 'rgba(29,78,99,0.08)',
            },
            data: ptPrices,
            markLine: pc
              ? {
                  symbol: 'none',
                  silent: true,
                  lineStyle: { color: axisColor, type: 'dashed', width: 1 },
                  label: { formatter: `昨收 ${pc.toFixed(2)}`, color: axisColor, fontSize: 11 },
                  data: [{ yAxis: pc }],
                }
              : undefined,
          },
          {
            name: '均价',
            type: 'line',
            showSymbol: false,
            lineStyle: { width: 1.2, color: warnColor, type: 'dashed' },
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
          backgroundColor: panelBg,
          borderColor: lineColor,
          borderWidth: 1,
          textStyle: { color: textColor, fontSize: 12 },
        },
        xAxis: {
          type: 'category',
          data: d.dates,
          axisLine: { lineStyle: { color: lineColor } },
          axisLabel: { color: axisColor, fontSize: 11 },
        },
        yAxis: {
          type: 'value',
          scale: true,
          axisLabel: { color: axisColor, fontSize: 11 },
          splitLine: { lineStyle: { color: splitColor } },
        },
        series: [
          {
            name: '收盘',
            type: 'line',
            showSymbol: false,
            lineStyle: { width: 2, color: accentColor },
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
        backgroundColor: panelBg,
        borderColor: lineColor,
        borderWidth: 1,
        textStyle: { color: textColor, fontSize: 12 },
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
          axisLabel: { color: axisColor, fontSize: 11, hideOverlap: true },
          boundaryGap: true,
        },
      ],
      yAxis: [
        {
          type: 'value',
          scale: true,
          axisLabel: { color: axisColor, fontSize: 11 },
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
          fillerColor: isDark ? 'rgba(142,194,216,0.16)' : 'rgba(29,78,99,0.10)',
          textStyle: { color: axisColor, fontSize: 11 },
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
  const fetching = period === 'intraday' ? Boolean(intradayQ.isFetching) : Boolean(klineQ.isFetching);
  const errObj = period === 'intraday' ? intradayQ.error : klineQ.error;
  const chartHeight = fullscreen ? 'calc(100dvh - 150px)' : height;
  const intradayPts = intradayQ.data?.points || [];
  const lastIntradayPt = intradayPts.length ? intradayPts[intradayPts.length - 1] : null;
  const intradayPrice = lastIntradayPt?.p ?? lastIntradayPt?.price ?? null;
  const intradayAvg = lastIntradayPt?.avg ?? null;
  const intradayPrevClose = intradayQ.data?.prev_close ?? null;
  const liveQuoteTime =
    activeData?.live_bar?.quote_time && /^\d{14}$/.test(activeData.live_bar.quote_time)
      ? `${activeData.live_bar.quote_time.slice(8, 10)}:${activeData.live_bar.quote_time.slice(10, 12)}`
      : null;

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

        {!isSector && period === 'day' && (
          <div className="inline-flex items-center border-l border-line pl-3">
            <button
              type="button"
              aria-pressed={liveBar}
              disabled={fq === 'hfq'}
              onClick={toggleLiveBar}
              title={
                fq === 'hfq'
                  ? '后复权价格与实时现价口径不同，不支持盘中实时柱'
                  : liveBar
                    ? '已开启盘中实时日K柱（交易时段每30秒自动刷新）'
                    : '开启盘中实时日K柱'
              }
              className={`editorial-btn inline-flex h-6 items-center gap-1.5 border px-2 text-[11.5px] disabled:cursor-not-allowed disabled:opacity-45 ${
                liveBar && fq !== 'hfq'
                  ? 'border-up/45 bg-up/10 font-semibold text-up'
                  : 'border-line text-muted hover:border-ink hover:text-ink'
              }`}
            >
              <span
                aria-hidden="true"
                className={`h-1.5 w-1.5 rounded-[1px] ${
                  liveBar && fq !== 'hfq' ? 'bg-up' : 'bg-muted/50'
                }`}
              />
              <span>盘中实时柱</span>
            </button>
          </div>
        )}

        <button
          type="button"
          onClick={() => setFullscreen((v) => !v)}
          title={fullscreen ? '退出全屏' : '全屏看图'}
          className="editorial-btn ml-auto inline-flex h-6 items-center gap-1 border border-line px-2 text-[11.5px] text-metric hover:border-ink hover:text-ink"
        >
          {fullscreen ? <Minimize2 className="h-3 w-3" /> : <Maximize2 className="h-3 w-3" />}
          <span>{fullscreen ? '退出' : '全屏'}</span>
        </button>
      </div>

      {/* Latest Bar & MA Legend (fixed min-height prevents vertical jitter across toggles) */}
      <div className="flex min-h-[26px] flex-wrap items-center gap-x-3 gap-y-1 text-[11.5px] leading-5 text-muted">
        {period === 'intraday' ? (
          lastIntradayPt ? (
            <>
              <span className="font-semibold text-ink">分时走势</span>
              {intradayPrevClose != null && (
                <span>
                  昨收 <b className="text-ink">{fmtNum(intradayPrevClose, 2)}</b>
                </span>
              )}
              {intradayPrice != null && (
                <span>
                  最新 <b className="text-ink">{fmtNum(intradayPrice, 2)}</b>
                </span>
              )}
              {intradayAvg != null && (
                <span>
                  均价 <b className="text-ink">{fmtNum(intradayAvg, 2)}</b>
                </span>
              )}
            </>
          ) : (
            <span>{loading ? '正在读取分时走势…' : '分时走势'}</span>
          )
        ) : lastBar ? (
          <>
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
            {period === 'day' && activeData?.is_live && activeData?.live_bar && (
              <span
                className="inline-flex h-[18px] items-center gap-1 rounded-[2px] border border-up/35 px-1.5 text-[10.5px] font-semibold leading-none text-up"
                style={{ background: 'var(--up-bg)' }}
              >
                <span>盘中实时</span>
                {liveQuoteTime && <span className="font-normal opacity-85">{liveQuoteTime}</span>}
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
                      className={`rounded-[2px] px-1.5 py-[1px] text-[11px] font-medium leading-4 border transition-colors ${
                        on ? 'border-line bg-panel2 text-ink' : 'border-transparent text-muted opacity-50 line-through'
                      }`}
                    >
                      MA{len}
                    </button>
                  );
                })}
              </div>
            )}
          </>
        ) : (
          <span>{loading ? `正在加载 ${name || code} 行情…` : '—'}</span>
        )}
      </div>

      {/* Fixed-height Chart Canvas (in-place updates, zero layout shift) */}
      <div className="relative" style={{ height: chartHeight }}>
        {errObj && option && (
          <div className="pointer-events-none absolute left-3 top-2 z-10 border-l-2 border-warn bg-panel/95 px-2.5 py-1 text-[11.5px] text-warn">
            实时刷新暂不可用，当前保留上次行情（{errObj instanceof Error ? errObj.message : '网络异常'}）
          </div>
        )}
        {fetching && option && (
          <div
            aria-live="polite"
            className="pointer-events-none absolute right-3 top-2 z-10 inline-flex items-center gap-1.5 rounded-[2px] border border-line bg-panel/92 px-2 py-0.5 text-[11px] text-muted"
          >
            <span className="inline-flex h-2.5 items-center gap-[2px]" aria-hidden="true">
              <span className="kline-candle-body h-2 w-[2.5px] bg-up" style={{ animationDelay: '0ms' }} />
              <span className="kline-candle-body h-2.5 w-[2.5px] bg-down" style={{ animationDelay: '120ms' }} />
              <span className="kline-candle-body h-2 w-[2.5px] bg-up" style={{ animationDelay: '240ms' }} />
            </span>
            <span>更新中</span>
          </div>
        )}
        {loading && !option ? (
          <ChartSkeleton
            label={`正在绘制 ${name || code} K 线图…`}
            height="100%"
          />
        ) : errObj && !option ? (
          <div className="flex h-full flex-col items-center justify-center gap-1 border-y border-tdline bg-panel2/30 px-4 text-center text-[12.5px] text-muted">
            <div className="font-semibold text-ink">暂无可用图表数据</div>
            <div>{errObj instanceof Error ? errObj.message : '加载失败'}</div>
          </div>
        ) : option ? (
          <EChart option={option} style={{ height: '100%' }} />
        ) : (
          <div className="flex h-full items-center justify-center border-y border-tdline bg-panel2/30 text-[12.5px] text-muted">
            该标的暂无历史 K 线快照
          </div>
        )}
      </div>
    </div>
  );

  if (fullscreen) {
    return (
      <div className="fixed inset-0 z-[160] flex flex-col bg-panel p-4 md:p-6">
        <div className="mb-3 flex items-center justify-between border-b border-line pb-2.5">
          <div className="font-display text-[16px] font-bold text-ink">
            {name || code} <span className="ml-1.5 text-[12.5px] font-normal text-muted">{code}</span>
          </div>
          <button
            type="button"
            onClick={() => setFullscreen(false)}
            className="editorial-btn border border-line bg-panel2 px-3 py-1 text-[12px] font-medium text-ink hover:border-ink"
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
