import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ArrowUpRight, BookOpen, ExternalLink, RefreshCw } from 'lucide-react';
import { apiFetch } from '../lib/api';
import { dirClass, fmtPct, safeExternalUrl } from '../lib/format';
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
  StageBadge,
  useToast,
} from '../components/ui';
import { EChart, getBroadsheetChartPalette, type EChartsOption } from '../components/EChart';
import { M5Chart } from '../components/M5Chart';
import { ShuffleText } from '../components/reactbits/Shuffle';
import { MetricNumber, MetricNumberGroup } from '../components/MetricNumber';
import type {
  FlowHistoryResponse,
  FlowRadarResponse,
  M5Response,
  RadarLeader,
  RadarNewsHit,
  RadarRow,
} from '../types/api';

const FILTERS = [
  ['all', '全部'],
  ['cont', '3/3连续'],
  ['hard', '硬催化'],
  ['diverge', '背离'],
  ['strong', '有强势股'],
] as const;

function fmtYiShort(v?: number | null): string {
  if (v == null || Number.isNaN(Number(v))) return '—';
  const n = Number(v);
  return `${(n / 1e8).toFixed(Math.abs(n) >= 1e9 ? 0 : 1)}亿`;
}

function kindMeta(kind?: string): { label: string; color: string; bg: string } {
  if (kind === 'hard') return { label: '硬催化', color: 'var(--up)', bg: 'var(--up-bg)' };
  if (kind === 'soft') return { label: '软催化', color: 'var(--warn)', bg: 'var(--warn-bg)' };
  if (kind === 'headwind') return { label: '利空压制', color: 'var(--down)', bg: 'var(--down-bg)' };
  return { label: '无催化', color: 'var(--muted)', bg: 'var(--panel2)' };
}

export function RadarPage({
  onOpenStock,
  onOpenSector,
  onOpenAI,
}: {
  onOpenStock: (code: string) => void;
  onOpenSector: (code: string) => void;
  onOpenAI?: (target: { code: string; name?: string }) => void;
}) {
  const { theme } = useTheme();
  const { toast } = useToast();

  const [dateInput, setDateInput] = useState('');
  const [queryDate, setQueryDate] = useState('');
  const [refreshNonce, setRefreshNonce] = useState(0);
  const [readNonce, setReadNonce] = useState(0);
  const [filter, setFilter] = useState<string>('all');
  const [selectedBk, setSelectedBk] = useState<string>('');
  const [selectedLeader, setSelectedLeader] = useState<RadarLeader | null>(null);
  const [modalNews, setModalNews] = useState<RadarNewsHit | null>(null);

  const radarQ = useQuery({
    queryKey: ['flow-radar', queryDate, refreshNonce, readNonce],
    queryFn: () => {
      const params = new URLSearchParams();
      if (queryDate) params.set('date', queryDate);
      if (refreshNonce > 0) params.set('refresh', '1');
      const qs = params.toString() ? `?${params.toString()}` : '';
      return apiFetch<FlowRadarResponse>(`/api/flow-radar${qs}`);
    },
    staleTime: 60_000,
  });

  const data = radarQ.data;
  const rows = data?.rows || [];

  useEffect(() => {
    if (data?.date) {
      setDateInput(data.date);
    }
  }, [data?.date]);

  const filteredRows = useMemo(() => {
    if (filter === 'cont') return rows.filter((r) => String(r.continuity || '').startsWith('3/3'));
    if (filter === 'hard') return rows.filter((r) => r.reason?.kind === 'hard');
    if (filter === 'diverge') return rows.filter((r) => Boolean(r.diverge));
    if (filter === 'strong') return rows.filter((r) => (r.strong_count || 0) > 0);
    return rows;
  }, [rows, filter]);

  const activeRow: RadarRow | undefined = useMemo(
    () => (filteredRows.length ? filteredRows.find((r) => r.bk === selectedBk) || filteredRows[0] : undefined),
    [filteredRows, selectedBk],
  );

  // Reset selected leader when switching sectors
  useEffect(() => {
    setSelectedLeader(null);
  }, [activeRow?.bk]);

  const leadDate = data?.source?.screener || data?.date || '';

  const m5Q = useQuery({
    queryKey: ['radar-m5', selectedLeader?.code, leadDate],
    queryFn: () =>
      apiFetch<M5Response>(
        `/api/m5/${encodeURIComponent(selectedLeader!.code)}?date=${encodeURIComponent(leadDate)}&as_of=10:00`,
      ),
    enabled: Boolean(selectedLeader?.code && leadDate),
    staleTime: 120_000,
  });

  const flowHistQ = useQuery({
    queryKey: ['radar-flow-history', activeRow?.bk],
    queryFn: () =>
      apiFetch<FlowHistoryResponse>(
        `/api/market/flow/history?bk=${encodeURIComponent(activeRow!.bk)}&days=30`,
      ),
    enabled: Boolean(activeRow?.bk),
    staleTime: 180_000,
  });

  const flowChartOption: EChartsOption | null = useMemo(() => {
    const days = flowHistQ.data?.days || [];
    if (!days.length) return null;
    const pal = getBroadsheetChartPalette(theme);

    return {
      animation: false,
      backgroundColor: 'transparent',
      grid: { left: 12, right: 12, top: 16, bottom: 24, containLabel: true },
      tooltip: {
        trigger: 'axis',
        ...pal.tooltip,
        formatter: (params: unknown) => {
          const arr = Array.isArray(params) ? params : [params];
          const p = arr[0] as { axisValue?: string; value?: number } | undefined;
          if (!p) return '';
          const v = Number(p.value || 0);
          return `${p.axisValue}<br/>主力 <b style="color:${v >= 0 ? pal.up : pal.down}">${v >= 0 ? '+' : ''}${v}亿</b>`;
        },
      },
      xAxis: {
        type: 'category',
        data: days.map((d) => (/^\d{4}-\d{2}-\d{2}$/.test(d.date) ? d.date.slice(5) : d.date)),
        axisLine: { lineStyle: { color: pal.line } },
        axisLabel: { color: pal.muted, fontSize: 10.5, hideOverlap: true },
      },
      yAxis: {
        type: 'value',
        axisLabel: { color: pal.muted, fontSize: 10.5, formatter: '{value}亿' },
        splitLine: { lineStyle: { color: pal.split } },
      },
      series: [
        {
          type: 'bar',
          barMaxWidth: 14,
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
        },
      ],
    };
  }, [flowHistQ.data, theme]);

  const s = data?.source || {};
  const staleLeaders = Boolean(leadDate && data?.date && leadDate !== data.date);

  return (
    <div className="page-frame space-y-5">
      {/* Meta & Date Controls */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line pb-3">
        <div className="text-[12.5px] text-muted">
          {data ? (
            <>
              <b className="font-display text-[13.5px] font-bold text-ink">{data.date}</b> ·{' '}
              <MetricNumber value={data.count || rows.length} mode="int" digits={0} /> 个板块 · 资金源{' '}
              {s.source || '—'}
              {s.stale ? '（缓存）' : ''}
              {staleLeaders ? ` · 强势股快照 ${s.screener}（非当日）` : ''}
              {s.news ? ` · 资讯 ${s.news}` : ''}
              {data.generated_at ? ` · 生成 ${data.generated_at}` : ''}
            </>
          ) : (
            <span>资金流 → 强势股 → 催化理由 · 每日 15:55 自动产出</span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <input
            type="date"
            aria-label="雷达数据日"
            value={dateInput}
            onChange={(e) => setDateInput(e.target.value)}
            className="editorial-input text-[12.5px]"
          />
          <button
            type="button"
            onClick={() => {
              setRefreshNonce(0);
              setQueryDate(dateInput);
              setReadNonce((n) => n + 1);
              setSelectedBk('');
            }}
            className="editorial-btn h-[34px] border border-line bg-transparent px-3 text-[12.5px] font-medium text-metric hover:border-ink hover:text-ink"
          >
            读取
          </button>
          <button
            type="button"
            onClick={() => {
              setSelectedBk('');
              setQueryDate(dateInput);
              setRefreshNonce((n) => n + 1);
              toast('正在重新计算并落盘资金雷达…');
            }}
            disabled={radarQ.isFetching}
            className="editorial-btn inline-flex h-[34px] items-center gap-1.5 bg-action px-3.5 text-[12.5px] font-semibold text-action-ink hover:opacity-92 disabled:opacity-60"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            {radarQ.isFetching ? '刷新中…' : '刷新判定'}
          </button>
        </div>
      </div>

      {/* Filter Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <FilterBar
          label="筛选"
          value={filter}
          onChange={setFilter}
          options={FILTERS.map(([k, label]) => ({ value: k, label }))}
        />
        <span className="text-[11.5px] text-muted">
          红=流入 / 绿=流出 · 重点关注 5/20 日资金连续性
        </span>
      </div>

      {radarQ.isError ? (
        <Panel>
          <ErrorState
            title="资金雷达暂不可用"
            message={
              radarQ.error instanceof Error
                ? radarQ.error.message
                : '暂无当日资金雷达快照（15:55 后自动产出）'
            }
            onRetry={() => void radarQ.refetch()}
          />
        </Panel>
      ) : radarQ.isLoading ? (
        <Panel>
          <LoadingBlock variant="split" label="正在加载资金雷达与催化分析…" />
        </Panel>
      ) : (
        <div className="grid grid-cols-1 items-start gap-6 lg:grid-cols-[minmax(520px,1.1fr)_minmax(0,1.1fr)]">
          {/* Left Sector Flow Table */}
          <Panel>
            <div className="overflow-x-auto max-h-[calc(100dvh-220px)]">
              <table className="w-full min-w-[490px] border-collapse text-[12px] tabular-nums">
                <thead className="sticky top-0 z-10 border-b border-line bg-canvas text-[11px] font-semibold text-muted">
                  <tr>
                    <th className="px-1.5 py-2 text-left whitespace-nowrap">板块</th>
                    <th className="px-1 py-2 text-left whitespace-nowrap">阶段</th>
                    <th className="px-1 py-2 text-right whitespace-nowrap">涨跌</th>
                    <th className="px-1 py-2 text-right whitespace-nowrap">今日主力</th>
                    <th className="px-1 py-2 text-right whitespace-nowrap">5 日</th>
                    <th className="px-1 py-2 text-right whitespace-nowrap">20 日</th>
                    <th className="px-1 py-2 text-right whitespace-nowrap">强势股</th>
                    <th className="px-1.5 py-2 text-left whitespace-nowrap">催化</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-tdline">
                  {filteredRows.length === 0 ? (
                    <tr>
                      <td colSpan={8} className="py-12 text-center text-muted">
                        无匹配板块
                      </td>
                    </tr>
                  ) : (
                    filteredRows.map((r) => {
                      const active = activeRow?.bk === r.bk;
                      const km = kindMeta(r.reason?.kind);
                      return (
                        <tr
                          key={r.bk}
                          onClick={() => setSelectedBk(r.bk)}
                          className={`cursor-pointer transition-colors ${
                            active ? 'bg-panel2/80' : 'hover:bg-panel2/55'
                          }`}
                        >
                          <td
                            className={`max-w-[104px] truncate px-1.5 py-2 font-semibold text-ink whitespace-nowrap ${
                              active ? 'border-l-2 border-l-ink pl-2' : ''
                            }`}
                            title={r.name}
                          >
                            {r.name}
                          </td>
                          <td className="px-1 py-2 whitespace-nowrap">
                            <StageBadge stage={r.stage} sub={r.sub} />
                          </td>
                          <td className={`px-1 py-2 text-right font-semibold whitespace-nowrap ${dirClass(r.chg)}`}>
                            {fmtPct(r.chg)}
                          </td>
                          <td className={`px-1 py-2 text-right font-semibold whitespace-nowrap ${dirClass(r.main)}`}>
                            {fmtYiShort(r.main)}
                          </td>
                          <td className={`px-1 py-2 text-right whitespace-nowrap ${dirClass(r.main5)}`}>
                            {fmtYiShort(r.main5)}
                          </td>
                          <td className={`px-1 py-2 text-right whitespace-nowrap ${dirClass(r.main20)}`}>
                            {fmtYiShort(r.main20)}
                          </td>
                          <td className="px-1 py-2 text-right text-metric whitespace-nowrap">
                            {r.strong_count || 0}
                            {r.limit_count ? `/${r.limit_count}板` : ''}
                          </td>
                          <td className="px-1.5 py-2 whitespace-nowrap">
                            <span
                              className="inline-flex rounded-[2px] px-1.5 py-0.5 text-[11px] font-semibold whitespace-nowrap"
                              style={{ color: km.color, background: km.bg }}
                              title={r.reason?.headline || ''}
                            >
                              {km.label}
                            </span>
                            {r.diverge && (
                              <span
                                className="ml-1 inline-flex rounded-[2px] px-1.5 py-0.5 text-[11px] font-semibold whitespace-nowrap"
                                style={{ color: 'var(--warn)', background: 'var(--warn-bg)' }}
                                title={typeof r.diverge === 'string' ? r.diverge : '资金与价格背离'}
                              >
                                背离
                              </span>
                            )}
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </Panel>

          {/* Right Causal Detail Sheet */}
          <Panel className="space-y-5 lg:sticky lg:top-[76px] lg:max-h-[calc(100dvh-96px)] lg:overflow-y-auto">
            {!activeRow ? (
              <EmptyState ambient title="请选择左侧板块" description="点击任意板块查看催化理由、领涨股 5min 承接及近 30 日主力资金流。" />
            ) : (
              <>
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-tdline pb-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <ShuffleText
                      tag="h2"
                      text={activeRow.name}
                      triggerKey={activeRow.bk}
                      duration={0.28}
                      stagger={0.02}
                      className="font-display text-[19px] font-bold text-ink"
                    />
                    <StageBadge stage={activeRow.stage} sub={activeRow.sub} />
                    <MetricNumberGroup>
                      <span className="text-[12px] text-muted">
                        {activeRow.position || ''}
                        {activeRow.position ? ' · ' : ''}RS60{' '}
                        <MetricNumber value={activeRow.rs60} mode="number" digits={1} />
                        {' · '}强势股{' '}
                        <MetricNumber value={activeRow.strong_count ?? 0} mode="int" digits={0} />
                        {activeRow.heat?.count ? ` · 资讯 ${activeRow.heat.count} 条` : ''}
                      </span>
                    </MetricNumberGroup>
                  </div>
                  {activeRow.code && (
                    <button
                      type="button"
                      onClick={() => onOpenSector(activeRow.code!)}
                      className="editorial-btn inline-flex h-7 items-center gap-1 border border-line px-2.5 text-[12px] font-medium text-metric hover:border-ink hover:text-ink"
                    >
                      进入板块
                      <ArrowUpRight className="h-3.5 w-3.5" />
                    </button>
                  )}
                </div>

                {/* Causal Summary (Left-Bordered Archival Notice) */}
                {(() => {
                  const km = kindMeta(activeRow.reason?.kind);
                  const conf = activeRow.reason?.confidence || 'low';
                  const causes = activeRow.reason?.causes || [];
                  const noticeTone =
                    activeRow.reason?.kind === 'hard'
                      ? 'editorial-notice-up'
                      : activeRow.reason?.kind === 'soft'
                        ? 'editorial-notice-warn'
                        : activeRow.reason?.kind === 'headwind'
                          ? 'editorial-notice-down'
                          : '';
                  return (
                    <div className={`editorial-notice ${noticeTone} py-3`}>
                      <div>
                        <div className="text-[14px] font-semibold leading-relaxed text-ink">
                          {activeRow.reason?.headline || '以主力资金与板块趋势为主导'}
                        </div>
                        <div className="mt-2 flex flex-wrap items-center gap-2">
                          <span
                            className="rounded-[2px] px-1.5 py-0.5 text-[11px] font-semibold"
                            style={{ color: km.color, background: km.bg }}
                          >
                            {km.label}
                          </span>
                          <span className="text-[11.5px] text-muted">证据覆盖：{conf}</span>
                        </div>
                        {causes.length > 0 && (
                          <ul className="mt-2.5 list-disc space-y-1 pl-4 text-[12.5px] leading-relaxed text-metric">
                            {causes.map((c, i) => (
                              <li key={i}>
                                <b className="text-ink">{c.type}</b>：{c.text}
                              </li>
                            ))}
                          </ul>
                        )}
                      </div>
                    </div>
                  );
                })()}

                {/* Related News */}
                <div>
                  <div className="mb-2 text-[12.5px] font-semibold text-ink">
                    相关资讯（{activeRow.news?.length || 0}）
                    <span className="ml-2 text-[11.5px] font-normal text-muted">点击查看完整内容与来源</span>
                  </div>
                  {!activeRow.news?.length ? (
                    <p className="text-[12px] text-muted">
                      资讯库未命中该板块的明确催化，当前结论主要依据资金流与价格结构给出。
                    </p>
                  ) : (
                    <div className="divide-y divide-tdline border-y border-tdline">
                      {activeRow.news.map((h, i) => (
                        <button
                          key={i}
                          type="button"
                          onClick={() => setModalNews(h)}
                          className="flex w-full items-center gap-2.5 px-2 py-2 text-left text-[12.5px] transition-colors hover:bg-panel2/60"
                        >
                          <span
                            className="shrink-0 rounded-[2px] px-1.5 py-0.5 text-[10.5px] font-semibold"
                            style={
                              h.impact === '利多'
                                ? { color: 'var(--up)', background: 'var(--up-bg)' }
                                : h.impact === '利空'
                                  ? { color: 'var(--down)', background: 'var(--down-bg)' }
                                  : { color: 'var(--muted)', background: 'var(--panel2)' }
                            }
                          >
                            {h.impact || '—'}
                          </span>
                          <span className="flex-1 truncate font-medium text-ink">{h.title}</span>
                          <span className="shrink-0 text-[11px] text-muted">详情 ↗</span>
                        </button>
                      ))}
                    </div>
                  )}
                </div>

                {/* Leader Stocks + Interactive 5-Min Uptake Analysis */}
                <div>
                  <div className="mb-2 text-[12.5px] font-semibold text-ink">
                    板块强势股
                    <span className="ml-2 text-[11.5px] font-normal text-muted">
                      点选查看 5min 承接判定与分时结构
                    </span>
                  </div>
                  {staleLeaders && (
                    <p className="editorial-notice editorial-notice-warn mb-2.5 text-[12px]">
                      强势股为 {leadDate} 收盘快照（当日 screener 未产出），5min 承接已按同日对齐。
                    </p>
                  )}
                  {!activeRow.leaders?.length ? (
                    <p className="text-[12px] text-muted">当日 screener 未抓到该板块强势股</p>
                  ) : (
                    <div className="flex flex-wrap gap-1.5">
                      {activeRow.leaders.map((ld) => {
                        const sel = selectedLeader?.code === ld.code;
                        return (
                          <button
                            key={ld.code}
                            type="button"
                            onClick={() => setSelectedLeader(ld)}
                            className={`editorial-btn inline-flex items-center gap-1.5 border px-2.5 py-1 text-[12.5px] ${
                              sel
                                ? 'border-ink bg-action text-action-ink'
                                : 'border-line bg-transparent text-ink hover:border-ink'
                            }`}
                          >
                            <span className="font-semibold">{ld.name}</span>
                            <span className="text-[11px] opacity-75">{ld.code}</span>
                            <span className={`font-semibold tabular-nums ${sel ? '' : dirClass(ld.chg)}`}>
                              {fmtPct(ld.chg)}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  )}

                  {selectedLeader && (
                    <div className="mt-4 space-y-3 border-t border-line pt-4">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="text-[13.5px] font-semibold text-ink">
                          <ShuffleText
                            text={selectedLeader.name}
                            triggerKey={`${activeRow.bk}-${selectedLeader.code}`}
                            duration={0.28}
                            stagger={0.02}
                          />
                          <span className="ml-2 text-[11.5px] font-normal text-muted">
                            {selectedLeader.code} · {leadDate} 10:00 决策时点
                            {m5Q.data?.bars_used ? ` · 判定 ${m5Q.data.bars_used} 根` : ''}
                          </span>
                        </div>
                        <div className="flex items-center gap-1.5">
                          {onOpenAI && (
                            <button
                              type="button"
                              onClick={() => onOpenAI({ code: selectedLeader.code, name: selectedLeader.name })}
                              className="editorial-btn inline-flex h-7 items-center gap-1 border border-line bg-panel2/70 px-2.5 text-[11.5px] font-semibold text-ink hover:border-ink"
                            >
                              <BookOpen className="h-3 w-3 text-up" />
                              AI 研判
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => onOpenStock(selectedLeader.code)}
                            className="editorial-btn h-7 border border-line px-2.5 text-[11.5px] font-medium text-metric hover:border-ink hover:text-ink"
                          >
                            查看 K 线图 →
                          </button>
                        </div>
                      </div>

                      {m5Q.isLoading ? (
                        <LoadingBlock variant="chart" compact label="正在绘制 5min 承接判定…" />
                      ) : m5Q.isError ? (
                        <ErrorState
                          title="5min 承接判定失败"
                          message={m5Q.error instanceof Error ? m5Q.error.message : '请求异常'}
                          onRetry={() => void m5Q.refetch()}
                        />
                      ) : m5Q.data ? (
                        (() => {
                          const m5 = m5Q.data;
                          const mt = m5.metrics || {};
                          const bars = m5.bars || [];
                          const last = bars[bars.length - 1];
                          const closePct =
                            last && Number(m5.prev_close) > 0
                              ? (last.c / Number(m5.prev_close) - 1) * 100
                              : null;
                          return (
                            <div className="space-y-3">
                              <div className="text-[12.5px] text-metric">
                                {m5.label || '—'}
                                {closePct != null && (
                                  <>
                                    {' '}
                                    · 当日收盘{' '}
                                    <b className={dirClass(closePct)}>{fmtPct(closePct)}</b>
                                  </>
                                )}
                                {' · '}列表涨幅 {fmtPct(selectedLeader.chg)}
                              </div>

                              <KpiRibbon
                                columnsClass="grid-cols-2 sm:grid-cols-5"
                                items={[
                                  {
                                    label: '早盘涨幅',
                                    value: mt.early_ret,
                                    numeric: { value: mt.early_ret, mode: 'pct', digits: 2 },
                                  },
                                  {
                                    label: '开盘 vs 昨收',
                                    value: mt.open_gap,
                                    numeric: { value: mt.open_gap, mode: 'pct', digits: 2 },
                                  },
                                  {
                                    label: '10:00 vs 昨收',
                                    value: mt.pos_pc,
                                    numeric: { value: mt.pos_pc, mode: 'pct', digits: 2 },
                                  },
                                  {
                                    label: '最深回撤',
                                    value: mt.early_drop,
                                    numeric: { value: mt.early_drop, mode: 'number', digits: 2, suffix: '%' },
                                  },
                                  {
                                    label: '买盘量比',
                                    value: mt.up_dn,
                                    numeric: { value: mt.up_dn, mode: 'number', digits: 2 },
                                  },
                                ]}
                              />

                              {m5.reasons && m5.reasons.length > 0 && (
                                <ul className="list-disc space-y-0.5 pl-4 text-[12px] text-muted">
                                  {m5.reasons.map((rs, i) => (
                                    <li key={i}>{rs}</li>
                                  ))}
                                </ul>
                              )}

                              <div className="overflow-x-auto border-y border-tdline py-2">
                                <M5Chart
                                  bars={bars}
                                  prevClose={m5.prev_close}
                                  hangPrice={mt.hang_price}
                                />
                              </div>
                              {m5.error && <div className="text-[12px] text-warn">{m5.error}</div>}
                            </div>
                          );
                        })()
                      ) : null}
                    </div>
                  )}
                </div>

                {/* 30-Day Flow Chart */}
                <div>
                  <PanelHeader
                    title={`${activeRow.name} · 资金流历史`}
                    hint={flowHistQ.data?.note || '单位：亿元'}
                  />
                  {flowHistQ.isLoading ? (
                    <LoadingBlock variant="chart" compact label="正在绘制历史资金流…" className="h-[200px]" />
                  ) : flowHistQ.isError ? (
                    <ErrorState
                      title="资金流历史加载失败"
                      message={flowHistQ.error instanceof Error ? flowHistQ.error.message : '请稍后重试'}
                      onRetry={() => void flowHistQ.refetch()}
                    />
                  ) : flowChartOption ? (
                    <EChart option={flowChartOption} className="h-[200px]" />
                  ) : (
                    <EmptyState title="暂无该板块资金流历史" />
                  )}
                </div>
              </>
            )}
          </Panel>
        </div>
      )}

      {/* Related News Detail Modal */}
      <ModalShell
        open={Boolean(modalNews)}
        onClose={() => setModalNews(null)}
        title={modalNews?.title || '资讯详情'}
        maxWidthClass="max-w-[680px]"
      >
        {modalNews && (
          <div className="space-y-4 text-[13px]">
            <div className="flex flex-wrap gap-x-4 gap-y-1 border-b border-tdline pb-3 text-[12px] text-muted">
              {[
                ['影响', modalNews.impact],
                ['置信', modalNews.confidence],
                ['周期', modalNews.horizon],
                ['分类', modalNews.category_name],
                ['时间', modalNews.time],
                ['来源', modalNews.source],
              ]
                .filter(([, v]) => Boolean(v))
                .map(([k, v]) => (
                  <span key={k}>
                    {k} <b className="font-semibold text-ink">{v}</b>
                  </span>
                ))}
            </div>
            {[
              ['内容摘要', modalNews.summary],
              ['影响说明', modalNews.impact_note],
              ['传导逻辑', modalNews.logic],
              ['板块映射说明', modalNews.note],
            ]
              .filter(([, v]) => Boolean(v))
              .map(([k, v]) => (
                <div key={k} className="editorial-notice">
                  <div className="text-[12px] font-semibold text-ink">{k}</div>
                  <p className="mt-1 leading-relaxed text-metric">{v}</p>
                </div>
              ))}
            {modalNews.keywords && modalNews.keywords.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {modalNews.keywords.map((kw) => (
                  <span
                    key={kw}
                    className="rounded-[2px] border border-line px-2 py-0.5 text-[11.5px] text-muted"
                  >
                    {kw}
                  </span>
                ))}
              </div>
            )}
            {(() => {
              const srcs = (modalNews.sources || []).filter((x) => x && (x.url || x.title));
              if (!srcs.length && modalNews.url) {
                srcs.push({ title: modalNews.title, url: modalNews.url, time: modalNews.time });
              }
              if (!srcs.length) return null;
              return (
                <div className="border-t border-line pt-3">
                  <div className="mb-2 text-[12px] font-semibold text-ink">
                    原始来源（{srcs.length}）
                  </div>
                  <div className="divide-y divide-tdline border-y border-tdline">
                    {srcs.map((src, i) => {
                      const u = safeExternalUrl(src.url);
                      return (
                        <div key={i} className="py-2.5 text-[12px]">
                          {u ? (
                            <a
                              href={u}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex items-center gap-1 font-medium text-accent hover:underline"
                            >
                              {src.title || '查看原文'}
                              <ExternalLink className="h-3 w-3" />
                            </a>
                          ) : (
                            <div className="font-medium text-ink">{src.title || '原文'}</div>
                          )}
                          {src.time && <div className="mt-0.5 text-[11px] text-muted">{src.time}</div>}
                          {src.snippet && <p className="mt-1 text-metric">{src.snippet}</p>}
                        </div>
                      );
                    })}
                  </div>
                </div>
              );
            })()}
          </div>
        )}
      </ModalShell>
    </div>
  );
}
