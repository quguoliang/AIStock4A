import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { AlertTriangle, LineChart, RefreshCw } from 'lucide-react';
import { ApiError, apiFetch } from '../lib/api';
import { fmtLocale, fmtMoney, fmtSigned, shortDate, shortDateTime } from '../lib/format';
import { useTheme } from '../context/ThemeContext';
import {
  EmptyState,
  ErrorState,
  KpiRibbon,
  LoadingBlock,
  Panel,
  PanelHeader,
  SegmentedControl,
} from '../components/ui';
import { ShuffleText } from '../components/reactbits/Shuffle';
import { MetricNumber, MetricNumberGroup } from '../components/MetricNumber';
import { EChart, getBroadsheetChartPalette, type EChartsOption } from '../components/EChart';
import type {
  BookKey,
  FilterExtraBook,
  ProfitGuardPayload,
  RiskReport,
  StrategyBookState,
  StrategyCheck,
  StrategyDay,
  StrategyLabPayload,
} from '../types/api';

const BOOK_META: Record<BookKey, { title: string; colorVar: string }> = {
  follow: { title: '10 万跟随仓', colorVar: 'var(--book-follow)' },
  early_one: { title: '一席埋伏组合', colorVar: 'var(--book-early)' },
  tail_guard: { title: '分歧过滤仓', colorVar: 'var(--book-tail)' },
  profit_guard: { title: '分歧过滤＋动态止盈仓', colorVar: 'var(--book-profit)' },
  filtered: { title: '风险过滤仓', colorVar: 'var(--book-filtered)' },
  core: { title: '趋势基准', colorVar: 'var(--book-core)' },
};

const BOOK_ORDER: BookKey[] = ['follow', 'early_one', 'tail_guard', 'profit_guard', 'filtered', 'core'];
const EXTRA_KEYS = new Set<BookKey>(['filtered', 'tail_guard', 'profit_guard']);

const DELIVERY_STATES: Record<string, string> = {
  sent: '飞书已送达',
  quiet: '无操作，未推送',
  backfill: '历史补记，未推送',
  missing: '缺少投递回执',
  unconfirmed: '投递未确认',
};

const DECISION_REASONS: Record<string, string> = {
  held: '已持有',
  cooldown: '处于冷却期',
  full: '仓位已满',
  blocked: '缺报价或开盘受限',
  lot: '不足最低股数',
  capital: '现金或总仓位不足',
  bought: '已买入',
  paused: '暂停开仓',
  sat_full: '埋伏席位已满',
  headroom: '回撤余量不足',
  risk: '高风险跳过',
};

const CHECK_ORIGINS: Record<string, string> = {
  report: '正式评测',
  bars: '盘后日线',
  supplement: '当晚补评',
  missing: '补评缺失',
  late: '事后补记',
  unavailable: '当日无有效报告',
};

function checkAlignment(base: StrategyLabPayload, extra: FilterExtraBook, expectedRule: string): Map<string, StrategyBookState> | null {
  const refDays = base.days.filter((d) => d.day >= extra.start);
  if (
    base.closed !== extra.closed ||
    extra.rule !== expectedRule ||
    extra.capital !== 1000000 ||
    extra.days.length !== refDays.length ||
    extra.days.some((d, i) => d.day !== refDays[i].day || d.reference !== refDays[i].books.early_one?.equity) ||
    (refDays.length ? extra.current.day !== base.closed : !extra.current.initial)
  ) {
    return null;
  }
  return new Map(extra.days.map((d) => [d.day, d.book]));
}

function formatCheckNote(check: StrategyCheck): string {
  const isTail = typeof check.hit === 'boolean' || 'hit' in check;
  const originLabel = isTail && check.origin === 'missing' ? '日线缺失' : CHECK_ORIGINS[check.origin] || '无有效评测';
  const parts = [originLabel];
  if (typeof check.hit === 'boolean') {
    if (check.veto) parts.push('触发分歧/炸板过滤', ...(check.reasons || []));
    else {
      parts.push('未触发分歧过滤');
      if (check.vr20 != null && check.amp != null) parts.push(`量比 ${check.vr20} 倍`, `振幅 ${check.amp}%`);
    }
    return parts.join(' · ');
  }
  if (check.score != null) parts.push(`${check.score} 分`, `完整度 ${check.coverage}%`);
  if (check.veto) parts.push(...(check.reasons || []));
  else if (!check.eligible) parts.push('资料不足，沿用原规则');
  else parts.push('未触发过滤');
  return parts.join(' · ');
}

function GuardComparisonPanel({
  title,
  subtitle,
  accentVar,
  extra,
  names,
  noun,
  readyLabel,
  evidenceCol,
  renderEvidence,
  rules,
  onOpenRisk,
}: {
  title: string;
  subtitle: string;
  accentVar: string;
  extra: FilterExtraBook;
  names: Record<string, string>;
  noun: string;
  readyLabel: string;
  evidenceCol: string;
  renderEvidence: (c: FilterExtraBook['analysis']['cases'][number]) => { head: string; detail: string };
  rules: string[];
  onOpenRisk: () => void;
}) {
  const [showCases, setShowCases] = useState(false);
  const a = extra.analysis;
  const frac = (n: number, d: number) => (d ? `${n} / ${d}` : '—');
  const labelOf = (code: string) => [names[code], code].filter(Boolean).join(' ');

  return (
    <Panel>
      <PanelHeader
        title={
          <span className="flex items-center gap-2.5">
            <span className="h-4 w-[3px] shrink-0" style={{ background: accentVar }} />
            <ShuffleText text={title} triggerKey={extra.closed} duration={0.28} stagger={0.02} />
          </span>
        }
        hint={subtitle}
        actions={
          a.cases.length > 0 && (
            <button
              type="button"
              onClick={() => setShowCases((v) => !v)}
              className="editorial-btn h-7 border border-line bg-transparent px-3 text-[12px] font-medium text-metric hover:border-ink hover:text-ink"
            >
              {showCases ? '收起记录' : `拦截记录（${a.cases.length}）`}
            </button>
          )
        }
      />

      <KpiRibbon
        items={[
          {
            label: '累计收益差',
            value: a.difference,
            numeric: { value: a.difference, mode: 'signed', suffix: ' 个百分点' },
            hint: '过滤仓减原组合',
            tone: a.difference != null && a.difference > 0 ? 'up' : a.difference != null && a.difference < 0 ? 'down' : 'neutral',
          },
          {
            label: '最大回撤改善',
            value: a.saved_dd,
            numeric: { value: a.saved_dd, mode: 'signed', suffix: ' 个百分点' },
            hint: '正值表示回撤减小',
          },
          {
            label: '避开亏损',
            value: a.realized ? a.avoided : null,
            numeric: { value: a.realized ? a.avoided : null, mode: 'money' },
            hint: '按原组合已平仓交易',
          },
          {
            label: '错过利润',
            value: a.realized ? a.missed : null,
            numeric: { value: a.realized ? a.missed : null, mode: 'money' },
            hint: '含减仓与交易费用',
          },
        ]}
      />

      <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-b border-tdline pb-3 text-[12.5px] text-metric">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <b className="text-ink">20 日观察</b>
          <span>
            避开重挫 <strong className="text-ink">{frac(a.skipped.severe, a.original.severe)}</strong>
          </span>
          <span>
            错过大涨 <strong className="text-ink">{frac(a.skipped.winners, a.original.winners)}</strong>
          </span>
        </div>
        <span className="text-[11.5px] text-muted">
          {a.checked
            ? `${readyLabel} ${a.eligible}/${a.checked} · 拦截 ${a.cases.length} 笔 · 原组合买入且被过滤 ${a.skipped.total} 笔`
            : `尚未触发${noun}`}
        </span>
      </div>

      {showCases && a.cases.length > 0 && (
        <div className="mt-3 overflow-x-auto">
          <table className="editorial-table min-w-[620px]">
            <thead>
              <tr>
                <th>信号日</th>
                <th>股票 / 来源</th>
                <th>{evidenceCol}</th>
                <th className="text-right">原组合成交</th>
                <th className="text-right">整笔盈亏</th>
                <th className="text-right">20 日变动</th>
              </tr>
            </thead>
            <tbody>
              {a.cases.map((c, idx) => {
                const ev = renderEvidence(c);
                const statusLabel =
                  c.status === 'matched'
                    ? `${c.date} 买入`
                    : { waiting: '待下个交易日', no_fill: '原组合未买入', other: '其他约束先阻止' }[c.status];
                return (
                  <tr key={`${c.signal}-${c.code}-${idx}`}>
                    <td className="text-muted whitespace-nowrap">{c.signal}</td>
                    <td>
                      <div className="font-semibold text-ink">{labelOf(c.code)}</div>
                      <div className="text-[11.5px] text-muted">{c.source === 'early' ? '埋伏' : '趋势'}</div>
                    </td>
                    <td>
                      <div className="font-medium text-ink">{ev.head}</div>
                      {ev.detail && <div className="text-[11.5px] text-muted">{ev.detail}</div>}
                    </td>
                    <td className="text-right text-metric whitespace-nowrap">{statusLabel}</td>
                    <td className="text-right whitespace-nowrap">
                      {c.exit ? (
                        <span className={c.pnl > 0 ? 'text-up font-semibold' : c.pnl < 0 ? 'text-down font-semibold' : ''}>
                          {fmtSigned(c.pnl)}
                        </span>
                      ) : c.status === 'matched' ? (
                        '未平仓'
                      ) : (
                        '—'
                      )}
                    </td>
                    <td className="text-right text-muted whitespace-nowrap">
                      {c.status === 'matched'
                        ? `${fmtSigned(c.low)}% 至 ${fmtSigned(c.peak)}%${c.severe ? ' · 重挫' : ''}${c.winner ? ' · 大涨' : ''}`
                        : '—'}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      <details className="mt-3 pt-1 text-[12px] text-muted">
        <summary className="cursor-pointer font-medium text-metric hover:text-ink">过滤条件与对照口径</summary>
        <div className="mt-2 space-y-1.5 leading-relaxed">
          {rules.map((p, i) => (
            <p key={i}>{p}</p>
          ))}
          <button type="button" onClick={onOpenRisk} className="text-accent font-medium hover:underline">
            前往个股风险评测 →
          </button>
        </div>
      </details>
    </Panel>
  );
}

export function StrategyLabPage({ onOpenRisk }: { onOpenRisk: (code?: string) => void }) {
  const { theme } = useTheme();
  const [showCurve, setShowCurve] = useState(false);
  const [accountFilter, setAccountFilter] = useState<'all' | BookKey>('all');
  const [ledgerView, setLedgerView] = useState<'decisions' | 'holdings' | 'fills'>('decisions');
  const [selectedDayIndex, setSelectedDayIndex] = useState<number | null>(null);

  const labQ = useQuery({
    queryKey: ['strategy-lab'],
    queryFn: () => apiFetch<StrategyLabPayload>('/api/strategy-lab', { raw: true }),
    staleTime: 60_000,
  });

  const filterQ = useQuery({
    queryKey: ['strategy-filter'],
    queryFn: () => apiFetch<FilterExtraBook>('/api/strategy-filter', { raw: true }),
    enabled: Boolean(labQ.data),
    staleTime: 60_000,
    retry: false,
  });

  const profitQ = useQuery({
    queryKey: ['strategy-profit'],
    queryFn: () => apiFetch<ProfitGuardPayload>('/api/strategy-profit', { raw: true }),
    enabled: Boolean(labQ.data && filterQ.data?.tail_guard),
    staleTime: 60_000,
    retry: false,
  });

  // Merge validated extra books cleanly
  const merged = useMemo(() => {
    const base = labQ.data;
    if (!base) return null;

    let names = { ...base.names };
    const capitals: Partial<Record<BookKey, number>> = { ...base.capitals };
    const current: Partial<Record<BookKey, StrategyBookState>> = { ...base.current };
    let days: StrategyDay[] = base.days.map((d) => ({ ...d, books: { ...d.books } }));
    let validFilter: FilterExtraBook | null = null;
    let validTail: FilterExtraBook | null = null;
    let validProfit: ProfitGuardPayload | null = null;

    if (filterQ.data) {
      const fMap = checkAlignment(base, filterQ.data, 'early-filter-v1');
      if (fMap) {
        validFilter = filterQ.data;
        names = { ...(filterQ.data.names || {}), ...names };
        capitals.filtered = filterQ.data.capital;
        current.filtered = filterQ.data.current;
        days = days.map((d) => (fMap.has(d.day) ? { ...d, books: { ...d.books, filtered: fMap.get(d.day) } } : d));

        if (filterQ.data.tail_guard) {
          const tMap = checkAlignment(base, filterQ.data.tail_guard, 'early-tail-v1');
          if (tMap) {
            validTail = filterQ.data.tail_guard;
            names = { ...(validTail.names || {}), ...names };
            capitals.tail_guard = validTail.capital;
            current.tail_guard = validTail.current;
            days = days.map((d) =>
              tMap.has(d.day) ? { ...d, books: { ...d.books, tail_guard: tMap.get(d.day) } } : d,
            );
          }
        }
      }
    }

    if (validTail && profitQ.data) {
      const p = profitQ.data;
      const dates = days.filter((d) => d.day >= p.start);
      const aligned =
        p.rule === 'early-tail-profit-v1' &&
        p.capital === 1000000 &&
        base.closed === p.closed &&
        (dates.length ? !p.current.initial && p.current.day === p.closed : p.current.initial && p.current.day === p.start) &&
        dates.length === p.days.length &&
        p.days.every((x, i) => x.day === dates[i].day && x.reference === dates[i].books.tail_guard?.equity) &&
        (!dates.length || p.days[p.days.length - 1].book.equity === p.current.equity);
      if (aligned) {
        validProfit = p;
        const pMap = new Map(p.days.map((x) => [x.day, x.book]));
        names = { ...(p.names || {}), ...names };
        capitals.profit_guard = p.capital;
        current.profit_guard = p.current;
        days = days.map((d) =>
          pMap.has(d.day) ? { ...d, books: { ...d.books, profit_guard: pMap.get(d.day) } } : d,
        );
      }
    }

    const keys = BOOK_ORDER.filter((k) => Boolean(current[k]));
    return { base, names, capitals, current, days, keys, validFilter, validTail, validProfit };
  }, [labQ.data, filterQ.data, profitQ.data]);

  const dayIdx = merged ? Math.min(selectedDayIndex ?? merged.days.length - 1, merged.days.length - 1) : 0;
  const currentDayStr = merged?.days[dayIdx]?.day || merged?.base.closed || '';

  const riskDayQ = useQuery({
    queryKey: ['risk-report-day', currentDayStr],
    queryFn: () =>
      apiFetch<RiskReport>(`/api/risk-review/${encodeURIComponent(currentDayStr)}`, {
        raw: true,
        skipAuthIntercept: true,
      }).catch(() => null),
    enabled: Boolean(currentDayStr),
    staleTime: 300_000,
  });

  const tailRiskCodes = useMemo(() => {
    const map = new Map<string, string[]>();
    const r = riskDayQ.data;
    if (!r || r.preview || r.day !== currentDayStr) return map;
    for (const row of r.rows || []) {
      if (row.tail_risk?.hit) map.set(row.code, row.tail_risk.tags || []);
    }
    return map;
  }, [riskDayQ.data, currentDayStr]);

  const equityChartOption: EChartsOption | null = useMemo(() => {
    if (!merged || merged.days.length < 2) return null;
    const pal = getBroadsheetChartPalette(theme);
    const colors: Record<BookKey, string> = pal.isDark
      ? {
          core: '#7fb2c7',
          early_one: '#b692d4',
          follow: '#3da377',
          filtered: '#d89a3c',
          tail_guard: '#df5b48',
          profit_guard: '#67a7bd',
        }
      : {
          core: '#1d4e63',
          early_one: '#6b468c',
          follow: '#126b48',
          filtered: '#9a5b13',
          tail_guard: '#b42318',
          profit_guard: '#2b6e82',
        };

    return {
      animation: false,
      grid: { top: 44, left: 16, right: 20, bottom: 28, containLabel: true },
      tooltip: {
        trigger: 'axis',
        ...pal.tooltip,
      },
      legend: { type: 'scroll', top: 4, textStyle: { color: pal.muted, fontSize: 11.5 } },
      xAxis: {
        type: 'category',
        boundaryGap: false,
        data: merged.days.map((d) => d.day),
        axisLine: { lineStyle: { color: pal.line } },
        axisLabel: { color: pal.muted, formatter: shortDate },
      },
      yAxis: {
        type: 'value',
        axisLabel: { color: pal.muted, formatter: '{value}%' },
        splitLine: { lineStyle: { color: pal.split } },
      },
      series: [...merged.keys].reverse().map((k) => ({
        type: 'line',
        name: BOOK_META[k].title,
        smooth: 0.15,
        showSymbol: merged.days.length < 16,
        itemStyle: { color: colors[k] },
        lineStyle: { width: 2 },
        data: merged.days.map((d) => d.books[k]?.total ?? null),
      })),
    };
  }, [merged, theme]);

  const availableKeys = merged?.keys || [];
  useEffect(() => {
    if (accountFilter !== 'all' && availableKeys.length > 0 && !availableKeys.includes(accountFilter)) {
      setAccountFilter('all');
    }
  }, [accountFilter, availableKeys]);

  if (labQ.isLoading) {
    return (
      <div className="page-frame">
        <Panel>
          <LoadingBlock variant="cards" label="正在读取策略实验室模拟账本…" />
        </Panel>
      </div>
    );
  }

  if (labQ.isError || !merged) {
    const is403 = labQ.error instanceof ApiError && labQ.error.status === 403;
    const errMsg = labQ.error instanceof Error ? labQ.error.message : '暂时无法读取模拟账本';
    return (
      <div className="page-frame">
        <Panel>
          <ErrorState
            title="无法读取策略实验室"
            message={
              is403 || errMsg.includes('403')
                ? '策略实验室仅限管理员查看，请切换管理员账号。'
                : errMsg
            }
            onRetry={is403 ? undefined : () => void labQ.refetch()}
          />
        </Panel>
      </div>
    );
  }

  const { base, names, capitals, current, days, keys, validFilter, validTail, validProfit } = merged;
  const follow = current.follow!;
  const early = current.early_one!;
  const core = current.core!;
  const activeBooks = keys.filter((k) => accountFilter === 'all' || accountFilter === k);
  const labelOf = (code: string) => [names[code], code].filter(Boolean).join(' ');

  // Hero ticket state
  const buys = follow.candidates.filter((c) => !c.block && c.ceiling > 0);
  const sales = Object.entries(follow.holdings).filter(
    ([, h]) => Boolean(h.action && h.action !== 'hold' && h.action !== '继续持有'),
  );
  const phaseLabel = { initial: '账户已建立', close: '收盘已核对', open: '开盘暂记', waiting: '等待报价' }[base.phase];
  const lastDay = days[days.length - 1];
  let ticketTitle = '等待一席埋伏组合推送';
  let ticketDesc = '只跟随飞书已送达的组合买点，下一交易日按开盘价模拟买入。';
  let ticketStep = 0;
  if (base.phase === 'waiting') {
    ticketTitle = '开盘报价不完整，等待核对';
    ticketDesc = '暂时保留上次收盘状态，报价齐全或盘后核对后更新。';
    ticketStep = 1;
  } else if (base.phase === 'open') {
    ticketTitle = `开盘暂记 · 成交 ${follow.fills.length} 笔`;
    ticketDesc = `${shortDateTime(base.opened)} 更新，按开盘价估值，盘后以日线核对为准。`;
    ticketStep = 2;
  } else if (sales.length || buys.length) {
    ticketTitle = `${shortDate(base.next)} 开盘 · 待买 ${buys.length} 只，待卖 ${sales.length} 只`;
    ticketDesc = [
      ...sales.map(([code, h]) => `${h.action} ${labelOf(code)}`),
      ...buys.map((x) => `买入 ${labelOf(x.code)}`),
    ].join('、');
    ticketStep = 1;
  } else if (follow.drawdown_stop || follow.pause) {
    ticketTitle = '风控暂停新开仓';
    ticketDesc = follow.drawdown_stop ? '已触发账户保护，停止新开仓。' : `暂停还剩 ${follow.pause} 个交易日。`;
  } else if (['missing', 'unconfirmed'].includes(lastDay?.delivery || '')) {
    ticketTitle = '推送未确认，本次不开新仓';
    ticketDesc = '组合候选可在下方「每日决策」中查看。';
  } else if (!follow.initial) {
    ticketTitle = follow.count ? '持仓观察 · 暂无新操作' : '暂无待执行计划';
    ticketDesc = `${shortDate(follow.day)} 已核对，当日模拟成交 ${follow.fills.length} 笔。`;
  }

  const dayObj = days[dayIdx];
  const todayStr = new Intl.DateTimeFormat('sv-SE', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(new Date());
  const isStale = Boolean(base.failed || (base.next && todayStr > base.next));
  const reasonFor = (k: BookKey, v: string) =>
    (k === 'tail_guard' || k === 'profit_guard') && v === 'risk'
      ? '分歧/炸板跳过'
      : DECISION_REASONS[v] || v;

  const isRefreshing = labQ.isFetching || filterQ.isFetching || profitQ.isFetching;

  return (
    <div className="page-frame space-y-5">
      {isStale && (
        <div className="editorial-notice editorial-notice-warn flex items-center gap-2 font-medium">
          <AlertTriangle className="h-4 w-4 shrink-0 text-warn" />
          <span>收盘更新尚未完成，最近核对日为 {base.closed}。</span>
        </div>
      )}
      {/* Top Meta Strip */}
      <div className="flex flex-wrap items-center justify-between gap-2 text-[12.5px] text-muted">
        <div className="flex flex-wrap items-center gap-2.5">
          <span className="rounded-[2px] border border-line bg-panel2/60 px-2 py-0.5 text-[11.5px] font-semibold text-ink">
            模拟核算
          </span>
          <span>更新于 {shortDateTime(base.updated)} 北京时间</span>
        </div>
        <button
          type="button"
          disabled={isRefreshing}
          onClick={() => {
            void labQ.refetch();
            void filterQ.refetch();
            void profitQ.refetch();
          }}
          className="editorial-btn inline-flex h-8 items-center gap-1.5 border border-line bg-transparent px-3 text-[12px] font-medium text-metric hover:border-ink hover:text-ink disabled:opacity-60"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          {isRefreshing ? '同步中…' : '刷新账本'}
        </button>
      </div>

      {/* Broadsheet Dual-Column Execution Overview Band (Paper & Sumi Ink) */}
      <section
        className="border-t-2 border-b border-line"
        style={{ borderTopColor: 'var(--line-strong)' }}
      >
        <MetricNumberGroup>
          <div className="grid grid-cols-1 divide-y md:grid-cols-[minmax(280px,0.72fr)_minmax(0,1.28fr)] md:divide-y-0 md:divide-x divide-line">
            <div className="py-5 md:pr-7">
              <div className="flex items-center justify-between gap-2 text-[12px] font-medium text-muted">
                <span>10 万跟随仓 · 总资产</span>
                <span className="rounded-[2px] border border-line px-1.5 py-0.5 text-[11px] font-semibold text-metric">
                  {shortDate(follow.day)} · {phaseLabel}
                </span>
              </div>
              <div className="mt-2 font-display text-[32px] font-bold leading-none tracking-[-0.025em] text-ink tabular-nums">
                <MetricNumber value={follow.equity} mode="money" willChange />
              </div>
              <p className="mt-2 text-[12.5px] text-muted">
                可用现金{' '}
                <span className="font-medium text-metric">
                  <MetricNumber value={follow.cash} mode="money" />
                </span>{' '}
                · 持仓{' '}
                <span className="font-medium text-metric">
                  <MetricNumber value={follow.count} mode="int" digits={0} suffix=" 只" />
                </span>
              </p>
            </div>

            <div className="flex flex-col justify-center py-5 md:pl-7">
              <div className="text-[11.5px] font-semibold text-muted">当期执行状态</div>
              <h2 className="mt-1 font-display text-[19px] font-bold tracking-[-0.015em] text-ink">
                <ShuffleText
                  text={ticketTitle}
                  triggerKey={base.phase + base.closed}
                  duration={0.28}
                  stagger={0.02}
                />
              </h2>
              <p className="mt-1.5 text-[13px] leading-relaxed text-metric">{ticketDesc}</p>
              <div className="mt-5 flex items-center gap-2 text-[12px]">
                {['盘后推送', '次日开盘', '盘后核对'].map((st, idx) => {
                  const isCurrent = idx === ticketStep;
                  const isDone = idx < ticketStep;
                  return (
                    <div key={st} className="flex flex-1 items-center gap-2 last:flex-none">
                      <span
                        className={`inline-flex items-center gap-1.5 whitespace-nowrap ${
                          isCurrent
                            ? 'font-semibold text-ink'
                            : isDone
                              ? 'font-medium text-metric'
                              : 'text-muted'
                        }`}
                      >
                        <span
                          className={`h-2 w-2 rounded-[2px] border ${
                            isCurrent
                              ? 'border-ink bg-action'
                              : isDone
                                ? 'border-ink bg-ink/40'
                                : 'border-line bg-panel'
                          }`}
                        />
                        {st}
                      </span>
                      {idx < 2 && <span className="h-px flex-1 bg-line" />}
                    </div>
                  );
                })}
              </div>
            </div>
          </div>
        </MetricNumberGroup>
      </section>

      {/* Multi-Book Performance Comparison */}
      <Panel>
        <PanelHeader
          title="收益对比"
          shuffleTitle
          shuffleKey={base.phase + base.closed}
          hint={`${shortDate(base.closed)} 收盘 · ${days.length} 个交易日`}
          actions={
            days.length >= 2 && (
              <button
                type="button"
                onClick={() => setShowCurve((v) => !v)}
                className="editorial-btn inline-flex h-7 items-center gap-1.5 border border-line bg-transparent px-3 text-[12px] font-medium text-metric hover:border-ink hover:text-ink"
              >
                <LineChart className="h-3.5 w-3.5" />
                {showCurve ? '收起曲线' : '查看曲线'}
              </button>
            )
          }
        />

        <div className="overflow-x-auto">
          <table className="editorial-table min-w-[600px]">
            <thead>
              <tr>
                <th>模拟账户</th>
                <th className="text-right">总资产 / 元</th>
                <th className="text-right">现金 / 元</th>
                <th className="text-right">累计收益</th>
                <th className="text-right">当前回撤</th>
                <th className="text-right">最大回撤</th>
                <th className="text-right">仓位</th>
              </tr>
            </thead>
            <tbody>
              {keys.map((k) => {
                const b = current[k]!;
                const status =
                  k === 'follow' && base.phase === 'open'
                    ? '开盘暂记'
                    : EXTRA_KEYS.has(k) && b.initial
                      ? '本金 100 万 · 待结算'
                      : b.initial
                        ? '初始资金'
                        : `本金 ${(capitals[k] || 0) / 10000} 万`;
                const isSelected = accountFilter === k;
                return (
                  <tr
                    key={k}
                    onClick={() => setAccountFilter(k)}
                    className={`cursor-pointer ${isSelected ? 'bg-panel2/75' : ''}`}
                  >
                    <td className="min-w-[144px] whitespace-nowrap">
                      <div className="flex items-center gap-2 font-semibold text-ink">
                        <span className="h-3.5 w-[3px] shrink-0" style={{ background: BOOK_META[k].colorVar }} />
                        {BOOK_META[k].title}
                      </div>
                      <div className="mt-0.5 pl-3 text-[11.5px] text-muted">
                        {status} · {b.count} 只
                      </div>
                    </td>
                    <td className="text-right font-semibold text-ink whitespace-nowrap">{fmtLocale(b.equity)}</td>
                    <td className="text-right text-metric whitespace-nowrap">{fmtLocale(b.cash)}</td>
                    <td
                      className={`text-right font-bold whitespace-nowrap ${
                        b.total > 0 ? 'text-up' : b.total < 0 ? 'text-down' : 'text-muted'
                      }`}
                    >
                      {fmtSigned(b.total)}%
                    </td>
                    <td className="text-right text-metric whitespace-nowrap">{fmtLocale(Math.abs(b.dd))}%</td>
                    <td className="text-right text-metric whitespace-nowrap">{fmtLocale(Math.abs(b.max_dd))}%</td>
                    <td className="text-right text-metric whitespace-nowrap">{fmtLocale(b.exposure)}%</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        {showCurve && equityChartOption && (
          <div className="mt-4 h-[260px] border-t border-tdline pt-3">
            <EChart option={equityChartOption} className="h-full" />
          </div>
        )}

        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-tdline pt-3 text-[12.5px] text-muted">
          <b className="font-semibold text-ink">
            组合相对基准 <MetricNumber value={early.total - core.total} mode="signed" suffix=" 个百分点" />
          </b>
          <span>曲线按各自起始本金计算，开盘暂记不计入</span>
        </div>
      </Panel>

      {/* Dynamic Profit Guard Panel */}
      {validProfit && (
        <Panel>
          <PanelHeader
            title={
              <span className="flex items-center gap-2.5">
                <span className="h-4 w-[3px] shrink-0" style={{ background: 'var(--book-profit)' }} />
                <ShuffleText
                  text="分歧过滤＋动态止盈仓"
                  triggerKey={base.phase + base.closed}
                  duration={0.28}
                  stagger={0.02}
                />
              </span>
            }
            hint="对照分歧过滤仓 · 独立模拟 100 万元"
            actions={
              <button
                type="button"
                onClick={() => {
                  setAccountFilter('profit_guard');
                  setLedgerView('decisions');
                }}
                className="editorial-btn h-7 border border-line bg-transparent px-3 text-[12px] font-medium text-metric hover:border-ink hover:text-ink"
              >
                查看明细
              </button>
            }
          />
          {!validProfit.current.initial && (
            <KpiRibbon
              items={[
                {
                  label: '累计收益差',
                  value: validProfit.analysis.difference,
                  numeric: {
                    value: validProfit.analysis.difference,
                    mode: 'signed',
                    suffix: ' 个百分点',
                  },
                  hint: '新仓减分歧过滤仓',
                },
                {
                  label: '最大回撤改善',
                  value: validProfit.analysis.saved_dd,
                  numeric: {
                    value: validProfit.analysis.saved_dd,
                    mode: 'signed',
                    suffix: ' 个百分点',
                  },
                  hint: '正值表示回撤减小',
                },
                {
                  label: '保护已启动',
                  value: validProfit.analysis.armed,
                  numeric: {
                    value: validProfit.analysis.armed,
                    mode: 'int',
                    digits: 0,
                    suffix: ' 只',
                  },
                  hint: '不含等待清仓的持仓',
                },
                {
                  label: '动态止盈成交',
                  value: validProfit.analysis.exits,
                  numeric: {
                    value: validProfit.analysis.exits,
                    mode: 'int',
                    digits: 0,
                    suffix: ' 笔',
                  },
                  hint: '仅计新增退出规则',
                },
              ]}
            />
          )}
          <div className="mt-3 editorial-notice">
            {validProfit.current.initial
              ? `账户已建立（${fmtMoney(validProfit.current.cash)}），${validProfit.start} 收盘后首次选股。`
              : `${validProfit.start} 起已结算 ${validProfit.days.length} 日 · 待动态止盈 ${validProfit.analysis.pending} 只 · 最高涨达 5% 后浮盈回吐一半即次日开盘止盈。`}
          </div>
        </Panel>
      )}

      {/* Tail Guard Comparison */}
      {validTail && (
        <GuardComparisonPanel
          title="分歧过滤对照"
          subtitle="与一席埋伏组合比较 · 涨停分歧 / 炸板排除（post_zt_div）"
          accentVar="var(--book-tail)"
          extra={validTail}
          names={names}
          noun="分歧/炸板过滤"
          readyLabel="日线齐全"
          evidenceCol="触发特征"
          renderEvidence={(c) => {
            const head = c.zha ? '当日炸板' : '近3日涨停分歧';
            const tags = (c.reasons || []).filter((t) => t && t !== head);
            const fallback = [
              c.vr20 != null ? `量比 ${c.vr20} 倍` : '',
              c.amp != null ? `振幅 ${c.amp}%` : '',
              c.upper_sh != null ? `上影 ${c.upper_sh}%` : '',
            ].filter(Boolean);
            return { head, detail: (tags.length ? tags : fallback).join('、') };
          }}
          rules={[
            '触发当日炸板，或近 3 日有涨停且今日未封板并伴随量比 ≥ 2.0 / 振幅 ≥ 8.0% / 上影 ≥ 3.0% 之一时跳过买入。',
            '独立账户使用 100 万模拟本金，不发送飞书买卖推送，不参与 10 万跟随仓。',
          ]}
          onOpenRisk={() => onOpenRisk()}
        />
      )}

      {/* Risk Filter Comparison */}
      {validFilter && (
        <GuardComparisonPanel
          title="风险过滤对照"
          subtitle="与一席埋伏组合比较 · 风险分 ≥ 60 且资料齐全跳过"
          accentVar="var(--book-filtered)"
          extra={validFilter}
          names={names}
          noun="风险过滤"
          readyLabel="资料齐全"
          evidenceCol="风险依据"
          renderEvidence={(c) => ({
            head: `${c.score ?? '—'} 分 · ${c.coverage ?? 0}%`,
            detail: (c.reasons || []).join('、'),
          })}
          rules={[
            '仅在新买入前检查当日正式风险报告：风险分达到 60、完整度 ≥ 80% 且关键资料齐全时跳过买入。',
            '独立账户不发送买卖推送，晚间原组合结算后自动对齐核对。',
          ]}
          onOpenRisk={() => onOpenRisk()}
        />
      )}

      {/* Account Ledger Panel */}
      <Panel>
        <PanelHeader
          title="账户明细"
          shuffleTitle
          shuffleKey={base.phase + base.closed}
          actions={
            <select
              aria-label="筛选模拟账户"
              value={accountFilter}
              onChange={(e) => setAccountFilter(e.target.value as 'all' | BookKey)}
              className="editorial-select font-medium"
            >
              <option value="all">全部账户</option>
              {keys.map((k) => (
                <option key={k} value={k}>
                  {BOOK_META[k].title}
                </option>
              ))}
            </select>
          }
        />

        <div className="mb-4 flex flex-wrap items-center justify-between gap-2 border-b border-line pb-3">
          <SegmentedControl
            ariaLabel="账本视图"
            value={ledgerView}
            onChange={setLedgerView}
            options={[
              { value: 'decisions', label: '每日决策' },
              { value: 'holdings', label: '当前持仓' },
              { value: 'fills', label: '交易记录' },
            ]}
          />

          {ledgerView === 'decisions' && dayObj && (
            <div className="flex items-center gap-2">
              <select
                aria-label="决策日期"
                value={dayIdx}
                onChange={(e) => setSelectedDayIndex(Number(e.target.value))}
                className="editorial-select"
              >
                {days
                  .map((d, i) => ({ d: d.day, i }))
                  .reverse()
                  .map((o) => (
                    <option key={o.d} value={o.i}>
                      {o.d}
                    </option>
                  ))}
              </select>
              <span className="rounded-[2px] border border-line bg-panel2/60 px-2 py-1 text-[11.5px] font-medium text-metric">
                {EXTRA_KEYS.has(accountFilter as BookKey)
                  ? '独立模拟，不推送'
                  : DELIVERY_STATES[dayObj.delivery] || dayObj.delivery}
              </span>
            </div>
          )}
        </div>

        {ledgerView === 'decisions' && dayObj && (
          <div className="space-y-3">
            <MetricNumberGroup>
              <div className="flex flex-wrap gap-x-5 gap-y-1 border-y border-tdline py-2 text-[12px] text-muted">
                <span>
                  沪深 300{' '}
                  <b className="text-ink">
                    <MetricNumber value={dayObj.market.close} digits={2} format={{ useGrouping: true }} />
                  </b>
                </span>
                <span>
                  60 日均线{' '}
                  <b className="text-ink">
                    <MetricNumber value={dayObj.market.ma60} digits={2} format={{ useGrouping: true }} />
                  </b>
                </span>
                <span>
                  成交额比（5/20日）{' '}
                  <b className="text-ink">
                    <MetricNumber value={dayObj.market.turnover} digits={3} format={{ useGrouping: true }} />
                  </b>
                </span>
                <span>
                  覆盖{' '}
                  <b className="text-ink">
                    <MetricNumber value={dayObj.market.coverage} mode="int" digits={0} suffix=" 只" />
                  </b>
                </span>
              </div>
            </MetricNumberGroup>

            <div className="divide-y divide-tdline">
              {activeBooks.map((k) => {
                const b = dayObj.books[k];
                const meta = BOOK_META[k];
                const buysList = b ? b.candidates.filter((x) => !x.block && x.ceiling > 0) : [];
                const sellsList = b ? b.exits : [];
                const rejected = b?.checks?.filter((c) => c.veto).length || 0;
                const headline = !b
                  ? '当日尚未开户'
                  : buysList.length || sellsList.length
                    ? `${shortDate(dayObj.next)} 计划 · ${[
                        sellsList.length ? `待卖 ${sellsList.length} 只` : '',
                        buysList.length ? `${k === 'follow' ? '待买' : '候选'} ${buysList.length} 只` : '',
                      ]
                        .filter(Boolean)
                        .join(' · ')}${rejected ? ` · 跳过 ${rejected} 只` : ''}`
                    : b.count
                      ? '持仓观察'
                      : '保持空仓';

                return (
                  <div key={k} className="grid grid-cols-1 gap-2 py-4 sm:grid-cols-[175px_1fr]">
                    <div className="flex items-center gap-2 self-start font-semibold text-ink text-[13.5px]">
                      <span className="h-3.5 w-[3px]" style={{ background: meta.colorVar }} />
                      {meta.title}
                    </div>
                    <div className="space-y-1 text-[13px]">
                      <div className="font-semibold text-ink">{headline}</div>
                      {!b ? (
                        <p className="text-muted">该账户于此时点尚未开始独立核算。</p>
                      ) : (
                        <>
                          {(b.drawdown_stop || b.pause) && (
                            <p className="text-[12px] font-medium text-warn">
                              风控暂停新开仓（回撤或大盘环境触发保护）
                            </p>
                          )}
                          {b.stale && b.stale.length > 0 && (
                            <p className="text-[12px] text-muted">
                              停牌或未更新标的沿用上次估值：{b.stale.map(labelOf).join('、')}
                            </p>
                          )}
                          {b.events.map((ev, i) => (
                            <p key={`ev-${i}`} className="text-metric">
                              {ev}
                            </p>
                          ))}
                          {b.orders.map((o, i) => (
                            <p key={`od-${i}`} className="text-metric">
                              {labelOf(o.code)} · {reasonFor(k, o.decision)}
                            </p>
                          ))}
                          {b.exits.map((ex, i) => (
                            <p key={`ex-${i}`} className="text-metric">
                              {ex.action} {labelOf(ex.code)} {ex.qty} 股 · {ex.reason}
                            </p>
                          ))}
                          {b.candidates.map((cand, i) => {
                            const ck = b.checks?.find(
                              (c) => c.code === cand.code && c.source === cand.source,
                            );
                            const warnTags = tailRiskCodes.get(cand.code);
                            const amt = cand.block
                              ? reasonFor(k, cand.block)
                              : cand.estimate && k === 'follow'
                                ? cand.estimate.short_lot
                                  ? `不足最低 ${cand.estimate.min_lot} 股`
                                  : `建议约 ${fmtLocale(cand.estimate.shares, 0)} 股（约 ${fmtMoney(cand.estimate.amount)}）`
                                : `上限 ${fmtMoney(cand.ceiling)}`;
                            return (
                              <p key={`ca-${i}`} className="flex flex-wrap items-center gap-1.5 text-metric">
                                <span>
                                  {cand.source === 'early' ? '埋伏' : '趋势'} {labelOf(cand.code)} · {amt}
                                  {ck ? ` · ${formatCheckNote(ck)}` : ''}
                                </span>
                                {warnTags && k !== 'tail_guard' && k !== 'profit_guard' && (
                                  <button
                                    type="button"
                                    onClick={() => onOpenRisk(cand.code)}
                                    className="inline-flex items-center gap-1 rounded-[2px] px-1.5 py-0.5 text-[11px] font-semibold"
                                    style={{ color: 'var(--up)', background: 'var(--up-bg)' }}
                                  >
                                    <AlertTriangle className="h-3 w-3" />
                                    涨停分歧/炸板
                                  </button>
                                )}
                              </p>
                            );
                          })}
                        </>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {ledgerView === 'holdings' && (
          <div className="overflow-x-auto">
            {(() => {
              const rows = activeBooks.flatMap((k) =>
                Object.entries(current[k]!.holdings).map(([code, h]) => ({ k, code, h })),
              );
              if (!rows.length) {
                return <EmptyState title="当前空仓" description="模拟买入成交后，持仓会自动显示在这里。" />;
              }
              return (
                <table className="editorial-table min-w-[680px]">
                  <thead>
                    <tr>
                      <th>账户</th>
                      <th>股票</th>
                      <th className="text-right">建仓日</th>
                      <th className="text-right">股数</th>
                      <th className="text-right">估值 / 元</th>
                      <th className="text-right">含减仓盈亏</th>
                      <th className="text-right">价格涨幅</th>
                      <th className="text-right">状态</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map(({ k, code, h }) => (
                      <tr key={`${k}-${code}`}>
                        <td className="font-medium text-ink whitespace-nowrap">{BOOK_META[k].title}</td>
                        <td className="whitespace-nowrap">
                          <div className="font-semibold text-ink">{labelOf(code)}</div>
                          <div className="text-[11.5px] text-muted">{h.source === 'early' ? '埋伏' : '趋势'}</div>
                        </td>
                        <td className="text-right text-muted whitespace-nowrap">{h.entry}</td>
                        <td className="text-right text-metric whitespace-nowrap">{fmtLocale(h.shares, 0)}</td>
                        <td className="text-right text-ink font-medium whitespace-nowrap">{fmtLocale(h.amount)}</td>
                        <td
                          className={`text-right font-semibold whitespace-nowrap ${
                            h.pnl > 0 ? 'text-up' : h.pnl < 0 ? 'text-down' : ''
                          }`}
                        >
                          {fmtSigned(h.pnl)}
                        </td>
                        <td
                          className={`text-right font-semibold whitespace-nowrap ${
                            h.change > 0 ? 'text-up' : h.change < 0 ? 'text-down' : ''
                          }`}
                        >
                          {fmtSigned(h.change)}%
                        </td>
                        <td className="text-right text-metric whitespace-nowrap">
                          {h.action ? (
                            <div>
                              <div>待{h.action} {h.qty} 股</div>
                              {h.reason && <div className="text-[11.5px] text-muted">{h.reason}</div>}
                            </div>
                          ) : k === 'profit_guard' ? (
                            <div>
                              <div>持有</div>
                              <div className="text-[11.5px] text-muted">
                                收盘峰值 {fmtLocale(h.peak)}% · {h.peak >= 5 ? '保护已启动' : '待涨至 5%'}
                              </div>
                            </div>
                          ) : (
                            '持有'
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              );
            })()}
          </div>
        )}

        {ledgerView === 'fills' && (
          <div className="overflow-x-auto">
            {(() => {
              const allDays: { day: string; open?: boolean; delivery?: string; books: Partial<Record<BookKey, StrategyBookState>> }[] =
                [...days].reverse();
              if (base.phase === 'open' && current.follow) {
                allDays.unshift({ day: current.follow.day, open: true, books: { follow: current.follow } });
              }
              const rows = allDays.flatMap((d) =>
                activeBooks.flatMap((k) =>
                  (d.books[k]?.fills || []).map((f, idx) => ({
                    day: d.day,
                    open: d.open,
                    delivery: d.delivery,
                    k,
                    f,
                    idx,
                  })),
                ),
              );
              if (!rows.length) {
                return <EmptyState title="暂无模拟成交" description="待执行和未成交的原因可在「每日决策」查看。" />;
              }
              return (
                <table className="editorial-table min-w-[680px]">
                  <thead>
                    <tr>
                      <th>账户</th>
                      <th>股票</th>
                      <th className="text-right">成交日</th>
                      <th className="text-right">方向</th>
                      <th className="text-right">股数</th>
                      <th className="text-right">开盘价</th>
                      <th className="text-right">结算盈亏</th>
                      <th className="text-right">原因</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map(({ day, open, delivery, k, f, idx }) => (
                      <tr key={`${day}-${open ? 'open' : 'eod'}-${k}-${f.code}-${idx}`}>
                        <td className="font-medium text-ink whitespace-nowrap">{BOOK_META[k].title}</td>
                        <td className="font-semibold text-ink whitespace-nowrap">{labelOf(f.code)}</td>
                        <td className="text-right text-muted whitespace-nowrap">
                          <div>{day}</div>
                          {(open || delivery === 'backfill') && (
                            <div className="text-[11px] text-warn">{open ? '开盘暂记' : '补记'}</div>
                          )}
                        </td>
                        <td className="text-right text-metric whitespace-nowrap">{f.action}</td>
                        <td className="text-right text-metric whitespace-nowrap">{fmtLocale(f.qty, 0)}</td>
                        <td className="text-right text-ink whitespace-nowrap">{fmtLocale(f.raw_open)}</td>
                        <td
                          className={`text-right font-semibold whitespace-nowrap ${
                            (f.pnl || 0) > 0 ? 'text-up' : (f.pnl || 0) < 0 ? 'text-down' : 'text-muted'
                          }`}
                        >
                          {f.pnl == null ? '—' : fmtSigned(f.pnl)}
                        </td>
                        <td className="text-right text-muted whitespace-nowrap">
                          {f.reason || (f.action === '减仓' ? '浮盈达 10%' : '次日开盘')}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              );
            })()}
          </div>
        )}
      </Panel>

      <footer className="pb-2 text-center text-[12px] text-muted">
        各账户独立核算 · 模拟验证口径，不向券商提交订单
      </footer>
    </div>
  );
}
