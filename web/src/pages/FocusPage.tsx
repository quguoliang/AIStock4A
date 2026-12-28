import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  BookOpen,
  GitCompare,
  RefreshCw,
  Search,
  ShieldAlert,
  Star,
  X,
} from 'lucide-react';
import { apiFetch } from '../lib/api';
import { dirClass, fmtNum, fmtPct, safeExternalUrl } from '../lib/format';
import { applySortClick, boardOf, multiSort, type SortRule } from '../lib/indicators';
import { useAuth } from '../context/AuthContext';
import { useTheme } from '../context/ThemeContext';
import { EmptyState, LoadingBlock, Panel, PanelHeader, SegmentedControl, StageBadge, useToast } from '../components/ui';
import { KlineChart, type PriceLine } from '../components/KlineChart';
import { EChart, type EChartsOption } from '../components/EChart';
import type {
  CompareResponse,
  FocusPoolResponse,
  LiveSignalsResponse,
  SignalRow,
  StockProfileResponse,
  StockResearchResponse,
  WatchItem,
} from '../types/api';

const DEFAULT_SORTS: SortRule[] = [{ key: 'rs60', order: 'desc' }];

const BASIC_LABEL_MAP: [string, string, (v: unknown) => string][] = [
  ['pe_ttm', '市盈率 (TTM)', (v) => fmtNum(Number(v), 2)],
  ['pb', '市净率 (PB)', (v) => fmtNum(Number(v), 2)],
  ['total_mktcap', '总市值', (v) => (Number(v) >= 1e8 ? `${(Number(v) / 1e8).toFixed(1)}亿` : `${fmtNum(Number(v), 1)}亿`)],
  ['float_mktcap', '流通市值', (v) => (Number(v) >= 1e8 ? `${(Number(v) / 1e8).toFixed(1)}亿` : `${fmtNum(Number(v), 1)}亿`)],
  ['turnover', '换手率', (v) => `${fmtNum(Number(v), 2)}%`],
  ['vol_ratio', '量比', (v) => fmtNum(Number(v), 2)],
  ['pos52', '52周位置', (v) => `${fmtNum(Number(v), 1)}%`],
  ['dividend_yield', '股息率', (v) => `${fmtNum(Number(v), 2)}%`],
  ['high52', '52周最高', (v) => fmtNum(Number(v), 2)],
  ['low52', '52周最低', (v) => fmtNum(Number(v), 2)],
];

function sanitizeResearchHtml(raw?: string): string {
  if (!raw) return '';
  return raw
    .replace(/<script[\s\S]*?<\/script>/gi, '')
    .replace(/<iframe[\s\S]*?<\/iframe>/gi, '')
    .replace(/\son[a-z]+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi, '')
    .replace(/javascript:/gi, '');
}

export function FocusPage({
  initialCode,
  initialCompareCodes,
  onOpenRisk,
  onOpenAI,
}: {
  initialCode?: string;
  initialCompareCodes?: string[];
  onOpenRisk: (code: string) => void;
  onOpenAI: (target: { code: string; name?: string }) => void;
}) {
  const qc = useQueryClient();
  const { theme } = useTheme();
  const { isLoggedIn, openLoginModal } = useAuth();
  const { toast } = useToast();

  const [mode, setMode] = useState<'pool' | 'live'>('pool');
  const [selectedCode, setSelectedCode] = useState(initialCode || '');
  const [gradeFilter, setGradeFilter] = useState<string>('all');
  const [typeFilter, setTypeFilter] = useState<string>('all');
  const [boardFilter, setBoardFilter] = useState<string>('all');
  const [search, setSearch] = useState('');
  const [sorts, setSorts] = useState<SortRule[]>(DEFAULT_SORTS);

  // Live breakout radar state
  const [liveFilter, setLiveFilter] = useState<'all' | 'triggered' | 'breakout_low_vol' | 'near' | 'A'>('all');
  const [livePoll, setLivePoll] = useState(false);

  // Right info tab
  const [infoTab, setInfoTab] = useState<'profile' | 'research'>('profile');
  const [researchSecIdx, setResearchSecIdx] = useState(0);

  // Multi-stock compare modal
  const [checkedCodes, setCheckedCodes] = useState<string[]>(initialCompareCodes || []);
  const [compareOpen, setCompareOpen] = useState<boolean>(
    Boolean(initialCompareCodes && initialCompareCodes.length >= 2),
  );
  const [compareWindow, setCompareWindow] = useState<'60' | '120' | '250'>('60');

  useEffect(() => {
    if (initialCode) {
      setSelectedCode(initialCode);
      setMode('pool');
    }
  }, [initialCode]);

  useEffect(() => {
    if (initialCompareCodes && initialCompareCodes.length >= 2) {
      setCheckedCodes(initialCompareCodes);
      setCompareOpen(true);
    }
  }, [initialCompareCodes]);

  const poolQ = useQuery({
    queryKey: ['focus-pool'],
    queryFn: () =>
      apiFetch<FocusPoolResponse>('/api/focus/pool').catch(async (): Promise<FocusPoolResponse> => {
        const items = await apiFetch<SignalRow[]>('/api/signals');
        return { items: items || [], meta: {}, counts: {} };
      }),
    staleTime: 60_000,
  });

  const watchQ = useQuery({
    queryKey: ['watchlist'],
    queryFn: () => apiFetch<WatchItem[]>('/api/watchlist').catch(() => []),
    staleTime: 30_000,
  });

  const liveQ = useQuery({
    queryKey: ['signals-live'],
    queryFn: () => apiFetch<LiveSignalsResponse>('/api/signals/live?near=1&enrich=1'),
    enabled: mode === 'live',
    refetchInterval: mode === 'live' && livePoll ? 30_000 : false,
    staleTime: 15_000,
  });

  const rebuildLiveMut = useMutation({
    mutationFn: () => apiFetch<LiveSignalsResponse>('/api/signals/live?near=1&enrich=1&rebuild=1'),
    onSuccess: (res) => {
      qc.setQueryData(['signals-live'], res);
      toast('盘中临界候选池已重建');
    },
    onError: (err) => toast(err instanceof Error ? `重建失败：${err.message}` : '重建失败', true),
  });

  const toggleWatchMut = useMutation({
    mutationFn: ({ code, name, watched }: { code: string; name: string; watched: boolean }) =>
      watched
        ? apiFetch<{ list?: WatchItem[] }>(`/api/watchlist/${encodeURIComponent(code)}`, { method: 'DELETE' })
        : apiFetch<{ list?: WatchItem[] }>('/api/watchlist', { method: 'POST', body: { code, name } }),
    onSuccess: (res, vars) => {
      if (res?.list) qc.setQueryData(['watchlist'], res.list);
      else void qc.invalidateQueries({ queryKey: ['watchlist'] });
      toast(vars.watched ? `已移出自选：${vars.name}` : `已加入自选：${vars.name}`);
    },
    onError: (err) => toast(err instanceof Error ? err.message : '操作失败', true),
  });

  const poolItems = poolQ.data?.items || [];
  const watchItems = watchQ.data || [];
  const watchedSet = useMemo(() => new Set(watchItems.map((w) => w.code.toLowerCase())), [watchItems]);

  const filteredSignals = useMemo(() => {
    const q = search.trim().toLowerCase();
    const list = poolItems.filter((r) => {
      if (gradeFilter !== 'all' && r.grade !== gradeFilter) return false;
      if (typeFilter !== 'all' && r.type !== typeFilter) return false;
      if (boardFilter !== 'all' && boardOf(r.code) !== boardFilter) return false;
      if (
        q &&
        !(
          r.code.toLowerCase().includes(q) ||
          (r.name || '').toLowerCase().includes(q) ||
          (r.sector || r.industry || '').toLowerCase().includes(q)
        )
      ) {
        return false;
      }
      return true;
    });
    return multiSort(
      list.map((r) => ({ ...r, _cur_price: r.close ?? r.price })) as unknown as Record<string, unknown>[],
      sorts.map((s) => (s.key === 'price' ? { ...s, key: '_cur_price' } : s)),
    ) as unknown as SignalRow[];
  }, [poolItems, gradeFilter, typeFilter, boardFilter, search, sorts]);

  const filteredLive = useMemo(() => {
    const rows = liveQ.data?.items || [];
    if (liveFilter === 'all') return rows;
    if (liveFilter === 'A') return rows.filter((x) => x.grade === 'A' && x.kind === 'triggered');
    return rows.filter((x) => x.kind === liveFilter);
  }, [liveQ.data, liveFilter]);

  const activeStock: SignalRow | null = useMemo(() => {
    if (selectedCode) {
      const fromPool = poolItems.find((x) => x.code === selectedCode);
      if (fromPool) return fromPool;
      const fromLive = (liveQ.data?.items || []).find((x) => x.code === selectedCode);
      if (fromLive) {
        return {
          code: fromLive.code,
          name: fromLive.name,
          industry: fromLive.industry,
          price: fromLive.price,
          close: fromLive.price,
          chg: fromLive.chg,
          stage: fromLive.stage,
          sub: fromLive.sub,
          pivot: fromLive.pivot,
          stop: fromLive.stop,
          grade: fromLive.grade,
        };
      }
      const fromWatch = watchItems.find((x) => x.code === selectedCode);
      if (fromWatch) {
        return {
          code: fromWatch.code,
          name: fromWatch.name || fromWatch.code,
          price: fromWatch.price,
          chg: fromWatch.chg,
          stage: fromWatch.stage,
          sub: fromWatch.sub,
          sub_confirmed: fromWatch.sub_confirmed,
          rs60: fromWatch.rs60,
          dist52: fromWatch.dist52,
          pivot: fromWatch.pivot,
        };
      }
      return { code: selectedCode, name: selectedCode };
    }
    return filteredSignals[0] || (watchItems[0] ? { code: watchItems[0].code, name: watchItems[0].name || watchItems[0].code, price: watchItems[0].price, chg: watchItems[0].chg, stage: watchItems[0].stage, sub: watchItems[0].sub, pivot: watchItems[0].pivot } : null);
  }, [selectedCode, poolItems, liveQ.data, watchItems, filteredSignals]);

  const profileQ = useQuery({
    queryKey: ['stock-profile', activeStock?.code],
    queryFn: () => apiFetch<StockProfileResponse>(`/api/profile/${encodeURIComponent(activeStock!.code)}`),
    enabled: Boolean(activeStock?.code) && infoTab === 'profile',
    staleTime: 300_000,
    retry: false,
  });

  const researchQ = useQuery({
    queryKey: ['stock-research', activeStock?.code],
    queryFn: () => apiFetch<StockResearchResponse>(`/api/research/${encodeURIComponent(activeStock!.code)}`),
    enabled: Boolean(activeStock?.code) && infoTab === 'research',
    staleTime: 180_000,
    retry: false,
  });

  useEffect(() => {
    setResearchSecIdx(0);
  }, [activeStock?.code]);

  const genResearchMut = useMutation({
    mutationFn: (code: string) =>
      apiFetch(`/api/research/${encodeURIComponent(code)}/refresh?force=1`, { method: 'POST' }),
    onSuccess: (_res, code) => {
      toast('已加入后台研究档案生成队列，完成后自动刷新');
      let tries = 0;
      const poll = async () => {
        tries += 1;
        try {
          const st = await apiFetch<{ state?: string; running?: boolean }>(
            `/api/research/status?code=${encodeURIComponent(code)}`,
          );
          if (st?.state === 'done' || st?.state === 'idle' || st?.running === false) {
            void qc.invalidateQueries({ queryKey: ['stock-research', code] });
            toast('深度研究档案已更新');
            return;
          }
          if (st?.state === 'error' || st?.state === 'failed') {
            toast('研究档案生成失败，请稍后重试', true);
            return;
          }
        } catch {
          return;
        }
        if (tries < 36) window.setTimeout(() => void poll(), 4000);
      };
      window.setTimeout(() => void poll(), 4000);
    },
    onError: (err) => toast(err instanceof Error ? err.message : '生成失败', true),
  });

  const compareQ = useQuery({
    queryKey: ['compare', checkedCodes.join(','), compareWindow],
    queryFn: () =>
      apiFetch<CompareResponse>(
        `/api/compare?codes=${encodeURIComponent(checkedCodes.join(','))}&mode=absolute&window=${compareWindow}`,
      ),
    enabled: compareOpen && checkedCodes.length >= 2,
    staleTime: 60_000,
  });

  const compareChartOption: EChartsOption | null = useMemo(() => {
    const c = compareQ.data;
    const xDates = c?.axis?.length ? c.axis : c?.dates || [];
    if (!c || !xDates.length || !c.series?.length) return null;
    const isDark = theme === 'dark';
    const axisColor = isDark ? '#8b8476' : '#6f695d';
    const lineColor = isDark ? '#2c2923' : '#dad4c6';
    const palette = ['#1d4e63', '#b42318', '#126b48', '#9a5b13', '#6b468c', '#2b6e82', '#9b3d4f', '#4b5563'];
    return {
      animation: false,
      backgroundColor: 'transparent',
      grid: { top: 44, left: 16, right: 20, bottom: 26, containLabel: true },
      tooltip: {
        trigger: 'axis',
        backgroundColor: isDark ? 'rgba(14,16,22,0.96)' : 'rgba(255,255,255,0.98)',
        borderColor: lineColor,
        textStyle: { color: isDark ? '#f8fafc' : '#0f172a', fontSize: 12 },
      },
      legend: { type: 'scroll', top: 4, textStyle: { color: axisColor, fontSize: 11.5 } },
      xAxis: {
        type: 'category',
        boundaryGap: false,
        data: xDates,
        axisLabel: { color: axisColor, formatter: (v: string) => v.slice(5) },
      },
      yAxis: {
        type: 'value',
        axisLabel: { color: axisColor, formatter: '{value}%' },
        splitLine: { lineStyle: { color: lineColor } },
      },
      series: c.series.map((s, i) => {
        const pctVals = Array.isArray(s.close_idx)
          ? s.close_idx.map((v) => (v == null || !Number.isFinite(v) ? null : +(v - 100).toFixed(2)))
          : s.values || [];
        return {
          type: 'line',
          name: `${s.name || s.code}`,
          showSymbol: false,
          lineStyle: { width: 2, color: palette[i % palette.length] },
          itemStyle: { color: palette[i % palette.length] },
          data: pctVals,
        };
      }),
    };
  }, [compareQ.data, theme]);

  const priceLines = useMemo<PriceLine[]>(() => {
    const lines: PriceLine[] = [];
    if (activeStock?.pivot) {
      lines.push({ price: activeStock.pivot, label: `关键点 ${activeStock.pivot.toFixed(2)}`, color: '#9a5b13', dashed: true });
    }
    if (activeStock?.stop) {
      lines.push({ price: activeStock.stop, label: `止损 ${activeStock.stop.toFixed(2)}`, color: '#b42318', dashed: true });
    }
    return lines;
  }, [activeStock?.pivot, activeStock?.stop]);

  const toggleCheck = (code: string) => {
    setCheckedCodes((prev) => {
      if (prev.includes(code)) return prev.filter((c) => c !== code);
      if (prev.length >= 8) {
        toast('最多选择 8 只股票比对', true);
        return prev;
      }
      return [...prev, code];
    });
  };

  const sortArrow = (key: string) => {
    const idx = sorts.findIndex((s) => s.key === key);
    if (idx < 0) return '';
    return `${sorts[idx].order === 'asc' ? ' ▲' : ' ▼'}${sorts.length > 1 ? idx + 1 : ''}`;
  };

  return (
    <div className="mx-auto max-w-[1680px] space-y-4 px-3.5 py-4 md:px-7">
      {/* Mode Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <SegmentedControl
          value={mode}
          onChange={setMode}
          options={[
            { value: 'pool', label: `关注买点池 (${poolItems.length})` },
            { value: 'live', label: '盘中实时突破雷达' },
          ]}
        />
        <div className="flex flex-wrap items-center gap-2">
          {checkedCodes.length >= 2 && (
            <button
              type="button"
              onClick={() => setCompareOpen(true)}
              className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-action px-3 text-[12px] font-semibold text-action-ink"
            >
              <GitCompare className="h-3.5 w-3.5" />
              多股比对（{checkedCodes.length}）
            </button>
          )}
          {mode === 'live' && (
            <>
              <button
                type="button"
                onClick={() => void liveQ.refetch()}
                className="inline-flex h-8 items-center gap-1 rounded-lg border border-line bg-panel px-2.5 text-[12px] text-metric hover:text-ink"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${liveQ.isFetching ? 'animate-spin' : ''}`} />
                刷新
              </button>
              <button
                type="button"
                disabled={rebuildLiveMut.isPending}
                onClick={() => rebuildLiveMut.mutate()}
                className="h-8 rounded-lg border border-line bg-panel px-2.5 text-[12px] text-metric hover:text-ink disabled:opacity-50"
              >
                {rebuildLiveMut.isPending ? '重建中…' : '重建候选池'}
              </button>
              <button
                type="button"
                onClick={() => setLivePoll((v) => !v)}
                className={`h-8 rounded-lg border px-2.5 text-[12px] font-medium ${
                  livePoll ? 'border-down/40 bg-down/10 text-down' : 'border-line bg-panel text-muted'
                }`}
              >
                自动轮询：{livePoll ? '开(30s)' : '关'}
              </button>
            </>
          )}
        </div>
      </div>

      {/* Main Split Workspace */}
      <div className="grid grid-cols-1 items-start gap-4 xl:grid-cols-[minmax(0,1.12fr)_minmax(0,1.15fr)]">
        {/* Left Table Panel */}
        <Panel>
          {mode === 'pool' ? (
            <>
              <PanelHeader
                title="关注信号池"
                hint={
                  poolQ.data?.meta?.date
                    ? `数据日 ${poolQ.data.meta.date} · 勾选 2–8 只可走势比对`
                    : '点击行查看关键点 K 线与深度档案'
                }
              />

              <div className="mb-3 space-y-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-[11.5px] text-muted">类型</span>
                  {[
                    ['all', '全部'],
                    ['buy', '买点'],
                    ['sell', '卖点'],
                  ].map(([k, lbl]) => (
                    <button
                      key={k}
                      type="button"
                      onClick={() => setTypeFilter(k)}
                      className={`rounded-lg border px-2 py-0.5 text-[11.5px] font-medium ${
                        typeFilter === k
                          ? 'border-action bg-action text-action-ink'
                          : 'border-line bg-panel2 text-metric hover:text-ink'
                      }`}
                    >
                      {lbl}
                    </button>
                  ))}
                  <span className="ml-2 text-[11.5px] text-muted">档位</span>
                  {['all', 'A', 'B', 'C'].map((g) => (
                    <button
                      key={g}
                      type="button"
                      onClick={() => setGradeFilter(g)}
                      className={`rounded-lg border px-2 py-0.5 text-[11.5px] font-medium ${
                        gradeFilter === g
                          ? 'border-action bg-action text-action-ink'
                          : 'border-line bg-panel2 text-metric hover:text-ink'
                      }`}
                    >
                      {g === 'all' ? '全部' : `${g}档`}
                    </button>
                  ))}
                  <span className="ml-2 text-[11.5px] text-muted">板块</span>
                  {['all', '主板', '创业板', '科创板', '北交所'].map((b) => (
                    <button
                      key={b}
                      type="button"
                      onClick={() => setBoardFilter(b)}
                      className={`rounded-lg border px-2 py-0.5 text-[11.5px] font-medium ${
                        boardFilter === b
                          ? 'border-action bg-action text-action-ink'
                          : 'border-line bg-panel2 text-metric hover:text-ink'
                      }`}
                    >
                      {b === 'all' ? '全部' : b}
                    </button>
                  ))}
                </div>

                <div className="relative">
                  <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
                  <input
                    type="search"
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    placeholder="搜代码 / 名称 / 所属行业…"
                    className="h-8 w-full rounded-lg border border-line bg-panel2 pl-8 pr-3 text-[12.5px] text-ink outline-none focus:border-ink"
                  />
                </div>
              </div>

              {poolQ.isLoading ? (
                <LoadingBlock variant="table" label="正在加载关注买点池…" />
              ) : (
                <div className="overflow-x-auto max-h-[620px]">
                  <table className="w-full min-w-[470px] border-collapse text-[12px]">
                    <thead className="sticky top-0 z-10 bg-panel2 text-[11px] font-semibold text-muted">
                      <tr>
                        <th className="w-6 rounded-l-lg px-1 py-2 text-center">比</th>
                        <th className="px-1.5 py-2 text-left">股票</th>
                        <th className="px-1.5 py-2 text-left">信号 / 阶段</th>
                        <th
                          onClick={() => setSorts((s) => applySortClick(s, 'price'))}
                          className="cursor-pointer px-1.5 py-2 text-right hover:text-ink"
                        >
                          现价 / 涨跌{sortArrow('price')}
                        </th>
                        <th
                          onClick={() => setSorts((s) => applySortClick(s, 'rs60'))}
                          className="cursor-pointer px-1.5 py-2 text-right hover:text-ink"
                        >
                          RS60{sortArrow('rs60')}
                        </th>
                        <th className="rounded-r-lg px-2 py-2 text-right">关键点 / 止损</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-tdline">
                      {filteredSignals.length === 0 ? (
                        <tr>
                          <td colSpan={6} className="py-10 text-center text-muted">
                            当前筛选下无命中标的
                          </td>
                        </tr>
                      ) : (
                        filteredSignals.map((r) => {
                          const active = activeStock?.code === r.code;
                          const checked = checkedCodes.includes(r.code);
                          return (
                            <tr
                              key={r.code}
                              onClick={() => setSelectedCode(r.code)}
                              className={`cursor-pointer transition-colors ${
                                active ? 'bg-panel2 ring-1 ring-inset ring-accent/40' : 'hover:bg-panel2/60'
                              }`}
                            >
                              <td className="px-1 py-2 text-center">
                                <input
                                  type="checkbox"
                                  checked={checked}
                                  onClick={(e) => e.stopPropagation()}
                                  onChange={() => toggleCheck(r.code)}
                                  aria-label={`比对 ${r.name}`}
                                />
                              </td>
                              <td className="px-1.5 py-2 whitespace-nowrap">
                                <div className="font-semibold text-ink">{r.name}</div>
                                <div className="text-[10.5px] text-muted">
                                  {r.code} {r.sector || r.industry ? `· ${r.sector || r.industry}` : ''}
                                </div>
                              </td>
                              <td className="px-1.5 py-2 whitespace-nowrap">
                                <div className="flex items-center gap-1">
                                  {r.type && (
                                    <span
                                      className="inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 text-[10.5px] font-semibold"
                                      style={
                                        r.type === 'buy'
                                          ? { color: 'var(--up)', background: 'var(--up-bg)' }
                                          : { color: 'var(--down)', background: 'var(--down-bg)' }
                                      }
                                    >
                                      {r.type === 'buy' ? '买点' : '卖点'}
                                      {r.grade ? ` ${r.grade}` : ''}
                                    </span>
                                  )}
                                  {r.stage ? (
                                    <StageBadge stage={r.stage} sub={r.sub} confirmed={r.sub_confirmed} />
                                  ) : null}
                                </div>
                              </td>
                              <td className="px-1.5 py-2 text-right whitespace-nowrap">
                                <div className={`font-semibold ${dirClass(r.chg)}`}>
                                  {fmtNum(r.close ?? r.price, 2)}
                                </div>
                                <div className={`text-[10.5px] font-medium ${dirClass(r.chg)}`}>
                                  {fmtPct(r.chg)}
                                </div>
                              </td>
                              <td className={`px-1.5 py-2 text-right font-semibold ${dirClass(r.rs60)}`}>
                                {fmtNum(r.rs60, 1)}
                              </td>
                              <td className="px-2 py-2 text-right whitespace-nowrap">
                                <div className="font-medium text-metric">{fmtNum(r.pivot, 2)}</div>
                                <div className="text-[10.5px] text-muted">
                                  止 {fmtNum(r.stop, 2)}
                                </div>
                              </td>
                            </tr>
                          );
                        })
                      )}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          ) : (
            /* Live Breakout Radar Mode */
            <div className="space-y-3">
              <PanelHeader
                title="盘中实时突破雷达"
                hint={
                  liveQ.data
                    ? `${liveQ.data.phase_label || liveQ.data.phase || ''} · 临界池 ${liveQ.data.watch_count || 0} 只 · 已报 ${liveQ.data.quoted_count || 0}`
                    : '实时监测突破关键点的临界候选'
                }
              />

              {liveQ.data?.stop_alerts && liveQ.data.stop_alerts.length > 0 && (
                <div
                  className="rounded-xl border px-3.5 py-2.5 text-[12px]"
                  style={{
                    color: 'var(--up)',
                    background: 'var(--up-bg)',
                    borderColor: 'color-mix(in srgb, var(--up) 35%, transparent)',
                  }}
                >
                  <b>盘中止损预警（{liveQ.data.stop_alerts.length}）：</b>
                  {liveQ.data.stop_alerts.map((a) => (
                    <button
                      key={a.code}
                      type="button"
                      onClick={() => setSelectedCode(a.code)}
                      className="mr-3 underline font-medium"
                    >
                      {a.name} {fmtNum(a.price, 2)}（止损 {fmtNum(a.stop, 2)}）
                    </button>
                  ))}
                </div>
              )}

              <div className="flex flex-wrap gap-1.5">
                {(
                  [
                    ['all', '全部'],
                    ['A', 'A档触发'],
                    ['triggered', '已突破'],
                    ['breakout_low_vol', '缩量突破'],
                    ['near', '临近临界'],
                  ] as const
                ).map(([k, lbl]) => (
                  <button
                    key={k}
                    type="button"
                    onClick={() => setLiveFilter(k)}
                    className={`rounded-lg border px-2.5 py-1 text-[12px] font-medium ${
                      liveFilter === k
                        ? 'border-action bg-action text-action-ink'
                        : 'border-line bg-panel2 text-metric hover:text-ink'
                    }`}
                  >
                    {lbl}
                  </button>
                ))}
              </div>

              {liveQ.isLoading ? (
                <LoadingBlock variant="table" label="正在扫描盘中实时临界突破…" />
              ) : liveQ.isError ? (
                <EmptyState
                  title="盘中雷达扫描失败"
                  description={liveQ.error instanceof Error ? liveQ.error.message : ''}
                />
              ) : (
                <div className="overflow-x-auto max-h-[560px]">
                  <table className="w-full min-w-[580px] border-collapse text-[12px]">
                    <thead className="sticky top-0 bg-panel2 text-[11px] font-semibold text-muted">
                      <tr>
                        <th className="px-2 py-2 text-left">股票</th>
                        <th className="px-1.5 py-2 text-left">状态</th>
                        <th className="px-1.5 py-2 text-right">现价</th>
                        <th className="px-1.5 py-2 text-right">涨跌</th>
                        <th className="px-1.5 py-2 text-right">关键点</th>
                        <th className="px-1.5 py-2 text-right">距临界</th>
                        <th className="px-1.5 py-2 text-right">量比(估)</th>
                        <th className="px-2 py-2 text-right">质量</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-tdline">
                      {filteredLive.length === 0 ? (
                        <tr>
                          <td colSpan={8} className="py-10 text-center text-muted">
                            当前筛选下暂无命中标的
                          </td>
                        </tr>
                      ) : (
                        filteredLive.map((r) => (
                          <tr
                            key={r.code}
                            onClick={() => setSelectedCode(r.code)}
                            className={`cursor-pointer hover:bg-panel2/70 ${
                              activeStock?.code === r.code ? 'bg-panel2' : ''
                            }`}
                          >
                            <td className="px-2 py-2 whitespace-nowrap">
                              <div className="font-semibold text-ink">
                                {r.name}
                                {r.hot_rank && (
                                  <span className="ml-1 rounded bg-warn/15 px-1 text-[10px] text-warn">
                                    热#{r.hot_rank}
                                  </span>
                                )}
                              </div>
                              <div className="text-[10.5px] text-muted">
                                {r.code} {r.industry ? `· ${r.industry}` : ''}
                              </div>
                            </td>
                            <td className="px-1.5 py-2 whitespace-nowrap">
                              <div
                                className="font-semibold"
                                style={{
                                  color:
                                    r.kind === 'triggered'
                                      ? 'var(--up)'
                                      : r.kind === 'breakout_low_vol'
                                        ? 'var(--warn)'
                                        : 'var(--accent)',
                                }}
                              >
                                {r.kind_label}
                              </div>
                              <div className="text-[10.5px] text-muted">{r.sub}</div>
                            </td>
                            <td className="px-1.5 py-2 text-right font-medium text-ink">
                              {fmtNum(r.price, 2)}
                            </td>
                            <td className={`px-1.5 py-2 text-right font-semibold ${dirClass(r.chg)}`}>
                              {fmtPct(r.chg)}
                            </td>
                            <td className="px-1.5 py-2 text-right text-metric">{fmtNum(r.pivot, 2)}</td>
                            <td className={`px-1.5 py-2 text-right ${dirClass(r.dist_pct)}`}>
                              {fmtPct(r.dist_pct)}
                            </td>
                            <td className="px-1.5 py-2 text-right text-ink">
                              {fmtNum(r.proj_vol_ratio, 2)}×
                            </td>
                            <td className="px-2 py-2 text-right font-semibold text-ink">
                              {r.quality ?? '—'} {r.grade ? `(${r.grade})` : ''}
                            </td>
                          </tr>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </Panel>

        {/* Right Detail Workstation */}
        <div className="space-y-4 xl:sticky xl:top-[76px]">
          <Panel className="space-y-4">
            {(mode === 'pool' ? poolQ.isLoading : liveQ.isLoading) && !activeStock ? (
              <LoadingBlock variant="chart" label="正在绘制标的明细与 K 线…" />
            ) : !activeStock ? (
              <EmptyState title="请选择左侧股票" description="点击任意关注股查看关键点 K 线、基本面档案与深度研究。" />
            ) : (
              (() => {
                const isWatched = watchedSet.has(activeStock.code.toLowerCase());
                return (
                  <>
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div>
                        <div className="flex flex-wrap items-center gap-2">
                          <h2 className="font-display text-[20px] font-bold text-ink">
                            {activeStock.name}
                          </h2>
                          <span className="text-[12.5px] text-muted">{activeStock.code}</span>
                          {activeStock.stage && (
                            <StageBadge
                              stage={activeStock.stage}
                              sub={activeStock.sub}
                              confirmed={activeStock.sub_confirmed}
                            />
                          )}
                        </div>
                        <div className="mt-1 flex flex-wrap gap-x-3 text-[12px] text-muted">
                          {(activeStock.close ?? activeStock.price) != null && (
                            <span>
                              现价{' '}
                              <b className={dirClass(activeStock.chg)}>
                                {fmtNum(activeStock.close ?? activeStock.price, 2)}
                              </b>
                            </span>
                          )}
                          {activeStock.chg != null && (
                            <span>
                              涨跌 <b className={dirClass(activeStock.chg)}>{fmtPct(activeStock.chg)}</b>
                            </span>
                          )}
                          {activeStock.pivot != null && (
                            <span>
                              关键点 <b className="text-ink">{fmtNum(activeStock.pivot, 2)}</b>
                            </span>
                          )}
                          {activeStock.stop != null && (
                            <span>
                              止损 <b className="text-up">{fmtNum(activeStock.stop, 2)}</b>
                            </span>
                          )}
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5">
                        <button
                          type="button"
                          onClick={() => onOpenAI({ code: activeStock.code, name: activeStock.name })}
                          className="editorial-btn inline-flex h-8 items-center gap-1 border border-line bg-panel2/70 px-2.5 text-[12px] font-semibold text-ink hover:border-muted hover:bg-panel2"
                        >
                          <BookOpen className="h-3.5 w-3.5 text-up" />
                          AI 研判
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            if (!isLoggedIn) {
                              openLoginModal();
                              return;
                            }
                            toggleWatchMut.mutate({
                              code: activeStock.code,
                              name: activeStock.name,
                              watched: isWatched,
                            });
                          }}
                          className={`inline-flex h-8 items-center gap-1 rounded-lg border px-2.5 text-[12px] font-medium ${
                            isWatched
                              ? 'border-warn/40 bg-warn/10 text-warn'
                              : 'border-line bg-panel2 text-metric hover:text-ink'
                          }`}
                        >
                          <Star className="h-3.5 w-3.5" fill={isWatched ? 'currentColor' : 'none'} />
                          {isWatched ? '已自选' : '加自选'}
                        </button>
                        <button
                          type="button"
                          onClick={() => onOpenRisk(activeStock.code)}
                          className="inline-flex h-8 items-center gap-1 rounded-lg border border-line bg-panel2 px-2.5 text-[12px] text-metric hover:text-ink"
                        >
                          <ShieldAlert className="h-3.5 w-3.5" />
                          风险
                        </button>
                      </div>
                    </div>

                    <KlineChart
                      code={activeStock.code}
                      name={activeStock.name}
                      height={380}
                      priceLines={priceLines}
                    />
                  </>
                );
              })()
            )}
          </Panel>

          {/* Profile & Research Tabs */}
          {activeStock && (
            <Panel>
              <div className="mb-3 flex items-center justify-between gap-2">
                <SegmentedControl
                  value={infoTab}
                  onChange={setInfoTab}
                  options={[
                    { value: 'profile', label: '基本面档案' },
                    { value: 'research', label: '深度研究档案' },
                  ]}
                />
                {infoTab === 'research' && (
                  <button
                    type="button"
                    disabled={genResearchMut.isPending}
                    onClick={() => genResearchMut.mutate(activeStock.code)}
                    className="inline-flex h-8 items-center gap-1 rounded-lg border border-line bg-panel2 px-2.5 text-[12px] text-metric hover:text-ink disabled:opacity-50"
                  >
                    <RefreshCw className={`h-3.5 w-3.5 ${genResearchMut.isPending ? 'animate-spin' : ''}`} />
                    {genResearchMut.isPending ? '提交中…' : '生成 / 重建档案'}
                  </button>
                )}
              </div>

              {infoTab === 'profile' ? (
                profileQ.isLoading ? (
                  <LoadingBlock compact label="正在加载基本面档案…" />
                ) : profileQ.isError || !profileQ.data ? (
                  <p className="text-[12.5px] text-muted">暂无该股基本面缓存</p>
                ) : (
                  (() => {
                    const basic = profileQ.data.basic || {};
                    const knownMetrics = BASIC_LABEL_MAP.filter(([k]) => basic[k] != null && basic[k] !== '').map(
                      ([k, lbl, fn]) => ({ key: k, label: lbl, val: fn(basic[k]) }),
                    );
                    const fallbackMetrics =
                      knownMetrics.length > 0
                        ? knownMetrics.slice(0, 9)
                        : Object.entries(basic)
                            .filter(([, v]) => v != null && v !== '' && typeof v !== 'object')
                            .slice(0, 9)
                            .map(([k, v]) => ({ key: k, label: k, val: String(v) }));
                    const rawReports = profileQ.data.reports;
                    const reportItems = Array.isArray(rawReports) ? rawReports : rawReports?.items || [];
                    const reportSummary = !Array.isArray(rawReports) ? rawReports : null;
                    const rawFin = profileQ.data.finance;
                    const finPeriods = Array.isArray(rawFin) ? rawFin : rawFin?.periods || [];

                    return (
                      <div className="space-y-3 text-[12.5px]">
                        {fallbackMetrics.length > 0 && (
                          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                            {fallbackMetrics.map((m) => (
                              <div key={m.key} className="rounded-lg bg-panel2 px-3 py-2">
                                <div className="text-[11px] text-muted">{m.label}</div>
                                <div className="mt-0.5 truncate font-semibold text-ink">{m.val}</div>
                              </div>
                            ))}
                          </div>
                        )}
                        {finPeriods.length > 0 && (
                          <div className="overflow-x-auto rounded-lg border border-tdline">
                            <table className="w-full min-w-[360px] border-collapse text-[11.5px]">
                              <thead className="bg-panel2 text-muted">
                                <tr>
                                  <th className="px-2.5 py-1.5 text-left">报告期</th>
                                  <th className="px-2 py-1.5 text-right">营收同比</th>
                                  <th className="px-2 py-1.5 text-right">净利同比</th>
                                  <th className="px-2 py-1.5 text-right">ROE</th>
                                  <th className="px-2.5 py-1.5 text-right">毛利率</th>
                                </tr>
                              </thead>
                              <tbody className="divide-y divide-tdline">
                                {finPeriods.slice(0, 4).map((fp, i) => (
                                  <tr key={i}>
                                    <td className="px-2.5 py-1.5 font-medium text-ink">
                                      {String(fp.period ?? fp.date ?? fp.report_date ?? '—')}
                                    </td>
                                    <td className={`px-2 py-1.5 text-right ${dirClass(Number(fp.rev_yoy))}`}>
                                      {fp.rev_yoy != null ? fmtPct(Number(fp.rev_yoy), 1) : '—'}
                                    </td>
                                    <td className={`px-2 py-1.5 text-right ${dirClass(Number(fp.profit_yoy ?? fp.np_yoy))}`}>
                                      {(fp.profit_yoy ?? fp.np_yoy) != null
                                        ? fmtPct(Number(fp.profit_yoy ?? fp.np_yoy), 1)
                                        : '—'}
                                    </td>
                                    <td className="px-2 py-1.5 text-right text-metric">
                                      {fp.roe != null ? `${fmtNum(Number(fp.roe), 1)}%` : '—'}
                                    </td>
                                    <td className="px-2.5 py-1.5 text-right text-metric">
                                      {fp.gross_margin != null ? `${fmtNum(Number(fp.gross_margin), 1)}%` : '—'}
                                    </td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          </div>
                        )}
                        {reportItems.length > 0 && (
                          <div className="space-y-1.5">
                            <div className="flex flex-wrap items-center justify-between gap-2 text-[12px]">
                              <span className="font-semibold text-ink">
                                近期券商研报（{reportSummary?.total ?? reportItems.length}）
                              </span>
                              {(reportSummary?.rating_main || reportSummary?.target_avg != null) && (
                                <span className="text-[11px] text-muted">
                                  {reportSummary.rating_main ? `主流评级 ${reportSummary.rating_main}` : ''}
                                  {reportSummary.target_avg != null
                                    ? ` · 一致目标价 ${fmtNum(reportSummary.target_avg, 2)}`
                                    : ''}
                                </span>
                              )}
                            </div>
                            {reportItems.slice(0, 5).map((rp, i) => {
                              const href = safeExternalUrl(rp.url || rp.pdf);
                              return (
                                <div
                                  key={i}
                                  className="flex items-center justify-between gap-2 rounded-lg bg-panel2/60 px-3 py-1.5 text-[12px]"
                                >
                                  <div className="min-w-0 flex-1">
                                    {href ? (
                                      <a
                                        href={href}
                                        target="_blank"
                                        rel="noopener noreferrer"
                                        className="block truncate text-ink hover:text-accent"
                                      >
                                        {rp.title}
                                      </a>
                                    ) : (
                                      <span className="block truncate text-ink">{rp.title}</span>
                                    )}
                                  </div>
                                  <span className="shrink-0 text-[11px] text-muted">
                                    {rp.rating ? `${rp.rating} · ` : ''}
                                    {rp.org} {rp.date}
                                  </span>
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    );
                  })()
                )
              ) : researchQ.isLoading ? (
                <LoadingBlock compact label="正在加载深度研究档案…" />
              ) : researchQ.data?.sections && researchQ.data.sections.length > 0 ? (
                (() => {
                  const secs = researchQ.data!.sections!;
                  const activeSec = secs[researchSecIdx] || secs[0];
                  const scenarios = researchQ.data?.valuation?.scenarios
                    ? Object.entries(researchQ.data.valuation.scenarios)
                    : [];
                  return (
                    <div className="space-y-3">
                      <div className="flex flex-wrap items-center justify-between gap-2 text-[11.5px] text-muted">
                        <span>
                          生成时间：{researchQ.data?.generated_at || researchQ.data?.updated_at || '—'}
                          {researchQ.data?.model ? ` · ${researchQ.data.model}` : ''}
                        </span>
                        {researchQ.data?.stale && <span className="text-warn">已有新财报，建议重建</span>}
                      </div>
                      {scenarios.length > 0 && (
                        <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                          {scenarios.map(([k, sc]) => (
                            <div key={k} className="rounded-lg border border-tdline bg-panel2 px-3 py-2 text-[12px]">
                              <div className="text-[11px] text-muted">{sc.label || k}</div>
                              <div className="mt-0.5 font-display text-[15px] font-bold text-ink">
                                {sc.target != null ? fmtNum(sc.target, 2) : '—'}
                                {sc.upside != null && (
                                  <span className={`ml-1.5 text-[11.5px] ${dirClass(sc.upside)}`}>
                                    {fmtPct(sc.upside, 1)}
                                  </span>
                                )}
                              </div>
                            </div>
                          ))}
                        </div>
                      )}
                      <div className="flex flex-wrap gap-1.5">
                        {secs.map((s, idx) => (
                          <button
                            key={s.key || idx}
                            type="button"
                            onClick={() => setResearchSecIdx(idx)}
                            className={`rounded-lg border px-2.5 py-1 text-[11.5px] font-medium ${
                              idx === researchSecIdx
                                ? 'border-action bg-action text-action-ink'
                                : 'border-line bg-panel2 text-metric hover:text-ink'
                            }`}
                          >
                            {s.title}
                          </button>
                        ))}
                      </div>
                      {activeSec.html ? (
                        <div
                          className="max-h-[380px] overflow-auto rounded-xl border border-tdline bg-panel2 p-3.5 text-[12.5px] leading-relaxed text-metric [&_h2]:font-bold [&_h2]:text-ink [&_h3]:font-semibold [&_h3]:text-ink [&_table]:w-full [&_table]:border-collapse [&_td]:border [&_td]:border-line [&_td]:px-2 [&_td]:py-1 [&_th]:border [&_th]:border-line [&_th]:bg-panel [&_th]:px-2 [&_th]:py-1"
                          dangerouslySetInnerHTML={{ __html: sanitizeResearchHtml(activeSec.html) }}
                        />
                      ) : (
                        <div className="max-h-[360px] overflow-auto whitespace-pre-wrap rounded-xl border border-tdline bg-panel2 p-3.5 text-[12.5px] leading-relaxed text-metric">
                          {activeSec.body || ''}
                        </div>
                      )}
                    </div>
                  );
                })()
              ) : researchQ.data?.markdown || researchQ.data?.content ? (
                <pre className="max-h-[340px] overflow-auto whitespace-pre-wrap rounded-xl border border-tdline bg-panel2 p-3.5 font-sans text-[12.5px] leading-relaxed text-metric">
                  {researchQ.data.markdown || researchQ.data.content}
                </pre>
              ) : (
                <p className="text-[12.5px] text-muted">
                  暂无落盘的六章深度研究档案，可点击右上角「生成 / 重建档案」按需生成。
                </p>
              )}
            </Panel>
          )}
        </div>
      </div>

      {/* Multi-Stock Comparison Modal */}
      {compareOpen && (
        <div
          className="fixed inset-0 z-[142] flex items-center justify-center bg-black/55 p-4 backdrop-blur-[2px]"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setCompareOpen(false);
          }}
        >
          <div className="desk-float flex max-h-[88vh] w-full max-w-[880px] flex-col overflow-hidden">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-5 py-3.5">
              <div className="flex items-center gap-3">
                <h3 className="font-display text-[16px] font-bold text-ink">
                  多股走势比对（{checkedCodes.length} 只）
                </h3>
                <SegmentedControl
                  value={compareWindow}
                  onChange={setCompareWindow}
                  options={[
                    { value: '60', label: '60日' },
                    { value: '120', label: '120日' },
                    { value: '250', label: '250日' },
                  ]}
                />
              </div>
              <button
                type="button"
                onClick={() => setCompareOpen(false)}
                className="grid h-7 w-7 place-items-center rounded-lg text-muted hover:bg-panel2 hover:text-ink"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="space-y-3 overflow-y-auto p-5">
              {compareQ.isLoading ? (
                <LoadingBlock variant="chart" label="正在绘制多股归一化走势比对…" />
              ) : compareQ.isError ? (
                <EmptyState
                  title="比对失败"
                  description={compareQ.error instanceof Error ? compareQ.error.message : ''}
                />
              ) : compareChartOption ? (
                <EChart option={compareChartOption} className="h-[360px]" />
              ) : (
                <EmptyState title="暂无可比对曲线" />
              )}
              {(() => {
                const warns = compareQ.data?.meta?.warnings || compareQ.data?.warnings || [];
                return warns.length > 0 ? (
                  <div className="text-[12px] text-warn">{warns.join(' · ')}</div>
                ) : null;
              })()}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
