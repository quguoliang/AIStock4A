import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ExternalLink, RefreshCw, Search } from 'lucide-react';
import { apiFetch } from '../lib/api';
import { dirClass, fmtBillion, fmtNum, fmtPct, safeExternalUrl } from '../lib/format';
import { ShuffleText } from '../components/reactbits/Shuffle';
import { MetricNumber, MetricNumberGroup } from '../components/MetricNumber';
import { EmptyState, ErrorState, FilterBar, LoadingBlock, Panel, PanelHeader, SegmentedControl, useToast } from '../components/ui';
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
    <div className="page-frame space-y-5">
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
          <div className="mb-3 flex flex-wrap items-center gap-3">
            <FilterBar
              label="榜单"
              value={hotKind}
              onChange={setHotKind}
              options={[
                { value: 'hot', label: '热股榜' },
                { value: 'skyrocket', label: '飙升榜' },
              ]}
            />
            <FilterBar
              label="周期"
              value={hotPeriod}
              onChange={setHotPeriod}
              options={[
                { value: 'day', label: '日榜' },
                { value: 'hour', label: '小时榜' },
              ]}
            />
            <button
              type="button"
              disabled={hotQuery.isFetching}
              onClick={() => void hotQuery.refetch()}
              className="editorial-btn ml-auto inline-flex h-8 items-center gap-1.5 border border-line bg-transparent px-3 text-[12px] font-medium text-metric hover:border-ink hover:text-ink disabled:opacity-60"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              {hotQuery.isFetching ? '刷新中…' : '刷新'}
            </button>
          </div>

          {hotQuery.isLoading ? (
            <LoadingBlock variant="table" label="正在加载同花顺热榜…" />
          ) : hotQuery.isError ? (
            <ErrorState
              title="热榜加载失败"
              message={hotQuery.error instanceof Error ? hotQuery.error.message : '暂时无法读取同花顺热榜'}
              onRetry={() => void hotQuery.refetch()}
            />
          ) : hotQuery.data?.available === false ? (
            <EmptyState title="同花顺接口未配置" description={hotQuery.data.reason || '请在系统设置中配置同花顺 API Key。'} />
          ) : hotQuery.data?.error ? (
            <ErrorState
              title="热榜请求异常"
              message={hotQuery.data.error}
              onRetry={() => void hotQuery.refetch()}
            />
          ) : (
            <div className="overflow-x-auto">
              <table className="editorial-table min-w-[560px]">
                <thead>
                  <tr>
                    <th className="text-right">排名</th>
                    <th>代码</th>
                    <th>名称</th>
                    <th className="text-right">排名变化</th>
                    <th className="text-right">热度</th>
                    <th>更新时间</th>
                  </tr>
                </thead>
                <tbody>
                  {(hotQuery.data?.items || []).map((r) => (
                    <tr
                      key={`${r.rank}-${r.code}`}
                      onClick={() => onOpenStock(thsToCode(r.code))}
                      className="cursor-pointer"
                    >
                      <td className="text-right font-display font-bold text-ink">#{r.rank}</td>
                      <td className="text-[12px] text-muted whitespace-nowrap">{r.code}</td>
                      <td className="font-semibold text-ink whitespace-nowrap">{r.name}</td>
                      <td className={`text-right font-semibold whitespace-nowrap ${dirClass(r.rank_change)}`}>
                        {r.rank_change != null
                          ? `${r.rank_change > 0 ? '↑' : r.rank_change < 0 ? '↓' : ''}${Math.abs(r.rank_change)}`
                          : '—'}
                      </td>
                      <td className="text-right text-metric whitespace-nowrap">{r.heat ?? '—'}</td>
                      <td className="text-[12px] text-muted whitespace-nowrap">{r.updated_at || '—'}</td>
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
        <div className="grid grid-cols-1 items-start gap-6 lg:grid-cols-[minmax(0,1.25fr)_minmax(340px,0.85fr)]">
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
                <span className="ml-auto rounded-[2px] border border-line bg-panel2/50 px-2 py-0.5 text-[11.5px] text-muted">
                  交易日 {dtQuery.data.trade_date}
                </span>
              )}
            </div>

            {dtQuery.isLoading ? (
              <LoadingBlock variant="table" label="正在加载龙虎榜与游资数据…" />
            ) : dtQuery.isError ? (
              <ErrorState
                title="龙虎榜加载失败"
                message={dtQuery.error instanceof Error ? dtQuery.error.message : '暂时无法读取龙虎榜'}
                onRetry={() => void dtQuery.refetch()}
              />
            ) : dtQuery.data?.available === false ? (
              <EmptyState title="同花顺接口未配置" description={dtQuery.data.reason || '未配置 API Key'} />
            ) : dtQuery.data?.error ? (
              <ErrorState
                title="龙虎榜请求异常"
                message={dtQuery.data.error}
                onRetry={() => void dtQuery.refetch()}
              />
            ) : dtType === 'hot_money' ? (
              <div className="divide-y divide-tdline border-t border-tdline">
                {(dtQuery.data?.hot_money_items || []).length === 0 ? (
                  <EmptyState title="暂无游资榜记录" />
                ) : (
                  (dtQuery.data?.hot_money_items || []).map((hm, idx) => (
                    <div key={`${hm.name}-${idx}`} className="py-3.5">
                      <div className="flex items-center justify-between text-[13px]">
                        <b className="text-ink">{hm.name}</b>
                        <span className={`font-semibold ${dirClass(hm.buying)}`}>
                          合计净买 {fmtBillion(hm.buying)}
                        </span>
                      </div>
                      <div className="mt-2 flex flex-wrap gap-1.5 text-[12px]">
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
                              className="editorial-btn border border-line bg-panel2/40 px-2 py-1 text-ink hover:border-ink"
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
                <table className="editorial-table min-w-[640px]">
                  <thead>
                    <tr>
                      <th>代码</th>
                      <th>名称</th>
                      <th className="text-right">涨跌</th>
                      <th className="text-right">净买入</th>
                      <th className="text-right">机构净买</th>
                      <th className="text-right">人气</th>
                      <th>上榜/涨停原因</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(dtQuery.data?.stock_items || []).map((r, idx) => {
                      const code = thsToCode(r.thscode);
                      const chgPct = r.change != null ? r.change * 100 : null;
                      const selected = dtSelection?.code === code;
                      return (
                        <tr
                          key={`${code}-${idx}`}
                          onClick={() => {
                            setDeptId('');
                            setDtSelection({ code, name: r.name, date: dtQuery.data?.trade_date || '' });
                          }}
                          className={`cursor-pointer ${selected ? 'bg-panel2/80' : ''}`}
                        >
                          <td className="text-muted whitespace-nowrap">{r.ticker || code}</td>
                          <td className="font-semibold text-ink whitespace-nowrap">
                            {r.name}
                            {r.range_days === 3 && (
                              <span className="ml-1 rounded-[2px] border border-tdline bg-panel2/60 px-1 py-[1px] text-[10.5px] text-muted">
                                3日
                              </span>
                            )}
                          </td>
                          <td className={`text-right font-semibold whitespace-nowrap ${dirClass(chgPct)}`}>
                            {fmtPct(chgPct)}
                          </td>
                          <td className={`text-right font-semibold whitespace-nowrap ${dirClass(r.net_value)}`}>
                            {fmtBillion(r.net_value)}
                          </td>
                          <td className={`text-right whitespace-nowrap ${dirClass(r.org_net_value)}`}>
                            {fmtBillion(r.org_net_value)}
                          </td>
                          <td className="text-right text-muted whitespace-nowrap">
                            {r.hot_rank ? `#${r.hot_rank}` : '—'}
                          </td>
                          <td className="max-w-[220px] text-[12px] text-metric">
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

          <Panel className="lg:sticky lg:top-[76px]">
            {deptId ? (
              deptQuery.isLoading ? (
                <LoadingBlock variant="table" label="正在加载营业部历史战绩…" />
              ) : deptQuery.isError ? (
                <ErrorState
                  title="营业部战绩加载失败"
                  message={deptQuery.error instanceof Error ? deptQuery.error.message : '请求异常'}
                  onRetry={() => void deptQuery.refetch()}
                />
              ) : (deptQuery.data as { available?: boolean; reason?: string; error?: string } | undefined)?.available === false ? (
                <EmptyState
                  title="同花顺接口未配置"
                  description={(deptQuery.data as { reason?: string }).reason || '未配置 API Key'}
                />
              ) : (deptQuery.data?.classic as { error?: string } | undefined)?.error ||
                (deptQuery.data?.history as { error?: string } | undefined)?.error ? (
                <ErrorState
                  title="营业部查询返回异常"
                  message={
                    (deptQuery.data?.classic as { error?: string } | undefined)?.error ||
                    (deptQuery.data?.history as { error?: string } | undefined)?.error ||
                    ''
                  }
                  onRetry={() => void deptQuery.refetch()}
                />
              ) : (
                <div className="space-y-3">
                  <div className="border-b border-tdline pb-2.5">
                    <div className="flex items-center justify-between gap-2">
                      <h3 className="font-display text-[15px] font-bold text-ink">
                        <ShuffleText
                          text={deptQuery.data?.classic?.department_name || deptId}
                          triggerKey={sub + deptId}
                          duration={0.28}
                          stagger={0.02}
                        />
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
                  </div>
                  {deptQuery.data?.classic?.classic_record && (
                    <div className="editorial-notice editorial-notice-warn text-[12.5px] text-warn">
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
                    <table className="editorial-table min-w-[300px]">
                      <thead>
                        <tr>
                          <th>日期</th>
                          <th>股票</th>
                          <th className="text-right">涨跌</th>
                          <th className="text-right">净买入</th>
                        </tr>
                      </thead>
                      <tbody>
                        {(deptQuery.data?.history?.item || []).map((h, i) => {
                          const cp = h.change_ratio != null ? h.change_ratio * 100 : null;
                          return (
                            <tr
                              key={i}
                              onClick={() => onOpenStock(thsToCode(h.thscode))}
                              className="cursor-pointer"
                            >
                              <td className="text-muted whitespace-nowrap">{h.trade_date}</td>
                              <td className="font-medium text-ink whitespace-nowrap">{h.name || h.thscode}</td>
                              <td className={`text-right whitespace-nowrap ${dirClass(cp)}`}>{fmtPct(cp)}</td>
                              <td className={`text-right whitespace-nowrap ${dirClass(h.net_buy_amount)}`}>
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
                <LoadingBlock variant="table" label={`正在加载 ${dtSelection.name} 机构与营业部明细…`} />
              ) : dtInstQuery.isError ? (
                <ErrorState
                  title="席位明细加载失败"
                  message={dtInstQuery.error instanceof Error ? dtInstQuery.error.message : '请求异常'}
                  onRetry={() => void dtInstQuery.refetch()}
                />
              ) : (dtInstQuery.data as { available?: boolean; reason?: string } | undefined)?.available === false ? (
                <EmptyState
                  title="同花顺接口未配置"
                  description={(dtInstQuery.data as { reason?: string }).reason || '未配置 API Key'}
                />
              ) : dtInstQuery.data?.error ? (
                <ErrorState
                  title="席位明细异常"
                  message={dtInstQuery.data.error}
                  onRetry={() => void dtInstQuery.refetch()}
                />
              ) : (
                <div className="space-y-3">
                  <div className="border-b border-tdline pb-2.5">
                    <div className="flex items-center justify-between gap-2">
                      <h3 className="font-display text-[15px] font-bold text-ink">
                        <ShuffleText
                          text={dtSelection.name}
                          triggerKey={`dt-${dtSelection.code}`}
                          duration={0.28}
                          stagger={0.02}
                        />
                        <span>（{dtSelection.code}）· 席位</span>
                      </h3>
                      <button
                        type="button"
                        onClick={() => onOpenStock(dtSelection.code)}
                        className="editorial-btn h-7 border border-line bg-transparent px-2.5 text-[12px] text-metric hover:border-ink hover:text-ink"
                      >
                        看 K 线 →
                      </button>
                    </div>
                  </div>
                  {!(dtInstQuery.data?.items || []).length ? (
                    <p className="text-[12.5px] text-muted">暂无营业部明细</p>
                  ) : (
                    <div className="divide-y divide-tdline border-t border-tdline">
                      {(dtInstQuery.data?.items || []).map((it, idx) => (
                        <div key={idx} className="py-3 text-[12.5px] space-y-2">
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
                              <div className="text-[11.5px] text-muted">{lbl as string}</div>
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
                      ))}
                    </div>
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
        <div className="grid grid-cols-1 items-start gap-6 lg:grid-cols-[minmax(0,1.15fr)_minmax(340px,0.85fr)]">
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
                    className="editorial-input !h-8 w-40 pl-8 text-[12px]"
                  />
                </div>
                <button
                  type="submit"
                  className="editorial-btn h-8 border border-line bg-transparent px-2.5 text-[12px] font-medium text-ink hover:border-ink"
                >
                  查
                </button>
              </form>
            </div>

            {conceptsQuery.isLoading ? (
              <LoadingBlock variant="table" label="正在加载同花顺概念板块…" />
            ) : conceptsQuery.isError ? (
              <ErrorState
                title="板块加载失败"
                message={conceptsQuery.error instanceof Error ? conceptsQuery.error.message : '暂时无法读取同花顺板块'}
                onRetry={() => void conceptsQuery.refetch()}
              />
            ) : conceptsQuery.data?.available === false ? (
              <EmptyState title="同花顺接口未配置" description={conceptsQuery.data.reason || '未配置 API Key'} />
            ) : conceptsQuery.data?.error ? (
              <ErrorState
                title="板块接口返回异常"
                message={conceptsQuery.data.error}
                onRetry={() => void conceptsQuery.refetch()}
              />
            ) : (
              <>
                <div className="mb-2 text-[11.5px] text-muted">
                  <MetricNumberGroup>
                    共 <MetricNumber value={conceptsQuery.data?.total ?? 0} mode="int" digits={0} /> 个（对前{' '}
                    <MetricNumber value={conceptsQuery.data?.quoted ?? 0} mode="int" digits={0} /> 个拉取实时涨跌并排序）
                  </MetricNumberGroup>
                </div>
                <div className="overflow-x-auto max-h-[560px]">
                  <table className="editorial-table min-w-[460px]">
                    <thead className="sticky top-0 z-10">
                      <tr>
                        <th>代码</th>
                        <th>名称</th>
                        <th className="text-right">最新</th>
                        <th className="text-right">涨跌</th>
                        <th className="text-right">成交额</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(conceptsQuery.data?.items || []).map((r) => (
                        <tr
                          key={r.thscode}
                          onClick={() => setSelectedConcept({ thscode: r.thscode, name: r.name })}
                          className={`cursor-pointer ${
                            selectedConcept?.thscode === r.thscode ? 'bg-panel2/80' : ''
                          }`}
                        >
                          <td className="text-muted whitespace-nowrap">{r.thscode}</td>
                          <td className="font-semibold text-ink whitespace-nowrap">{r.name}</td>
                          <td className="text-right text-metric whitespace-nowrap">{fmtNum(r.price, 2)}</td>
                          <td className={`text-right font-semibold whitespace-nowrap ${dirClass(r.chg)}`}>
                            {fmtPct(r.chg)}
                          </td>
                          <td className="text-right text-muted whitespace-nowrap">{wanToYi(r.amount)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            )}
          </Panel>

          <Panel className="lg:sticky lg:top-[76px]">
            {!selectedConcept ? (
              <EmptyState title="板块成分股" description="点击左侧概念/行业查看成分股与实时涨跌。" />
            ) : conceptStocksQuery.isLoading ? (
              <LoadingBlock variant="table" label={`正在加载「${selectedConcept.name}」成分股…`} />
            ) : conceptStocksQuery.isError ? (
              <ErrorState
                title="成分股加载失败"
                message={conceptStocksQuery.error instanceof Error ? conceptStocksQuery.error.message : '暂时无法读取成分股'}
                onRetry={() => void conceptStocksQuery.refetch()}
              />
            ) : (conceptStocksQuery.data as { available?: boolean; reason?: string } | undefined)?.available === false ? (
              <EmptyState
                title="同花顺接口未配置"
                description={(conceptStocksQuery.data as { reason?: string }).reason || '未配置 API Key'}
              />
            ) : conceptStocksQuery.data?.error ? (
              <ErrorState
                title="成分股返回异常"
                message={conceptStocksQuery.data.error}
                onRetry={() => void conceptStocksQuery.refetch()}
              />
            ) : (
              <div>
                <PanelHeader
                  title={
                    <ShuffleText
                      text={selectedConcept.name}
                      triggerKey={sub + (selectedConcept?.thscode || dtSelection?.code || '')}
                      duration={0.28}
                      stagger={0.02}
                    />
                  }
                  hint={
                    <>
                      {selectedConcept.thscode} · 共{' '}
                      <MetricNumber value={conceptStocksQuery.data?.total ?? 0} mode="int" digits={0} /> 只
                    </>
                  }
                />
                <div className="overflow-x-auto max-h-[520px]">
                  <table className="editorial-table min-w-[380px]">
                    <thead className="sticky top-0 z-10">
                      <tr>
                        <th>代码</th>
                        <th>名称</th>
                        <th className="text-right">现价</th>
                        <th className="text-right">涨跌</th>
                        <th className="text-right">成交额</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(conceptStocksQuery.data?.items || []).map((r) => (
                        <tr
                          key={r.code}
                          onClick={() => onOpenStock(thsToCode(r.code))}
                          className="cursor-pointer"
                        >
                          <td className="text-muted whitespace-nowrap">{r.code}</td>
                          <td className="font-semibold text-ink whitespace-nowrap">{r.name}</td>
                          <td className="text-right text-metric whitespace-nowrap">{fmtNum(r.price, 2)}</td>
                          <td className={`text-right font-semibold whitespace-nowrap ${dirClass(r.chg)}`}>
                            {fmtPct(r.chg)}
                          </td>
                          <td className="text-right text-muted whitespace-nowrap">{wanToYi(r.amount)}</td>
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
        <div className="grid grid-cols-1 items-start gap-6 lg:grid-cols-2">
          <Panel>
            <PanelHeader
              title={
                <ShuffleText
                  text="同花顺热门深度专题"
                  triggerKey={sub + (selectedConcept?.thscode || dtSelection?.code || '')}
                  duration={0.28}
                  stagger={0.02}
                />
              }
              hint="含产业链传导梳理"
            />
            {topicsQuery.isLoading ? (
              <LoadingBlock compact label="正在加载热门深度专题…" />
            ) : topicsQuery.isError ? (
              <ErrorState
                title="深度专题加载失败"
                message={topicsQuery.error instanceof Error ? topicsQuery.error.message : '暂时无法读取深度专题'}
                onRetry={() => void topicsQuery.refetch()}
              />
            ) : (topicsQuery.data as { available?: boolean; reason?: string; error?: string } | undefined)?.available === false ? (
              <EmptyState
                title="同花顺接口未配置"
                description={(topicsQuery.data as { reason?: string }).reason || '未配置 API Key'}
              />
            ) : (topicsQuery.data as { error?: string } | undefined)?.error ? (
              <ErrorState
                title="深度专题返回异常"
                message={(topicsQuery.data as { error?: string }).error || ''}
                onRetry={() => void topicsQuery.refetch()}
              />
            ) : !(topicsQuery.data?.items || []).length ? (
              <EmptyState title="暂无专题" />
            ) : (
              <div className="divide-y divide-tdline">
                {(topicsQuery.data?.items || []).map((x, i) => {
                  const u = safeExternalUrl(x.url);
                  return (
                    <div key={i} className="py-3.5 first:pt-1">
                      <div className="flex flex-wrap items-center gap-2">
                        {x.pin_label && (
                          <span
                            className="rounded-[2px] px-1.5 py-[2px] text-[10.5px] font-semibold leading-none"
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
                        <div className="mt-1 text-[11.5px] text-muted">{x.source_created_at}</div>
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
              <LoadingBlock compact label="正在检查同花顺接口状态…" />
            ) : statusQuery.isError ? (
              <ErrorState
                title="接口状态读取异常"
                message={statusQuery.error instanceof Error ? statusQuery.error.message : '暂时无法获取接口状态'}
                onRetry={() => void statusQuery.refetch()}
              />
            ) : statusQuery.data ? (
              <div className="divide-y divide-tdline text-[13px] leading-relaxed text-metric">
                <div className="pb-3.5 space-y-1.5">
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

                <div className="pt-3.5 space-y-2.5">
                  <div className="font-semibold text-ink">交易日历</div>
                  <div>
                    今日：{statusQuery.data.calendar?.date || '—'} ·{' '}
                    {statusQuery.data.calendar?.is_trading_day ? '交易日' : '休市'} · 已存节假日{' '}
                    <MetricNumber value={statusQuery.data.calendar?.holidays_count ?? 0} mode="int" digits={0} /> 天
                  </div>
                  <button
                    type="button"
                    disabled={syncCalMut.isPending}
                    onClick={() => syncCalMut.mutate()}
                    className="editorial-btn inline-flex h-8 items-center gap-1.5 bg-action px-3.5 text-[12px] font-semibold text-action-ink disabled:opacity-50"
                  >
                    <RefreshCw className="h-3.5 w-3.5" />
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
