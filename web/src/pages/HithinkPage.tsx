import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ExternalLink, RefreshCw, Search } from 'lucide-react';
import { apiFetch } from '../lib/api';
import { dirClass, fmtBillion, fmtNum, fmtPct, safeExternalUrl } from '../lib/format';
import { EmptyState, Panel, PanelHeader, SegmentedControl, useToast } from '../components/ui';
import type {
  HithinkConceptListResponse,
  HithinkConceptStocksResponse,
  HithinkDeptResponse,
  HithinkDtInstResponse,
  HithinkDtResponse,
  HithinkHotResponse,
  HithinkStatusResponse,
  HithinkTopicsResponse,
} from '../types/api';

type SubTab = 'hot' | 'dt' | 'concept' | 'topic';

function thsToCode(ths?: string): string {
  const s = String(ths || '').trim();
  if (!s) return '';
  const up = s.toUpperCase();
  const p = up.split('.');
  if (p.length === 2 && (p[1] === 'SH' || p[1] === 'SZ' || p[1] === 'BJ')) {
    return `${p[1].toLowerCase()}${p[0]}`;
  }
  return up.endsWith('.TI') ? up : up.toLowerCase();
}

function wanToYi(v?: number | null): string {
  if (v == null || Number.isNaN(Number(v))) return '—';
  return `${(Number(v) / 1e4).toFixed(2)}亿`;
}

export function HithinkPage({ onOpenStock }: { onOpenStock: (code: string) => void }) {
  const qc = useQueryClient();
  const { toast } = useToast();

  const [sub, setSub] = useState<SubTab>('hot');

  // Hot subtab
  const [hotKind, setHotKind] = useState<'hot' | 'skyrocket'>('hot');
  const [hotPeriod, setHotPeriod] = useState<'day' | 'hour'>('day');

  // Dragon-Tiger subtab
  const [dtType, setDtType] = useState<'all' | 'org' | 'hot_money'>('all');
  const [dtSelection, setDtSelection] = useState<{ code: string; name: string; date: string } | null>(null);
  const [deptId, setDeptId] = useState<string>('');

  // Concept subtab
  const [conceptTag, setConceptTag] = useState<'cn_concept' | 'industry' | 'region' | 'tszs'>('cn_concept');
  const [conceptInput, setConceptInput] = useState('');
  const [conceptQ, setConceptQ] = useState('');
  const [selectedConcept, setSelectedConcept] = useState<{ thscode: string; name: string } | null>(null);

  // Queries
  const hotQuery = useQuery({
    queryKey: ['hithink-hot', hotKind, hotPeriod],
    queryFn: () =>
      apiFetch<HithinkHotResponse>(`/api/hithink/hot?kind=${hotKind}&period=${hotPeriod}&limit=60`),
    enabled: sub === 'hot',
    staleTime: 60_000,
  });

  const dtQuery = useQuery({
    queryKey: ['hithink-dt', dtType],
    queryFn: () => apiFetch<HithinkDtResponse>(`/api/hithink/dragon-tiger?board_type=${dtType}`),
    enabled: sub === 'dt',
    staleTime: 120_000,
  });

  const dtInstQuery = useQuery({
    queryKey: ['hithink-dt-inst', dtSelection?.code, dtSelection?.date],
    queryFn: () =>
      apiFetch<HithinkDtInstResponse>(
        `/api/hithink/dragon-tiger/stock/${encodeURIComponent(dtSelection!.code)}${
          dtSelection?.date ? `?date=${encodeURIComponent(dtSelection.date)}` : ''
        }`,
      ),
    enabled: sub === 'dt' && Boolean(dtSelection?.code) && !deptId,
    staleTime: 120_000,
  });

  const deptQuery = useQuery({
    queryKey: ['hithink-dept', deptId],
    queryFn: () =>
      apiFetch<HithinkDeptResponse>(`/api/hithink/department/${encodeURIComponent(deptId)}?size=20`),
    enabled: sub === 'dt' && Boolean(deptId),
    staleTime: 120_000,
  });

  const conceptsQuery = useQuery({
    queryKey: ['hithink-concepts', conceptTag, conceptQ],
    queryFn: () =>
      apiFetch<HithinkConceptListResponse>(
        `/api/hithink/concepts?tag=${conceptTag}&q=${encodeURIComponent(conceptQ)}&limit=80&with_quote=1`,
      ),
    enabled: sub === 'concept',
    staleTime: 120_000,
  });

  const conceptStocksQuery = useQuery({
    queryKey: ['hithink-concept-stocks', selectedConcept?.thscode],
    queryFn: () =>
      apiFetch<HithinkConceptStocksResponse>(
        `/api/hithink/concepts/${encodeURIComponent(selectedConcept!.thscode)}/stocks?with_quote=1`,
      ),
    enabled: sub === 'concept' && Boolean(selectedConcept?.thscode),
    staleTime: 120_000,
  });

  const topicsQuery = useQuery({
    queryKey: ['hithink-topics'],
    queryFn: () => apiFetch<HithinkTopicsResponse>('/api/hithink/topics?limit=10'),
    enabled: sub === 'topic',
    staleTime: 180_000,
  });

  const statusQuery = useQuery({
    queryKey: ['hithink-status'],
    queryFn: () => apiFetch<HithinkStatusResponse>('/api/hithink/status'),
    enabled: sub === 'topic',
    staleTime: 60_000,
  });

  const syncCalMut = useMutation({
    mutationFn: () =>
      apiFetch<{ coverage?: string[]; holidays?: number }>('/api/hithink/calendar/sync', {
        method: 'POST',
      }),
    onSuccess: (r) => {
      toast(`已同步交易日历 ${r?.coverage ? r.coverage.join('~') : ''}（休市 ${r?.holidays ?? 0} 天）`);
      void qc.invalidateQueries({ queryKey: ['hithink-status'] });
    },
    onError: (e) => toast(e instanceof Error ? `同步失败：${e.message}` : '同步失败', true),
  });

  return (
    <div className="mx-auto max-w-[1640px] space-y-4 px-3.5 py-4 md:px-7">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <SegmentedControl
          value={sub}
          onChange={setSub}
          options={[
            { value: 'hot', label: '热股 / 飙升榜' },
            { value: 'dt', label: '龙虎榜 / 游资' },
            { value: 'concept', label: '同花顺板块' },
            { value: 'topic', label: '专题与状态' },
          ]}
        />
        <span className="text-[12px] text-muted">独立同花顺扩展口径，不混入本地申万二级板块</span>
      </div>

      {/* Subtab 1: Hot */}
      {sub === 'hot' && (
        <Panel>
          <div className="mb-3 flex flex-wrap items-center gap-2">
            <SegmentedControl
              value={hotKind}
              onChange={setHotKind}
              options={[
                { value: 'hot', label: '热股榜' },
                { value: 'skyrocket', label: '飙升榜' },
              ]}
            />
            <SegmentedControl
              value={hotPeriod}
              onChange={setHotPeriod}
              options={[
                { value: 'day', label: '日榜' },
                { value: 'hour', label: '小时榜' },
              ]}
            />
            <button
              type="button"
              onClick={() => void hotQuery.refetch()}
              className="ml-auto inline-flex h-8 items-center gap-1.5 rounded-lg border border-line bg-panel2 px-3 text-[12px] font-medium text-metric hover:text-ink"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${hotQuery.isFetching ? 'animate-spin' : ''}`} />
              刷新
            </button>
          </div>

          {hotQuery.isLoading ? (
            <div className="py-10 text-center text-[12.5px] text-muted">加载热榜中…</div>
          ) : hotQuery.isError ? (
            <EmptyState title="热榜加载失败" description={hotQuery.error instanceof Error ? hotQuery.error.message : ''} />
          ) : hotQuery.data?.available === false ? (
            <EmptyState title="同花顺接口未配置" description={hotQuery.data.reason || '请在系统设置中配置同花顺 API Key。'} />
          ) : hotQuery.data?.error ? (
            <EmptyState title="热榜请求失败" description={hotQuery.data.error} />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[560px] border-collapse text-[13px]">
                <thead className="bg-panel2 text-[11.5px] font-semibold text-muted">
                  <tr>
                    <th className="rounded-l-lg px-3 py-2 text-right">排名</th>
                    <th className="px-3 py-2 text-left">代码</th>
                    <th className="px-3 py-2 text-left">名称</th>
                    <th className="px-3 py-2 text-right">排名变化</th>
                    <th className="px-3 py-2 text-right">热度</th>
                    <th className="rounded-r-lg px-3 py-2 text-left">更新时间</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-tdline">
                  {(hotQuery.data?.items || []).map((r) => (
                    <tr
                      key={`${r.rank}-${r.code}`}
                      onClick={() => onOpenStock(thsToCode(r.code))}
                      className="cursor-pointer transition-colors hover:bg-panel2/70"
                    >
                      <td className="px-3 py-2.5 text-right font-display font-bold text-ink">#{r.rank}</td>
                      <td className="px-3 py-2.5 text-[12px] text-muted">{r.code}</td>
                      <td className="px-3 py-2.5 font-semibold text-ink">{r.name}</td>
                      <td className={`px-3 py-2.5 text-right font-semibold ${dirClass(r.rank_change)}`}>
                        {r.rank_change != null
                          ? `${r.rank_change > 0 ? '↑' : r.rank_change < 0 ? '↓' : ''}${Math.abs(r.rank_change)}`
                          : '—'}
                      </td>
                      <td className="px-3 py-2.5 text-right text-metric">{r.heat ?? '—'}</td>
                      <td className="px-3 py-2.5 text-[11.5px] text-muted">{r.updated_at || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Panel>
      )}

      {/* Subtab 2: Dragon-Tiger */}
      {sub === 'dt' && (
        <div className="grid grid-cols-1 items-start gap-4 xl:grid-cols-[minmax(0,1.25fr)_minmax(340px,0.85fr)]">
          <Panel>
            <div className="mb-3 flex flex-wrap items-center gap-2">
              <SegmentedControl
                value={dtType}
                onChange={setDtType}
                options={[
                  { value: 'all', label: '全部' },
                  { value: 'org', label: '机构榜' },
                  { value: 'hot_money', label: '游资榜' },
                ]}
              />
              {dtQuery.data?.trade_date && (
                <span className="ml-auto rounded-md bg-panel2 px-2.5 py-1 text-[11.5px] text-muted">
                  交易日 {dtQuery.data.trade_date}
                </span>
              )}
            </div>

            {dtQuery.isLoading ? (
              <div className="py-10 text-center text-[12.5px] text-muted">加载龙虎榜…</div>
            ) : dtQuery.isError ? (
              <EmptyState title="龙虎榜加载失败" description={dtQuery.error instanceof Error ? dtQuery.error.message : ''} />
            ) : dtQuery.data?.available === false ? (
              <EmptyState title="同花顺接口未配置" description={dtQuery.data.reason || '未配置 API Key'} />
            ) : dtQuery.data?.error ? (
              <EmptyState title="龙虎榜请求失败" description={dtQuery.data.error} />
            ) : dtType === 'hot_money' ? (
              <div className="space-y-2.5">
                {(dtQuery.data?.hot_money_items || []).length === 0 ? (
                  <EmptyState title="暂无游资榜记录" />
                ) : (
                  (dtQuery.data?.hot_money_items || []).map((hm, idx) => (
                    <div key={`${hm.name}-${idx}`} className="rounded-xl border border-line bg-panel2 p-3.5">
                      <div className="flex items-center justify-between text-[13px]">
                        <b className="text-ink">{hm.name}</b>
                        <span className={`font-semibold ${dirClass(hm.buying)}`}>
                          合计净买 {fmtBillion(hm.buying)}
                        </span>
                      </div>
                      <div className="mt-2 flex flex-wrap gap-2 text-[12px]">
                        {(hm.rows || []).map((r, ri) => {
                          const code = thsToCode(r.thscode);
                          const val = r.hot_money_item_net_value ?? r.net_value;
                          return (
                            <button
                              key={`${code}-${ri}`}
                              type="button"
                              onClick={() => {
                                setDeptId('');
                                setDtSelection({ code, name: r.name, date: dtQuery.data?.trade_date || '' });
                              }}
                              className="rounded-md border border-line bg-panel px-2 py-1 text-ink hover:border-accent"
                            >
                              {r.name}{' '}
                              <span className={`font-semibold ${dirClass(val)}`}>{fmtBillion(val)}</span>
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  ))
                )}
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[640px] border-collapse text-[12.5px]">
                  <thead className="bg-panel2 text-[11.5px] font-semibold text-muted">
                    <tr>
                      <th className="rounded-l-lg px-2.5 py-2 text-left">代码</th>
                      <th className="px-2.5 py-2 text-left">名称</th>
                      <th className="px-2.5 py-2 text-right">涨跌</th>
                      <th className="px-2.5 py-2 text-right">净买入</th>
                      <th className="px-2.5 py-2 text-right">机构净买</th>
                      <th className="px-2.5 py-2 text-right">人气</th>
                      <th className="rounded-r-lg px-2.5 py-2 text-left">上榜/涨停原因</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-tdline">
                    {(dtQuery.data?.stock_items || []).map((r, idx) => {
                      const code = thsToCode(r.thscode);
                      const chgPct = r.change != null ? r.change * 100 : null;
                      return (
                        <tr
                          key={`${code}-${idx}`}
                          onClick={() => {
                            setDeptId('');
                            setDtSelection({ code, name: r.name, date: dtQuery.data?.trade_date || '' });
                          }}
                          className="cursor-pointer transition-colors hover:bg-panel2/70"
                        >
                          <td className="px-2.5 py-2 text-muted">{r.ticker || code}</td>
                          <td className="px-2.5 py-2 font-semibold text-ink whitespace-nowrap">
                            {r.name}
                            {r.range_days === 3 && (
                              <span className="ml-1 rounded bg-panel2 px-1 py-0.5 text-[10px] text-muted">3日</span>
                            )}
                          </td>
                          <td className={`px-2.5 py-2 text-right font-semibold ${dirClass(chgPct)}`}>
                            {fmtPct(chgPct)}
                          </td>
                          <td className={`px-2.5 py-2 text-right font-semibold ${dirClass(r.net_value)}`}>
                            {fmtBillion(r.net_value)}
                          </td>
                          <td className={`px-2.5 py-2 text-right ${dirClass(r.org_net_value)}`}>
                            {fmtBillion(r.org_net_value)}
                          </td>
                          <td className="px-2.5 py-2 text-right text-muted">
                            {r.hot_rank ? `#${r.hot_rank}` : '—'}
                          </td>
                          <td className="max-w-[220px] px-2.5 py-2 text-[11.5px] text-metric">
                            {r.limit_reason || '—'}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>

          <Panel className="xl:sticky xl:top-[76px]">
            {deptId ? (
              deptQuery.isLoading ? (
                <div className="py-10 text-center text-[12.5px] text-muted">加载营业部战绩…</div>
              ) : deptQuery.isError ? (
                <EmptyState
                  title="营业部战绩加载失败"
                  description={deptQuery.error instanceof Error ? deptQuery.error.message : '请求异常'}
                />
              ) : (deptQuery.data as { available?: boolean; reason?: string; error?: string } | undefined)?.available === false ? (
                <EmptyState
                  title="同花顺接口未配置"
                  description={(deptQuery.data as { reason?: string }).reason || '未配置 API Key'}
                />
              ) : (deptQuery.data?.classic as { error?: string } | undefined)?.error ||
                (deptQuery.data?.history as { error?: string } | undefined)?.error ? (
                <EmptyState
                  title="营业部查询返回异常"
                  description={
                    (deptQuery.data?.classic as { error?: string } | undefined)?.error ||
                    (deptQuery.data?.history as { error?: string } | undefined)?.error ||
                    ''
                  }
                />
              ) : (
                <div className="space-y-3">
                  <div className="flex items-center justify-between gap-2">
                    <h3 className="font-display text-[15px] font-bold text-ink">
                      {deptQuery.data?.classic?.department_name || deptId}
                    </h3>
                    {dtSelection && (
                      <button
                        type="button"
                        onClick={() => setDeptId('')}
                        className="text-[12px] text-accent hover:underline"
                      >
                        ← 返回席位
                      </button>
                    )}
                  </div>
                  {deptQuery.data?.classic?.classic_record && (
                    <div
                      className="rounded-xl border px-3 py-2.5 text-[12.5px]"
                      style={{ color: 'var(--warn)', background: 'var(--warn-bg)', borderColor: 'color-mix(in srgb, var(--warn) 30%, transparent)' }}
                    >
                      代表战绩：
                      <button
                        type="button"
                        onClick={() => onOpenStock(thsToCode(deptQuery.data!.classic!.classic_record!.thscode))}
                        className="font-semibold underline"
                      >
                        {deptQuery.data.classic.classic_record.name}
                      </button>
                      （{deptQuery.data.classic.classic_record.board_pattern}）
                    </div>
                  )}
                  <div className="overflow-x-auto">
                    <table className="w-full border-collapse text-[12px]">
                      <thead className="bg-panel2 text-[11px] text-muted">
                        <tr>
                          <th className="px-2 py-1.5 text-left">日期</th>
                          <th className="px-2 py-1.5 text-left">股票</th>
                          <th className="px-2 py-1.5 text-right">涨跌</th>
                          <th className="px-2 py-1.5 text-right">净买入</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-tdline">
                        {(deptQuery.data?.history?.item || []).map((h, i) => {
                          const cp = h.change_ratio != null ? h.change_ratio * 100 : null;
                          return (
                            <tr
                              key={i}
                              onClick={() => onOpenStock(thsToCode(h.thscode))}
                              className="cursor-pointer hover:bg-panel2"
                            >
                              <td className="px-2 py-1.5 text-muted">{h.trade_date}</td>
                              <td className="px-2 py-1.5 font-medium text-ink">{h.name || h.thscode}</td>
                              <td className={`px-2 py-1.5 text-right ${dirClass(cp)}`}>{fmtPct(cp)}</td>
                              <td className={`px-2 py-1.5 text-right ${dirClass(h.net_buy_amount)}`}>
                                {fmtBillion(h.net_buy_amount)}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </div>
              )
            ) : dtSelection ? (
              dtInstQuery.isLoading ? (
                <div className="py-10 text-center text-[12.5px] text-muted">
                  加载 {dtSelection.name} 机构与营业部明细…
                </div>
              ) : dtInstQuery.isError ? (
                <EmptyState
                  title="席位明细加载失败"
                  description={dtInstQuery.error instanceof Error ? dtInstQuery.error.message : '请求异常'}
                />
              ) : (dtInstQuery.data as { available?: boolean; reason?: string } | undefined)?.available === false ? (
                <EmptyState
                  title="同花顺接口未配置"
                  description={(dtInstQuery.data as { reason?: string }).reason || '未配置 API Key'}
                />
              ) : dtInstQuery.data?.error ? (
                <EmptyState title="席位明细异常" description={dtInstQuery.data.error} />
              ) : (
                <div className="space-y-3">
                  <div className="flex items-center justify-between gap-2">
                    <h3 className="font-display text-[15px] font-bold text-ink">
                      {dtSelection.name}（{dtSelection.code}）· 席位
                    </h3>
                    <button
                      type="button"
                      onClick={() => onOpenStock(dtSelection.code)}
                      className="rounded-lg border border-line bg-panel2 px-2.5 py-1 text-[12px] text-metric hover:text-ink"
                    >
                      看 K 线 →
                    </button>
                  </div>
                  {!(dtInstQuery.data?.items || []).length ? (
                    <p className="text-[12.5px] text-muted">暂无营业部明细</p>
                  ) : (
                    (dtInstQuery.data?.items || []).map((it, idx) => (
                      <div key={idx} className="rounded-xl border border-line bg-panel2 p-3 text-[12.5px] space-y-2">
                        <div>
                          <b className="text-ink">{it.range_days || 1}日榜</b> · 机构 {it.org_buy_num || 0} 买 /{' '}
                          {it.org_sell_num || 0} 卖 · 机构净额{' '}
                          <span className={`font-semibold ${dirClass(it.org_net_value)}`}>
                            {fmtBillion(it.org_net_value)}
                          </span>
                        </div>
                        {[
                          ['买入营业部（点选查战绩）', it.buy_departments],
                          ['卖出营业部（点选查战绩）', it.sell_departments],
                        ].map(([lbl, deps]) => (
                          <div key={lbl as string}>
                            <div className="text-[11px] text-muted">{lbl as string}</div>
                            <div className="mt-1 space-y-1">
                              {((deps as { department_id: string; name?: string }[]) || []).length === 0 ? (
                                <span className="text-muted">—</span>
                              ) : (
                                ((deps as { department_id?: string; name?: string }[]) || []).map((dp, di) =>
                                  dp.department_id ? (
                                    <button
                                      key={`${dp.department_id}-${di}`}
                                      type="button"
                                      onClick={() => setDeptId(dp.department_id!)}
                                      className="block text-left text-[12px] text-ink hover:text-accent hover:underline"
                                    >
                                      {dp.name || dp.department_id}
                                    </button>
                                  ) : (
                                    <div key={`anon-${di}`} className="text-[12px] text-muted">
                                      {dp.name || '机构专用'}
                                    </div>
                                  ),
                                )
                              )}
                            </div>
                          </div>
                        ))}
                      </div>
                    ))
                  )}
                </div>
              )
            ) : (
              <EmptyState
                title="龙虎榜席位详情"
                description="点击左侧股票查看机构/营业部明细，再点营业部可查代表战绩与历史上榜记录。"
              />
            )}
          </Panel>
        </div>
      )}

      {/* Subtab 3: Concepts */}
      {sub === 'concept' && (
        <div className="grid grid-cols-1 items-start gap-4 xl:grid-cols-[minmax(0,1.15fr)_minmax(340px,0.85fr)]">
          <Panel>
            <div className="mb-3 flex flex-wrap items-center gap-2">
              <SegmentedControl
                value={conceptTag}
                onChange={setConceptTag}
                options={[
                  { value: 'cn_concept', label: '概念' },
                  { value: 'industry', label: '行业' },
                  { value: 'region', label: '地域' },
                  { value: 'tszs', label: '特色' },
                ]}
              />
              <form
                className="ml-auto flex items-center gap-1.5"
                onSubmit={(e) => {
                  e.preventDefault();
                  setConceptQ(conceptInput.trim());
                }}
              >
                <div className="relative">
                  <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
                  <input
                    value={conceptInput}
                    onChange={(e) => setConceptInput(e.target.value)}
                    placeholder="过滤名称 / 代码"
                    className="h-8 w-40 rounded-lg border border-line bg-panel2 pl-8 pr-2 text-[12px] text-ink outline-none focus:border-ink"
                  />
                </div>
                <button
                  type="submit"
                  className="h-8 rounded-lg border border-line bg-panel px-2.5 text-[12px] font-medium text-ink hover:bg-panel2"
                >
                  查
                </button>
              </form>
            </div>

            {conceptsQuery.isLoading ? (
              <div className="py-10 text-center text-[12.5px] text-muted">加载同花顺板块…</div>
            ) : conceptsQuery.isError ? (
              <EmptyState title="板块加载失败" description={conceptsQuery.error instanceof Error ? conceptsQuery.error.message : ''} />
            ) : conceptsQuery.data?.available === false ? (
              <EmptyState title="同花顺接口未配置" description={conceptsQuery.data.reason || '未配置 API Key'} />
            ) : conceptsQuery.data?.error ? (
              <EmptyState title="板块接口返回异常" description={conceptsQuery.data.error} />
            ) : (
              <>
                <div className="mb-2 text-[11.5px] text-muted">
                  共 {conceptsQuery.data?.total || 0} 个（对前 {conceptsQuery.data?.quoted || 0} 个拉取实时涨跌并排序）
                </div>
                <div className="overflow-x-auto max-h-[560px]">
                  <table className="w-full border-collapse text-[12.5px]">
                    <thead className="sticky top-0 bg-panel2 text-[11.5px] text-muted">
                      <tr>
                        <th className="px-2.5 py-2 text-left">代码</th>
                        <th className="px-2.5 py-2 text-left">名称</th>
                        <th className="px-2.5 py-2 text-right">最新</th>
                        <th className="px-2.5 py-2 text-right">涨跌</th>
                        <th className="px-2.5 py-2 text-right">成交额</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-tdline">
                      {(conceptsQuery.data?.items || []).map((r) => (
                        <tr
                          key={r.thscode}
                          onClick={() => setSelectedConcept({ thscode: r.thscode, name: r.name })}
                          className={`cursor-pointer hover:bg-panel2/70 ${
                            selectedConcept?.thscode === r.thscode ? 'bg-panel2' : ''
                          }`}
                        >
                          <td className="px-2.5 py-2 text-muted">{r.thscode}</td>
                          <td className="px-2.5 py-2 font-semibold text-ink">{r.name}</td>
                          <td className="px-2.5 py-2 text-right text-metric">{fmtNum(r.price, 2)}</td>
                          <td className={`px-2.5 py-2 text-right font-semibold ${dirClass(r.chg)}`}>
                            {fmtPct(r.chg)}
                          </td>
                          <td className="px-2.5 py-2 text-right text-muted">{wanToYi(r.amount)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            )}
          </Panel>

          <Panel className="xl:sticky xl:top-[76px]">
            {!selectedConcept ? (
              <EmptyState title="板块成分股" description="点击左侧概念/行业查看成分股与实时涨跌。" />
            ) : conceptStocksQuery.isLoading ? (
              <div className="py-10 text-center text-[12.5px] text-muted">
                加载「{selectedConcept.name}」成分股…
              </div>
            ) : conceptStocksQuery.isError ? (
              <EmptyState
                title="成分股加载失败"
                description={conceptStocksQuery.error instanceof Error ? conceptStocksQuery.error.message : ''}
              />
            ) : (conceptStocksQuery.data as { available?: boolean; reason?: string } | undefined)?.available === false ? (
              <EmptyState
                title="同花顺接口未配置"
                description={(conceptStocksQuery.data as { reason?: string }).reason || '未配置 API Key'}
              />
            ) : conceptStocksQuery.data?.error ? (
              <EmptyState title="成分股返回异常" description={conceptStocksQuery.data.error} />
            ) : (
              <div>
                <PanelHeader
                  title={selectedConcept.name}
                  hint={`${selectedConcept.thscode} · 共 ${conceptStocksQuery.data?.total || 0} 只`}
                />
                <div className="overflow-x-auto max-h-[520px]">
                  <table className="w-full border-collapse text-[12.5px]">
                    <thead className="sticky top-0 bg-panel2 text-[11px] text-muted">
                      <tr>
                        <th className="px-2 py-1.5 text-left">代码</th>
                        <th className="px-2 py-1.5 text-left">名称</th>
                        <th className="px-2 py-1.5 text-right">现价</th>
                        <th className="px-2 py-1.5 text-right">涨跌</th>
                        <th className="px-2 py-1.5 text-right">成交额</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-tdline">
                      {(conceptStocksQuery.data?.items || []).map((r) => (
                        <tr
                          key={r.code}
                          onClick={() => onOpenStock(thsToCode(r.code))}
                          className="cursor-pointer hover:bg-panel2"
                        >
                          <td className="px-2 py-1.5 text-muted">{r.code}</td>
                          <td className="px-2 py-1.5 font-semibold text-ink">{r.name}</td>
                          <td className="px-2 py-1.5 text-right text-metric">{fmtNum(r.price, 2)}</td>
                          <td className={`px-2 py-1.5 text-right font-semibold ${dirClass(r.chg)}`}>
                            {fmtPct(r.chg)}
                          </td>
                          <td className="px-2 py-1.5 text-right text-muted">{wanToYi(r.amount)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </Panel>
        </div>
      )}

      {/* Subtab 4: Topics & Status */}
      {sub === 'topic' && (
        <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-2">
          <Panel>
            <PanelHeader title="同花顺热门深度专题" hint="含产业链传导梳理" />
            {topicsQuery.isLoading ? (
              <div className="py-8 text-center text-[12.5px] text-muted">加载热门深度专题…</div>
            ) : topicsQuery.isError ? (
              <EmptyState
                title="深度专题加载失败"
                description={topicsQuery.error instanceof Error ? topicsQuery.error.message : ''}
              />
            ) : (topicsQuery.data as { available?: boolean; reason?: string; error?: string } | undefined)?.available === false ? (
              <EmptyState
                title="同花顺接口未配置"
                description={(topicsQuery.data as { reason?: string }).reason || '未配置 API Key'}
              />
            ) : (topicsQuery.data as { error?: string } | undefined)?.error ? (
              <EmptyState title="深度专题返回异常" description={(topicsQuery.data as { error?: string }).error} />
            ) : !(topicsQuery.data?.items || []).length ? (
              <EmptyState title="暂无专题" />
            ) : (
              <div className="space-y-3">
                {(topicsQuery.data?.items || []).map((x, i) => {
                  const u = safeExternalUrl(x.url);
                  return (
                    <div key={i} className="rounded-xl border border-line bg-panel2 p-3.5">
                      <div className="flex flex-wrap items-center gap-2">
                        {x.pin_label && (
                          <span
                            className="rounded px-1.5 py-0.5 text-[10.5px] font-semibold"
                            style={{ color: 'var(--warn)', background: 'var(--warn-bg)' }}
                          >
                            {x.pin_label}
                          </span>
                        )}
                        {u ? (
                          <a
                            href={u}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex items-center gap-1 font-semibold text-ink hover:text-accent"
                          >
                            {x.title}
                            <ExternalLink className="h-3 w-3" />
                          </a>
                        ) : (
                          <span className="font-semibold text-ink">{x.title}</span>
                        )}
                      </div>
                      {x.propagation_chain && (
                        <div className="mt-1.5 text-[12px] text-accent">传导：{x.propagation_chain}</div>
                      )}
                      {x.source_created_at && (
                        <div className="mt-1 text-[11px] text-muted">{x.source_created_at}</div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </Panel>

          <Panel>
            <PanelHeader title="同花顺接口与交易日历状态" />
            {statusQuery.isLoading ? (
              <div className="py-8 text-center text-[12.5px] text-muted">加载接口状态…</div>
            ) : statusQuery.data ? (
              <div className="space-y-3 text-[13px] leading-relaxed text-metric">
                <div className="rounded-xl border border-tdline bg-panel2 p-4 space-y-1.5">
                  <div>
                    API Key：
                    <b className={statusQuery.data.configured ? 'text-down' : 'text-up'}>
                      {statusQuery.data.configured ? '已配置' : '未配置'}
                    </b>{' '}
                    · 可用：{statusQuery.data.available ? '是' : '否（冷却中）'}
                  </div>
                  <div>
                    端点：<code className="text-[12px] text-ink">{statusQuery.data.base_url || '—'}</code>
                  </div>
                  <div>
                    Market Dumps 引擎：
                    <code className="text-[12px] text-ink">
                      {statusQuery.data.market_dump?.engine || '未安装 duckdb/pyarrow'}
                    </code>{' '}
                    · 本地数据：{statusQuery.data.market_dump?.has_data ? '已就绪' : '未下载'}
                  </div>
                </div>

                <div className="rounded-xl border border-tdline bg-panel2 p-4 space-y-2.5">
                  <div className="font-semibold text-ink">交易日历</div>
                  <div>
                    今日：{statusQuery.data.calendar?.date || '—'} ·{' '}
                    {statusQuery.data.calendar?.is_trading_day ? '交易日' : '休市'} · 已存节假日{' '}
                    {statusQuery.data.calendar?.holidays_count || 0} 天
                  </div>
                  <button
                    type="button"
                    disabled={syncCalMut.isPending}
                    onClick={() => syncCalMut.mutate()}
                    className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-action px-3.5 text-[12px] font-semibold text-action-ink disabled:opacity-50"
                  >
                    <RefreshCw className={`h-3.5 w-3.5 ${syncCalMut.isPending ? 'animate-spin' : ''}`} />
                    {syncCalMut.isPending ? '同步中…' : '从同花顺同步交易日历'}
                  </button>
                </div>
              </div>
            ) : (
              <EmptyState title="接口状态暂不可用" />
            )}
          </Panel>
        </div>
      )}
    </div>
  );
}
