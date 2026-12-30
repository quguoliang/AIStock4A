import { useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowRight, ArrowUpRight, Plus, Search, X } from 'lucide-react';
import { apiFetch } from '../lib/api';
import {
  dirClass,
  fmtBillion,
  fmtNum,
  fmtPct,
  parseStockCode,
  stagePosAdvice,
  STAGE_POSITIONS,
} from '../lib/format';
import { useTheme } from '../context/ThemeContext';
import { useAuth } from '../context/AuthContext';
import {
  ConfirmModal,
  EmptyState,
  ErrorState,
  LoadingBlock,
  ModalShell,
  Panel,
  PanelHeader,
  StageBadge,
  useToast,
} from '../components/ui';
import { ShuffleText } from '../components/reactbits/Shuffle';
import { MetricNumber, MetricNumberGroup } from '../components/MetricNumber';
import { Sparkline } from '../components/Sparkline';
import { KlineChart } from '../components/KlineChart';
import { EChart, getBroadsheetChartPalette, type EChartsOption } from '../components/EChart';
import type {
  ChartResponse,
  FlowHistoryResponse,
  FlowResponse,
  FlowRow,
  MarketData,
  MarketIndex,
  SearchItem,
  WatchItem,
} from '../types/api';

function flowDayLabel(s: string): string {
  return /^\d{4}-\d{2}-\d{2}$/.test(s) ? s.slice(5).replace('-', '/') : s;
}

export function MarketPage({
  onOpenStock,
  onOpenSector,
}: {
  onOpenStock: (code: string) => void;
  onOpenSector: (code: string) => void;
}) {
  const { theme } = useTheme();
  const { isLoggedIn, authRequired, openLoginModal } = useAuth();
  const { toast } = useToast();
  const qc = useQueryClient();

  const [showMetrics, setShowMetrics] = useState<boolean>(() => {
    try {
      const saved = localStorage.getItem('astock_indicators');
      return saved === null ? true : saved === '1';
    } catch {
      return true;
    }
  });
  const [watchFilter, setWatchFilter] = useState('');
  const [addInput, setAddInput] = useState('');
  const [addSuggestions, setAddSuggestions] = useState<SearchItem[]>([]);
  const [sugOpen, setSugOpen] = useState(false);
  const [selectedFlowBk, setSelectedFlowBk] = useState<string>('');
  const [activeIndex, setActiveIndex] = useState<MarketIndex | null>(null);
  const [confirmRemoveWatch, setConfirmRemoveWatch] = useState<{ code: string; name: string } | null>(null);
  const addSeqRef = useRef(0);

  const marketQ = useQuery({
    queryKey: ['market'],
    queryFn: () => apiFetch<MarketData>('/api/market'),
    staleTime: 15_000,
    refetchInterval: (query) =>
      query.state.data?.session_state === '盘中' ? 20_000 : false,
  });

  const watchQ = useQuery({
    queryKey: ['watchlist'],
    queryFn: () => apiFetch<WatchItem[]>('/api/watchlist'),
    staleTime: 30_000,
  });

  const holdingsQ = useQuery({
    queryKey: ['holdings'],
    queryFn: () =>
      apiFetch<WatchItem[]>('/api/holdings', { skipAuthIntercept: !isLoggedIn }).catch(() => []),
    staleTime: 30_000,
  });

  const flowQ = useQuery({
    queryKey: ['market-flow'],
    queryFn: () => apiFetch<FlowResponse>('/api/market/flow'),
    staleTime: 120_000,
  });

  const indices = marketQ.data?.indices || [];
  const marketDate = marketQ.data?.date || '';

  const sparkQueries = useQueries({
    queries: indices.map((idx) => ({
      queryKey: [
        'index-chart',
        idx.code,
        marketDate,
        idx.is_live ? idx.quote_date || 'live' : 'eod',
      ],
      queryFn: () =>
        apiFetch<ChartResponse>(
          `/api/chart/${encodeURIComponent(idx.code)}${idx.is_live ? '?live=1' : ''}`,
        ),
      enabled: Boolean(!idx.no_data && /^(sh|sz)\d{6}$/.test(idx.code) && marketDate),
      staleTime: idx.is_live ? 20_000 : 300_000,
    })),
  });

  // Flow lists & selected sector
  const validFlowRows = useMemo(
    () => (flowQ.data?.rows || []).filter((r) => r.main != null),
    [flowQ.data],
  );
  const topInflow = useMemo(
    () =>
      validFlowRows
        .filter((r) => (r.main ?? 0) > 0)
        .sort((a, b) => (b.main ?? 0) - (a.main ?? 0))
        .slice(0, 10),
    [validFlowRows],
  );
  const topOutflow = useMemo(
    () =>
      validFlowRows
        .filter((r) => (r.main ?? 0) < 0)
        .sort((a, b) => (a.main ?? 0) - (b.main ?? 0))
        .slice(0, 10),
    [validFlowRows],
  );

  useEffect(() => {
    const firstBk = topInflow[0]?.bk || topOutflow[0]?.bk;
    if (!selectedFlowBk && firstBk) {
      setSelectedFlowBk(firstBk);
    }
  }, [selectedFlowBk, topInflow, topOutflow]);

  const activeFlowRow: FlowRow | undefined = useMemo(
    () => validFlowRows.find((r) => r.bk === selectedFlowBk) || topInflow[0] || topOutflow[0],
    [validFlowRows, selectedFlowBk, topInflow, topOutflow],
  );

  const flowHistQ = useQuery({
    queryKey: ['flow-history', activeFlowRow?.bk],
    queryFn: () =>
      apiFetch<FlowHistoryResponse>(
        `/api/market/flow/history?bk=${encodeURIComponent(activeFlowRow!.bk)}&days=30`,
      ),
    enabled: Boolean(activeFlowRow?.bk),
    staleTime: 180_000,
    placeholderData: (prev) => prev,
  });

  // Watchlist search autocomplete
  useEffect(() => {
    const q = addInput.trim();
    if (!q) {
      setAddSuggestions([]);
      setSugOpen(false);
      return;
    }
    const seq = ++addSeqRef.current;
    const timer = window.setTimeout(async () => {
      try {
        const res = await apiFetch<{ items?: SearchItem[] }>(
          `/api/search?q=${encodeURIComponent(q)}&limit=14`,
        );
        if (seq !== addSeqRef.current) return;
        const stocks = (res?.items || []).filter(
          (it) => it.kind === 'stock' && it.code && !/^pt/i.test(it.code),
        );
        setAddSuggestions(stocks.slice(0, 10));
        setSugOpen(true);
      } catch {
        if (seq === addSeqRef.current) setAddSuggestions([]);
      }
    }, 150);
    return () => window.clearTimeout(timer);
  }, [addInput]);

  const addWatchMut = useMutation({
    mutationFn: ({ code, name }: { code: string; name: string }) =>
      apiFetch<{ list?: WatchItem[]; item?: { name?: string }; created?: boolean }>('/api/watchlist', {
        method: 'POST',
        body: { code, name },
      }),
    onSuccess: (res, vars) => {
      if (res?.list) qc.setQueryData(['watchlist'], res.list);
      else void qc.invalidateQueries({ queryKey: ['watchlist'] });
      setAddInput('');
      setSugOpen(false);
      const nm = res?.item?.name || vars.name || vars.code;
      toast(res?.created ? `已加入自选：${nm}` : `该股已在自选清单中：${nm}`);
    },
    onError: (err) => toast(err instanceof Error ? `添加失败：${err.message}` : '添加失败', true),
  });

  const delWatchMut = useMutation({
    mutationFn: (code: string) =>
      apiFetch<{ list?: WatchItem[] }>(`/api/watchlist/${encodeURIComponent(code)}`, {
        method: 'DELETE',
      }),
    onSuccess: (res, code) => {
      if (res?.list) qc.setQueryData(['watchlist'], res.list);
      else void qc.invalidateQueries({ queryKey: ['watchlist'] });
      toast(`已移出自选：${code}`);
    },
    onError: (err) => toast(err instanceof Error ? `移除失败：${err.message}` : '移除失败', true),
  });

  const handleAddWatch = (code: string, name = '') => {
    const clean = code.trim().toLowerCase();
    if (!clean) return;
    if (authRequired && !isLoggedIn) {
      openLoginModal();
      return;
    }
    addWatchMut.mutate({ code: clean, name });
  };

  const handleAddSubmit = () => {
    const raw = addInput.trim();
    if (!raw) {
      toast('请输入股票名称或代码', true);
      return;
    }
    const parsed = parseStockCode(raw);
    if (parsed) {
      handleAddWatch(parsed, '');
      return;
    }
    const exact = addSuggestions.find((s) => s.name === raw);
    if (exact) {
      handleAddWatch(exact.code, exact.name || '');
    } else if (addSuggestions.length === 1) {
      handleAddWatch(addSuggestions[0].code, addSuggestions[0].name || '');
    } else {
      setSugOpen(true);
    }
  };

  // Combined watchlist + holdings rows (mark held stocks as 持仓)
  const watchRows = useMemo(() => {
    const w = watchQ.data || [];
    const h = holdingsQ.data || [];
    const heldSet = new Set(h.map((item) => item.code));
    const combined = [
      ...w.map((item) => ({ ...item, _src: (heldSet.has(item.code) ? '持仓' : '自选') as '持仓' | '自选' })),
      ...h.filter((hi) => !w.some((wi) => wi.code === hi.code)).map((item) => ({ ...item, _src: '持仓' as const })),
    ];
    const needle = watchFilter.trim().toLowerCase();
    if (!needle) return combined;
    return combined.filter(
      (r) => r.code.toLowerCase().includes(needle) || (r.name || '').toLowerCase().includes(needle),
    );
  }, [watchQ.data, holdingsQ.data, watchFilter]);

  // Index aggregate position summary (interval-intersection matching Weinstein stage guidance)
  const posSummary = useMemo(() => {
    const m = marketQ.data;
    if (!m || !indices.length) return null;
    if (m.health?.expected && m.date !== m.health.expected) {
      return { degraded: true as const, text: '指数数据待核验，暂停综合仓位提示' };
    }
    const valid = indices.filter((i) => !i.no_data && i.stage);
    if (valid.length < 4) return null;
    const ranges: Record<number, [number, number]> = {
      1: [20, 40],
      2: [60, 80],
      3: [30, 50],
      4: [0, 20],
    };
    let loSum = 0;
    let hiSum = 0;
    let s2Count = 0;
    for (const idx of valid) {
      const [lo, hi] = ranges[idx.stage!] || [0, 20];
      loSum += lo;
      hiSum += hi;
      if (idx.stage === 2) s2Count += 1;
    }
    const lo = Math.round(loSum / valid.length / 5) * 5;
    const hi = Math.round(hiSum / valid.length / 5) * 5;
    const advice =
      s2Count >= 3
        ? STAGE_POSITIONS[2]
        : s2Count >= 2
          ? { ...STAGE_POSITIONS[3], pct: `${lo}–${hi}%`, act: '结构分化 / 择强控仓' }
          : lo >= 20
            ? { ...STAGE_POSITIONS[1], pct: `${lo}–${hi}%`, act: '轻仓试探 / 严控回撤' }
            : { ...STAGE_POSITIONS[4], pct: `${lo}–${hi}%`, act: '防守为主 / 等待右侧信号' };
    return {
      degraded: false as const,
      advice: { ...advice, pct: `${lo}–${hi}%` },
      detail: `${s2Count}/${valid.length} 只核心指数处于 S2 上升阶段`,
    };
  }, [marketQ.data, indices]);

  // Flow ECharts option
  const flowChartOption: EChartsOption | null = useMemo(() => {
    const days = flowHistQ.data?.days || [];
    if (!days.length) return null;
    const pal = getBroadsheetChartPalette(theme);

    return {
      animation: false,
      backgroundColor: 'transparent',
      grid: { left: 48, right: 14, top: 20, bottom: 26 },
      tooltip: {
        trigger: 'axis',
        ...pal.tooltip,
        formatter: (params: unknown) => {
          const arr = Array.isArray(params) ? params : [params];
          const first = arr[0] as { dataIndex?: number } | undefined;
          const d = first?.dataIndex != null ? days[first.dataIndex] : undefined;
          if (!d) return '';
          const up = (d.chg || 0) >= 0;
          return `<b>${d.date}</b> · <span style="color:${up ? pal.up : pal.down}">${fmtPct(d.chg)}</span><br/>主力净额：<b>${fmtBillion(d.main)}</b>（占比 ${fmtNum(d.main_pct, 1)}%）<br/>超大单 ${fmtBillion(d.super)} · 大单 ${fmtBillion(d.big)}`;
        },
      },
      xAxis: {
        type: 'category',
        data: days.map((d) => flowDayLabel(d.date)),
        axisTick: { show: false },
        axisLine: { lineStyle: { color: pal.line } },
        axisLabel: { color: pal.muted, fontSize: 10.5, hideOverlap: true },
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: { color: pal.muted, fontSize: 10.5, formatter: (v: number) => `${v.toFixed(0)}亿` },
        splitLine: { lineStyle: { color: pal.split } },
      },
      series: [
        {
          type: 'bar',
          barMaxWidth: 16,
          data: days.map((d) => {
            const val = d.main == null ? 0 : +(d.main / 1e8).toFixed(2);
            return {
              value: val,
              itemStyle: {
                color: val >= 0 ? pal.up : pal.down,
                borderRadius: [0, 0, 0, 0],
              },
            };
          }),
          markLine: {
            symbol: 'none',
            silent: true,
            label: { show: false },
            data: [{ yAxis: 0, lineStyle: { color: pal.line, width: 1 } }],
          },
        },
      ],
    };
  }, [flowHistQ.data, theme]);

  const flowSummary = useMemo(() => {
    const vals = (flowHistQ.data?.days || []).filter((d) => d.main != null);
    if (!vals.length) return null;
    const isBucket = vals.some((d) => !/^\d{4}-\d{2}-\d{2}$/.test(d.date));
    if (isBucket) {
      return { isBucket: true as const, count: vals.length, sum: 0, pos: 0, note: flowHistQ.data?.note };
    }
    const sum = vals.reduce((a, d) => a + (d.main || 0), 0) / 1e8;
    const pos = vals.filter((d) => (d.main || 0) >= 0).length;
    return { isBucket: false as const, count: vals.length, sum, pos, note: flowHistQ.data?.note };
  }, [flowHistQ.data]);

  const m = marketQ.data;
  const s = m?.sentiment;
  const sectorTotal = m?.coverage?.sectors_current || m?.distribution?.reduce((a, b) => a + b.count, 0) || 0;
  const modalIndex = useMemo(
    () => (activeIndex ? indices.find((x) => x.code === activeIndex.code) || activeIndex : null),
    [activeIndex, indices],
  );
  const livePhaseLabel =
    m?.session_state === '午休'
      ? '早盘收盘'
      : m?.session_state === '盘后'
        ? '当日收盘'
        : '盘中实时';

  return (
    <div className="page-frame space-y-5">
      {/* Broadsheet Edition Dateline */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-2.5 text-[12px] text-muted">
        <div className="flex flex-wrap items-center gap-3">
          {m?.indices_live ? (
            <>
              <span className="inline-flex items-center gap-1.5 text-ink">
                <span
                  className="h-1.5 w-1.5 rounded-[1px]"
                  style={{ background: 'var(--up)' }}
                  aria-hidden="true"
                />
                <b className="font-display text-[13.5px] font-bold">
                  指数{livePhaseLabel} {m.indices_quote_date?.slice(5) || ''}{' '}
                  {m.indices_quote_time || ''}
                </b>
              </span>
              {m.date && (
                <span className="border-l border-line pl-3">
                  阶段与情绪基准 {m.date}
                  {m.generated_at ? ` · 快照 ${m.generated_at}` : ''}
                </span>
              )}
            </>
          ) : (
            <>
              <span>
                <b className="font-display text-[13.5px] font-bold text-ink">
                  <ShuffleText text={m?.date || '加载中…'} triggerKey={m?.date} duration={0.28} stagger={0.02} />
                </b>
                {m?.date ? ' · 收盘简报' : ''}
              </span>
              {m?.generated_at && (
                <span className="border-l border-line pl-3">快照 {m.generated_at}</span>
              )}
            </>
          )}
        </div>
        {m?.health && (() => {
          const isDegraded =
            m.health.ok === false ||
            (m.health.status != null && m.health.status !== 'ok') ||
            Boolean(m.health.issues && m.health.issues.length > 0);
          const healthText =
            m.health.summary ||
            (isDegraded ? m.health.issues?.[0] || '数据受限，仅供回看' : '快照核验完整');
          return (
            <details className="text-[11.5px] text-metric">
              <summary className="flex cursor-pointer list-none items-center gap-2 font-medium">
                <span
                  className="h-1.5 w-1.5 rounded-[1px]"
                  style={{ background: isDegraded ? 'var(--warn)' : 'var(--down)' }}
                />
                {healthText}
              </summary>
              {m.health.issues?.length ? (
                <div className="mt-2 space-y-1 border-t border-line pt-2 text-[11.5px] text-muted">
                  {m.health.issues.map((line, i) => (
                    <div key={i}>{line}</div>
                  ))}
                </div>
              ) : null}
            </details>
          );
        })()}
      </div>

      {/* Major Indices Broadsheet Strip */}
      <div>
        <div className="mb-3 flex flex-wrap items-baseline gap-3">
          <h2 className="font-display text-[18px] font-bold tracking-[-0.015em] text-ink">
            <ShuffleText text="核心指数行情" duration={0.28} stagger={0.02} />
          </h2>
          {posSummary && (
            <div className="flex flex-wrap items-baseline gap-2 border-l border-line pl-3 text-[12.5px] text-muted">
              {posSummary.degraded ? (
                <span>{posSummary.text}</span>
              ) : (
                <>
                  <span>综合仓位参考</span>
                  <strong
                    className="font-display text-[16px] font-bold"
                    style={{ color: `var(--s${posSummary.advice.stage})` }}
                  >
                    {posSummary.advice.pct}
                  </strong>
                  <span className="font-medium text-metric">{posSummary.advice.act}</span>
                  <span className="hidden lg:inline">· {posSummary.detail}</span>
                </>
              )}
            </div>
          )}
          <button
            type="button"
            onClick={() => {
              const next = !showMetrics;
              setShowMetrics(next);
              try {
                localStorage.setItem('astock_indicators', next ? '1' : '0');
              } catch {
                // ignore
              }
            }}
            className="editorial-btn ml-auto border border-line px-2.5 py-1 text-[11.5px] font-medium text-muted hover:border-ink hover:text-ink"
          >
            {showMetrics ? '收起指标' : '展开指标'}
          </button>
        </div>

        {marketQ.isLoading ? (
          <div className="border-t border-b border-line" style={{ borderTopColor: 'var(--line-strong)' }}>
            <LoadingBlock variant="cards" label="正在加载核心指数与阶段评估…" />
          </div>
        ) : marketQ.isError ? (
          <Panel>
            <ErrorState
              title="无法加载大盘快照"
              message={
                marketQ.error instanceof Error ? marketQ.error.message : '请检查后端服务状态或登录凭据'
              }
              onRetry={() => void marketQ.refetch()}
              retryLabel="重新加载"
            />
          </Panel>
        ) : (
          <div
            className="overflow-hidden border-t border-b border-line"
            style={{ borderTopColor: 'var(--line-strong)' }}
          >
            <MetricNumberGroup>
              <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 -ml-px -mt-px">
                {indices.map((idx: MarketIndex, i: number) => {
                  const chg = idx.chg ?? 0;
                  const dir = chg > 0 ? 'up' : chg < 0 ? 'down' : 'flat';
                  const pos = stagePosAdvice(idx.stage);
                  const chartData = sparkQueries[i]?.data;
                  const points = chartData?.bars?.slice(-40).map((b) => b[1]);
                  const dates = chartData?.dates?.slice(-40);
                  const pillStyle =
                    chg > 0
                      ? { color: 'var(--up)', background: 'var(--up-bg)' }
                      : chg < 0
                        ? { color: 'var(--down)', background: 'var(--down-bg)' }
                        : { color: 'var(--muted)', background: 'transparent' };
                  const canOpenIndex = !idx.no_data && /^(sh|sz)\d{6}$/.test(idx.code);

                  return (
                    <article
                      key={idx.code}
                      role={canOpenIndex ? 'button' : undefined}
                      tabIndex={canOpenIndex ? 0 : undefined}
                      aria-label={canOpenIndex ? `查看 ${idx.name} K 线详情` : undefined}
                      title={canOpenIndex ? `点击查看 ${idx.name} K 线详情` : undefined}
                      onClick={() => {
                        if (canOpenIndex) setActiveIndex(idx);
                      }}
                      onKeyDown={(e) => {
                        if (canOpenIndex && (e.key === 'Enter' || e.key === ' ')) {
                          e.preventDefault();
                          setActiveIndex(idx);
                        }
                      }}
                      className={`group relative border-l border-t border-line px-4 py-4 transition-colors ${
                        canOpenIndex
                          ? 'cursor-pointer hover:bg-panel2/55 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-accent'
                          : ''
                      } ${
                        dir === 'up' ? 'desk-card-up' : dir === 'down' ? 'desk-card-down' : ''
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2 min-w-0">
                          <span className="truncate font-display text-[15px] font-bold text-ink">{idx.name}</span>
                          {idx.is_live && (
                            <span
                              className="inline-block h-1.5 w-1.5 shrink-0 rounded-[1px]"
                              style={{ background: 'var(--up)' }}
                              title={`当日行情 ${idx.quote_date || ''} ${idx.quote_time || ''}（阶段指标沿用 ${m?.date || ''} 收盘确认）`}
                            />
                          )}
                          {!idx.no_data ? (
                            <StageBadge stage={idx.stage} sub={idx.sub} confirmed={idx.sub_confirmed} />
                          ) : (
                            <StageBadge stage={0} sub="数据积累中" />
                          )}
                        </div>
                        {!idx.no_data && (
                          <span
                            className="inline-flex shrink-0 items-center gap-1 text-[11px] font-semibold"
                            style={{ color: `var(--s${pos.stage})` }}
                            title={`S${pos.stage} ${pos.act}`}
                          >
                            {pos.pct}
                            {canOpenIndex && (
                              <ArrowUpRight className="h-3.5 w-3.5 text-muted opacity-0 transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100" />
                            )}
                          </span>
                        )}
                      </div>

                      <div className="mt-3 grid grid-cols-[max-content_minmax(0,1fr)] items-end gap-3.5">
                        <div>
                          <div className="font-display text-[30px] font-bold leading-none tracking-[-0.03em] text-ink">
                            <MetricNumber value={idx.price} mode="number" digits={2} willChange />
                          </div>
                          <div className="mt-2">
                            <span
                              className="inline-flex items-center rounded-[2px] px-1.5 py-[2px] text-[13px] font-semibold tabular-nums whitespace-nowrap"
                              style={pillStyle}
                            >
                              <MetricNumber value={idx.chg} mode="pct" digits={2} willChange />
                            </span>
                          </div>
                        </div>
                        <Sparkline
                          points={points}
                          dates={dates}
                          direction={dir}
                          loading={sparkQueries[i]?.isLoading}
                        />
                      </div>

                      {showMetrics && !idx.no_data && (
                        <div className="mt-3.5 grid grid-cols-2 gap-x-4 gap-y-1 border-t border-tdline pt-2.5 text-[11.5px] text-muted">
                          <div className="flex items-center justify-between gap-1">
                            <span>距年线</span>
                            <b className={`font-semibold ${dirClass(idx.dev250)}`}>
                              <MetricNumber value={idx.dev250} mode="pct" digits={2} />
                            </b>
                          </div>
                          <div className="flex items-center justify-between gap-1">
                            <span>5周斜率</span>
                            <b className={`font-semibold ${dirClass(idx.slope_5w)}`}>
                              <MetricNumber value={idx.slope_5w} mode="pct" digits={2} />
                            </b>
                          </div>
                          <div className="flex items-center justify-between gap-1">
                            <span>RS60</span>
                            <b className={`font-semibold ${dirClass(idx.rs60)}`}>
                              <MetricNumber value={idx.rs60} mode="number" digits={1} />
                            </b>
                          </div>
                          <div className="flex items-center justify-between gap-1">
                            <span>距52周高</span>
                            <b className={`font-semibold ${dirClass(idx.dist52)}`}>
                              <MetricNumber value={idx.dist52} mode="pct" digits={2} />
                            </b>
                          </div>
                        </div>
                      )}
                    </article>
                  );
                })}
              </div>
            </MetricNumberGroup>
          </div>
        )}
      </div>

      {/* Middle 2-Column Broadsheet Spread: Breadth + Stage Distribution | Watchlist */}
      <div className="grid grid-cols-1 gap-7 xl:grid-cols-[minmax(0,0.78fr)_minmax(0,1.38fr)] items-start">
        <div className="space-y-6">
          {/* Market Sentiment */}
          <Panel>
            <PanelHeader
              title="市场情绪"
              hint={
                s?.status === 'ok'
                  ? `收盘 · ${s.date || m?.date || ''}`
                  : s?.status === 'stale'
                    ? `数据滞后 · ${s.date || ''}`
                    : 'EOD 全市场快照'
              }
            />
            {marketQ.isLoading ? (
              <LoadingBlock compact label="正在加载市场情绪…" />
            ) : s && s.status === 'ok' && s.total ? (
              <MetricNumberGroup>
                <div>
                  <div className="flex items-baseline justify-between gap-2 text-[12.5px]">
                    <span className="text-up font-medium">
                      上涨{' '}
                      <b className="font-display text-[25px] font-bold tracking-[-0.02em] ml-1">
                        <MetricNumber value={s.up} mode="int" digits={0} />
                      </b>
                    </span>
                    <span className="text-muted">
                      平盘{' '}
                      <b className="font-display text-[16px] font-semibold text-metric ml-1">
                        <MetricNumber value={s.flat} mode="int" digits={0} />
                      </b>
                    </span>
                    <span className="text-down font-medium">
                      下跌{' '}
                      <b className="font-display text-[25px] font-bold tracking-[-0.02em] ml-1">
                        <MetricNumber value={s.down} mode="int" digits={0} />
                      </b>
                    </span>
                  </div>

                  <div className="my-3 flex h-[6px] gap-[2px] overflow-hidden bg-panel2">
                    {s.up ? <i className="bg-up" style={{ flex: s.up }} /> : null}
                    {s.flat ? <i className="bg-muted/50" style={{ flex: s.flat }} /> : null}
                    {s.down ? <i className="bg-down" style={{ flex: s.down }} /> : null}
                  </div>

                  <div className="flex items-center justify-between text-[11.5px] text-muted">
                    <span>
                      占比 <MetricNumber value={s.up_ratio} mode="number" digits={2} suffix="%" />
                    </span>
                    <span>
                      共 <MetricNumber value={s.total} mode="int" digits={0} /> 家
                    </span>
                    <span>
                      占比 <MetricNumber value={s.down_ratio} mode="number" digits={2} suffix="%" />
                    </span>
                  </div>

                  <div className="mt-4 grid grid-cols-3 divide-x divide-line border-y border-tdline py-2.5">
                    <div className="pr-3">
                      <div className="text-[11px] text-muted">涨停 / 跌停</div>
                      <div className="mt-1 font-display text-[18px] font-bold">
                        <span className="text-up">
                          <MetricNumber value={s.limit_up} mode="int" digits={0} />
                        </span>
                        <span className="mx-1 text-muted font-normal">/</span>
                        <span className="text-down">
                          <MetricNumber value={s.limit_down} mode="int" digits={0} />
                        </span>
                      </div>
                    </div>
                    <div className="px-3">
                      <div className="text-[11px] text-muted">涨跌家数比</div>
                      <div className="mt-1 font-display text-[18px] font-bold text-ink">
                        <MetricNumber value={s.updown_ratio} mode="number" digits={2} />
                      </div>
                    </div>
                    <div className="pl-3">
                      <div className="text-[11px] text-muted">涨跌停比</div>
                      <div className="mt-1 font-display text-[18px] font-bold text-ink">
                        <MetricNumber
                          value={s.limit_down && s.limit_up != null ? s.limit_up / s.limit_down : null}
                          mode="number"
                          digits={2}
                        />
                      </div>
                    </div>
                  </div>
                </div>
              </MetricNumberGroup>
            ) : (
              <div className="py-5 text-[12.5px] text-muted">情绪数据暂不可用</div>
            )}
          </Panel>

          {/* Industry Stage Distribution */}
          <Panel>
            <PanelHeader
              title="行业阶段分布"
              hint={`申万二级 · ${sectorTotal}/${m?.coverage?.sectors_total ?? 124} 可用`}
            />
            {marketQ.isLoading ? (
              <LoadingBlock compact label="正在加载行业阶段分布…" />
            ) : (
              <MetricNumberGroup>
                <div className="space-y-3">
                  {(m?.distribution || []).map((d) => {
                    const pctW = sectorTotal ? (d.count / sectorTotal) * 100 : 0;
                    return (
                      <div key={d.stage} className="grid grid-cols-[92px_1fr_46px] items-center gap-3 text-[12.5px]">
                        <span className="whitespace-nowrap font-medium text-metric">{d.name}</span>
                        <div className="h-[5px] overflow-hidden bg-panel2">
                          <div
                            className="h-full transition-[width] duration-300"
                            style={{ width: `${pctW}%`, background: `var(--s${d.stage})` }}
                          />
                        </div>
                        <span className="text-right font-semibold text-ink">
                          <MetricNumber value={d.count} mode="int" digits={0} /> 个
                        </span>
                      </div>
                    );
                  })}
                </div>
              </MetricNumberGroup>
            )}
            {m?.s2_list && (
              <p className="mt-4 border-t border-tdline pt-3 text-[12px] leading-relaxed text-muted">
                <b className="font-semibold text-ink">Stage 2 名单（{m.s2_list.length}）</b>：
                {m.s2_list.length ? m.s2_list.join(' · ') : '暂无'}
              </p>
            )}
          </Panel>
        </div>

        {/* Watchlist Panel */}
        <Panel className="flex flex-col xl:border-l xl:border-line xl:pl-7">
          <PanelHeader
            title="自选与持仓快览"
            hint="点击直达关键点 K 线"
            actions={
              <div className="flex items-center gap-2">
                <div className="relative">
                  <Search className="pointer-events-none absolute left-1 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
                  <input
                    type="text"
                    value={addInput}
                    onChange={(e) => setAddInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        e.preventDefault();
                        handleAddSubmit();
                      } else if (e.key === 'Escape') {
                        setSugOpen(false);
                      }
                    }}
                    placeholder="添加股票名称或代码"
                    className="h-7 w-[164px] border-0 border-b border-line bg-transparent pl-6 pr-5 text-[12px] text-ink outline-none focus:border-ink"
                  />
                  {addInput && (
                    <button
                      type="button"
                      onClick={() => {
                        setAddInput('');
                        setSugOpen(false);
                      }}
                      className="absolute right-0.5 top-1/2 -translate-y-1/2 text-muted hover:text-ink"
                      aria-label="清空"
                    >
                      <X className="h-3.5 w-3.5" />
                    </button>
                  )}
                  {sugOpen && addSuggestions.length > 0 && (
                    <div className="desk-float absolute right-0 top-[calc(100%+6px)] z-40 w-[290px] max-h-[240px] overflow-auto p-1">
                      {addSuggestions.map((it) => (
                        <button
                          key={it.code}
                          type="button"
                          onMouseDown={(e) => {
                            e.preventDefault();
                            handleAddWatch(it.code, it.name || '');
                          }}
                          className="flex w-full items-center justify-between gap-2 px-2.5 py-1.5 text-left text-[12.5px] hover:bg-panel2"
                        >
                          <span className="truncate font-semibold text-ink">{it.name || it.code}</span>
                          <span className="text-[11px] text-muted">{it.code}</span>
                          <Plus className="h-3.5 w-3.5 shrink-0 text-accent" />
                        </button>
                      ))}
                    </div>
                  )}
                </div>
                <button
                  type="button"
                  onClick={handleAddSubmit}
                  disabled={addWatchMut.isPending}
                  className="editorial-btn inline-flex h-7 items-center gap-1 border border-line bg-panel2/70 px-2.5 text-[12px] font-semibold text-ink hover:border-muted hover:bg-panel2 disabled:opacity-50"
                >
                  <Plus className="h-3 w-3" />
                  添加
                </button>
              </div>
            }
          />

          <div className="mb-2.5 flex items-center gap-2 border-b border-tdline pb-1.5">
            <Search className="h-3.5 w-3.5 text-muted" />
            <input
              type="text"
              value={watchFilter}
              onChange={(e) => setWatchFilter(e.target.value)}
              placeholder="筛选自选股名称 / 代码…"
              className="flex-1 bg-transparent text-[12.5px] text-ink outline-none placeholder:text-muted"
            />
            <span className="text-[11.5px] text-muted">{watchRows.length} 只</span>
          </div>

          <div className="overflow-x-auto max-h-[410px] overflow-y-auto">
            {watchQ.isLoading && watchRows.length === 0 ? (
              <LoadingBlock variant="table" label="正在加载自选与持仓快览…" />
            ) : watchQ.isError && watchRows.length === 0 ? (
              <ErrorState
                title="自选股加载失败"
                message={watchQ.error instanceof Error ? watchQ.error.message : '请检查服务状态后重试'}
                onRetry={() => void watchQ.refetch()}
              />
            ) : watchRows.length === 0 ? (
              <EmptyState title="暂无自选股" description="在右上角输入股票名称或代码添加观察标的。" />
            ) : (
              <table className="editorial-table min-w-[660px] [&_th]:px-1.5 [&_td]:px-1.5">
                <thead className="sticky top-0 z-10">
                  <tr>
                    <th className="text-left">代码</th>
                    <th className="text-left">名称</th>
                    <th className="text-left">来源</th>
                    <th className="text-right">现价</th>
                    <th className="text-right">涨跌幅</th>
                    <th className="text-left">细分态</th>
                    <th className="text-right">距52周高</th>
                    <th className="text-right">RS60</th>
                    <th className="text-right">关键点</th>
                    <th className="text-left">最近信号</th>
                    <th className="w-10 text-center">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {watchRows.map((r) => {
                    const sig = r.alert || r.last_signal;
                    return (
                      <tr
                        key={r.code}
                        onClick={() => onOpenStock(r.code)}
                        className="cursor-pointer"
                      >
                        <td className="text-[11.5px] text-muted whitespace-nowrap">{r.code}</td>
                        <td className="font-semibold text-ink whitespace-nowrap">
                          {r.name || r.code}
                        </td>
                        <td className="text-[11.5px] font-medium whitespace-nowrap">
                          <span
                            className="inline-block whitespace-nowrap"
                            style={{ color: r._src === '持仓' ? 'var(--up)' : 'var(--accent)' }}
                          >
                            {r._src}
                          </span>
                        </td>
                        <td className={`text-right font-semibold whitespace-nowrap ${dirClass(r.chg)}`}>
                          {fmtNum(r.price, 2)}
                        </td>
                        <td className={`text-right font-semibold whitespace-nowrap ${dirClass(r.chg)}`}>
                          {fmtPct(r.chg)}
                        </td>
                        <td className="whitespace-nowrap">
                          {r.sub ? (
                            <StageBadge stage={r.stage} sub={r.sub} confirmed={r.sub_confirmed} />
                          ) : (
                            <span className="text-[11px] text-muted whitespace-nowrap">待快照</span>
                          )}
                        </td>
                        <td className={`text-right whitespace-nowrap ${dirClass(r.dist52)}`}>{fmtPct(r.dist52)}</td>
                        <td className={`text-right font-semibold whitespace-nowrap ${dirClass(r.rs60)}`}>
                          {fmtNum(r.rs60, 1)}
                        </td>
                        <td className="text-right text-metric whitespace-nowrap">
                          {fmtNum(r.pivot ?? sig?.pivot, 2)}
                        </td>
                        <td className="whitespace-nowrap text-[11.5px]">
                          {sig ? (
                            <span
                              className="font-semibold whitespace-nowrap"
                              style={{ color: sig.type === 'buy' ? 'var(--up)' : 'var(--down)' }}
                            >
                              {sig.type === 'buy' ? '买点' : '卖点'} {(sig.date || '').slice(5)}
                            </span>
                          ) : (
                            <span className="text-muted">—</span>
                          )}
                        </td>
                        <td className="text-center whitespace-nowrap">
                          {r._src === '自选' ? (
                            <button
                              type="button"
                              title={`移出自选 ${r.name || r.code}`}
                              aria-label={`移出自选 ${r.name || r.code}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                setConfirmRemoveWatch({ code: r.code, name: r.name || r.code });
                              }}
                              className="editorial-btn inline-grid h-5 w-5 place-items-center text-muted hover:text-up"
                            >
                              <X className="h-3.5 w-3.5" />
                            </button>
                          ) : (
                            <span className="text-muted">—</span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </div>
        </Panel>
      </div>

      {/* Industry Capital Flow Broadsheet Spread */}
      <Panel>
        <PanelHeader
          title="行业资金流向"
          hint={`主力净流入 = 超大单 + 大单 · 单击对比历史 · 双击进入行业板块${flowQ.data?.asof ? ` · ${flowQ.data.asof}` : ''}`}
        />

        {flowQ.isLoading ? (
          <LoadingBlock variant="table" label="正在加载行业主力资金流…" />
        ) : flowQ.isError ? (
          <ErrorState
            title="行业资金流加载失败"
            message={flowQ.error instanceof Error ? flowQ.error.message : '请检查网络或服务状态'}
            onRetry={() => void flowQ.refetch()}
          />
        ) : !validFlowRows.length ? (
          <EmptyState title="暂无资金流数据" description="上游接口暂不可用，或当日主力资金快照尚未更新。" />
        ) : (
          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2 xl:grid-cols-[1fr_1fr_1.35fr] xl:gap-0 xl:divide-x divide-line">
            {[
              { title: '主力净流入前十', rows: topInflow, tone: 'text-up' },
              { title: '主力净流出前十', rows: topOutflow, tone: 'text-down' },
            ].map((col, ci) => (
              <div key={col.title} className={ci === 0 ? 'xl:pr-5' : 'xl:px-5'}>
                <div className={`mb-2 font-display text-[14px] font-bold ${col.tone}`}>{col.title}</div>
                <div className="grid grid-cols-[18px_minmax(82px,1fr)_52px_66px_46px] gap-1 border-b border-line pb-1.5 text-[11px] text-muted">
                  <span>#</span>
                  <span>行业</span>
                  <span className="text-right">涨跌幅</span>
                  <span className="text-right">主力净额</span>
                  <span className="text-right">净占比</span>
                </div>
                <div className="divide-y divide-tdline">
                  {col.rows.map((r, i) => {
                    const selected = activeFlowRow?.bk === r.bk;
                    return (
                      <button
                        key={r.bk}
                        type="button"
                        onClick={() => setSelectedFlowBk(r.bk)}
                        onDoubleClick={() => r.code && onOpenSector(r.code)}
                        className={`grid w-full grid-cols-[18px_minmax(82px,1fr)_52px_66px_46px] items-center gap-1 px-1 py-1.5 text-left text-[12.5px] transition-colors ${
                          selected ? 'bg-panel2 font-semibold' : 'hover:bg-panel2/50'
                        }`}
                      >
                        <span className="text-[11px] text-muted">{i + 1}</span>
                        <span className="flex items-center gap-1.5 truncate font-medium text-ink">
                          <span className="truncate">{r.name}</span>
                          {r.stage != null && (
                            <span className="shrink-0 text-[10px] font-semibold text-accent">
                              {r.approx ? `≈S${r.stage}` : `S${r.stage}`}
                            </span>
                          )}
                        </span>
                        <span className={`text-right font-medium ${dirClass(r.chg)}`}>{fmtPct(r.chg)}</span>
                        <span className={`text-right font-semibold ${dirClass(r.main)}`}>
                          {fmtBillion(r.main)}
                        </span>
                        <span className="text-right text-[11.5px] text-muted">
                          {r.main_pct == null ? '—' : `${r.main_pct >= 0 ? '+' : ''}${r.main_pct.toFixed(1)}%`}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            ))}

            {/* Historical Flow Bar Chart */}
            <div className="flex flex-col justify-between lg:col-span-2 xl:col-span-1 xl:pl-6">
              <div>
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <div className="font-display text-[15px] font-bold text-ink">
                    {activeFlowRow ? (
                      <>
                        <ShuffleText
                          text={activeFlowRow.name}
                          triggerKey={activeFlowRow.bk}
                          duration={0.28}
                          stagger={0.02}
                        />
                        {` · ${flowSummary?.isBucket ? '阶段累计主力资金' : '近 30 日主力资金'}`}
                      </>
                    ) : (
                      '选择行业查看趋势'
                    )}
                  </div>
                  {activeFlowRow?.code && (
                    <button
                      type="button"
                      onClick={() => onOpenSector(activeFlowRow.code!)}
                      className="inline-flex items-center gap-1 text-[11.5px] font-medium text-accent hover:underline"
                    >
                      进入板块
                      <ArrowRight className="h-3 w-3" />
                    </button>
                  )}
                </div>
                {flowSummary && (
                  <MetricNumberGroup>
                    <div className="mt-1 text-[11.5px] text-muted">
                      {flowSummary.isBucket ? (
                        <span>{flowSummary.note || '腾讯源区间累计口径（今日 / 近5日 / 近20日）'}</span>
                      ) : (
                        <>
                          近 {flowSummary.count} 日累计{' '}
                          <b className={flowSummary.sum >= 0 ? 'text-up' : 'text-down'}>
                            <MetricNumber
                              value={flowSummary.sum}
                              mode="signed"
                              digits={2}
                              suffix="亿"
                              format={{ useGrouping: false }}
                            />
                          </b>{' '}
                          · 净流入 <MetricNumber value={flowSummary.pos} mode="int" digits={0} />/{flowSummary.count} 天
                        </>
                      )}
                    </div>
                  </MetricNumberGroup>
                )}
              </div>

              <div className="mt-2 h-[240px]">
                {flowHistQ.isLoading ? (
                  <LoadingBlock variant="chart" compact label="正在绘制资金流历史…" className="h-full" />
                ) : flowHistQ.isError ? (
                  <div className="flex h-full items-center justify-center">
                    <ErrorState
                      className="w-full"
                      title="资金流历史读取失败"
                      message={flowHistQ.error instanceof Error ? flowHistQ.error.message : '请求异常'}
                      onRetry={() => void flowHistQ.refetch()}
                    />
                  </div>
                ) : flowChartOption ? (
                  <EChart option={flowChartOption} className="h-full" />
                ) : (
                  <EmptyState title="暂无资金流走势" description="点击左侧行业查看主力资金柱图。" />
                )}
              </div>
            </div>
          </div>
        )}
      </Panel>

      <footer className="border-t border-line pt-3 pb-2 text-[11.5px] leading-relaxed text-muted">
        行情来源：腾讯、东方财富公开日线与市场概览数据 · 研究框架：温斯坦日线 9 细分态与利弗莫尔关键点 · 仅作投研记录，不构成投资建议。
      </footer>

      <ModalShell
        open={Boolean(modalIndex)}
        onClose={() => setActiveIndex(null)}
        maxWidthClass="max-w-[960px]"
        title={modalIndex ? `${modalIndex.name} · 指数 K 线结构` : ''}
        subtitle={
          modalIndex
            ? `${modalIndex.code} · ${
                modalIndex.is_live
                  ? `当日行情 ${modalIndex.quote_date || ''} ${modalIndex.quote_time || ''}（阶段基准 ${m?.date || ''}）`
                  : m?.date || ''
              } · 综合仓位建议 ${stagePosAdvice(modalIndex.stage).pct}（${stagePosAdvice(modalIndex.stage).act}）`
            : undefined
        }
      >
        {modalIndex && (
          <div className="space-y-4">
            <MetricNumberGroup>
              <div className="flex flex-wrap items-center justify-between gap-4 border-y border-line py-3">
                <div className="flex flex-wrap items-baseline gap-3">
                  <span className="font-display text-[26px] font-bold leading-none tracking-[-0.03em] text-ink">
                    <MetricNumber value={modalIndex.price} mode="number" digits={2} />
                  </span>
                  <span
                    className="inline-flex items-center rounded-[2px] px-1.5 py-[2px] text-[12.5px] font-semibold tabular-nums"
                    style={
                      (modalIndex.chg ?? 0) > 0
                        ? { color: 'var(--up)', background: 'var(--up-bg)' }
                        : (modalIndex.chg ?? 0) < 0
                          ? { color: 'var(--down)', background: 'var(--down-bg)' }
                          : { color: 'var(--muted)', background: 'transparent' }
                    }
                  >
                    <MetricNumber value={modalIndex.chg} mode="pct" digits={2} />
                  </span>
                  <StageBadge
                    stage={modalIndex.stage}
                    sub={modalIndex.sub}
                    confirmed={modalIndex.sub_confirmed}
                  />
                </div>
                <div className="flex flex-wrap items-center gap-x-5 gap-y-1 text-[12px] text-muted">
                  <span>
                    距年线{' '}
                    <b className={`font-semibold ${dirClass(modalIndex.dev250)}`}>
                      <MetricNumber value={modalIndex.dev250} mode="pct" digits={2} />
                    </b>
                  </span>
                  <span>
                    5周斜率{' '}
                    <b className={`font-semibold ${dirClass(modalIndex.slope_5w)}`}>
                      <MetricNumber value={modalIndex.slope_5w} mode="pct" digits={2} />
                    </b>
                  </span>
                  <span>
                    RS60{' '}
                    <b className={`font-semibold ${dirClass(modalIndex.rs60)}`}>
                      <MetricNumber value={modalIndex.rs60} mode="number" digits={1} />
                    </b>
                  </span>
                  <span>
                    距52周高{' '}
                    <b className={`font-semibold ${dirClass(modalIndex.dist52)}`}>
                      <MetricNumber value={modalIndex.dist52} mode="pct" digits={2} />
                    </b>
                  </span>
                </div>
              </div>
            </MetricNumberGroup>

            <KlineChart code={modalIndex.code} name={modalIndex.name} height={420} allowFq={false} />
          </div>
        )}
      </ModalShell>

      <ConfirmModal
        open={Boolean(confirmRemoveWatch)}
        title="移出自选股"
        message={confirmRemoveWatch ? `确定把「${confirmRemoveWatch.name}」移出自选列表？` : ''}
        confirmLabel="移出"
        pending={delWatchMut.isPending}
        onCancel={() => setConfirmRemoveWatch(null)}
        onConfirm={() => {
          if (!confirmRemoveWatch) return;
          const code = confirmRemoveWatch.code;
          setConfirmRemoveWatch(null);
          delWatchMut.mutate(code);
        }}
      />
    </div>
  );
}
