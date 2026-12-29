import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ArrowUpRight, BookOpen, Search } from 'lucide-react';
import { apiFetch } from '../lib/api';
import { dirClass, fmtNum, fmtPct } from '../lib/format';
import {
  EmptyState,
  ErrorState,
  FilterBar,
  LoadingBlock,
  Panel,
  PanelHeader,
  SegmentedControl,
  StageBadge,
} from '../components/ui';
import { KlineChart } from '../components/KlineChart';
import { ShuffleText } from '../components/reactbits/Shuffle';
import { MetricNumber, MetricNumberGroup } from '../components/MetricNumber';
import type {
  MemberIndexEntry,
  SectorMembersResponse,
  SectorRow,
  StageTransition,
} from '../types/api';

type SortKey = 'name' | 'changed' | 'chg' | 'rs60' | 'slope_5w';

const STAGE_COLORS: Record<number, string> = {
  1: 'var(--s1)',
  2: 'var(--s2)',
  3: 'var(--s3)',
  4: 'var(--s4)',
};

export function SectorPage({
  initialSectorCode,
  onOpenStock,
  onOpenAI,
}: {
  initialSectorCode?: string;
  onOpenStock: (code: string) => void;
  onOpenAI: (target: { code: string; name?: string }) => void;
}) {
  const [stageFilter, setStageFilter] = useState<string>('all');
  const [subFilter, setSubFilter] = useState<string>('all');
  const [search, setSearch] = useState('');
  const [sortKey, setSortKey] = useState<SortKey>('changed');
  const [sortOrder, setSortOrder] = useState<'asc' | 'desc'>('desc');
  const [selectedCode, setSelectedCode] = useState<string>(initialSectorCode || '');
  const [rightMode, setRightMode] = useState<'chart' | 'members'>('chart');
  const [memberStage, setMemberStage] = useState<string>('all');

  useEffect(() => {
    if (initialSectorCode) {
      setSelectedCode(initialSectorCode);
      setStageFilter('all');
      setSubFilter('all');
    }
  }, [initialSectorCode]);

  const sectorsQ = useQuery({
    queryKey: ['sectors'],
    queryFn: () => apiFetch<SectorRow[]>('/api/sectors'),
    staleTime: 120_000,
  });

  const transitionsQ = useQuery({
    queryKey: ['transitions'],
    queryFn: () => apiFetch<StageTransition[]>('/api/transitions').catch(() => []),
    staleTime: 120_000,
  });

  const memberIdxQ = useQuery({
    queryKey: ['members-index'],
    queryFn: () =>
      apiFetch<Record<string, MemberIndexEntry>>('/api/members/index').catch(
        () => ({}) as Record<string, MemberIndexEntry>,
      ),
    staleTime: 180_000,
  });

  const sectors = sectorsQ.data || [];
  const memberIdx = memberIdxQ.data || {};

  const transitions = useMemo(() => {
    const raw = Array.isArray(transitionsQ.data) ? transitionsQ.data : [];
    const ups = raw
      .filter((t) => (t.frm_stage || 1) <= 1 && t.to_stage === 2)
      .slice(0, 8)
      .map((t) => ({ ...t, hl: true }));
    const downs = raw
      .filter((t) => (t.to_stage || 0) > (t.frm_stage || 0) && (t.to_stage || 0) >= 3)
      .slice(0, 8)
      .map((t) => ({ ...t, hl: false }));
    return [...ups, ...downs].slice(0, 8);
  }, [transitionsQ.data]);

  const subOptions = useMemo(
    () => ['all', ...Array.from(new Set(sectors.map((s) => s.sub).filter(Boolean) as string[]))],
    [sectors],
  );

  const filteredSectors = useMemo(() => {
    const q = search.trim().toLowerCase();
    const dir = sortOrder === 'asc' ? 1 : -1;
    return sectors
      .filter((s) => {
        if (stageFilter !== 'all' && String(s.stage) !== stageFilter) return false;
        if (subFilter !== 'all' && s.sub !== subFilter) return false;
        if (q && !(s.name.toLowerCase().includes(q) || s.code.toLowerCase().includes(q))) return false;
        return true;
      })
      .slice()
      .sort((a, b) => {
        const va = a[sortKey];
        const vb = b[sortKey];
        const na = va == null || va === '';
        const nb = vb == null || vb === '';
        if (na !== nb) return na ? 1 : -1;
        if (typeof va === 'string' || typeof vb === 'string') {
          return String(va).localeCompare(String(vb), 'zh') * dir;
        }
        return ((Number(va) || 0) - (Number(vb) || 0)) * dir;
      });
  }, [sectors, stageFilter, subFilter, search, sortKey, sortOrder]);

  const activeSector = useMemo(
    () =>
      filteredSectors.find((s) => s.code === selectedCode) ||
      sectors.find((s) => s.code === selectedCode) ||
      filteredSectors[0] ||
      null,
    [filteredSectors, sectors, selectedCode],
  );

  const membersQ = useQuery({
    queryKey: ['sector-members', activeSector?.code],
    queryFn: () =>
      apiFetch<SectorMembersResponse>(`/api/sector/${encodeURIComponent(activeSector!.code)}/members`),
    enabled: Boolean(activeSector?.code) && rightMode === 'members',
    staleTime: 180_000,
  });

  const visibleMembers = useMemo(() => {
    const list = membersQ.data?.members || [];
    if (memberStage === 'all') return list;
    return list.filter((m) => String(m.stage) === memberStage);
  }, [membersQ.data, memberStage]);

  const clickSort = (key: SortKey) => {
    if (sortKey === key) setSortOrder((o) => (o === 'desc' ? 'asc' : 'desc'));
    else {
      setSortKey(key);
      setSortOrder(key === 'name' ? 'asc' : 'desc');
    }
  };

  const sortArrow = (key: SortKey) => (sortKey === key ? (sortOrder === 'asc' ? ' ▲' : ' ▼') : '');

  const okCount = sectors.filter((s) => s.data_status === 'ok').length;
  const quoteCount = sectors.filter((s) => s.data_status === 'ok' || s.data_status === 'quote_only').length;

  return (
    <div className="page-frame space-y-5">
      {/* Stage Transition Highlights */}
      <Panel>
        <PanelHeader
          title="阶段变化重点区"
          hint="S1/S1末 → S2 突破为买点候选 · 点击直达对应行业"
        />
        {transitionsQ.isLoading ? (
          <LoadingBlock compact label="正在加载近期阶段切换…" />
        ) : transitions.length === 0 ? (
          <p className="text-[12.5px] text-muted">最近无阶段切换</p>
        ) : (
          <div className="border-y border-line">
            <div className="grid grid-cols-1 gap-px bg-tdline sm:grid-cols-2 lg:grid-cols-4">
              {transitions.map((t) => (
                <button
                  key={`${t.code}-${t.date}`}
                  type="button"
                  onClick={() => {
                    setStageFilter('all');
                    setSubFilter('all');
                    setSelectedCode(t.code);
                    setRightMode('chart');
                  }}
                  className={`bg-canvas/75 px-3.5 py-2.5 text-left transition-colors hover:bg-panel2/80 ${
                    t.hl ? 'border-l-2 border-l-up' : ''
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-semibold text-[13.5px] text-ink">{t.name}</span>
                    {t.hl && (
                      <span
                        className="shrink-0 rounded-[2px] px-1.5 py-0.5 text-[10.5px] font-semibold"
                        style={{ color: 'var(--up)', background: 'var(--up-bg)' }}
                      >
                        突破
                      </span>
                    )}
                  </div>
                  <div className="mt-1 text-[12px] font-medium">
                    <span style={{ color: STAGE_COLORS[t.frm_stage || 1] || 'var(--muted)' }}>
                      {t.frm || '起点'}
                    </span>
                    <span className="mx-1 text-muted">→</span>
                    <span style={{ color: STAGE_COLORS[t.to_stage || 2] || 'var(--ink)' }}>
                      {t.to}
                    </span>
                  </div>
                  <div className="mt-0.5 text-[11.5px] text-muted tabular-nums">
                    {t.date} · 收 {fmtNum(t.close, 2)}
                  </div>
                </button>
              ))}
            </div>
          </div>
        )}
      </Panel>

      {/* Main Split Workspace */}
      <div className="grid grid-cols-1 items-start gap-6 lg:grid-cols-[minmax(485px,1.05fr)_minmax(0,1.15fr)]">
        {/* Left: 124 Industry Table */}
        <Panel>
          <PanelHeader
            title="申万二级行业 · 温斯坦阶段"
            hint={
              <MetricNumberGroup>
                <span className="inline-flex flex-wrap items-center gap-1">
                  共 <MetricNumber value={sectors.length} mode="int" digits={0} /> 个 · 同日收盘{' '}
                  <MetricNumber value={quoteCount} mode="int" digits={0} /> 个 · 阶段可用{' '}
                  <MetricNumber value={okCount} mode="int" digits={0} /> 个
                </span>
              </MetricNumberGroup>
            }
          />

          <div className="mb-3 space-y-2.5">
            <FilterBar
              label="阶段"
              value={stageFilter}
              onChange={setStageFilter}
              options={[
                { value: 'all', label: '全部' },
                { value: '2', label: 'S2' },
                { value: '1', label: 'S1' },
                { value: '3', label: 'S3' },
                { value: '4', label: 'S4' },
              ]}
            />

            <div className="flex flex-wrap items-center gap-2">
              {subOptions.length > 1 && (
                <div className="flex items-center gap-1.5">
                  <label htmlFor="sector-sub-filter" className="text-[11.5px] font-medium text-muted whitespace-nowrap">
                    细分态
                  </label>
                  <select
                    id="sector-sub-filter"
                    value={subFilter}
                    onChange={(e) => setSubFilter(e.target.value)}
                    className="editorial-select"
                  >
                    {subOptions.map((sub) => (
                      <option key={sub} value={sub}>
                        {sub === 'all' ? '全部细分态' : sub}
                      </option>
                    ))}
                  </select>
                </div>
              )}

              <div className="relative min-w-[160px] flex-1">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
                <input
                  type="search"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="搜行业名称 / 代码…"
                  style={{ paddingLeft: 30, paddingRight: 12 }}
                  className="editorial-input h-8 w-full text-[12.5px]"
                />
              </div>
            </div>
          </div>

          {sectorsQ.isLoading ? (
            <LoadingBlock variant="table" label="正在加载申万二级行业…" />
          ) : sectorsQ.isError ? (
            <ErrorState
              title="行业列表加载失败"
              message={sectorsQ.error instanceof Error ? sectorsQ.error.message : '请检查服务状态'}
              onRetry={() => void sectorsQ.refetch()}
            />
          ) : (
            <div className="overflow-x-auto max-h-[560px]">
              <table className="w-full min-w-[460px] border-collapse text-[12px] tabular-nums">
                <thead className="sticky top-0 z-10 border-b border-line bg-canvas text-[11px] font-semibold text-muted">
                  <tr>
                    <th
                      onClick={() => clickSort('name')}
                      className="cursor-pointer px-1.5 py-2 text-left hover:text-ink whitespace-nowrap"
                    >
                      行业{sortArrow('name')}
                    </th>
                    <th className="px-1.5 py-2 text-left whitespace-nowrap">阶段</th>
                    <th
                      onClick={() => clickSort('changed')}
                      className="cursor-pointer px-1.5 py-2 text-right hover:text-ink whitespace-nowrap"
                    >
                      切换日{sortArrow('changed')}
                    </th>
                    <th
                      onClick={() => clickSort('chg')}
                      className="cursor-pointer px-1.5 py-2 text-right hover:text-ink whitespace-nowrap"
                    >
                      今日{sortArrow('chg')}
                    </th>
                    <th
                      onClick={() => clickSort('rs60')}
                      className="cursor-pointer px-1.5 py-2 text-right hover:text-ink whitespace-nowrap"
                    >
                      RS60{sortArrow('rs60')}
                    </th>
                    <th
                      onClick={() => clickSort('slope_5w')}
                      className="cursor-pointer px-1.5 py-2 text-right hover:text-ink whitespace-nowrap"
                    >
                      斜率{sortArrow('slope_5w')}
                    </th>
                    <th className="px-1.5 py-2 text-right whitespace-nowrap">成分股</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-tdline">
                  {filteredSectors.length === 0 ? (
                    <tr>
                      <td colSpan={7} className="py-10 text-center text-muted">
                        无匹配行业
                      </td>
                    </tr>
                  ) : (
                    filteredSectors.map((s) => {
                      const active = activeSector?.code === s.code;
                      const mi = memberIdx[s.code];
                      const btnText =
                        mi?.total && s.stage && mi.sector_stage === s.stage
                          ? `${mi.total}只·S${mi.sector_stage} ${mi.dist?.[String(mi.sector_stage)] || 0}`
                          : '查看 →';
                      return (
                        <tr
                          key={s.code}
                          onClick={() => {
                            setSelectedCode(s.code);
                            setRightMode('chart');
                          }}
                          className={`cursor-pointer transition-colors ${
                            active ? 'bg-panel2/80' : 'hover:bg-panel2/55'
                          }`}
                        >
                          <td
                            className={`px-1.5 py-2 font-semibold text-ink whitespace-nowrap ${
                              active ? 'border-l-2 border-l-ink pl-2' : ''
                            }`}
                          >
                            {s.name}
                          </td>
                          <td className="px-1.5 py-2 whitespace-nowrap">
                            {s.stage ? (
                              <StageBadge stage={s.stage} sub={s.sub} confirmed={s.sub_confirmed} />
                            ) : (
                              <span className="text-[11.5px] text-muted">
                                {s.data_status === 'quote_only' ? '历史不足' : '待快照'}
                              </span>
                            )}
                          </td>
                          <td className="px-1.5 py-2 text-right text-[11.5px] text-muted whitespace-nowrap">
                            {s.changed || '—'}
                          </td>
                          <td className={`px-1.5 py-2 text-right font-semibold whitespace-nowrap ${dirClass(s.chg)}`}>
                            {fmtPct(s.chg)}
                          </td>
                          <td className={`px-1.5 py-2 text-right font-semibold whitespace-nowrap ${dirClass(s.rs60)}`}>
                            {fmtNum(s.rs60, 1)}
                          </td>
                          <td className={`px-1.5 py-2 text-right whitespace-nowrap ${dirClass(s.slope_5w)}`}>
                            {fmtPct(s.slope_5w)}
                          </td>
                          <td className="px-1.5 py-2 text-right whitespace-nowrap">
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                setSelectedCode(s.code);
                                setRightMode('members');
                                setMemberStage('all');
                              }}
                              className="editorial-btn inline-flex items-center whitespace-nowrap border border-line bg-transparent px-2 py-0.5 text-[11.5px] font-medium text-metric hover:border-ink hover:text-ink"
                            >
                              {btnText}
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

        {/* Right: Sector K-Line & Constituents Panel */}
        <Panel className="space-y-4 lg:sticky lg:top-[76px]">
          {sectorsQ.isLoading && !activeSector ? (
            <LoadingBlock variant="chart" label="正在绘制行业 K 线…" />
          ) : !activeSector ? (
            <EmptyState ambient title="请选择左侧行业" description="点击行业查看趋势 K 线，点击「成分股」下钻查看行业内各股温斯坦阶段。" />
          ) : (
            <>
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-tdline pb-3">
                <div className="flex flex-wrap items-center gap-2">
                  <ShuffleText
                    tag="h2"
                    text={activeSector.name}
                    triggerKey={activeSector.code}
                    duration={0.28}
                    stagger={0.02}
                    className="font-display text-[19px] font-bold text-ink"
                  />
                  {activeSector.stage && (
                    <StageBadge
                      stage={activeSector.stage}
                      sub={activeSector.sub}
                      confirmed={activeSector.sub_confirmed}
                    />
                  )}
                  <MetricNumberGroup>
                    <span className="text-[12px] text-muted tabular-nums">
                      RS60 <MetricNumber value={activeSector.rs60} mode="number" digits={1} /> · 距年线{' '}
                      <MetricNumber value={activeSector.dev250} mode="pct" digits={2} /> · 斜率{' '}
                      <MetricNumber value={activeSector.slope_5w} mode="pct" digits={2} />
                    </span>
                  </MetricNumberGroup>
                </div>
                <SegmentedControl
                  value={rightMode}
                  onChange={setRightMode}
                  options={[
                    { value: 'chart', label: '行业趋势' },
                    { value: 'members', label: '成分股明细' },
                  ]}
                />
              </div>

              {rightMode === 'chart' ? (
                <KlineChart
                  code={activeSector.code}
                  name={activeSector.name}
                  height={440}
                  allowIntraday={false}
                  allowFq={false}
                />
              ) : membersQ.isLoading ? (
                <LoadingBlock variant="table" label={`正在加载「${activeSector.name}」成分股…`} />
              ) : membersQ.isError ? (
                <ErrorState
                  title="成分股加载失败"
                  message={membersQ.error instanceof Error ? membersQ.error.message : '请稍后重试'}
                  onRetry={() => void membersQ.refetch()}
                />
              ) : (
                <div className="space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <FilterBar
                      value={memberStage}
                      onChange={setMemberStage}
                      options={[
                        { value: 'all', label: `全部 ${membersQ.data?.members?.length || 0}` },
                        { value: '2', label: `S2 (${membersQ.data?.dist?.['2'] || 0})` },
                        { value: '1', label: `S1 (${membersQ.data?.dist?.['1'] || 0})` },
                        { value: '3', label: `S3 (${membersQ.data?.dist?.['3'] || 0})` },
                        { value: '4', label: `S4 (${membersQ.data?.dist?.['4'] || 0})` },
                      ]}
                    />
                    <span className="text-[11.5px] text-muted">
                      数据日 {membersQ.data?.sector_as_of || '—'}
                    </span>
                  </div>

                  <div className="overflow-x-auto max-h-[460px]">
                    <table className="editorial-table min-w-[500px]">
                      <thead className="sticky top-0 z-10">
                        <tr>
                          <th>股票</th>
                          <th>阶段</th>
                          <th className="text-right">现价</th>
                          <th className="text-right">涨跌</th>
                          <th className="text-right">RS60</th>
                          <th className="text-right">关键点</th>
                          <th className="text-right">操作</th>
                        </tr>
                      </thead>
                      <tbody>
                        {visibleMembers.length === 0 ? (
                          <tr>
                            <td colSpan={7} className="py-10 text-center text-muted">
                              当前筛选下无成分股
                            </td>
                          </tr>
                        ) : (
                          visibleMembers.map((m) => (
                            <tr
                              key={m.code}
                              onClick={() => onOpenStock(m.code)}
                              className="cursor-pointer"
                            >
                              <td>
                                <div className="font-semibold text-ink">{m.name}</div>
                                <div className="text-[11.5px] text-muted">{m.code}</div>
                              </td>
                              <td className="whitespace-nowrap">
                                {m.stage ? (
                                  <StageBadge stage={m.stage} sub={m.sub} confirmed={m.sub_confirmed} />
                                ) : (
                                  '—'
                                )}
                              </td>
                              <td className={`text-right font-semibold ${dirClass(m.chg)}`}>
                                {fmtNum(m.price ?? m.close, 2)}
                              </td>
                              <td className={`text-right font-semibold ${dirClass(m.chg)}`}>
                                {fmtPct(m.chg)}
                              </td>
                              <td className={`text-right ${dirClass(m.rs60)}`}>
                                {fmtNum(m.rs60, 1)}
                              </td>
                              <td className="text-right text-metric">
                                {fmtNum(m.pivot, 2)}
                              </td>
                              <td className="text-right whitespace-nowrap">
                                <button
                                  type="button"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    onOpenAI({ code: m.code, name: m.name });
                                  }}
                                  className="editorial-btn inline-flex items-center gap-1 border border-line px-2 py-0.5 text-[11.5px] font-medium text-metric hover:border-ink hover:text-ink"
                                >
                                  <BookOpen className="h-3 w-3" />
                                  研判
                                </button>
                                <button
                                  type="button"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    onOpenStock(m.code);
                                  }}
                                  className="editorial-btn ml-1 inline-flex items-center border border-line bg-transparent px-1.5 py-0.5 text-[11.5px] text-metric hover:border-ink hover:text-ink"
                                  title="打开深度档案"
                                >
                                  <ArrowUpRight className="h-3 w-3" />
                                </button>
                              </td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </>
          )}
        </Panel>
      </div>
    </div>
  );
}
