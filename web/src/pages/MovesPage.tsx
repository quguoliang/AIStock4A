import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  ArrowUpRight,
  BookOpen,
  RefreshCw,
  Search,
  ShieldAlert,
  Star,
} from 'lucide-react';
import { apiFetch } from '../lib/api';
import { dirClass, fmtNum, fmtPct } from '../lib/format';
import { applySortClick, boardOf, multiSort, type SortRule } from '../lib/indicators';
import { useAuth } from '../context/AuthContext';
import { EmptyState, Panel, PanelHeader, SegmentedControl, StageBadge, useToast } from '../components/ui';
import { KlineChart } from '../components/KlineChart';
import type {
  MemberIndexEntry,
  ScreenerItem,
  ScreenerResponse,
  SectorRow,
  WatchItem,
} from '../types/api';

const TAGS = ['全部', '放量上攻', '放量下跌', '高位放量滞涨', '涨停'] as const;
const DEFAULT_SORTS: SortRule[] = [{ key: 'vol_ratio', order: 'desc' }];

interface IndustryMoveSummary {
  key: string;
  indPt: string | null;
  name: string;
  n: number;
  up: number;
  down: number;
  stall: number;
  limit: number;
  avgVol: number;
  avgChg: number;
  ratio: number | null;
  dir: 'up' | 'down' | 'mix';
  strength: '强' | '中' | '弱';
  stage?: number;
  sub?: string;
  leader: ScreenerItem;
}

export function MovesPage({
  onOpenStock,
  onOpenSector,
  onOpenRisk,
  onOpenAI,
}: {
  onOpenStock: (code: string) => void;
  onOpenSector: (code: string) => void;
  onOpenRisk: (code: string) => void;
  onOpenAI: (target: { code: string; name?: string }) => void;
}) {
  const qc = useQueryClient();
  const { isLoggedIn, openLoginModal } = useAuth();
  const { toast } = useToast();

  const [selectedDate, setSelectedDate] = useState('');
  const [viewMode, setViewMode] = useState<'stock' | 'industry'>('stock');
  const [drillInd, setDrillInd] = useState<{ pt: string; name: string } | null>(null);
  const [tag, setTag] = useState<string>('全部');
  const [stage, setStage] = useState<string>('all');
  const [board, setBoard] = useState<string>('all');
  const [indDir, setIndDir] = useState<'all' | 'up' | 'down' | 'mix'>('all');
  const [indStage, setIndStage] = useState<string>('all');
  const [search, setSearch] = useState('');
  const [sorts, setSorts] = useState<SortRule[]>(DEFAULT_SORTS);
  const [selectedCode, setSelectedCode] = useState('');

  const screenerQ = useQuery({
    queryKey: ['screener', selectedDate],
    queryFn: () =>
      apiFetch<ScreenerResponse>(
        `/api/screener${selectedDate ? `?date=${encodeURIComponent(selectedDate)}` : ''}`,
      ),
    staleTime: 60_000,
  });

  const sectorsQ = useQuery({
    queryKey: ['sectors'],
    queryFn: () => apiFetch<SectorRow[]>('/api/sectors').catch(() => []),
    staleTime: 180_000,
  });

  const memberIdxQ = useQuery({
    queryKey: ['members-index'],
    queryFn: () =>
      apiFetch<Record<string, MemberIndexEntry>>('/api/members/index').catch(
        () => ({}) as Record<string, MemberIndexEntry>,
      ),
    staleTime: 180_000,
  });

  const watchQ = useQuery({
    queryKey: ['watchlist'],
    queryFn: () => apiFetch<WatchItem[]>('/api/watchlist').catch(() => []),
    staleTime: 30_000,
  });

  const scanMut = useMutation({
    mutationFn: () => apiFetch<ScreenerResponse>('/api/screener/scan', { method: 'POST' }),
    onSuccess: (res) => {
      setSelectedDate('');
      qc.setQueryData(['screener', ''], res);
      toast(`扫描完成：${res.current?.stats.total ?? 0} 只异动`);
    },
    onError: (err) => toast(err instanceof Error ? `扫描失败：${err.message}` : '扫描失败', true),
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

  const snap = screenerQ.data?.current || null;
  const dates = screenerQ.data?.dates || [];
  const activeDate = selectedDate || snap?.date || '';
  const items = snap?.items || [];

  const watchedSet = useMemo(
    () => new Set((watchQ.data || []).map((w) => w.code.toLowerCase())),
    [watchQ.data],
  );

  const presentBoards = useMemo(() => {
    const map = new Map<string, number>();
    items.forEach((it) => {
      const b = boardOf(it.code);
      map.set(b, (map.get(b) || 0) + 1);
    });
    return [...map.entries()];
  }, [items]);

  const filteredStocks = useMemo(() => {
    const q = search.trim().toLowerCase();
    const list = items.filter((r) => {
      if (drillInd) {
        if (drillInd.pt === '__unclassified__') {
          if (r.ind_pt) return false;
        } else if (r.ind_pt !== drillInd.pt) {
          return false;
        }
      }
      if (stage !== 'all' && String(r.stage) !== stage) return false;
      if (board !== 'all' && boardOf(r.code) !== board) return false;
      if (tag === '涨停' && !(r.extra || []).includes('涨停')) return false;
      if (tag !== '全部' && tag !== '涨停' && r.tag !== tag) return false;
      if (q && !(r.code.toLowerCase().includes(q) || r.name.toLowerCase().includes(q) || (r.industry || '').toLowerCase().includes(q))) {
        return false;
      }
      return true;
    });
    return multiSort(list as unknown as Record<string, unknown>[], sorts) as unknown as ScreenerItem[];
  }, [items, drillInd, stage, board, tag, search, sorts]);

  const industrySummaries = useMemo<IndustryMoveSummary[]>(() => {
    const secMap = new Map((sectorsQ.data || []).map((s) => [s.code, s]));
    const idx = memberIdxQ.data || {};
    const groups = new Map<string, { indPt: string | null; name: string; items: ScreenerItem[] }>();
    items.forEach((it) => {
      const key = it.ind_pt || `na:${it.industry || '未分类'}`;
      let g = groups.get(key);
      if (!g) {
        g = { indPt: it.ind_pt || null, name: it.industry || '未分类', items: [] };
        groups.set(key, g);
      }
      g.items.push(it);
    });
    return [...groups.entries()]
      .filter(([, g]) => g.items.length >= 2)
      .map(([key, g]) => {
        const n = g.items.length;
        const up = g.items.filter((x) => x.tag === '放量上攻').length;
        const down = g.items.filter((x) => x.tag === '放量下跌').length;
        const stall = n - up - down;
        const limit = g.items.filter((x) => (x.extra || []).includes('涨停')).length;
        const avgVol = g.items.reduce((a, x) => a + (x.vol_ratio || 0), 0) / n;
        const avgChg = g.items.reduce((a, x) => a + (x.chg || 0), 0) / n;
        const leader = g.items.reduce((best, x) => ((x.chg ?? -999) > (best.chg ?? -999) ? x : best), g.items[0]);
        const meta = g.indPt ? idx[g.indPt] : undefined;
        const sec = g.indPt ? secMap.get(g.indPt) : undefined;
        const total = meta?.total || null;
        const ratio = total ? +((n / total) * 100).toFixed(1) : null;
        const dir: 'up' | 'down' | 'mix' =
          up > 0 && up >= down * 1.5 ? 'up' : down > 0 && down >= up * 1.5 ? 'down' : 'mix';
        const strength: '强' | '中' | '弱' =
          n >= 5 || limit >= 2 || (ratio != null && ratio >= 15)
            ? '强'
            : n >= 3 || limit >= 1 || (ratio != null && ratio >= 10)
              ? '中'
              : '弱';
        return {
          key,
          indPt: g.indPt,
          name: g.name,
          n,
          up,
          down,
          stall,
          limit,
          avgVol,
          avgChg,
          ratio,
          dir,
          strength,
          stage: sec?.stage || meta?.sector_stage,
          sub: sec?.sub || meta?.sector_sub,
          leader,
        };
      })
      .filter((r) => (indDir === 'all' || r.dir === indDir) && (indStage === 'all' || String(r.stage) === indStage))
      .sort((a, b) => b.n - a.n || b.avgVol - a.avgVol);
  }, [items, sectorsQ.data, memberIdxQ.data, indDir, indStage]);

  const activeStock = useMemo(
    () => filteredStocks.find((r) => r.code === selectedCode) || filteredStocks[0] || null,
    [filteredStocks, selectedCode],
  );

  const sortIndicator = (key: string) => {
    const idx = sorts.findIndex((s) => s.key === key);
    if (idx < 0) return '';
    return `${sorts[idx].order === 'asc' ? ' ▲' : ' ▼'}${sorts.length > 1 ? idx + 1 : ''}`;
  };

  const tagBadgeStyle = (t: string) =>
    t === '放量上攻'
      ? { color: 'var(--up)', background: 'var(--up-bg)' }
      : t === '放量下跌'
        ? { color: 'var(--down)', background: 'var(--down-bg)' }
        : { color: 'var(--warn)', background: 'var(--warn-bg)' };

  return (
    <div className="mx-auto max-w-[1680px] space-y-4 px-3.5 py-4 md:px-7">
      {/* Top Dates & Scan Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          {dates.slice(0, 8).map((dt) => (
            <button
              key={dt}
              type="button"
              onClick={() => {
                setSelectedDate(dt);
                setDrillInd(null);
              }}
              className={`rounded-lg border px-2.5 py-1 text-[12px] font-medium transition-colors ${
                activeDate === dt
                  ? 'border-action bg-action text-action-ink'
                  : 'border-line bg-panel text-metric hover:text-ink'
              }`}
            >
              {dt}
              {activeDate === dt && snap ? ` · ${snap.stats.total}只` : ''}
            </button>
          ))}
          <button
            type="button"
            disabled={scanMut.isPending}
            onClick={() => scanMut.mutate()}
            className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-line bg-panel px-3 text-[12px] font-semibold text-ink hover:bg-panel2 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${scanMut.isPending ? 'animate-spin' : ''}`} />
            {scanMut.isPending ? '扫描中…' : '立即扫描'}
          </button>
          {snap?.scanned_at && (
            <span className="ml-1 text-[11.5px] text-muted">
              扫描于 {snap.scanned_at} · 覆盖 {snap.universe || '—'} 只
            </span>
          )}
        </div>

        <SegmentedControl
          value={viewMode}
          onChange={(v) => {
            setViewMode(v);
            setDrillInd(null);
          }}
          options={[
            { value: 'stock', label: '个股异动' },
            { value: 'industry', label: `行业汇总 (${industrySummaries.length})` },
          ]}
        />
      </div>

      {screenerQ.isLoading ? (
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-[1.25fr_1fr]">
          <div className="desk-card h-[520px] animate-pulse bg-panel2/60" />
          <div className="desk-card h-[520px] animate-pulse bg-panel2/60" />
        </div>
      ) : screenerQ.isError ? (
        <Panel>
          <EmptyState
            title="量能异动加载失败"
            description={screenerQ.error instanceof Error ? screenerQ.error.message : ''}
          />
        </Panel>
      ) : !snap ? (
        <Panel>
          <EmptyState
            title="还没有扫描数据"
            description="点击上方「立即扫描」跑一次全市场量能异动扫描（量比 ≥ 2 且 涨跌 ≥ 3% 或高位滞涨）。"
          />
        </Panel>
      ) : viewMode === 'industry' && !drillInd ? (
        /* Industry Aggregated Moves View */
        <Panel>
          <PanelHeader
            title="行业异动汇总"
            hint="入榜门槛：当日异动股 ≥ 2 只 · 点击行下钻查看该行业异动个股"
          />
          <div className="mb-3 flex flex-wrap items-center gap-3">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[11.5px] text-muted">方向</span>
              {(
                [
                  ['all', '全部'],
                  ['up', '上攻主导'],
                  ['down', '下跌主导'],
                  ['mix', '多空分歧'],
                ] as const
              ).map(([k, lbl]) => (
                <button
                  key={k}
                  type="button"
                  onClick={() => setIndDir(k)}
                  className={`rounded-lg border px-2.5 py-1 text-[12px] font-medium ${
                    indDir === k
                      ? 'border-action bg-action text-action-ink'
                      : 'border-line bg-panel2 text-metric hover:text-ink'
                  }`}
                >
                  {lbl}
                </button>
              ))}
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[11.5px] text-muted">阶段</span>
              {['all', '1', '2', '3', '4'].map((k) => (
                <button
                  key={k}
                  type="button"
                  onClick={() => setIndStage(k)}
                  className={`rounded-lg border px-2 py-1 text-[12px] font-medium ${
                    indStage === k
                      ? 'border-action bg-action text-action-ink'
                      : 'border-line bg-panel2 text-metric hover:text-ink'
                  }`}
                >
                  {k === 'all' ? '全部' : `S${k}`}
                </button>
              ))}
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full min-w-[740px] border-collapse text-[12.5px]">
              <thead className="bg-panel2 text-[11.5px] font-semibold text-muted">
                <tr>
                  <th className="rounded-l-lg px-3 py-2 text-left">行业</th>
                  <th className="px-2 py-2 text-left">阶段</th>
                  <th className="px-2 py-2 text-center">强度</th>
                  <th className="px-2 py-2 text-right">异动数</th>
                  <th className="px-2 py-2 text-right">占比</th>
                  <th className="px-2 py-2 text-right">上攻 / 下跌 / 滞涨</th>
                  <th className="px-2 py-2 text-right">涨停</th>
                  <th className="px-2 py-2 text-right">均量比</th>
                  <th className="px-2 py-2 text-right">均涨跌</th>
                  <th className="rounded-r-lg px-3 py-2 text-left">领涨代表</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-tdline">
                {industrySummaries.length === 0 ? (
                  <tr>
                    <td colSpan={10} className="py-10 text-center text-muted">
                      当前筛选下无异动聚集行业
                    </td>
                  </tr>
                ) : (
                  industrySummaries.map((r) => (
                    <tr
                      key={r.key}
                      onClick={() => {
                        setDrillInd({ pt: r.indPt || '__unclassified__', name: r.name });
                        setTag('全部');
                        setStage('all');
                        setBoard('all');
                        setSearch('');
                        setSorts(DEFAULT_SORTS);
                        setViewMode('stock');
                      }}
                      className="cursor-pointer hover:bg-panel2/70"
                    >
                      <td className="px-3 py-2.5 font-semibold text-ink">{r.name}</td>
                      <td className="px-2 py-2.5">
                        {r.stage ? <StageBadge stage={r.stage} sub={r.sub} /> : '—'}
                      </td>
                      <td className="px-2 py-2.5 text-center">
                        <span
                          className="inline-flex rounded px-1.5 py-0.5 text-[11px] font-semibold"
                          style={
                            r.strength === '强'
                              ? { color: 'var(--up)', background: 'var(--up-bg)' }
                              : r.strength === '中'
                                ? { color: 'var(--warn)', background: 'var(--warn-bg)' }
                                : { color: 'var(--muted)', background: 'var(--panel2)' }
                          }
                        >
                          {r.strength}
                        </span>
                      </td>
                      <td className="px-2 py-2.5 text-right font-bold text-ink">{r.n}</td>
                      <td className="px-2 py-2.5 text-right text-muted">
                        {r.ratio != null ? `${r.ratio}%` : '—'}
                      </td>
                      <td className="px-2 py-2.5 text-right text-[12px]">
                        <span className="text-up font-semibold">{r.up}</span> /{' '}
                        <span className="text-down font-semibold">{r.down}</span> /{' '}
                        <span className="text-warn">{r.stall}</span>
                      </td>
                      <td className="px-2 py-2.5 text-right font-semibold text-up">
                        {r.limit || '—'}
                      </td>
                      <td className="px-2 py-2.5 text-right font-semibold text-ink">
                        {r.avgVol.toFixed(2)}
                      </td>
                      <td className={`px-2 py-2.5 text-right font-semibold ${dirClass(r.avgChg)}`}>
                        {fmtPct(r.avgChg)}
                      </td>
                      <td className="px-3 py-2.5 text-metric">
                        {r.leader.name}{' '}
                        <span className={`font-semibold ${dirClass(r.leader.chg)}`}>
                          {fmtPct(r.leader.chg)}
                        </span>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </Panel>
      ) : (
        /* Stock Moves Master-Detail View */
        <div className="grid grid-cols-1 items-start gap-4 xl:grid-cols-[minmax(0,1.22fr)_minmax(0,1fr)]">
          <Panel>
            <PanelHeader
              title={drillInd ? `${drillInd.name} · 异动个股` : '量能异动个股'}
              hint={`共 ${filteredStocks.length} 只 · 点表头多条件排序（倒序 → 正序 → 取消）`}
              actions={
                drillInd && (
                  <button
                    type="button"
                    onClick={() => setDrillInd(null)}
                    className="rounded-lg border border-line bg-panel2 px-2.5 py-1 text-[12px] text-metric hover:text-ink"
                  >
                    返回全部异动
                  </button>
                )
              }
            />

            {/* Filter Controls */}
            <div className="mb-3 space-y-2">
              <div className="flex flex-wrap items-center gap-1.5">
                {TAGS.map((t) => (
                  <button
                    key={t}
                    type="button"
                    onClick={() => setTag(t)}
                    className={`rounded-lg border px-2.5 py-1 text-[12px] font-medium ${
                      tag === t
                        ? 'border-action bg-action text-action-ink'
                        : 'border-line bg-panel2 text-metric hover:text-ink'
                    }`}
                  >
                    {t}
                  </button>
                ))}
              </div>
              <div className="flex flex-wrap items-center gap-3">
                <div className="flex flex-wrap items-center gap-1">
                  <span className="text-[11.5px] text-muted">阶段</span>
                  {['all', '1', '2', '3', '4'].map((k) => (
                    <button
                      key={k}
                      type="button"
                      onClick={() => setStage(k)}
                      className={`rounded-md border px-2 py-0.5 text-[11.5px] font-medium ${
                        stage === k
                          ? 'border-action bg-action text-action-ink'
                          : 'border-line bg-panel2 text-metric hover:text-ink'
                      }`}
                    >
                      {k === 'all' ? '全部' : `S${k}`}
                    </button>
                  ))}
                </div>
                <div className="flex flex-wrap items-center gap-1">
                  <span className="text-[11.5px] text-muted">板块</span>
                  <button
                    type="button"
                    onClick={() => setBoard('all')}
                    className={`rounded-md border px-2 py-0.5 text-[11.5px] font-medium ${
                      board === 'all'
                        ? 'border-action bg-action text-action-ink'
                        : 'border-line bg-panel2 text-metric hover:text-ink'
                    }`}
                  >
                    全部
                  </button>
                  {presentBoards.map(([b, cnt]) => (
                    <button
                      key={b}
                      type="button"
                      onClick={() => setBoard(b)}
                      className={`rounded-md border px-2 py-0.5 text-[11.5px] font-medium ${
                        board === b
                          ? 'border-action bg-action text-action-ink'
                          : 'border-line bg-panel2 text-metric hover:text-ink'
                      }`}
                    >
                      {b}({cnt})
                    </button>
                  ))}
                </div>
              </div>
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
                <input
                  type="search"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="筛股票代码 / 名称 / 所属行业…"
                  className="h-8 w-full rounded-lg border border-line bg-panel2 pl-8 pr-3 text-[12.5px] text-ink outline-none focus:border-ink"
                />
              </div>
            </div>

            <div className="overflow-x-auto max-h-[560px]">
              <table className="w-full min-w-[680px] border-collapse text-[12px]">
                <thead className="sticky top-0 z-10 bg-panel2 text-[11px] font-semibold text-muted">
                  <tr>
                    <th className="rounded-l-lg px-2 py-2 text-left">股票</th>
                    <th
                      onClick={() => setSorts((s) => applySortClick(s, 'price'))}
                      className="cursor-pointer px-1.5 py-2 text-right hover:text-ink whitespace-nowrap"
                    >
                      现价{sortIndicator('price')}
                    </th>
                    <th
                      onClick={() => setSorts((s) => applySortClick(s, 'chg'))}
                      className="cursor-pointer px-1.5 py-2 text-right hover:text-ink whitespace-nowrap"
                    >
                      涨跌{sortIndicator('chg')}
                    </th>
                    <th
                      onClick={() => setSorts((s) => applySortClick(s, 'vol_ratio'))}
                      className="cursor-pointer px-1.5 py-2 text-right hover:text-ink whitespace-nowrap"
                    >
                      量比{sortIndicator('vol_ratio')}
                    </th>
                    <th
                      onClick={() => setSorts((s) => applySortClick(s, 'turnover'))}
                      className="cursor-pointer px-1.5 py-2 text-right hover:text-ink whitespace-nowrap"
                    >
                      换手{sortIndicator('turnover')}
                    </th>
                    <th
                      onClick={() => setSorts((s) => applySortClick(s, 'amount'))}
                      className="cursor-pointer px-1.5 py-2 text-right hover:text-ink whitespace-nowrap"
                    >
                      额(亿){sortIndicator('amount')}
                    </th>
                    <th className="px-1.5 py-2 text-left whitespace-nowrap">异动</th>
                    <th className="px-1.5 py-2 text-left whitespace-nowrap">行业</th>
                    <th className="px-1.5 py-2 text-left whitespace-nowrap">阶段</th>
                    <th
                      onClick={() => setSorts((s) => applySortClick(s, 'rs60'))}
                      className="cursor-pointer rounded-r-lg px-2 py-2 text-right hover:text-ink whitespace-nowrap"
                    >
                      RS60{sortIndicator('rs60')}
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-tdline">
                  {filteredStocks.length === 0 ? (
                    <tr>
                      <td colSpan={10} className="py-10 text-center text-muted">
                        该筛选下没有异动股
                      </td>
                    </tr>
                  ) : (
                    filteredStocks.map((r) => {
                      const active = activeStock?.code === r.code;
                      return (
                        <tr
                          key={r.code}
                          onClick={() => setSelectedCode(r.code)}
                          className={`cursor-pointer transition-colors ${
                            active ? 'bg-panel2 ring-1 ring-inset ring-accent/40' : 'hover:bg-panel2/60'
                          }`}
                        >
                          <td className="px-2 py-2 whitespace-nowrap">
                            <div className="font-semibold text-ink">{r.name}</div>
                            <div className="text-[10.5px] text-muted">
                              {r.code} · {boardOf(r.code)}
                            </div>
                          </td>
                          <td className="px-1.5 py-2 text-right font-medium text-ink whitespace-nowrap">
                            {fmtNum(r.price, 2)}
                          </td>
                          <td className={`px-1.5 py-2 text-right font-semibold whitespace-nowrap ${dirClass(r.chg)}`}>
                            {fmtPct(r.chg)}
                          </td>
                          <td
                            className={`px-1.5 py-2 text-right font-semibold whitespace-nowrap ${
                              (r.vol_ratio || 0) >= 3 ? 'text-up' : 'text-ink'
                            }`}
                          >
                            {fmtNum(r.vol_ratio, 2)}
                          </td>
                          <td className="px-1.5 py-2 text-right text-metric whitespace-nowrap">
                            {r.turnover != null ? `${r.turnover.toFixed(1)}%` : '—'}
                          </td>
                          <td className="px-1.5 py-2 text-right text-metric whitespace-nowrap">
                            {r.amount != null ? (r.amount / 10000).toFixed(2) : '—'}
                          </td>
                          <td className="px-1.5 py-2 whitespace-nowrap">
                            <span
                              className="inline-flex rounded px-1.5 py-0.5 text-[10.5px] font-semibold"
                              style={tagBadgeStyle(r.tag)}
                            >
                              {r.tag}
                            </span>
                            {(r.extra || [])
                              .filter((x) => x !== 'ST')
                              .map((ex) => (
                                <span
                                  key={ex}
                                  className="ml-1 inline-flex rounded px-1 py-0.5 text-[10px] font-semibold"
                                  style={{ color: 'var(--up)', background: 'var(--up-bg)' }}
                                >
                                  {ex}
                                </span>
                              ))}
                          </td>
                          <td className="px-1.5 py-2 whitespace-nowrap">
                            {r.ind_pt ? (
                              <button
                                type="button"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  onOpenSector(r.ind_pt!);
                                }}
                                className="text-accent hover:underline"
                              >
                                {r.industry}
                              </button>
                            ) : (
                              <span className="text-muted">—</span>
                            )}
                          </td>
                          <td className="px-1.5 py-2 whitespace-nowrap">
                            {r.stage ? <StageBadge stage={r.stage} sub={r.sub} /> : '—'}
                          </td>
                          <td className={`px-2 py-2 text-right font-semibold whitespace-nowrap ${dirClass(r.rs60)}`}>
                            {r.rs60 == null ? '—' : fmtPct(r.rs60)}
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </Panel>

          {/* Right Stock Detail + Live K-Line */}
          <Panel className="space-y-4 xl:sticky xl:top-[76px]">
            {!activeStock ? (
              <EmptyState title="请选择异动标的" description="点击左侧任意异动股票查看实时 K 线、技术指标与 AI 解读。" />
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
                            <StageBadge stage={activeStock.stage} sub={activeStock.sub} />
                          )}
                          <span
                            className="rounded px-1.5 py-0.5 text-[11px] font-semibold"
                            style={tagBadgeStyle(activeStock.tag)}
                          >
                            {activeStock.tag}
                          </span>
                        </div>
                        <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-muted">
                          <span>
                            现价 <b className={dirClass(activeStock.chg)}>{fmtNum(activeStock.price, 2)}</b>
                          </span>
                          <span>
                            涨跌 <b className={dirClass(activeStock.chg)}>{fmtPct(activeStock.chg)}</b>
                          </span>
                          <span>
                            量比 <b className="text-ink">{fmtNum(activeStock.vol_ratio, 2)}</b>
                          </span>
                          <span>
                            换手 <b className="text-ink">{fmtNum(activeStock.turnover, 1)}%</b>
                          </span>
                          {activeStock.industry && <span>行业 {activeStock.industry}</span>}
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5">
                        <button
                          type="button"
                          onClick={() => onOpenAI({ code: activeStock.code, name: activeStock.name })}
                          className="editorial-btn inline-flex h-8 items-center gap-1 border border-ink px-2.5 text-[12px] font-semibold text-ink hover:bg-action hover:text-action-ink"
                        >
                          <BookOpen className="h-3.5 w-3.5" />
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
                        <button
                          type="button"
                          onClick={() => onOpenStock(activeStock.code)}
                          className="inline-flex h-8 items-center gap-1 rounded-lg border border-line bg-panel2 px-2.5 text-[12px] text-metric hover:text-ink"
                        >
                          档案
                          <ArrowUpRight className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    </div>

                    <KlineChart
                      code={activeStock.code}
                      name={activeStock.name}
                      height={420}
                      priceLines={[
                        ...(activeStock.pivot
                          ? [{ price: activeStock.pivot, label: `关键点 ${activeStock.pivot.toFixed(2)}`, color: '#9a5b13', dashed: true }]
                          : []),
                        ...(activeStock.stop
                          ? [{ price: activeStock.stop, label: `止损 ${activeStock.stop.toFixed(2)}`, color: '#b42318', dashed: true }]
                          : []),
                      ]}
                    />
                  </>
                );
              })()
            )}
          </Panel>
        </div>
      )}
    </div>
  );
}
