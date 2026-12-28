import { useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowRight, Plus, Search, X } from 'lucide-react';
import { apiFetch } from '../lib/api';
import {
  dirClass,
  fmtBillion,
  fmtLocale,
  fmtNum,
  fmtPct,
  parseStockCode,
  stagePosAdvice,
  STAGE_POSITIONS,
} from '../lib/format';
import { useTheme } from '../context/ThemeContext';
import { useAuth } from '../context/AuthContext';
import { ChangePill, EmptyState, Panel, PanelHeader, StageBadge, useToast } from '../components/ui';
import { Sparkline } from '../components/Sparkline';
import { EChart, type EChartsOption } from '../components/EChart';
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
  const addSeqRef = useRef(0);

  const marketQ = useQuery({
    queryKey: ['market'],
    queryFn: () => apiFetch<MarketData>('/api/market'),
    staleTime: 60_000,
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
      queryKey: ['index-chart', idx.code, marketDate],
      queryFn: () => apiFetch<ChartResponse>(`/api/chart/${encodeURIComponent(idx.code)}`),
      enabled: Boolean(!idx.no_data && /^(sh|sz)\d{6}$/.test(idx.code) && marketDate),
      staleTime: 300_000,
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
    const isDark = theme === 'dark';
    const upColor = isDark ? '#f43f5e' : '#dc2626';
    const downColor = isDark ? '#10b981' : '#059669';
    const axisColor = isDark ? '#8b95a7' : '#64748b';
    const splitColor = isDark ? 'rgba(255,255,255,0.06)' : '#eef0f5';
    const lineColor = isDark ? 'rgba(255,255,255,0.10)' : '#e2e6ee';

    return {
      animation: false,
      backgroundColor: 'transparent',
      grid: { left: 48, right: 14, top: 20, bottom: 26 },
      tooltip: {
        trigger: 'axis',
        backgroundColor: isDark ? 'rgba(14,16,22,0.96)' : 'rgba(255,255,255,0.98)',
        borderColor: lineColor,
        textStyle: { color: isDark ? '#f8fafc' : '#0f172a', fontSize: 12 },
        formatter: (params: unknown) => {
          const arr = Array.isArray(params) ? params : [params];
          const first = arr[0] as { dataIndex?: number } | undefined;
          const d = first?.dataIndex != null ? days[first.dataIndex] : undefined;
          if (!d) return '';
          const up = (d.chg || 0) >= 0;
          return `<b>${d.date}</b> · <span style="color:${up ? upColor : downColor}">${fmtPct(d.chg)}</span><br/>主力净额：<b>${fmtBillion(d.main)}</b>（占比 ${fmtNum(d.main_pct, 1)}%）<br/>超大单 ${fmtBillion(d.super)} · 大单 ${fmtBillion(d.big)}`;
        },
      },
      xAxis: {
        type: 'category',
        data: days.map((d) => flowDayLabel(d.date)),
        axisTick: { show: false },
        axisLine: { lineStyle: { color: lineColor } },
        axisLabel: { color: axisColor, fontSize: 10.5, hideOverlap: true },
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: { color: axisColor, fontSize: 10.5, formatter: (v: number) => `${v.toFixed(0)}亿` },
        splitLine: { lineStyle: { color: splitColor } },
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
                color: val >= 0 ? upColor : downColor,
                borderRadius: val >= 0 ? [4, 4, 0, 0] : [0, 0, 4, 4],
              },
            };
          }),
          markLine: {
            symbol: 'none',
            silent: true,
            label: { show: false },
            data: [{ yAxis: 0, lineStyle: { color: lineColor, width: 1 } }],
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

  return (
    <div className="mx-auto max-w-[1680px] px-3.5 py-3 md:px-7 md:py-4 space-y-4">
      {/* Status & Snapshot Line */}
      <div className="flex flex-wrap items-center justify-between gap-2 text-[12px] text-muted">
        <div className="flex flex-wrap items-center gap-3">
          <span>
            <b className="font-semibold text-ink">{m?.date || '加载中…'}</b>
            {m?.date ? ' · 已收盘' : ''}
          </span>
          {m?.generated_at && (
            <span className="border-l border-line pl-3">快照生成 {m.generated_at}</span>
          )}
        </div>
        {m?.health && (() => {
          const isDegraded =
            m.health.ok === false ||
            (m.health.status != null && m.health.status !== 'ok') ||
            Boolean(m.health.issues && m.health.issues.length > 0);
          const healthText =
            m.health.summary ||
            (isDegraded ? m.health.issues?.[0] || '数据受限，仅供回看' : '快照完整');
          return (
            <details className="rounded-full border border-line bg-panel px-3 py-1 text-[11.5px] text-metric">
              <summary className="flex cursor-pointer list-none items-center gap-2 font-medium">
                <span
                  className="h-2 w-2 rounded-full"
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

      {/* Major Indices Section */}
      <div>
        <div className="mb-3 flex flex-wrap items-center gap-3">
          <h2 className="font-display text-[16.5px] font-bold tracking-[-0.025em] text-ink">
            主要指数
          </h2>
          {posSummary && (
            <div className="flex flex-wrap items-center gap-2 border-l border-line pl-3 text-[12.5px] text-muted">
              {posSummary.degraded ? (
                <span>{posSummary.text}</span>
              ) : (
                <>
                  <span>综合建议仓位</span>
                  <strong
                    className="font-display text-[15px] font-bold"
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
            className="ml-auto rounded-lg border border-line bg-panel px-2.5 py-1 text-[12px] font-medium text-muted hover:text-ink"
          >
            {showMetrics ? '收起指标' : '展开指标'}
          </button>
        </div>

        {marketQ.isLoading ? (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
            {[0, 1, 2, 3].map((k) => (
              <div key={k} className="desk-card h-[168px] animate-pulse bg-panel2/60" />
            ))}
          </div>
        ) : marketQ.isError ? (
          <Panel>
            <div className="flex flex-wrap items-center justify-between gap-3 py-2">
              <div>
                <div className="text-[14px] font-semibold text-ink">无法加载大盘快照</div>
                <div className="mt-0.5 text-[12.5px] text-muted">
                  {marketQ.error instanceof Error ? marketQ.error.message : '请检查后端服务状态或登录凭据'}
                </div>
              </div>
              <button
                type="button"
                onClick={() => void marketQ.refetch()}
                className="h-8 rounded-lg bg-action px-3.5 text-[12.5px] font-semibold text-action-ink"
              >
                重新加载
              </button>
            </div>
          </Panel>
        ) : (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
            {indices.map((idx: MarketIndex, i: number) => {
              const chg = idx.chg ?? 0;
              const dir = chg > 0 ? 'up' : chg < 0 ? 'down' : 'flat';
              const pos = stagePosAdvice(idx.stage);
              const chartData = sparkQueries[i]?.data;
              const points = chartData?.bars?.slice(-40).map((b) => b[1]);
              const dates = chartData?.dates?.slice(-40);

              return (
                <article
                  key={idx.code}
                  className={`desk-card relative overflow-hidden p-4 transition-all hover:-translate-y-0.5 ${
                    dir === 'up' ? 'desk-card-up' : dir === 'down' ? 'desk-card-down' : ''
                  }`}
                >
                  <div
                    className="absolute inset-x-0 top-0 h-[2.5px]"
                    style={{
                      background:
                        dir === 'up'
                          ? 'linear-gradient(90deg, var(--up), color-mix(in srgb, var(--up) 20%, transparent))'
                          : dir === 'down'
                            ? 'linear-gradient(90deg, var(--down), color-mix(in srgb, var(--down) 20%, transparent))'
                            : 'var(--line)',
                    }}
                  />

                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 min-w-0">
                      <span className="truncate text-[13.5px] font-semibold text-ink">{idx.name}</span>
                      {!idx.no_data ? (
                        <StageBadge stage={idx.stage} sub={idx.sub} confirmed={idx.sub_confirmed} />
                      ) : (
                        <StageBadge stage={4} sub="数据积累中" />
                      )}
                    </div>
                    {!idx.no_data && (
                      <span
                        className="shrink-0 rounded-md px-1.5 py-0.5 text-[11px] font-semibold"
                        style={{
                          color: `var(--s${pos.stage})`,
                          background: `color-mix(in srgb, var(--s${pos.stage}) 12%, transparent)`,
                        }}
                        title={`S${pos.stage} ${pos.act}`}
                      >
                        {pos.pct}
                      </span>
                    )}
                  </div>

                  <div className="mt-3 grid grid-cols-[max-content_minmax(0,1fr)] items-end gap-3.5">
                    <div>
                      <div className="font-display text-[28px] font-bold leading-none tracking-[-0.04em] text-ink">
                        {fmtNum(idx.price, 2)}
                      </div>
                      <div className="mt-2">
                        <ChangePill value={idx.chg} text={fmtPct(idx.chg)} />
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
                    <div className="-mx-4 -mb-4 mt-3.5 grid grid-cols-2 gap-x-3 gap-y-1.5 border-t border-tdline bg-panel2/80 px-4 py-2.5 text-[11.5px] text-muted">
                      <div className="flex items-center justify-between gap-1">
                        <span>距年线</span>
                        <b className={`font-semibold ${dirClass(idx.dev250)}`}>{fmtPct(idx.dev250)}</b>
                      </div>
                      <div className="flex items-center justify-between gap-1">
                        <span>5周斜率</span>
                        <b className={`font-semibold ${dirClass(idx.slope_5w)}`}>{fmtPct(idx.slope_5w)}</b>
                      </div>
                      <div className="flex items-center justify-between gap-1">
                        <span>RS60</span>
                        <b className={`font-semibold ${dirClass(idx.rs60)}`}>{fmtNum(idx.rs60, 1)}</b>
                      </div>
                      <div className="flex items-center justify-between gap-1">
                        <span>距52周高</span>
                        <b className="font-semibold text-down">{fmtPct(idx.dist52)}</b>
                      </div>
                    </div>
                  )}
                </article>
              );
            })}
          </div>
        )}
      </div>

      {/* Middle 2-Column Row: Breadth + Stage Distribution | Watchlist */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-[minmax(0,0.8fr)_minmax(0,1.35fr)] items-start">
        <div className="space-y-4">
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
            {s && s.status === 'ok' && s.total ? (
              <div>
                <div className="flex items-baseline justify-between gap-2 text-[12.5px]">
                  <span className="text-up font-medium">
                    上涨 <b className="font-display text-[23px] font-bold tracking-[-0.03em] ml-1">{fmtLocale(s.up, 0)}</b>
                  </span>
                  <span className="text-muted">
                    平盘 <b className="text-[15px] font-semibold text-metric ml-1">{fmtLocale(s.flat, 0)}</b>
                  </span>
                  <span className="text-down font-medium">
                    下跌 <b className="font-display text-[23px] font-bold tracking-[-0.03em] ml-1">{fmtLocale(s.down, 0)}</b>
                  </span>
                </div>

                <div className="my-2.5 flex h-[10px] gap-1 overflow-hidden rounded-full bg-panel2 p-[1px]">
                  {s.up ? <i className="rounded-full bg-up" style={{ flex: s.up }} /> : null}
                  {s.flat ? <i className="rounded-full bg-slate-400" style={{ flex: s.flat }} /> : null}
                  {s.down ? <i className="rounded-full bg-down" style={{ flex: s.down }} /> : null}
                </div>

                <div className="flex items-center justify-between text-[11.5px] text-muted">
                  <span>占比 {fmtNum(s.up_ratio, 2)}%</span>
                  <span>共 {fmtLocale(s.total, 0)} 家</span>
                  <span>占比 {fmtNum(s.down_ratio, 2)}%</span>
                </div>

                <div className="mt-3.5 grid grid-cols-3 gap-2">
                  <div className="rounded-[10px] border border-tdline bg-panel2 px-3 py-2.5">
                    <div className="text-[11.5px] text-muted">涨停 / 跌停</div>
                    <div className="mt-1 font-display text-[17px] font-bold">
                      <span className="text-up">{fmtLocale(s.limit_up, 0)}</span>
                      <span className="mx-1 text-muted">/</span>
                      <span className="text-down">{fmtLocale(s.limit_down, 0)}</span>
                    </div>
                  </div>
                  <div className="rounded-[10px] border border-tdline bg-panel2 px-3 py-2.5">
                    <div className="text-[11.5px] text-muted">涨跌家数比</div>
                    <div className="mt-1 font-display text-[17px] font-bold text-ink">
                      {fmtNum(s.updown_ratio, 2)}
                    </div>
                  </div>
                  <div className="rounded-[10px] border border-tdline bg-panel2 px-3 py-2.5">
                    <div className="text-[11.5px] text-muted">涨跌停比</div>
                    <div className="mt-1 font-display text-[17px] font-bold text-ink">
                      {s.limit_down && s.limit_up != null ? fmtNum(s.limit_up / s.limit_down, 2) : '—'}
                    </div>
                  </div>
                </div>
              </div>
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
            <div className="space-y-3">
              {(m?.distribution || []).map((d) => {
                const pctW = sectorTotal ? (d.count / sectorTotal) * 100 : 0;
                return (
                  <div key={d.stage} className="grid grid-cols-[64px_1fr_44px] items-center gap-3 text-[12.5px]">
                    <span className="font-medium text-metric">{d.name}</span>
                    <div className="h-2 overflow-hidden rounded-full bg-panel2">
                      <div
                        className="h-full rounded-full transition-[width] duration-300"
                        style={{ width: `${pctW}%`, background: `var(--s${d.stage})` }}
                      />
                    </div>
                    <span className="text-right font-semibold text-ink">{d.count} 个</span>
                  </div>
                );
              })}
            </div>
            {m?.s2_list && (
              <p className="mt-3.5 border-t border-tdline pt-3 text-[12px] leading-relaxed text-muted">
                <b className="font-semibold text-ink">Stage 2 名单（{m.s2_list.length}）</b>：
                {m.s2_list.length ? m.s2_list.join(' · ') : '暂无'}
              </p>
            )}
          </Panel>
        </div>

        {/* Watchlist Panel */}
        <Panel className="flex flex-col">
          <PanelHeader
            title="自选股"
            hint="含持仓 · 点击进入关键点图"
            actions={
              <div className="flex items-center gap-2">
                <div className="relative">
                  <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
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
                    placeholder="股票名称或代码"
                    className="h-8 w-[168px] rounded-[9px] border border-line bg-panel2 pl-8 pr-6 text-[12px] text-ink outline-none focus:border-ink"
                  />
                  {addInput && (
                    <button
                      type="button"
                      onClick={() => {
                        setAddInput('');
                        setSugOpen(false);
                      }}
                      className="absolute right-1.5 top-1/2 -translate-y-1/2 text-muted hover:text-ink"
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
                          className="flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-[12.5px] hover:bg-panel2"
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
                  className="inline-flex h-8 items-center gap-1 rounded-[9px] bg-action px-3 text-[12px] font-semibold text-action-ink hover:opacity-90 disabled:opacity-50"
                >
                  <Plus className="h-3.5 w-3.5" />
                  添加
                </button>
              </div>
            }
          />

          <div className="mb-2.5 flex items-center gap-2 rounded-[9px] border border-line bg-panel2 px-3 py-1.5">
            <Search className="h-3.5 w-3.5 text-muted" />
            <input
              type="text"
              value={watchFilter}
              onChange={(e) => setWatchFilter(e.target.value)}
              placeholder="筛选自选股名称 / 代码…"
              className="flex-1 bg-transparent text-[12.5px] text-ink outline-none placeholder:text-muted"
            />
            <span className="text-[11.5px] text-muted">{watchRows.length} 条</span>
          </div>

          <div className="overflow-x-auto max-h-[385px] overflow-y-auto">
            {watchRows.length === 0 ? (
              <EmptyState title="暂无自选股" description="在右上角输入股票名称或代码添加观察标的。" />
            ) : (
              <table className="w-full border-collapse text-[12.5px]">
                <thead className="sticky top-0 z-10 bg-panel2 text-[11.5px] font-semibold text-muted">
                  <tr>
                    <th className="rounded-l-lg px-2 py-2 text-center">操作</th>
                    <th className="px-2 py-2 text-left">代码</th>
                    <th className="px-2 py-2 text-left">名称</th>
                    <th className="px-2 py-2 text-left">来源</th>
                    <th className="px-2 py-2 text-right">现价</th>
                    <th className="px-2 py-2 text-right">涨跌幅</th>
                    <th className="px-2 py-2 text-left">细分态</th>
                    <th className="px-2 py-2 text-right">距52周高</th>
                    <th className="px-2 py-2 text-right">RS60</th>
                    <th className="px-2 py-2 text-right">关键点</th>
                    <th className="rounded-r-lg px-2 py-2 text-left">最近信号</th>
                  </tr>
                </thead>
                <tbody>
                  {watchRows.map((r) => {
                    const sig = r.alert || r.last_signal;
                    return (
                      <tr
                        key={r.code}
                        onClick={() => onOpenStock(r.code)}
                        className="cursor-pointer border-b border-tdline transition-colors hover:bg-panel2"
                      >
                        <td className="px-2 py-2.5 text-center">
                          {r._src === '自选' ? (
                            <button
                              type="button"
                              title={`移出自选 ${r.name || r.code}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                if (window.confirm(`确定把「${r.name || r.code}」移出自选？`)) {
                                  delWatchMut.mutate(r.code);
                                }
                              }}
                              className="inline-grid h-5 w-5 place-items-center rounded text-muted hover:bg-up/10 hover:text-up"
                            >
                              ×
                            </button>
                          ) : (
                            <span className="text-muted">—</span>
                          )}
                        </td>
                        <td className="px-2 py-2.5 text-[12px] text-muted">{r.code}</td>
                        <td className="px-2 py-2.5 font-semibold text-ink whitespace-nowrap">
                          {r.name || r.code}
                        </td>
                        <td className="px-2 py-2.5">
                          <span
                            className="inline-flex rounded-full px-2 py-0.5 text-[10.5px] font-semibold"
                            style={
                              r._src === '持仓'
                                ? { color: 'var(--up)', background: 'var(--up-bg)' }
                                : { color: 'var(--accent)', background: 'var(--tint)' }
                            }
                          >
                            {r._src}
                          </span>
                        </td>
                        <td className={`px-2 py-2.5 text-right font-semibold ${dirClass(r.chg)}`}>
                          {fmtNum(r.price, 2)}
                        </td>
                        <td className={`px-2 py-2.5 text-right font-semibold ${dirClass(r.chg)}`}>
                          {fmtPct(r.chg)}
                        </td>
                        <td className="px-2 py-2.5">
                          {r.sub ? (
                            <StageBadge stage={r.stage} sub={r.sub} confirmed={r.sub_confirmed} />
                          ) : (
                            <span className="text-[11px] text-muted">待快照</span>
                          )}
                        </td>
                        <td className="px-2 py-2.5 text-right text-down">{fmtPct(r.dist52)}</td>
                        <td className={`px-2 py-2.5 text-right font-semibold ${dirClass(r.rs60)}`}>
                          {fmtNum(r.rs60, 1)}
                        </td>
                        <td className="px-2 py-2.5 text-right text-metric">
                          {fmtNum(r.pivot ?? sig?.pivot, 2)}
                        </td>
                        <td className="px-2 py-2.5 whitespace-nowrap">
                          {sig ? (
                            <span
                              className="inline-flex rounded px-1.5 py-0.5 text-[11px] font-semibold"
                              style={
                                sig.type === 'buy'
                                  ? { color: 'var(--up)', background: 'var(--up-bg)' }
                                  : { color: 'var(--down)', background: 'var(--down-bg)' }
                              }
                            >
                              {sig.type === 'buy' ? '买点' : '卖点'} {(sig.date || '').slice(5)}
                            </span>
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

      {/* Industry Capital Flow */}
      <Panel>
        <PanelHeader
          title="行业资金流向"
          hint={`主力净流入 = 超大单 + 大单 · 单击看近 30 日对比 · 双击进入行业板块${flowQ.data?.asof ? ` · ${flowQ.data.asof}` : ''}`}
        />

        {flowQ.isLoading ? (
          <div className="py-8 text-center text-[12.5px] text-muted">加载行业资金流…</div>
        ) : !validFlowRows.length ? (
          <EmptyState title="暂无资金流数据" description="上游接口暂不可用或尚未更新当日主力资金快照。" />
        ) : (
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 xl:grid-cols-[1fr_1fr_1.35fr]">
            {[
              { title: '流入 TOP10', rows: topInflow, tone: 'text-up' },
              { title: '流出 TOP10', rows: topOutflow, tone: 'text-down' },
            ].map((col) => (
              <div key={col.title} className="rounded-xl border border-tdline bg-panel2 p-3">
                <div className={`mb-2 font-display text-[13px] font-bold ${col.tone}`}>{col.title}</div>
                <div className="grid grid-cols-[18px_minmax(82px,1fr)_52px_66px_46px] gap-1 border-b border-line pb-1.5 text-[11px] text-muted">
                  <span>#</span>
                  <span>行业</span>
                  <span className="text-right">涨跌幅</span>
                  <span className="text-right">主力净额</span>
                  <span className="text-right">净占比</span>
                </div>
                <div className="mt-1 space-y-0.5">
                  {col.rows.map((r, i) => {
                    const selected = activeFlowRow?.bk === r.bk;
                    return (
                      <button
                        key={r.bk}
                        type="button"
                        onClick={() => setSelectedFlowBk(r.bk)}
                        onDoubleClick={() => r.code && onOpenSector(r.code)}
                        className={`grid w-full grid-cols-[18px_minmax(82px,1fr)_52px_66px_46px] items-center gap-1 rounded-lg px-1.5 py-1.5 text-left text-[12.5px] transition-colors ${
                          selected
                            ? 'bg-panel font-semibold shadow-sm ring-1 ring-accent/35'
                            : 'hover:bg-panel/80'
                        }`}
                      >
                        <span className="text-[11px] text-muted">{i + 1}</span>
                        <span className="flex items-center gap-1.5 truncate font-medium text-ink">
                          <span className="truncate">{r.name}</span>
                          {r.stage != null && (
                            <span className="shrink-0 rounded bg-panel px-1 text-[10px] text-accent">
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

            {/* 30-day Bar Chart */}
            <div className="flex flex-col justify-between rounded-xl border border-tdline bg-panel p-3.5 lg:col-span-2 xl:col-span-1">
              <div>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="font-display text-[13.5px] font-bold text-ink">
                    {activeFlowRow
                      ? `${activeFlowRow.name} · ${flowSummary?.isBucket ? '阶段累计主力资金' : '近 30 日主力资金'}`
                      : '选择行业查看趋势'}
                  </div>
                  {activeFlowRow?.code && (
                    <button
                      type="button"
                      onClick={() => onOpenSector(activeFlowRow.code!)}
                      className="inline-flex items-center gap-1 rounded-lg border border-line bg-panel2 px-2.5 py-1 text-[11.5px] font-medium text-metric hover:text-ink"
                    >
                      进入板块
                      <ArrowRight className="h-3 w-3" />
                    </button>
                  )}
                </div>
                {flowSummary && (
                  <div className="mt-1 text-[11.5px] text-muted">
                    {flowSummary.isBucket ? (
                      <span>{flowSummary.note || '腾讯源区间累计口径（今日 / 近5日 / 近20日）'}</span>
                    ) : (
                      <>
                        近 {flowSummary.count} 日累计{' '}
                        <b className={flowSummary.sum >= 0 ? 'text-up' : 'text-down'}>
                          {flowSummary.sum >= 0 ? '+' : ''}
                          {flowSummary.sum.toFixed(2)}亿
                        </b>{' '}
                        · 净流入 {flowSummary.pos}/{flowSummary.count} 天
                      </>
                    )}
                  </div>
                )}
              </div>

              <div className="mt-2 h-[230px]">
                {flowHistQ.isLoading ? (
                  <div className="flex h-full items-center justify-center text-[12px] text-muted">
                    加载 30 日资金流…
                  </div>
                ) : flowChartOption ? (
                  <EChart option={flowChartOption} className="h-full" />
                ) : (
                  <div className="flex h-full items-center justify-center text-[12px] text-muted">
                    点击左侧行业查看近 30 日主力资金柱图
                  </div>
                )}
              </div>
            </div>
          </div>
        )}
      </Panel>

      <footer className="pb-2 text-[11.5px] leading-relaxed text-muted">
        数据源：腾讯与东财公开行情接口（日K / 市场概览） · 引擎：温斯坦日线 9 细分态判定树 + 利弗莫尔关键点 · 本页仅为研究工具，不构成任何买卖建议。
      </footer>
    </div>
  );
}
