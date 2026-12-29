import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  BookOpen,
  GitCompare,
  RefreshCw,
  Search,
  ShieldAlert,
  Star,
} from 'lucide-react';
import { apiFetch } from '../lib/api';
import { dirClass, fmtNum, fmtPct, safeExternalUrl } from '../lib/format';
import { applySortClick, boardOf, multiSort, type SortRule } from '../lib/indicators';
import { useAuth } from '../context/AuthContext';
import { useTheme } from '../context/ThemeContext';
import {
  EmptyState,
  ErrorState,
  FilterBar,
  KpiRibbon,
  LoadingBlock,
  ModalShell,
  Panel,
  PanelHeader,
  SegmentedControl,
  StageBadge,
  useToast,
} from '../components/ui';
import { ShuffleText } from '../components/reactbits/Shuffle';
import { MetricNumber, MetricNumberGroup } from '../components/MetricNumber';
import { KlineChart, type PriceLine } from '../components/KlineChart';
import { EChart, getBroadsheetChartPalette, type EChartsOption } from '../components/EChart';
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

interface BasicMetricSpec {
  value: number;
  digits: number;
  suffix?: string;
}

const BASIC_LABEL_MAP: [string, string, (v: unknown) => BasicMetricSpec][] = [
  ['pe_ttm', '市盈率 (TTM)', (v) => ({ value: Number(v), digits: 2 })],
  ['pb', '市净率 (PB)', (v) => ({ value: Number(v), digits: 2 })],
  ['total_mktcap', '总市值', (v) => ({ value: Number(v) >= 1e8 ? Number(v) / 1e8 : Number(v), digits: 1, suffix: '亿' })],
  ['float_mktcap', '流通市值', (v) => ({ value: Number(v) >= 1e8 ? Number(v) / 1e8 : Number(v), digits: 1, suffix: '亿' })],
  ['turnover', '换手率', (v) => ({ value: Number(v), digits: 2, suffix: '%' })],
  ['vol_ratio', '量比', (v) => ({ value: Number(v), digits: 2 })],
  ['pos52', '52周位置', (v) => ({ value: Number(v), digits: 1, suffix: '%' })],
  ['dividend_yield', '股息率', (v) => ({ value: Number(v), digits: 2, suffix: '%' })],
  ['high52', '52周最高', (v) => ({ value: Number(v), digits: 2 })],
  ['low52', '52周最低', (v) => ({ value: Number(v), digits: 2 })],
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
    const pal = getBroadsheetChartPalette(theme);
    return {
      animation: false,
      backgroundColor: 'transparent',
      grid: { top: 44, left: 16, right: 20, bottom: 26, containLabel: true },
      tooltip: {
        trigger: 'axis',
        ...pal.tooltip,
      },
      legend: { type: 'scroll', top: 4, textStyle: { color: pal.muted, fontSize: 11.5 } },
      xAxis: {
        type: 'category',
        boundaryGap: false,
        data: xDates,
        axisLine: { lineStyle: { color: pal.line } },
        axisLabel: { color: pal.muted, formatter: (v: string) => v.slice(5) },
      },
      yAxis: {
        type: 'value',
        axisLabel: { color: pal.muted, formatter: '{value}%' },
        splitLine: { lineStyle: { color: pal.split } },
      },
      series: c.series.map((s, i) => {
        const pctVals = Array.isArray(s.close_idx)
          ? s.close_idx.map((v) => (v == null || !Number.isFinite(v) ? null : +(v - 100).toFixed(2)))
          : s.values || [];
        const color = pal.seriesColors[i % pal.seriesColors.length];
        return {
          type: 'line',
          name: `${s.name || s.code}`,
          showSymbol: false,
          lineStyle: { width: 2, color },
          itemStyle: { color },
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
    <div className="page-frame space-y-5">
      {/* Mode Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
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
              className="editorial-btn inline-flex h-8 items-center gap-1.5 bg-action px-3 text-[12px] font-semibold text-action-ink hover:opacity-92"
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
                disabled={liveQ.isFetching}
                className="editorial-btn inline-flex h-8 items-center gap-1 border border-line bg-transparent px-2.5 text-[12px] text-metric hover:border-ink hover:text-ink disabled:opacity-60"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                {liveQ.isFetching ? '刷新中…' : '刷新'}
              </button>
              <button
                type="button"
                disabled={rebuildLiveMut.isPending}
                onClick={() => rebuildLiveMut.mutate()}
                className="editorial-btn h-8 border border-line bg-transparent px-2.5 text-[12px] text-metric hover:border-ink hover:text-ink disabled:opacity-50"
              >
                {rebuildLiveMut.isPending ? '重建中…' : '重建候选池'}
              </button>
              <button
                type="button"
                onClick={() => setLivePoll((v) => !v)}
                className={`editorial-btn h-8 border px-2.5 text-[12px] font-medium ${
                  livePoll ? 'border-down/50 bg-down/10 text-down' : 'border-line bg-transparent text-muted hover:text-ink'
                }`}
              >
                自动轮询：{livePoll ? '开 (30s)' : '关'}
              </button>
            </>
          )}
        </div>
      </div>

      {/* Main Split Workspace */}
      <div className="grid grid-cols-1 items-start gap-6 lg:grid-cols-[minmax(510px,1.08fr)_minmax(0,1.12fr)]">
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

              <div className="mb-3 space-y-2.5">
                <div className="flex flex-wrap items-center gap-2">
                  <FilterBar
                    label="类型"
                    value={typeFilter}
                    onChange={setTypeFilter}
                    options={[
                      { value: 'all', label: '全部' },
                      { value: 'buy', label: '买点' },
                      { value: 'sell', label: '卖点' },
                    ]}
                  />
                  <div className="flex items-center gap-1.5">
                    <label htmlFor="focus-grade-filter" className="text-[11.5px] text-muted">
                      档位
                    </label>
                    <select
                      id="focus-grade-filter"
                      value={gradeFilter}
                      onChange={(e) => setGradeFilter(e.target.value)}
                      className="editorial-select"
                    >
                      <option value="all">全部档位</option>
                      <option value="A">A 档</option>
                      <option value="B">B 档</option>
                      <option value="C">C 档</option>
                    </select>
                  </div>
                  <div className="flex items-center gap-1.5">
                    <label htmlFor="focus-board-filter" className="text-[11.5px] text-muted">
                      板块
                    </label>
                    <select
                      id="focus-board-filter"
                      value={boardFilter}
                      onChange={(e) => setBoardFilter(e.target.value)}
                      className="editorial-select"
                    >
                      <option value="all">全部板块</option>
                      <option value="主板">主板</option>
                      <option value="创业板">创业板</option>
                      <option value="科创板">科创板</option>
                      <option value="北交所">北交所</option>
                    </select>
                  </div>
                </div>

                <div className="relative">
                  <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
                  <input
                    type="search"
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    placeholder="搜代码 / 名称 / 所属行业…"
                    style={{ paddingLeft: 30, paddingRight: 12 }}
                    className="editorial-input h-8 w-full text-[12.5px]"
                  />
                </div>
              </div>

              {poolQ.isLoading ? (
                <LoadingBlock variant="table" label="正在加载关注买点池…" />
              ) : poolQ.isError ? (
                <ErrorState
                  title="关注信号池加载失败"
                  message={poolQ.error instanceof Error ? poolQ.error.message : '请检查服务状态'}
                  onRetry={() => void poolQ.refetch()}
                />
              ) : (
                <div className="overflow-x-auto max-h-[620px]">
                  <table className="w-full min-w-[460px] border-collapse text-[12px] tabular-nums">
                    <thead className="sticky top-0 z-10 border-b border-line bg-canvas text-[11px] font-semibold text-muted">
                      <tr>
                        <th className="w-6 px-1 py-2 text-center whitespace-nowrap">比</th>
                        <th className="px-1.5 py-2 text-left whitespace-nowrap">股票</th>
                        <th className="px-1.5 py-2 text-left whitespace-nowrap">信号 / 阶段</th>
                        <th
                          onClick={() => setSorts((s) => applySortClick(s, 'price'))}
                          className="cursor-pointer px-1.5 py-2 text-right hover:text-ink whitespace-nowrap"
                        >
                          现价 / 涨跌{sortArrow('price')}
                        </th>
                        <th
                          onClick={() => setSorts((s) => applySortClick(s, 'rs60'))}
                          className="cursor-pointer px-1.5 py-2 text-right hover:text-ink whitespace-nowrap"
                        >
                          RS60{sortArrow('rs60')}
                        </th>
                        <th className="px-1.5 py-2 text-right whitespace-nowrap">关键点 / 止损</th>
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
                                active ? 'bg-panel2/80' : 'hover:bg-panel2/55'
                              }`}
                            >
                              <td
                                className={`px-1 py-2 text-center ${
                                  active ? 'border-l-2 border-l-ink' : ''
                                }`}
                              >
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
                                <div className="max-w-[140px] truncate text-[11px] text-muted">
                                  {r.code} {r.sector || r.industry ? `· ${r.sector || r.industry}` : ''}
                                </div>
                              </td>
                              <td className="px-1.5 py-2 whitespace-nowrap">
                                <div className="flex items-center gap-1">
                                  {r.type && (
                                    <span
                                      className="inline-flex items-center gap-0.5 rounded-[2px] px-1.5 py-0.5 text-[11px] font-semibold"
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
                                <div className={`text-[11px] font-medium ${dirClass(r.chg)}`}>
                                  {fmtPct(r.chg)}
                                </div>
                              </td>
                              <td className={`px-1.5 py-2 text-right font-semibold whitespace-nowrap ${dirClass(r.rs60)}`}>
                                {fmtNum(r.rs60, 1)}
                              </td>
                              <td className="px-1.5 py-2 text-right whitespace-nowrap">
                                <div className="font-medium text-metric">{fmtNum(r.pivot, 2)}</div>
                                <div className="text-[11px] text-muted">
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
                <div className="editorial-notice editorial-notice-up text-[12px]">
                  <b className="text-up">盘中止损预警（{liveQ.data.stop_alerts.length}）：</b>
                  {liveQ.data.stop_alerts.map((a) => (
                    <button
                      key={a.code}
                      type="button"
                      onClick={() => setSelectedCode(a.code)}
                      className="mr-3 font-medium text-ink underline hover:text-up"
                    >
                      {a.name} {fmtNum(a.price, 2)}（止损 {fmtNum(a.stop, 2)}）
                    </button>
                  ))}
                </div>
              )}

              <FilterBar
                value={liveFilter}
                onChange={setLiveFilter}
                options={[
                  { value: 'all', label: '全部' },
                  { value: 'A', label: 'A档触发' },
                  { value: 'triggered', label: '已突破' },
                  { value: 'breakout_low_vol', label: '缩量突破' },
                  { value: 'near', label: '临近临界' },
                ]}
              />

              {liveQ.isLoading ? (
                <LoadingBlock variant="table" label="正在扫描盘中实时临界突破…" />
              ) : liveQ.isError ? (
                <ErrorState
                  title="盘中雷达扫描失败"
                  message={liveQ.error instanceof Error ? liveQ.error.message : '请稍后重试'}
                  onRetry={() => void liveQ.refetch()}
                />
              ) : (
                <div className="overflow-x-auto max-h-[560px]">
                  <table className="w-full min-w-[500px] border-collapse text-[12px] tabular-nums">
                    <thead className="sticky top-0 z-10 border-b border-line bg-canvas text-[11px] font-semibold text-muted">
                      <tr>
                        <th className="px-1.5 py-2 text-left whitespace-nowrap">股票</th>
                        <th className="px-1.5 py-2 text-left whitespace-nowrap">状态</th>
                        <th className="px-1.5 py-2 text-right whitespace-nowrap">现价</th>
                        <th className="px-1.5 py-2 text-right whitespace-nowrap">涨跌</th>
                        <th className="px-1.5 py-2 text-right whitespace-nowrap">关键点</th>
                        <th className="px-1.5 py-2 text-right whitespace-nowrap">距临界</th>
                        <th className="px-1.5 py-2 text-right whitespace-nowrap">量比(估)</th>
                        <th className="px-1.5 py-2 text-right whitespace-nowrap">质量</th>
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
                        filteredLive.map((r) => {
                          const active = activeStock?.code === r.code;
                          return (
                            <tr
                              key={r.code}
                              onClick={() => setSelectedCode(r.code)}
                              className={`cursor-pointer transition-colors ${
                                active ? 'bg-panel2/80' : 'hover:bg-panel2/55'
                              }`}
                            >
                              <td
                                className={`px-1.5 py-2 whitespace-nowrap ${
                                  active ? 'border-l-2 border-l-ink pl-2' : ''
                                }`}
                              >
                                <div className="font-semibold text-ink">
                                  {r.name}
                                  {r.hot_rank && (
                                    <span
                                      className="ml-1.5 rounded-[2px] px-1 py-0.5 text-[10.5px] font-semibold"
                                      style={{ color: 'var(--warn)', background: 'var(--warn-bg)' }}
                                    >
                                      热#{r.hot_rank}
                                    </span>
                                  )}
                                </div>
                                <div className="max-w-[140px] truncate text-[11px] text-muted">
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
                                <div className="text-[11px] text-muted">{r.sub}</div>
                              </td>
                              <td className="px-1.5 py-2 text-right font-medium text-ink whitespace-nowrap">
                                {fmtNum(r.price, 2)}
                              </td>
                              <td className={`px-1.5 py-2 text-right font-semibold whitespace-nowrap ${dirClass(r.chg)}`}>
                                {fmtPct(r.chg)}
                              </td>
                              <td className="px-1.5 py-2 text-right text-metric whitespace-nowrap">{fmtNum(r.pivot, 2)}</td>
                              <td className={`px-1.5 py-2 text-right whitespace-nowrap ${dirClass(r.dist_pct)}`}>
                                {fmtPct(r.dist_pct)}
                              </td>
                              <td className="px-1.5 py-2 text-right text-ink whitespace-nowrap">
                                {fmtNum(r.proj_vol_ratio, 2)}×
                              </td>
                              <td className="px-1.5 py-2 text-right font-semibold text-ink whitespace-nowrap">
                                {r.quality ?? '—'} {r.grade ? `(${r.grade})` : ''}
                              </td>
                            </tr>
                          );
                        })
                      )}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </Panel>

        {/* Right Detail Workstation */}
        <div className="space-y-4 lg:sticky lg:top-[76px]">
          <Panel className="space-y-4">
            {(mode === 'pool' ? poolQ.isLoading : liveQ.isLoading) && !activeStock ? (
              <LoadingBlock variant="chart" label="正在绘制标的明细与 K 线…" />
            ) : !activeStock ? (
              <EmptyState ambient title="请选择左侧股票" description="点击任意关注股查看关键点 K 线、基本面档案与深度研究。" />
            ) : (
              (() => {
                const isWatched = watchedSet.has(activeStock.code.toLowerCase());
                return (
                  <>
                    <div className="border-b border-tdline pb-3">
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div>
                          <div className="flex flex-wrap items-center gap-2">
                            <h2 className="font-display text-[20px] font-bold text-ink">
                              <ShuffleText
                                text={activeStock.name}
                                triggerKey={activeStock?.code}
                                duration={0.28}
                                stagger={0.02}
                              />
                            </h2>
                            <span className="text-[12.5px] text-muted">
                              <ShuffleText
                                text={activeStock.code}
                                triggerKey={activeStock?.code}
                                duration={0.28}
                                stagger={0.018}
                              />
                            </span>
                            {activeStock.stage && (
                              <StageBadge
                                stage={activeStock.stage}
                                sub={activeStock.sub}
                                confirmed={activeStock.sub_confirmed}
                              />
                            )}
                          </div>
                          <MetricNumberGroup>
                            <div className="mt-1 flex flex-wrap gap-x-3 text-[12px] text-muted tabular-nums">
                              {(activeStock.close ?? activeStock.price) != null && (
                                <span>
                                  现价{' '}
                                  <b className={dirClass(activeStock.chg)}>
                                    <MetricNumber value={activeStock.close ?? activeStock.price} digits={2} />
                                  </b>
                                </span>
                              )}
                              {activeStock.chg != null && (
                                <span>
                                  涨跌{' '}
                                  <b className={dirClass(activeStock.chg)}>
                                    <MetricNumber value={activeStock.chg} mode="pct" />
                                  </b>
                                </span>
                              )}
                              {activeStock.pivot != null && (
                                <span>
                                  关键点{' '}
                                  <b className="text-ink">
                                    <MetricNumber value={activeStock.pivot} digits={2} />
                                  </b>
                                </span>
                              )}
                              {activeStock.stop != null && (
                                <span>
                                  止损{' '}
                                  <b className="text-up">
                                    <MetricNumber value={activeStock.stop} digits={2} />
                                  </b>
                                </span>
                              )}
                            </div>
                          </MetricNumberGroup>
                        </div>

                        <div className="flex flex-wrap items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => onOpenAI({ code: activeStock.code, name: activeStock.name })}
                            className="editorial-btn inline-flex h-8 items-center gap-1 border border-line bg-panel2/70 px-2.5 text-[12px] font-semibold text-ink hover:border-ink"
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
                            className={`editorial-btn inline-flex h-8 items-center gap-1 border px-2.5 text-[12px] font-medium ${
                              isWatched
                                ? 'border-warn/50 bg-warn/10 text-warn'
                                : 'border-line bg-transparent text-metric hover:border-ink hover:text-ink'
                            }`}
                          >
                            <Star className="h-3.5 w-3.5" fill={isWatched ? 'currentColor' : 'none'} />
                            {isWatched ? '已自选' : '加自选'}
                          </button>
                          <button
                            type="button"
                            onClick={() => onOpenRisk(activeStock.code)}
                            className="editorial-btn inline-flex h-8 items-center gap-1 border border-line bg-transparent px-2.5 text-[12px] text-metric hover:border-ink hover:text-ink"
                          >
                            <ShieldAlert className="h-3.5 w-3.5" />
                            风险
                          </button>
                        </div>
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
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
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
                    className="editorial-btn inline-flex h-8 items-center gap-1 border border-line bg-transparent px-2.5 text-[12px] text-metric hover:border-ink hover:text-ink disabled:opacity-50"
                  >
                    <RefreshCw className="h-3.5 w-3.5" />
                    {genResearchMut.isPending ? '提交中…' : '生成 / 重建档案'}
                  </button>
                )}
              </div>

              {infoTab === 'profile' ? (
                profileQ.isLoading ? (
                  <LoadingBlock compact label="正在加载基本面档案…" />
                ) : profileQ.isError || !profileQ.data ? (
                  <ErrorState
                    title="基本面档案暂不可用"
                    message={
                      profileQ.error instanceof Error ? profileQ.error.message : '暂无该股基本面缓存'
                    }
                    onRetry={() => void profileQ.refetch()}
                  />
                ) : (
                  (() => {
                    const basic = profileQ.data.basic || {};
                    const knownMetrics = BASIC_LABEL_MAP.filter(([k]) => basic[k] != null && basic[k] !== '').map(
                      ([k, lbl, fn]) => ({
                        key: k,
                        label: lbl,
                        spec: fn(basic[k]) as BasicMetricSpec | null,
                        rawVal: basic[k],
                      }),
                    );
                    const fallbackMetrics =
                      knownMetrics.length > 0
                        ? knownMetrics.slice(0, 9)
                        : Object.entries(basic)
                            .filter(([, v]) => v != null && v !== '' && typeof v !== 'object')
                            .slice(0, 9)
                            .map(([k, v]) => ({
                              key: k,
                              label: k,
                              spec:
                                typeof v === 'number' && Number.isFinite(v)
                                  ? ({ value: v, digits: 2 } as BasicMetricSpec)
                                  : null,
                              rawVal: v,
                            }));
                    const rawReports = profileQ.data.reports;
                    const reportItems = Array.isArray(rawReports) ? rawReports : rawReports?.items || [];
                    const reportSummary = !Array.isArray(rawReports) ? rawReports : null;
                    const rawFin = profileQ.data.finance;
                    const finPeriods = Array.isArray(rawFin) ? rawFin : rawFin?.periods || [];

                    return (
                      <div className="space-y-4 text-[12.5px]">
                        {fallbackMetrics.length > 0 && (
                          <MetricNumberGroup>
                            <div className="grid grid-cols-2 gap-px border-y border-line bg-tdline sm:grid-cols-3">
                              {fallbackMetrics.map((m) => (
                                <div key={m.key} className="bg-canvas px-3 py-2">
                                  <div className="text-[11.5px] text-muted">{m.label}</div>
                                  <div className="mt-0.5 truncate font-semibold text-ink tabular-nums">
                                    {m.spec && Number.isFinite(m.spec.value) ? (
                                      <MetricNumber value={m.spec.value} digits={m.spec.digits} suffix={m.spec.suffix} />
                                    ) : (
                                      String(m.rawVal)
                                    )}
                                  </div>
                                </div>
                              ))}
                            </div>
                          </MetricNumberGroup>
                        )}
                        {finPeriods.length > 0 && (
                          <div className="overflow-x-auto border-y border-tdline">
                            <table className="editorial-table min-w-[360px]">
                              <thead>
                                <tr>
                                  <th>报告期</th>
                                  <th className="text-right">营收同比</th>
                                  <th className="text-right">净利同比</th>
                                  <th className="text-right">ROE</th>
                                  <th className="text-right">毛利率</th>
                                </tr>
                              </thead>
                              <tbody>
                                {finPeriods.slice(0, 4).map((fp, i) => (
                                  <tr key={i}>
                                    <td className="font-medium text-ink">
                                      {String(fp.period ?? fp.date ?? fp.report_date ?? '—')}
                                    </td>
                                    <td className={`text-right ${dirClass(Number(fp.rev_yoy))}`}>
                                      {fp.rev_yoy != null ? fmtPct(Number(fp.rev_yoy), 1) : '—'}
                                    </td>
                                    <td className={`text-right ${dirClass(Number(fp.profit_yoy ?? fp.np_yoy))}`}>
                                      {(fp.profit_yoy ?? fp.np_yoy) != null
                                        ? fmtPct(Number(fp.profit_yoy ?? fp.np_yoy), 1)
                                        : '—'}
                                    </td>
                                    <td className="text-right text-metric">
                                      {fp.roe != null ? `${fmtNum(Number(fp.roe), 1)}%` : '—'}
                                    </td>
                                    <td className="text-right text-metric">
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
                                <span className="text-[11.5px] text-muted">
                                  {reportSummary.rating_main ? `主流评级 ${reportSummary.rating_main}` : ''}
                                  {reportSummary.target_avg != null
                                    ? ` · 一致目标价 ${fmtNum(reportSummary.target_avg, 2)}`
                                    : ''}
                                </span>
                              )}
                            </div>
                            <div className="divide-y divide-tdline border-y border-tdline">
                              {reportItems.slice(0, 5).map((rp, i) => {
                                const href = safeExternalUrl(rp.url || rp.pdf);
                                return (
                                  <div
                                    key={i}
                                    className="flex items-center justify-between gap-2 py-2 text-[12px] hover:bg-panel2/50"
                                  >
                                    <div className="min-w-0 flex-1">
                                      {href ? (
                                        <a
                                          href={href}
                                          target="_blank"
                                          rel="noopener noreferrer"
                                          className="block truncate text-ink hover:text-accent hover:underline"
                                        >
                                          {rp.title}
                                        </a>
                                      ) : (
                                        <span className="block truncate text-ink">{rp.title}</span>
                                      )}
                                    </div>
                                    <span className="shrink-0 text-[11.5px] text-muted tabular-nums">
                                      {rp.rating ? `${rp.rating} · ` : ''}
                                      {rp.org} {rp.date}
                                    </span>
                                  </div>
                                );
                              })}
                            </div>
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
                        <KpiRibbon
                          columnsClass="grid-cols-1 sm:grid-cols-3"
                          items={scenarios.map(([k, sc]) => ({
                            label: sc.label || k,
                            value: (
                              <>
                                <MetricNumber value={sc.target} digits={2} />
                                {sc.upside != null && (
                                  <span className={`ml-2 text-[12px] font-semibold ${dirClass(sc.upside)}`}>
                                    <MetricNumber value={sc.upside} mode="pct" digits={1} />
                                  </span>
                                )}
                              </>
                            ),
                          }))}
                        />
                      )}
                      <FilterBar
                        value={String(researchSecIdx)}
                        onChange={(v) => setResearchSecIdx(Number(v))}
                        options={secs.map((s, idx) => ({
                          value: String(idx),
                          label: s.title,
                        }))}
                      />
                      {activeSec.html ? (
                        <div
                          className="max-h-[380px] overflow-auto border-y border-tdline py-3 text-[12.5px] leading-relaxed text-metric [&_h2]:font-bold [&_h2]:text-ink [&_h3]:font-semibold [&_h3]:text-ink [&_table]:w-full [&_table]:border-collapse [&_td]:border [&_td]:border-line [&_td]:px-2 [&_td]:py-1 [&_th]:border [&_th]:border-line [&_th]:bg-panel2/50 [&_th]:px-2 [&_th]:py-1"
                          dangerouslySetInnerHTML={{ __html: sanitizeResearchHtml(activeSec.html) }}
                        />
                      ) : (
                        <div className="max-h-[360px] overflow-auto whitespace-pre-wrap border-y border-tdline py-3 text-[12.5px] leading-relaxed text-metric">
                          {activeSec.body || ''}
                        </div>
                      )}
                    </div>
                  );
                })()
              ) : researchQ.data?.markdown || researchQ.data?.content ? (
                <pre className="max-h-[340px] overflow-auto whitespace-pre-wrap border-y border-tdline py-3 font-sans text-[12.5px] leading-relaxed text-metric">
                  {researchQ.data.markdown || researchQ.data.content}
                </pre>
              ) : (
                <EmptyState
                  title="暂无深度研究档案"
                  description="尚未生成六章深度研究报告，可点击右上角「生成 / 重建档案」按需启动。"
                />
              )}
            </Panel>
          )}
        </div>
      </div>

      {/* Multi-Stock Comparison Modal */}
      <ModalShell
        open={compareOpen}
        onClose={() => setCompareOpen(false)}
        title={`多股走势比对（${checkedCodes.length} 只）`}
        maxWidthClass="max-w-[880px]"
      >
        <div className="space-y-4">
          <SegmentedControl
            value={compareWindow}
            onChange={setCompareWindow}
            options={[
              { value: '60', label: '60日' },
              { value: '120', label: '120日' },
              { value: '250', label: '250日' },
            ]}
          />
          {compareQ.isLoading ? (
            <LoadingBlock variant="chart" label="正在绘制多股归一化走势比对…" />
          ) : compareQ.isError ? (
            <ErrorState
              title="比对失败"
              message={compareQ.error instanceof Error ? compareQ.error.message : '请求异常'}
              onRetry={() => void compareQ.refetch()}
            />
          ) : compareChartOption ? (
            <EChart option={compareChartOption} className="h-[360px]" />
          ) : (
            <EmptyState title="暂无可比对曲线" />
          )}
          {(() => {
            const warns = compareQ.data?.meta?.warnings || compareQ.data?.warnings || [];
            return warns.length > 0 ? (
              <div className="editorial-notice editorial-notice-warn text-[12px]">{warns.join(' · ')}</div>
            ) : null;
          })()}
        </div>
      </ModalShell>
    </div>
  );
}
