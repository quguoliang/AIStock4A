import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { AlertTriangle, Lock, RefreshCw, Search } from 'lucide-react';
import { apiFetch } from '../lib/api';
import { shortDate, shortDateTime } from '../lib/format';
import { EmptyState, Panel } from '../components/ui';
import type { RiskManifest, RiskReport, RiskRow } from '../types/api';

const LEVELS: Record<RiskRow['level'], { label: string; color: string; bg: string }> = {
  high: { label: '高风险', color: 'var(--up)', bg: 'var(--up-bg)' },
  mid: { label: '中风险', color: 'var(--warn)', bg: 'var(--warn-bg)' },
  normal: { label: '未达中档', color: 'var(--down)', bg: 'var(--down-bg)' },
  unknown: { label: '待补资料', color: 'var(--muted)', bg: 'var(--panel2)' },
};

const GROUPS = [
  { key: 'all', label: '全部' },
  { key: 'held', label: '持仓' },
  { key: 'focus', label: '关注买点' },
  { key: 'move', label: '异动' },
] as const;

function hasGroup(r: RiskRow, g: string): boolean {
  return g === 'all' || r.sources.includes(g);
}

function isPrivacyOn(): boolean {
  try {
    return (
      localStorage.getItem('astock_holdings_privacy_v1') === '1' ||
      /[?&#]privacy=1/.test(window.location.href)
    );
  } catch {
    return true;
  }
}

export function RiskReviewPage({
  initialCode,
  onOpenStock,
}: {
  initialCode?: string;
  onOpenStock: (code: string) => void;
}) {
  const [locked, setLocked] = useState<boolean>(isPrivacyOn);
  const [selectedDay, setSelectedDay] = useState<string>('');
  const [group, setGroup] = useState<string>('all');
  const [needle, setNeedle] = useState('');
  const [filter, setFilter] = useState('');
  const [selectedCode, setSelectedCode] = useState(initialCode || '');

  useEffect(() => {
    if (initialCode) setSelectedCode(initialCode);
  }, [initialCode]);

  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === 'astock_holdings_privacy_v1' && isPrivacyOn()) setLocked(true);
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, []);

  const manifestQ = useQuery({
    queryKey: ['risk-manifest'],
    queryFn: () => apiFetch<RiskManifest>('/api/risk-review', { raw: true }),
    enabled: !locked,
    staleTime: 60_000,
  });

  const rawActiveDay = selectedDay || manifestQ.data?.latest || '';
  const activeDay = /^(preview|\d{4}-\d{2}-\d{2})$/.test(rawActiveDay) ? rawActiveDay : '';

  const reportQ = useQuery({
    queryKey: ['risk-report', activeDay],
    queryFn: () => apiFetch<RiskReport>(`/api/risk-review/${encodeURIComponent(activeDay)}`, { raw: true }),
    enabled: !locked && Boolean(activeDay),
    staleTime: 60_000,
  });

  const sortedRows = useMemo(() => {
    const rows = reportQ.data?.rows ? [...reportQ.data.rows] : [];
    return rows.sort(
      (a, b) =>
        Number(hasGroup(b, 'held')) - Number(hasGroup(a, 'held')) ||
        (b.score ?? -1) - (a.score ?? -1) ||
        b.coverage - a.coverage ||
        a.code.localeCompare(b.code),
    );
  }, [reportQ.data]);

  const filteredRows = useMemo(() => {
    const q = needle.trim().toLowerCase();
    return sortedRows.filter((r) => {
      if (!hasGroup(r, group)) return false;
      if (q && !(r.code + r.name).toLowerCase().includes(q)) return false;
      switch (filter) {
        case 'enough':
          return r.enough;
        case 'unknown':
          return !r.enough;
        case 'hit':
          return r.level === 'high' || r.level === 'mid';
        case 'zt_div':
          return Boolean(r.tail_risk?.hit);
        default:
          return !filter || r.level === filter;
      }
    });
  }, [sortedRows, group, needle, filter]);

  const missingRequestedCode = Boolean(
    selectedCode && !reportQ.isLoading && sortedRows.length > 0 && !sortedRows.some((r) => r.code === selectedCode),
  );

  const activeRow = useMemo(
    () =>
      selectedCode
        ? filteredRows.find((r) => r.code === selectedCode) ||
          (missingRequestedCode ? null : filteredRows[0] || null)
        : filteredRows[0] || null,
    [filteredRows, selectedCode, missingRequestedCode],
  );

  if (locked) {
    return (
      <div className="mx-auto max-w-[960px] px-4 py-12 md:px-7">
        <Panel className="text-center py-12">
          <Lock className="mx-auto h-8 w-8 text-muted" />
          <h2 className="mt-3 font-display text-[18px] font-bold text-ink">已开启持仓隐私保护</h2>
          <p className="mt-1.5 text-[13px] text-muted">
            查看个股风险评测会显示持仓名称与代码，请确认当前环境适合展示。
          </p>
          <button
            type="button"
            onClick={() => setLocked(false)}
            className="mt-5 h-9 rounded-[10px] bg-action px-5 text-[13px] font-semibold text-action-ink"
          >
            仅本次显示持仓与报告
          </button>
        </Panel>
      </div>
    );
  }

  const report = reportQ.data;
  const manifest = manifestQ.data;
  const highCnt = sortedRows.filter((r) => r.level === 'high').length;
  const midCnt = sortedRows.filter((r) => r.level === 'mid').length;
  const divCnt = sortedRows.filter((r) => r.tail_risk?.hit).length;
  const days = report?.preview ? ['preview'] : manifest?.days || [];

  return (
    <div className="mx-auto max-w-[1440px] space-y-4 px-3.5 py-4 md:px-7">
      {/* Top Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="text-[13px] text-metric">
          {report ? (
            <>
              <b className="font-semibold text-ink">
                {report.preview ? '首期预览' : '收盘评测'} · {report.day}
              </b>
              <span className="ml-3 text-muted">
                {sortedRows.length} 只标的 · <b className="text-up">{highCnt} 高风险</b> ·{' '}
                <b className="text-warn">{midCnt} 中风险</b>
                {divCnt > 0 && <b className="ml-1.5 text-up">· {divCnt} 涨停分歧/炸板</b>}
              </span>
            </>
          ) : (
            <span className="text-muted">正在读取评测记录…</span>
          )}
        </div>

        <div className="flex items-center gap-2">
          <select
            aria-label="评测日期"
            value={activeDay}
            disabled={!days.length}
            onChange={(e) => setSelectedDay(e.target.value)}
            className="h-9 rounded-[10px] border border-line bg-panel px-3 text-[12.5px] font-medium text-ink"
          >
            {days.map((d) => (
              <option key={d} value={d}>
                {d === 'preview' ? `${report?.day || ''} · 预览` : d}
              </option>
            ))}
          </select>
          <button
            type="button"
            onClick={() => {
              void manifestQ.refetch();
              void reportQ.refetch();
            }}
            className="inline-flex h-9 items-center gap-1.5 rounded-[10px] border border-line bg-panel px-3 text-[12.5px] font-medium text-metric hover:bg-panel2 hover:text-ink"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${reportQ.isFetching ? 'animate-spin' : ''}`} />
            刷新
          </button>
        </div>
      </div>

      {manifestQ.isError || reportQ.isError ? (
        <Panel>
          <EmptyState
            title="无法读取个股风险报告"
            description={
              (manifestQ.error || reportQ.error) instanceof Error
                ? (manifestQ.error || reportQ.error)!.message
                : '请使用管理员账号登录后刷新'
            }
          />
        </Panel>
      ) : !report ? (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-[380px_1fr]">
          <div className="desk-card h-[480px] animate-pulse bg-panel2/50" />
          <div className="desk-card h-[480px] animate-pulse bg-panel2/50" />
        </div>
      ) : (
        <>
          <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-[minmax(360px,0.85fr)_minmax(0,1.45fr)]">
            {/* Left Stock Risk Library */}
            <section className="desk-card overflow-hidden lg:sticky lg:top-[76px]">
              <nav className="grid grid-cols-4 border-b border-line px-2 pt-1" aria-label="股票来源">
                {GROUPS.map((g) => {
                  const active = group === g.key;
                  const cnt = sortedRows.filter((r) => hasGroup(r, g.key)).length;
                  return (
                    <button
                      key={g.key}
                      type="button"
                      onClick={() => setGroup(g.key)}
                      className={`border-b-2 py-2.5 text-[12.5px] transition-colors ${
                        active
                          ? 'border-action font-semibold text-ink'
                          : 'border-transparent font-medium text-muted hover:text-ink'
                      }`}
                    >
                      {g.label} <span className="text-[11px] opacity-75">{cnt}</span>
                    </button>
                  );
                })}
              </nav>

              <div className="flex items-center gap-2 p-3">
                <div className="relative flex-1">
                  <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
                  <input
                    type="search"
                    value={needle}
                    onChange={(e) => setNeedle(e.target.value)}
                    placeholder="搜索股票名称或代码"
                    className="h-9 w-full rounded-[9px] border border-line bg-panel2 pl-8 pr-2.5 text-[12.5px] text-ink outline-none focus:border-ink"
                  />
                </div>
                <select
                  aria-label="风险筛选"
                  value={filter}
                  onChange={(e) => setFilter(e.target.value)}
                  className="h-9 rounded-[9px] border border-line bg-panel2 px-2.5 text-[12px] text-ink"
                >
                  <option value="">全部状态</option>
                  <option value="hit">中高风险</option>
                  <option value="high">高风险</option>
                  <option value="zt_div">涨停分歧/炸板</option>
                  <option value="unknown">资料不全</option>
                  <option value="enough">资料较齐</option>
                </select>
              </div>

              <div className="grid grid-cols-[1.55fr_0.75fr_0.75fr_0.95fr] gap-2 bg-panel2 px-4 py-2 text-[11.5px] font-semibold text-muted">
                <span>标的 · {filteredRows.length} 只</span>
                <span className="text-right">风险分</span>
                <span className="text-right">完整度</span>
                <span className="text-right">状态</span>
              </div>

              <div className="max-h-[min(640px,calc(100dvh-310px))] overflow-y-auto divide-y divide-tdline">
                {filteredRows.length === 0 ? (
                  <EmptyState title="没有匹配的标的" description="试试切换分组或放宽筛选条件。" />
                ) : (
                  filteredRows.map((r) => {
                    const selected = activeRow?.code === r.code;
                    const lv = LEVELS[r.level];
                    return (
                      <button
                        key={r.code}
                        type="button"
                        onClick={() => setSelectedCode(r.code)}
                        className={`grid w-full grid-cols-[1.55fr_0.75fr_0.75fr_0.95fr] items-center gap-2 border-l-[3px] px-3.5 py-3 text-left transition-colors ${
                          selected
                            ? 'border-l-action bg-panel2/90'
                            : 'border-l-transparent hover:bg-panel2/50'
                        }`}
                      >
                        <div className="min-w-0">
                          <div className="truncate font-semibold text-ink text-[13.5px]">{r.name}</div>
                          <div className="mt-0.5 flex flex-wrap items-center gap-1 text-[11px] text-muted">
                            <span>{r.code}</span>
                            {hasGroup(r, 'held') && (
                              <span className="rounded bg-panel2 px-1 text-[10px] font-semibold text-accent">
                                持仓
                              </span>
                            )}
                            {r.tail_risk?.hit && (
                              <span
                                className="rounded px-1 text-[10px] font-semibold"
                                style={{ color: 'var(--up)', background: 'var(--up-bg)' }}
                              >
                                分歧/炸板
                              </span>
                            )}
                          </div>
                        </div>
                        <span
                          className="text-right font-display text-[16px] font-bold"
                          style={{ color: lv.color }}
                        >
                          {r.score ?? '—'}
                        </span>
                        <span className="text-right text-[12.5px] text-metric">{r.coverage}%</span>
                        <span className="text-right">
                          <span
                            className="inline-flex rounded-md px-1.5 py-0.5 text-[11px] font-semibold"
                            style={{ color: lv.color, background: lv.bg }}
                          >
                            {lv.label}
                          </span>
                        </span>
                      </button>
                    );
                  })
                )}
              </div>
            </section>

            {/* Right Detail Sheet */}
            <Panel>
              {missingRequestedCode ? (
                <EmptyState
                  title={`「${selectedCode}」当日暂无风险评测`}
                  description="当日个股风险评测仅覆盖持仓、关注买点与市场异动标的；可在左侧选择其他已评测标的或切换日期。"
                />
              ) : !activeRow ? (
                <EmptyState title="暂无评测记录" description="请选择左侧标的或切换历史报告日期。" />
              ) : (
                (() => {
                  const lv = LEVELS[activeRow.level];
                  const gaps = activeRow.categories.flatMap((c) => c.missing);
                  const groupedTriggers = new Map<string, RiskRow['reasons']>();
                  for (const t of activeRow.reasons) {
                    const list = groupedTriggers.get(t.category) || [];
                    list.push(t);
                    groupedTriggers.set(t.category, list);
                  }
                  const heldHist = (manifest?.held?.[activeRow.code] || []).filter(
                    (h) => h[0] <= report.day,
                  );
                  const trendList: [string, number | null, number][] = report.preview
                    ? []
                    : hasGroup(activeRow, 'held') && heldHist.length
                      ? heldHist
                      : [
                          [report.day, activeRow.score, activeRow.coverage],
                          ...(activeRow.prior
                            ? [[activeRow.prior.day, activeRow.prior.score, activeRow.prior.coverage] as [string, number | null, number]]
                            : []),
                        ];

                  return (
                    <div className="space-y-5">
                      {/* Header */}
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-baseline gap-2.5">
                          <h2 className="font-display text-[22px] font-bold tracking-[-0.025em] text-ink">
                            {activeRow.name}
                          </h2>
                          <span className="text-[12.5px] text-muted">{activeRow.code}</span>
                          {activeRow.close != null && (
                            <span className="text-[12.5px] text-muted">
                              收盘 ¥{activeRow.close.toFixed(2)}
                            </span>
                          )}
                          {activeRow.grade && (
                            <span className="rounded bg-panel2 px-1.5 py-0.5 text-[11px] font-semibold text-ink">
                              {activeRow.grade}档
                            </span>
                          )}
                          {activeRow.signal_date && (
                            <span className="text-[11.5px] text-muted">信号日 {activeRow.signal_date}</span>
                          )}
                          {(activeRow.sources || []).map((src) => (
                            <span
                              key={src}
                              className="rounded bg-panel2 px-1.5 py-0.5 text-[10.5px] text-metric"
                            >
                              {src === 'held' ? '持仓' : src === 'focus' ? '关注买点' : src === 'move' ? '异动' : src}
                            </span>
                          ))}
                        </div>
                        <button
                          type="button"
                          onClick={() => onOpenStock(activeRow.code)}
                          className="rounded-lg border border-line bg-panel2 px-3 py-1.5 text-[12px] font-medium text-metric hover:text-ink"
                        >
                          查看 K 线图 →
                        </button>
                      </div>

                      {/* Score Strip */}
                      <div className="flex flex-wrap items-center gap-6 border-y border-line py-4">
                        <div>
                          <div className="text-[11.5px] text-muted">已识别风险分</div>
                          <div className="mt-0.5 flex items-baseline gap-1">
                            <span
                              className="font-display text-[32px] font-bold leading-none tracking-[-0.04em]"
                              style={{ color: lv.color }}
                            >
                              {activeRow.score ?? '—'}
                            </span>
                            <span className="text-[13px] text-muted">/ 100</span>
                          </div>
                        </div>
                        <div>
                          <div className="text-[11.5px] text-muted">数据完整度</div>
                          <div className="mt-0.5 font-display text-[32px] font-bold leading-none tracking-[-0.04em] text-ink">
                            {activeRow.coverage}%
                          </div>
                        </div>
                        <div className="min-w-[180px] flex-1">
                          <div className="text-[15px] font-bold" style={{ color: lv.color }}>
                            {lv.label}
                            {!activeRow.enough && activeRow.level !== 'unknown' ? ' · 资料不全' : ''}
                          </div>
                          <p className="mt-0.5 text-[12.5px] text-muted">
                            {!activeRow.enough
                              ? '分数仅含已知信号，缺失资料可能影响判断。'
                              : '请结合触发原因与公告原文复核。'}
                          </p>
                        </div>
                      </div>

                      {/* Tail Risk Banner */}
                      {activeRow.tail_risk?.hit && (
                        <div
                          className="rounded-xl border p-3.5 space-y-2"
                          style={{
                            borderColor: 'color-mix(in srgb, var(--up) 38%, transparent)',
                            background: 'var(--up-wash)',
                          }}
                        >
                          <div className="flex items-center gap-2 text-[13px] font-bold text-up">
                            <AlertTriangle className="h-4 w-4 shrink-0" />
                            极端尾部风险警示 · 近 3 日涨停后放量分歧 / 炸板
                          </div>
                          <div className="flex flex-wrap gap-1.5">
                            {(activeRow.tail_risk.tags || []).map((t) => (
                              <span
                                key={t}
                                className="rounded px-2 py-0.5 text-[11.5px] font-semibold"
                                style={{ color: 'var(--up)', background: 'var(--up-bg)' }}
                              >
                                {t}
                              </span>
                            ))}
                          </div>
                          <p className="text-[12px] leading-relaxed text-muted">
                            全市场跨周期验证：该形态未来 20 日连跌停风险显著偏高，建议谨慎追高或跳过；本项为独立观察警示，不改变原五维风险分口径。
                          </p>
                        </div>
                      )}

                      {/* Triggered Reasons */}
                      <div>
                        <h3 className="mb-2.5 font-display text-[14.5px] font-bold text-ink">触发原因</h3>
                        {activeRow.reasons.length === 0 ? (
                          <div className="rounded-xl bg-panel2 px-3.5 py-2.5 text-[12.5px] text-muted">
                            已有资料未触发评分项，请同时核对缺失资料。
                          </div>
                        ) : (
                          <div className="space-y-2">
                            {[...groupedTriggers.entries()].map(([cat, items]) => (
                              <div
                                key={cat}
                                className="grid grid-cols-[72px_1fr] gap-2 rounded-xl bg-panel2 px-3.5 py-2.5 text-[13px]"
                              >
                                <strong className="font-semibold text-warn">{cat}</strong>
                                <div className="flex flex-wrap gap-x-4 gap-y-1">
                                  {items.map((t, i) => (
                                    <span key={i} className="text-metric">
                                      {t.name} <b className="text-ink">{t.value}</b>{' '}
                                      <small className="text-[11.5px] text-muted">{t.rule}</small>
                                    </span>
                                  ))}
                                </div>
                              </div>
                            ))}
                          </div>
                        )}
                        {gaps.length > 0 && (
                          <p className="mt-2 text-[12px] text-warn">缺少：{gaps.join('、')}</p>
                        )}
                      </div>

                      {/* 5-Dimension Risk Meters */}
                      <div>
                        <div className="mb-2 flex items-center justify-between">
                          <h3 className="font-display text-[14.5px] font-bold text-ink">五维风险</h3>
                          <span className="text-[11.5px] text-muted">展开查看数据及来源</span>
                        </div>
                        <div className="divide-y divide-tdline border-t border-tdline">
                          {activeRow.categories.map((g) => (
                            <details key={g.label} className="py-3 text-[13px]">
                              <summary className="grid cursor-pointer list-none grid-cols-[minmax(84px,136px)_1fr_58px_72px] items-center gap-3">
                                <b className="font-semibold text-ink">{g.label}</b>
                                <div className="flex h-2 gap-1">
                                  {[0, 5, 10, 15].map((th) => {
                                    const bg =
                                      g.score === null
                                        ? 'repeating-linear-gradient(120deg, var(--track) 0 3px, var(--panel) 3px 5px)'
                                        : g.score > th
                                          ? g.score === 20
                                            ? 'var(--up)'
                                            : 'var(--warn)'
                                          : 'var(--track)';
                                    return <span key={th} className="flex-1 rounded-[3px]" style={{ background: bg }} />;
                                  })}
                                </div>
                                <strong className="text-right text-ink">{g.score ?? '—'} / 20</strong>
                                <span className="text-right text-[11.5px] text-muted">完整 {g.coverage}%</span>
                              </summary>
                              <div className="mt-2.5 space-y-1 rounded-lg bg-panel2 p-3 text-[12.5px] text-metric">
                                <div>{g.observations.join('　') || '无异常记录'}</div>
                                {g.missing.length > 0 && (
                                  <div className="text-warn">缺少：{g.missing.join('、')}</div>
                                )}
                                <div className="text-[11.5px] text-muted">{g.source}</div>
                              </div>
                            </details>
                          ))}
                        </div>
                      </div>

                      {activeRow.context.length > 0 && (
                        <div>
                          <div className="mb-2 flex items-center justify-between">
                            <h3 className="font-display text-[14.5px] font-bold text-ink">定价与资讯背景</h3>
                            <span className="text-[11.5px] text-muted">不计分</span>
                          </div>
                          <div className="rounded-xl bg-panel2 p-3.5 text-[12.5px] leading-relaxed text-metric space-y-1">
                            {activeRow.context.map((c, i) => (
                              <div key={i}>{c}</div>
                            ))}
                          </div>
                        </div>
                      )}

                      {/* Historical Trend */}
                      <div>
                        <div className="mb-2 flex items-center justify-between">
                          <h3 className="font-display text-[14.5px] font-bold text-ink">
                            {hasGroup(activeRow, 'held') ? '持仓风险跟踪' : '评测记录'}
                          </h3>
                          <span className="text-[11.5px] text-muted">点击切换历史报告</span>
                        </div>
                        {report.preview ? (
                          <div className="rounded-xl bg-panel2 p-3 text-[12.5px] text-muted">
                            首期预览不进入正式历史。正式报告从当日盘后开始保存。
                          </div>
                        ) : (
                          <div className="flex gap-2 overflow-x-auto pb-1">
                            {trendList.map(([d, sc, cov]) => {
                              const active = d === report.day;
                              return (
                                <button
                                  key={d}
                                  type="button"
                                  onClick={() => setSelectedDay(d)}
                                  className={`shrink-0 rounded-xl border px-3.5 py-2 text-left transition-colors ${
                                    active
                                      ? 'border-action bg-panel2 font-semibold'
                                      : 'border-line bg-panel hover:bg-panel2'
                                  }`}
                                >
                                  <div className="text-[11.5px] text-muted">{shortDate(d)}</div>
                                  <div className="font-display text-[16px] font-bold text-ink">
                                    {sc ?? '—'} 分
                                  </div>
                                  <div className="text-[11px] text-muted">完整 {cov}%</div>
                                </button>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })()
              )}
            </Panel>
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <details className="desk-card px-5 py-3.5 text-[12.5px]">
              <summary className="cursor-pointer font-semibold text-metric">评分口径与数据限制</summary>
              <p className="mt-2.5 leading-relaxed text-muted">
                筹码、情绪、基本面、事件和位置各最多 20 分。30 分起为中风险，60 分起为高风险。独立尾部风险警示「近 3 日涨停后放量分歧 / 炸板」仅作标红复核提示，不计入原五维风险分。
              </p>
            </details>
            <details className="desk-card px-5 py-3.5 text-[12.5px]">
              <summary className="cursor-pointer font-semibold text-metric">
                飞书风险摘要 · {manifest?.delivery ? '已启用' : '仅预览'} · 生成于{' '}
                {shortDateTime(report.generated)}
              </summary>
              <div className="mt-2.5 space-y-1.5 text-muted">
                {report.digest.length ? (
                  report.digest.map((msg, i) => <p key={i}>{msg}</p>)
                ) : (
                  <p>本期没有首次进入高风险区间的持仓。</p>
                )}
              </div>
            </details>
          </div>
        </>
      )}
    </div>
  );
}
