import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowUpRight, RefreshCw, RotateCcw, ShieldAlert, Trash2 } from 'lucide-react';
import { apiFetch } from '../lib/api';
import { dirClass, fmtNum, fmtPct } from '../lib/format';
import {
  AiActionButton,
  EmptyState,
  ErrorState,
  FilterBar,
  KpiRibbon,
  LoadingBlock,
  Panel,
  PanelHeader,
  SegmentedControl,
  StageBadge,
  useToast,
} from '../components/ui';
import { KlineChart } from '../components/KlineChart';
import { M5Chart } from '../components/M5Chart';
import { ShuffleText } from '../components/reactbits/Shuffle';
import { MetricNumber, MetricNumberGroup } from '../components/MetricNumber';
import type {
  DragonDateEntry,
  DragonItem,
  DragonResponse,
  DragonTomorrowResponse,
  HithinkLadderResponse,
  M5Response,
} from '../types/api';

type ViewMode = 'pool' | 'tomorrow' | 'ladder';
type LaneKey = 'confirmed' | 'pending' | 'retired' | 'observing';

const VERDICT_FILTERS = [
  ['all', '全部'],
  ['buy', '可挂单'],
  ['watch', '观察'],
  ['chase', '追高谨慎'],
  ['abandon', '放弃'],
  ['pending', '未判定'],
] as const;

const STATE_LABELS: Record<string, { label: string; color: string; bg: string }> = {
  sealed: { label: '封板', color: 'var(--up)', bg: 'var(--up-bg)' },
  broken: { label: '炸板', color: 'var(--warn)', bg: 'var(--warn-bg)' },
  weak: { label: '走弱', color: 'var(--down)', bg: 'var(--down-bg)' },
  pending: { label: '未表态', color: 'var(--muted)', bg: 'var(--panel2)' },
  unknown: { label: '未知', color: 'var(--muted)', bg: 'var(--panel2)' },
};

function getPoolLane(pool: DragonResponse | undefined, key: LaneKey): DragonItem[] {
  if (!pool) return [];
  if (key === 'confirmed') return pool.confirmed ?? pool.confirm ?? [];
  if (key === 'pending') return pool.pending ?? [];
  if (key === 'retired') return pool.retired ?? pool.retreat ?? [];
  return pool.observing ?? pool.observe ?? [];
}

function normalizeDateOption(entry: DragonDateEntry): { value: string; label: string } {
  if (typeof entry === 'string') return { value: entry, label: entry };
  const suffix = entry.regime ? ` · ${entry.regime}` : entry.awaiting_verification ? ' · 待验证' : '';
  return { value: entry.date, label: `${entry.date}${suffix}` };
}

function thsToCode(ths?: string): string {
  const s = String(ths || '').trim().toUpperCase();
  const p = s.split('.');
  if (p.length === 2 && (p[1] === 'SH' || p[1] === 'SZ' || p[1] === 'BJ')) {
    return `${p[1].toLowerCase()}${p[0]}`;
  }
  return s.toLowerCase();
}

export function DragonPage({
  onOpenStock,
  onOpenRisk,
  onOpenAI,
}: {
  onOpenStock: (code: string) => void;
  onOpenRisk: (code: string) => void;
  onOpenAI: (target: { code: string; name?: string }) => void;
}) {
  const qc = useQueryClient();
  const { toast } = useToast();

  const [view, setView] = useState<ViewMode>('pool');
  const [lane, setLane] = useState<LaneKey>('confirmed');
  const [selectedDate, setSelectedDate] = useState('');
  const [selectedCode, setSelectedCode] = useState('');

  // Tomorrow Watch state
  const [twDate, setTwDate] = useState('');
  const [twFilter, setTwFilter] = useState<string>('all');
  const [twSelectedCode, setTwSelectedCode] = useState('');
  const [m5AsOf, setM5AsOf] = useState<'09:35' | '10:00' | '10:30' | '15:00'>('10:00');

  // Pool Queries
  const datesQ = useQuery({
    queryKey: ['dragon-dates'],
    queryFn: () => apiFetch<DragonDateEntry[]>('/api/dragon/dates').catch(() => [] as DragonDateEntry[]),
    staleTime: 120_000,
  });

  const dragonQ = useQuery({
    queryKey: ['dragon', selectedDate],
    queryFn: () =>
      apiFetch<DragonResponse>(
        `/api/dragon${selectedDate ? `?date=${encodeURIComponent(selectedDate)}` : ''}`,
      ),
    enabled: view === 'pool',
    staleTime: 60_000,
  });

  const refreshPoolMut = useMutation({
    mutationFn: () =>
      apiFetch<DragonResponse>(
        `/api/dragon?refresh=1${selectedDate ? `&date=${encodeURIComponent(selectedDate)}` : ''}`,
      ),
    onSuccess: (res) => {
      qc.setQueryData(['dragon', selectedDate], res);
      toast('盘中验证快照已刷新');
    },
    onError: (e) => toast(e instanceof Error ? e.message : '刷新失败', true),
  });

  // Tomorrow Watch Queries & Actions
  const twDatesQ = useQuery({
    queryKey: ['dragon-tw-dates'],
    queryFn: () => apiFetch<string[]>('/api/dragon/tomorrow/dates').catch(() => [] as string[]),
    enabled: view === 'tomorrow',
    staleTime: 120_000,
  });

  const twQ = useQuery({
    queryKey: ['dragon-tomorrow', twDate],
    queryFn: () =>
      apiFetch<DragonTomorrowResponse>(
        `/api/dragon/tomorrow${twDate ? `?date=${encodeURIComponent(twDate)}` : ''}`,
      ),
    enabled: view === 'tomorrow',
    staleTime: 60_000,
  });

  const twBuildMut = useMutation({
    mutationFn: () =>
      apiFetch<DragonTomorrowResponse>(
        `/api/dragon/tomorrow?build=1${twDate ? `&date=${encodeURIComponent(twDate)}` : ''}`,
      ),
    onSuccess: (res) => {
      qc.setQueryData(['dragon-tomorrow', twDate], res);
      toast(`关注池已重建：${res.items?.length || 0} 只`);
    },
    onError: (e) => toast(e instanceof Error ? e.message : '建池失败', true),
  });

  const twVerdictMut = useMutation({
    mutationFn: () =>
      apiFetch<Partial<DragonTomorrowResponse>>(
        `/api/dragon/tomorrow/verdict${twQ.data?.date ? `?date=${encodeURIComponent(twQ.data.date)}` : ''}`,
        { method: 'POST' },
      ),
    onSuccess: (res) => {
      qc.setQueryData<DragonTomorrowResponse | undefined>(['dragon-tomorrow', twDate], (old) =>
        old
          ? {
              ...old,
              t1: res.t1 ?? old.t1,
              verdicts: { ...(old.verdicts || {}), ...(res.verdicts || {}) },
              verdict_meta: res.verdict_meta ?? old.verdict_meta,
            }
          : (res as DragonTomorrowResponse),
      );
      toast('T+1 10:00 批量判定已更新');
    },
    onError: (e) => toast(e instanceof Error ? e.message : '判定失败', true),
  });

  const twStageMut = useMutation({
    mutationFn: () =>
      apiFetch<DragonTomorrowResponse>(
        `/api/dragon/tomorrow/stage${twQ.data?.date ? `?date=${encodeURIComponent(twQ.data.date)}` : ''}`,
        { method: 'POST' },
      ),
    onSuccess: (res) => {
      qc.setQueryData(['dragon-tomorrow', twDate], res);
      toast('阶段徽标已补齐');
    },
    onError: (e) => toast(e instanceof Error ? e.message : '补阶段失败', true),
  });

  const twRemoveMut = useMutation({
    mutationFn: ({ code, action }: { code?: string; action: 'remove' | 'restore' | 'clear' }) => {
      const params = new URLSearchParams({ action });
      if (twQ.data?.date) params.set('date', twQ.data.date);
      if (code) params.set('codes', code);
      return apiFetch<DragonTomorrowResponse>(`/api/dragon/tomorrow/remove?${params.toString()}`, {
        method: 'POST',
      });
    },
    onSuccess: (res) => {
      qc.setQueryData(['dragon-tomorrow', twDate], res);
    },
    onError: (e) => toast(e instanceof Error ? e.message : '操作失败', true),
  });

  // Ladder Query
  const ladderQ = useQuery({
    queryKey: ['hithink-ladder'],
    queryFn: () => apiFetch<HithinkLadderResponse>('/api/hithink/ladder'),
    enabled: view === 'ladder',
    staleTime: 60_000,
  });

  const poolData = dragonQ.data;
  useEffect(() => {
    if (!poolData) return;
    if (getPoolLane(poolData, lane).length > 0) return;
    const firstNonEmpty = (['confirmed', 'pending', 'retired', 'observing'] as LaneKey[]).find(
      (k) => getPoolLane(poolData, k).length > 0,
    );
    if (firstNonEmpty) setLane(firstNonEmpty);
  }, [poolData]); // eslint-disable-line react-hooks/exhaustive-deps

  const laneRows: DragonItem[] = useMemo(() => getPoolLane(poolData, lane), [poolData, lane]);

  const intradayByCode = useMemo(() => {
    const map = new Map<string, { state?: string; chg?: number }>();
    const intra = poolData?.intraday;
    if (!intra || typeof intra !== 'object') return map;
    for (const slot of ['open', 'mid', 'close'] as const) {
      const box = intra[slot];
      if (box && Array.isArray(box.items)) {
        for (const it of box.items) {
          if (it?.code) map.set(it.code, { state: it.state, chg: it.chg });
        }
      }
    }
    for (const [k, v] of Object.entries(intra)) {
      if (v && !Array.isArray(v.items) && typeof v.state === 'string') {
        map.set(k, { state: v.state, chg: v.chg });
      }
    }
    return map;
  }, [poolData?.intraday]);

  const activeDragon = useMemo(
    () => laneRows.find((r) => r.code === selectedCode) || laneRows[0] || null,
    [laneRows, selectedCode],
  );

  // Tomorrow filtered list
  const twData = twQ.data;
  const twItems = twData?.items || [];
  const twVerdicts = twData?.verdicts || {};
  const twFiltered = useMemo(() => {
    if (twFilter === 'all') return twItems;
    return twItems.filter((x) => {
      const sig = twVerdicts[x.code]?.signal || 'pending';
      return sig === twFilter;
    });
  }, [twItems, twVerdicts, twFilter]);

  const activeTw = useMemo(
    () => twFiltered.find((x) => x.code === twSelectedCode) || twFiltered[0] || null,
    [twFiltered, twSelectedCode],
  );

  const m5Date = twData?.t1 || twData?.date || '';
  const m5Q = useQuery({
    queryKey: ['dragon-m5', activeTw?.code, m5Date, m5AsOf],
    queryFn: () =>
      apiFetch<M5Response>(
        `/api/m5/${encodeURIComponent(activeTw!.code)}?date=${encodeURIComponent(m5Date)}&as_of=${encodeURIComponent(m5AsOf)}`,
      ),
    enabled: view === 'tomorrow' && Boolean(activeTw?.code && m5Date),
    staleTime: 120_000,
  });

  const dateOptions = (Array.isArray(datesQ.data) ? datesQ.data : []).map(normalizeDateOption);
  const twDates = Array.isArray(twDatesQ.data) ? twDatesQ.data : [];

  return (
    <div className="page-frame space-y-5">
      {/* Top View Switcher */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <SegmentedControl
          value={view}
          onChange={setView}
          options={[
            { value: 'pool', label: '潜龙池' },
            { value: 'tomorrow', label: '明日关注（首板低吸）' },
            { value: 'ladder', label: '连板天梯与监控' },
          ]}
        />

        {view === 'pool' && (
          <div className="flex flex-wrap items-center gap-2">
            {dateOptions.length > 0 && (
              <select
                aria-label="潜龙池日期"
                value={selectedDate || poolData?.date || ''}
                onChange={(e) => setSelectedDate(e.target.value)}
                className="editorial-select"
              >
                {dateOptions.slice(0, 20).map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            )}
            <button
              type="button"
              disabled={refreshPoolMut.isPending}
              onClick={() => refreshPoolMut.mutate()}
              className="editorial-btn inline-flex h-8 items-center gap-1.5 border border-line bg-transparent px-3 text-[12px] font-medium text-metric hover:border-ink hover:text-ink disabled:opacity-60"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              {refreshPoolMut.isPending ? '刷新中…' : '刷新盘中快照'}
            </button>
          </div>
        )}

        {view === 'tomorrow' && (
          <div className="flex flex-wrap items-center gap-2">
            {twDates.length > 0 && (
              <select
                aria-label="关注池日期"
                value={twDate || twData?.date || ''}
                onChange={(e) => setTwDate(e.target.value)}
                className="editorial-select"
              >
                {twDates.slice(0, 20).map((d) => (
                  <option key={d} value={d}>
                    {d}
                  </option>
                ))}
              </select>
            )}
            <button
              type="button"
              disabled={twBuildMut.isPending}
              onClick={() => twBuildMut.mutate()}
              className="editorial-btn h-8 border border-line bg-transparent px-3 text-[12px] font-medium text-metric hover:border-ink hover:text-ink disabled:opacity-50"
            >
              {twBuildMut.isPending ? '建池中…' : '建关注池'}
            </button>
            <button
              type="button"
              disabled={twStageMut.isPending}
              onClick={() => twStageMut.mutate()}
              className="editorial-btn h-8 border border-line bg-transparent px-3 text-[12px] font-medium text-metric hover:border-ink hover:text-ink disabled:opacity-50"
            >
              {twStageMut.isPending
                ? '补阶段中…'
                : `补阶段${twData?.stage_missing?.length ? ` (${twData.stage_missing.length})` : ''}`}
            </button>
            <button
              type="button"
              disabled={twVerdictMut.isPending}
              onClick={() => twVerdictMut.mutate()}
              className="editorial-btn inline-flex h-8 items-center gap-1.5 bg-action px-3.5 text-[12px] font-semibold text-action-ink disabled:opacity-50"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              {twVerdictMut.isPending ? '判定中…' : '刷新判定'}
            </button>
          </div>
        )}
      </div>

      {/* VIEW 1: DRAGON POOL */}
      {view === 'pool' && (
        <div className="grid grid-cols-1 items-start gap-5 xl:grid-cols-[minmax(450px,1.02fr)_minmax(0,1.15fr)]">
          <Panel>
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <SegmentedControl
                value={lane}
                onChange={setLane}
                options={[
                  { value: 'confirmed', label: `确认龙 (${getPoolLane(poolData, 'confirmed').length})` },
                  { value: 'pending', label: `待确认 (${getPoolLane(poolData, 'pending').length})` },
                  { value: 'retired', label: `退位龙 (${getPoolLane(poolData, 'retired').length})` },
                  { value: 'observing', label: `只观察 (${getPoolLane(poolData, 'observing').length})` },
                ]}
              />
              {poolData?.date && (
                <span className="text-[11.5px] text-muted">
                  建池日 {poolData.date} · 过线门槛 {poolData.confirm_min ?? 65} 分
                </span>
              )}
            </div>

            {dragonQ.isLoading ? (
              <LoadingBlock variant="table" label="正在加载潜龙池…" />
            ) : dragonQ.isError ? (
              <ErrorState
                title="潜龙池读取异常"
                message={dragonQ.error instanceof Error ? dragonQ.error.message : '暂时无法读取潜龙池'}
                onRetry={() => void dragonQ.refetch()}
              />
            ) : (
              <div className="overflow-x-auto max-h-[600px]">
                <table className="editorial-table min-w-[440px] [&_th]:px-2 [&_td]:px-2">
                  <thead className="sticky top-0 z-10">
                    <tr>
                      <th>标的</th>
                      <th className="text-right">得分</th>
                      <th className="text-right">连 / 炸</th>
                      <th>行业 / 阶段</th>
                      <th className="text-right">现价 / 涨跌</th>
                      <th className="text-right">状态</th>
                    </tr>
                  </thead>
                  <tbody>
                    {laneRows.length === 0 ? (
                      <tr>
                        <td colSpan={6} className="py-10 text-center text-muted">
                          {poolData?.empty ? '暂无擒龙记录，请先执行盘后建池。' : '本档暂无标的'}
                        </td>
                      </tr>
                    ) : (
                      laneRows.map((r) => {
                        const active = activeDragon?.code === r.code;
                        const intraInfo = intradayByCode.get(r.code);
                        const intra = intraInfo?.state || r.intraday_state || r.state;
                        const st = intra ? STATE_LABELS[intra] : null;
                        const chg = intraInfo?.chg ?? r.quote?.chg;
                        const lbc = r.now_lbc ?? r.prev_lbc ?? r.lbc;
                        const zbc = r.metrics?.zbc ?? r.zbc;
                        const regLabel =
                          r.reg?.short ||
                          (r.reg?.level && r.reg.level !== 'normal' && r.reg.level !== 'none' && r.reg.label !== '正常'
                            ? r.reg.label || r.reg.text
                            : '');
                        return (
                          <tr
                            key={r.code}
                            onClick={() => setSelectedCode(r.code)}
                            className={`cursor-pointer ${
                              active ? 'bg-panel2/85' : ''
                            }`}
                          >
                            <td className={`whitespace-nowrap border-l-2 ${active ? 'border-l-ink' : 'border-l-transparent'}`}>
                              <div className="flex items-center gap-1.5 font-semibold text-ink">
                                <span>{r.name}</span>
                                {regLabel && (
                                  <span
                                    className="rounded-[2px] px-1 py-[1px] text-[10.5px] font-semibold"
                                    style={{ color: 'var(--up)', background: 'var(--up-bg)' }}
                                    title={r.reg?.detail || ''}
                                  >
                                    {regLabel}
                                  </span>
                                )}
                              </div>
                              <div className="text-[11px] text-muted">{r.code}</div>
                            </td>
                            <td className="text-right font-display font-bold text-ink whitespace-nowrap">
                              {r.score != null ? Math.round(r.score) : '—'}
                            </td>
                            <td className="text-right whitespace-nowrap">
                              <div className="font-semibold text-up">{lbc != null ? `${lbc}板` : '—'}</div>
                              <div className="text-[11px] text-muted">{zbc != null ? `${zbc}炸` : '—'}</div>
                            </td>
                            <td className="whitespace-nowrap">
                              <div className="text-metric">{r.industry || '—'}</div>
                              <div className="mt-0.5">
                                {r.stage ? <StageBadge stage={r.stage} sub={r.sub || `S${r.stage}`} /> : null}
                              </div>
                            </td>
                            <td className="text-right whitespace-nowrap">
                              <div className="font-medium text-ink">{fmtNum(r.quote?.price, 2)}</div>
                              <div className={`text-[11px] font-semibold ${dirClass(chg)}`}>{fmtPct(chg)}</div>
                            </td>
                            <td className="text-right whitespace-nowrap">
                              {st ? (
                                <span
                                  className="inline-block rounded-[2px] px-1.5 py-[2px] text-[11px] font-semibold whitespace-nowrap"
                                  style={{ color: st.color, background: st.bg }}
                                >
                                  {st.label}
                                </span>
                              ) : (
                                <span className="text-muted">—</span>
                              )}
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>

          <Panel className="space-y-4 xl:sticky xl:top-[76px] xl:max-h-[calc(100dvh-96px)] xl:overflow-y-auto">
            {dragonQ.isLoading && !activeDragon ? (
              <LoadingBlock variant="chart" label="正在绘制潜龙 K 线与四支柱拆解…" />
            ) : !activeDragon ? (
              <EmptyState ambient title="请选择潜龙标的" description="点击左侧标的查看四支柱评分拆解、K 线结构与 AI 解读。" />
            ) : (
              <>
                <div className="border-b border-tdline pb-3">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <ShuffleText
                          tag="h2"
                          text={activeDragon.name}
                          triggerKey={activeDragon.code || view}
                          duration={0.28}
                          stagger={0.02}
                          className="font-display text-[20px] font-bold text-ink"
                        />
                        <span className="text-[12.5px] text-muted">{activeDragon.code}</span>
                        {activeDragon.stage && (
                          <StageBadge stage={activeDragon.stage} sub={activeDragon.sub || `S${activeDragon.stage}`} />
                        )}
                      </div>
                      {(activeDragon.score != null || activeDragon.score_detail) && (
                        <MetricNumberGroup>
                          <div className="mt-1.5 flex flex-wrap gap-3 text-[12px] text-muted tabular-nums">
                            {activeDragon.score != null && (
                              <span>
                                总分{' '}
                                <b className="font-display text-ink">
                                  <MetricNumber value={Math.round(activeDragon.score)} mode="int" digits={0} />
                                </b>
                              </span>
                            )}
                            {activeDragon.score_detail && (
                              <>
                                <span>
                                  高度{' '}
                                  <b className="text-ink">
                                    <MetricNumber value={activeDragon.score_detail.height ?? 0} mode="int" digits={0} />
                                  </b>
                                </span>
                                <span>
                                  强度{' '}
                                  <b className="text-ink">
                                    <MetricNumber value={activeDragon.score_detail.strength ?? 0} mode="int" digits={0} />
                                  </b>
                                </span>
                                <span>
                                  带动{' '}
                                  <b className="text-ink">
                                    <MetricNumber value={activeDragon.score_detail.drive ?? 0} mode="int" digits={0} />
                                  </b>
                                </span>
                                <span>
                                  资金{' '}
                                  <b className="text-ink">
                                    <MetricNumber value={activeDragon.score_detail.money ?? 0} mode="int" digits={0} />
                                  </b>
                                </span>
                              </>
                            )}
                          </div>
                        </MetricNumberGroup>
                      )}
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <AiActionButton
                        onClick={() => onOpenAI({ code: activeDragon.code, name: activeDragon.name })}
                      />
                      <button
                        type="button"
                        onClick={() => onOpenRisk(activeDragon.code)}
                        className="editorial-btn inline-flex h-8 items-center gap-1 border border-line bg-transparent px-2.5 text-[12px] text-metric hover:border-ink hover:text-ink"
                      >
                        <ShieldAlert className="h-3.5 w-3.5" />
                        风险
                      </button>
                      <button
                        type="button"
                        onClick={() => onOpenStock(activeDragon.code)}
                        className="editorial-btn inline-flex h-8 items-center gap-1 border border-line bg-transparent px-2.5 text-[12px] text-metric hover:border-ink hover:text-ink"
                      >
                        档案
                        <ArrowUpRight className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>
                </div>

                <KlineChart code={activeDragon.code} name={activeDragon.name} height={410} />
              </>
            )}
          </Panel>
        </div>
      )}

      {/* VIEW 2: TOMORROW WATCH (FIRST-BOARD LOW-ABSORB) */}
      {view === 'tomorrow' && (
        <div className="grid grid-cols-1 items-start gap-5 xl:grid-cols-[minmax(460px,1.02fr)_minmax(0,1.15fr)]">
          <Panel>
            <PanelHeader
              title="首板低吸 · 明日关注池"
              hint={
                <span className="inline-flex flex-wrap items-center gap-1">
                  首板日 {twData?.date || '—'}
                  {twData?.t1 ? ` → T+1 ${twData.t1}` : ''} · 当前{' '}
                  <MetricNumber value={twItems.length} mode="int" digits={0} /> 只
                  {twData?.removed?.length ? ` · 已剔除 ${twData.removed.length} 只` : ''}
                </span>
              }
              actions={
                twData?.removed && twData.removed.length > 0 && (
                  <button
                    type="button"
                    onClick={() => twRemoveMut.mutate({ action: 'clear' })}
                    className="editorial-btn inline-flex h-7 items-center gap-1 border border-line bg-transparent px-2.5 text-[11.5px] text-metric hover:border-ink hover:text-ink"
                  >
                    <RotateCcw className="h-3 w-3" />
                    恢复全部已删
                  </button>
                )
              }
            />

            <FilterBar
              className="mb-3"
              value={twFilter}
              onChange={setTwFilter}
              options={VERDICT_FILTERS.map(([k, lbl]) => ({ value: k, label: lbl }))}
            />

            {twQ.isLoading ? (
              <LoadingBlock variant="table" label="正在加载首板低吸关注池…" />
            ) : twQ.isError ? (
              <ErrorState
                title="关注池读取异常"
                message={twQ.error instanceof Error ? twQ.error.message : '暂时无法读取首板低吸关注池'}
                onRetry={() => void twQ.refetch()}
              />
            ) : (
              <div className="overflow-x-auto max-h-[580px]">
                <table className="editorial-table min-w-[460px] [&_th]:px-2 [&_td]:px-2">
                  <thead className="sticky top-0 z-10">
                    <tr>
                      <th>股票 / T+1 判定</th>
                      <th>阶段</th>
                      <th>行业</th>
                      <th className="text-right">首封 / 收盘</th>
                      <th className="text-right">炸板 / 换手</th>
                      <th className="text-center">剔除</th>
                    </tr>
                  </thead>
                  <tbody>
                    {twFiltered.length === 0 ? (
                      <tr>
                        <td colSpan={6} className="py-10 text-center text-muted">
                          当前筛选下无首板标的，可点击右上角「建关注池」
                        </td>
                      </tr>
                    ) : (
                      twFiltered.map((x) => {
                        const v = twVerdicts[x.code];
                        const active = activeTw?.code === x.code;
                        const badgeStyle =
                          v?.color === 'green'
                            ? { color: 'var(--down)', background: 'var(--down-bg)' }
                            : v?.color === 'red'
                              ? { color: 'var(--up)', background: 'var(--up-bg)' }
                              : v?.color === 'amber'
                                ? { color: 'var(--warn)', background: 'var(--warn-bg)' }
                                : { color: 'var(--muted)', background: 'var(--panel2)' };
                        return (
                          <tr
                            key={x.code}
                            onClick={() => setTwSelectedCode(x.code)}
                            className={`cursor-pointer ${active ? 'bg-panel2/85' : ''}`}
                          >
                            <td className={`border-l-2 ${active ? 'border-l-ink' : 'border-l-transparent'}`}>
                              <div className="flex items-center gap-1.5 font-semibold text-ink">
                                <span>{x.name}</span>
                                <span className="text-[11px] font-normal text-muted">{x.code}</span>
                              </div>
                              <span
                                className="mt-0.5 inline-flex rounded-[2px] px-1.5 py-[2px] text-[11px] font-semibold leading-none"
                                style={badgeStyle}
                                title={v?.reason || ''}
                              >
                                {v?.label || '未判定'}
                              </span>
                            </td>
                            <td className="whitespace-nowrap">
                              {x.stage ? (
                                <StageBadge stage={x.stage} sub={x.sub || `S${x.stage}`} confirmed={x.sub_confirmed} />
                              ) : (
                                <span className="text-muted">—</span>
                              )}
                            </td>
                            <td className="text-metric whitespace-nowrap">{x.industry || '—'}</td>
                            <td className="text-right font-medium text-ink whitespace-nowrap">
                              {x.first_seal || (x.close != null ? fmtNum(x.close, 2) : '—')}
                            </td>
                            <td className="text-right text-muted whitespace-nowrap">
                              {x.zbc != null
                                ? `${x.zbc}炸`
                                : x.turnover != null
                                  ? `${x.turnover.toFixed(1)}%`
                                  : '—'}
                            </td>
                            <td className="text-center">
                              <button
                                type="button"
                                title="从关注池剔除"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  twRemoveMut.mutate({ code: x.code, action: 'remove' });
                                }}
                                className="editorial-btn inline-grid h-6 w-6 place-items-center text-muted hover:bg-up/10 hover:text-up"
                              >
                                <Trash2 className="h-3.5 w-3.5" />
                              </button>
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>

          <Panel className="space-y-4 xl:sticky xl:top-[76px] xl:max-h-[calc(100dvh-96px)] xl:overflow-y-auto">
            {twQ.isLoading && !activeTw ? (
              <LoadingBlock variant="chart" label="正在绘制 5min 承接与 K 线…" />
            ) : !activeTw ? (
              <EmptyState ambient title="请选择关注池标的" description="查看 5min 承接判定图与日线走势。" />
            ) : (
              <>
                <div className="border-b border-tdline pb-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <h2 className="font-display text-[19px] font-bold text-ink">
                        <ShuffleText
                          text={activeTw.name}
                          triggerKey={activeTw.code || view}
                          duration={0.28}
                          stagger={0.02}
                        />{' '}
                        <span className="text-[12.5px] font-normal text-muted">{activeTw.code}</span>
                      </h2>
                      {twVerdicts[activeTw.code]?.reason && (
                        <p className="mt-0.5 text-[12px] text-metric">{twVerdicts[activeTw.code].reason}</p>
                      )}
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <AiActionButton
                        onClick={() => onOpenAI({ code: activeTw.code, name: activeTw.name })}
                      />
                      <button
                        type="button"
                        onClick={() => onOpenRisk(activeTw.code)}
                        className="editorial-btn inline-flex h-8 items-center gap-1 border border-line bg-transparent px-2.5 text-[12px] text-metric hover:border-ink hover:text-ink"
                      >
                        <ShieldAlert className="h-3.5 w-3.5" />
                        风险
                      </button>
                      <button
                        type="button"
                        onClick={() => onOpenStock(activeTw.code)}
                        className="editorial-btn inline-flex h-8 items-center gap-1 border border-line bg-transparent px-2.5 text-[12px] text-metric hover:border-ink hover:text-ink"
                      >
                        档案
                        <ArrowUpRight className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>
                </div>

                <div className="border-y border-tdline py-3 space-y-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="text-[12.5px] font-semibold text-ink">
                      T+1（{m5Date || '—'}）5min 承接判定 · {m5Q.data?.label || `${m5AsOf} 时点`}
                    </div>
                    <div className="inline-flex border border-line rounded-[2px] text-[11.5px]">
                      {(['09:35', '10:00', '10:30', '15:00'] as const).map((t) => (
                        <button
                          key={t}
                          type="button"
                          onClick={() => setM5AsOf(t)}
                          className={`px-2 py-0.5 ${
                            m5AsOf === t
                              ? 'bg-action text-action-ink font-semibold'
                              : 'text-muted hover:text-ink'
                          }`}
                        >
                          {t}
                        </button>
                      ))}
                    </div>
                  </div>
                  {m5Q.isLoading ? (
                    <LoadingBlock variant="chart" compact label="正在绘制 5min 分时承接…" />
                  ) : m5Q.isError ? (
                    <ErrorState
                      title="5min 分时承接读取失败"
                      message={m5Q.error instanceof Error ? m5Q.error.message : '请求异常'}
                      onRetry={() => void m5Q.refetch()}
                    />
                  ) : m5Q.data?.bars && m5Q.data.bars.length > 0 ? (
                    <M5Chart
                      bars={m5Q.data.bars}
                      prevClose={m5Q.data.prev_close}
                      hangPrice={m5Q.data.metrics?.hang_price}
                    />
                  ) : (
                    <div className="py-3 text-[12px] text-muted">
                      {m5Q.data?.error ||
                        (m5Q.data?.reasons?.length ? m5Q.data.reasons.join('；') : 'T+1 5min 走势尚未生成')}
                    </div>
                  )}
                </div>

                <KlineChart code={activeTw.code} name={activeTw.name} height={320} />
              </>
            )}
          </Panel>
        </div>
      )}

      {/* VIEW 3: CONSECUTIVE BOARD LADDER & MONITOR */}
      {view === 'ladder' && (
        <Panel className="space-y-4">
          <PanelHeader
            title="连板天梯与官方重点监控"
            shuffleTitle
            shuffleKey={view}
            hint={ladderQ.data?.statistics?.trade_date ? `交易日 ${ladderQ.data.statistics.trade_date}` : ''}
            actions={
              <button
                type="button"
                disabled={ladderQ.isFetching}
                onClick={() => void ladderQ.refetch()}
                className="editorial-btn inline-flex h-7 items-center gap-1 border border-line bg-transparent px-3 text-[12px] text-metric hover:border-ink hover:text-ink disabled:opacity-60"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                {ladderQ.isFetching ? '刷新中…' : '刷新'}
              </button>
            }
          />

          {ladderQ.isLoading ? (
            <LoadingBlock variant="table" label="正在加载连板天梯与官方监控…" />
          ) : ladderQ.isError ? (
            <ErrorState
              title="连板天梯加载失败"
              message={ladderQ.error instanceof Error ? ladderQ.error.message : '请稍后重试'}
              onRetry={() => void ladderQ.refetch()}
            />
          ) : ladderQ.data?.available === false ? (
            <EmptyState
              title="同花顺连板接口未配置"
              description={ladderQ.data.reason || '请在系统设置中配置同花顺 API Key。'}
            />
          ) : (
            <>
              <div>
                <div>
                  <KpiRibbon
                    items={[
                      {
                        label: '涨停家数',
                        value: ladderQ.data?.statistics?.limit_up_stock_count ?? '—',
                        numeric: {
                          value: ladderQ.data?.statistics?.limit_up_stock_count,
                          mode: 'int',
                          digits: 0,
                        },
                        tone: 'up',
                      },
                      {
                        label: '炸板家数',
                        value: ladderQ.data?.statistics?.open_stock_count ?? '—',
                        numeric: {
                          value: ladderQ.data?.statistics?.open_stock_count,
                          mode: 'int',
                          digits: 0,
                        },
                        tone: 'warn',
                      },
                      {
                        label: '跌停家数',
                        value: ladderQ.data?.limit_down?.length ?? 0,
                        numeric: {
                          value: ladderQ.data?.limit_down?.length ?? 0,
                          mode: 'int',
                          digits: 0,
                        },
                        tone: 'down',
                      },
                      {
                        label: '封板率',
                        value:
                          ladderQ.data?.statistics?.seal_rate != null
                            ? `${(ladderQ.data.statistics.seal_rate <= 1
                                ? ladderQ.data.statistics.seal_rate * 100
                                : ladderQ.data.statistics.seal_rate
                              ).toFixed(1)}%`
                            : '—',
                        numeric: {
                          value:
                            ladderQ.data?.statistics?.seal_rate != null
                              ? ladderQ.data.statistics.seal_rate <= 1
                                ? ladderQ.data.statistics.seal_rate * 100
                                : ladderQ.data.statistics.seal_rate
                              : null,
                          mode: 'number',
                          digits: 1,
                          suffix: '%',
                        },
                      },
                    ]}
                  />
                </div>
              </div>

              {(ladderQ.data?.monitor || []).length > 0 && (
                <div>
                  <div className="mb-2 text-[12.5px] font-semibold text-ink">
                    官方严重异动 / 重点监控（{ladderQ.data!.monitor!.length} 只）
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {ladderQ.data!.monitor!.map((m) => (
                      <button
                        key={m.code}
                        type="button"
                        onClick={() => onOpenStock(m.code)}
                        className="editorial-btn inline-flex items-center gap-1.5 border border-line bg-panel2/40 px-3 py-1.5 text-[12px] hover:border-ink"
                      >
                        <b className="text-ink">{m.name}</b>
                        <span className={m.is_severe ? 'text-up font-semibold' : 'text-warn font-semibold'}>
                          {m.monitor_label}
                        </span>
                        <span className="text-[11.5px] text-muted">
                          {m.start_date || '?'}~{m.end_date || '待定'}
                        </span>
                      </button>
                    ))}
                  </div>
                </div>
              )}

              <div className="overflow-x-auto">
                <table className="editorial-table min-w-[680px]">
                  <thead>
                    <tr>
                      <th className="w-20">板位</th>
                      {(ladderQ.data?.ladder?.item || []).slice(0, 5).map((day) => (
                        <th key={day.date}>{day.date}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {(
                      [
                        ['seven_over', '7', '7板+'],
                        ['six_board', '6', '6板'],
                        ['five_board', '5', '5板'],
                        ['four_board', '4', '4板'],
                        ['three_board', '3', '3板'],
                        ['two_board', '2', '2板'],
                      ] as const
                    ).map(([k, alt, lbl]) => (
                      <tr key={k}>
                        <td className="font-display font-bold text-ink">{lbl}</td>
                        {(ladderQ.data?.ladder?.item || []).slice(0, 5).map((day) => {
                          const arr = day.boards?.[k] || day.boards?.[alt] || [];
                          return (
                            <td key={day.date} className="align-top">
                              {arr.length === 0 ? (
                                <span className="text-muted">—</span>
                              ) : (
                                <div className="flex flex-wrap gap-1.5">
                                  {arr.map((s, si) => {
                                    const code = thsToCode(s.thscode);
                                    return (
                                      <button
                                        key={si}
                                        type="button"
                                        disabled={!code}
                                        onClick={() => code && onOpenStock(code)}
                                        className="rounded-[2px] border border-tdline bg-panel2/50 px-1.5 py-0.5 text-[11.5px] font-medium text-ink hover:border-ink hover:text-accent disabled:opacity-60"
                                      >
                                        {s.name}
                                        {s.board_num && s.board_num > 6 ? `(${s.board_num})` : ''}
                                      </button>
                                    );
                                  })}
                                </div>
                              )}
                            </td>
                          );
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </Panel>
      )}
    </div>
  );
}
