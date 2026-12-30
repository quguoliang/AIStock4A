import { useEffect, useMemo, useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Eye,
  EyeOff,
  Pencil,
  Plus,
  ShieldAlert,
  Trash2,
} from 'lucide-react';
import { apiFetch } from '../lib/api';
import { dirClass, fmtLocale, fmtNum, fmtPct, fmtSigned } from '../lib/format';
import {
  AiActionButton,
  ConfirmModal,
  EmptyState,
  ErrorState,
  FilterBar,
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
import type {
  HoldingNote,
  HoldingRow,
  HoldingsCalendarResponse,
  HoldingsPnlResponse,
  HoldingsRealizedResponse,
} from '../types/api';

const STOP_RULE_NAME: Record<string, string> = {
  cost: '成本底线',
  trail: '滚动止盈',
  pivot: '关键破位',
};

const STOP_RULE_TONE: Record<string, PriceLine['tone']> = {
  cost: 'muted',
  trail: 'accent',
  pivot: 'warn',
};

function readPrivacy(): boolean {
  try {
    const qs = new URLSearchParams(window.location.search);
    if (qs.get('privacy') === '1' || window.location.hash.includes('privacy=1')) return true;
    return localStorage.getItem('astock_holdings_privacy_v1') === '1';
  } catch {
    return false;
  }
}

function maskCode(): string {
  return '••••••';
}

export function HoldingsPage({
  initialCode,
  onOpenRisk,
  onOpenAI,
}: {
  initialCode?: string;
  onOpenRisk: (code: string) => void;
  onOpenAI: (target: { code: string; name?: string }) => void;
}) {
  const qc = useQueryClient();
  const { toast } = useToast();

  const [view, setView] = useState<'list' | 'calendar' | 'realized'>('list');
  const [privacy, setPrivacy] = useState<boolean>(readPrivacy);
  const [groupFilter, setGroupFilter] = useState<string>('all');
  const [selectedCode, setSelectedCode] = useState<string>(initialCode || '');
  const [calMonth, setCalMonth] = useState<string>('');
  const [selectedCalDay, setSelectedCalDay] = useState<string>('');
  const [noteInput, setNoteInput] = useState('');
  const [editNoteId, setEditNoteId] = useState<string | null>(null);
  const [editNoteText, setEditNoteText] = useState('');
  const [editRealizedKey, setEditRealizedKey] = useState<string | null>(null);
  const [editRealizedNote, setEditRealizedNote] = useState('');

  // Add / Edit Holding Modal
  const [modalMode, setModalMode] = useState<'none' | 'add' | 'edit'>('none');
  const [editingRow, setEditingRow] = useState<HoldingRow | null>(null);
  const [confirmState, setConfirmState] = useState<
    | { kind: 'deleteHolding'; code: string; label: string }
    | { kind: 'deleteNote'; code: string; id: string }
    | null
  >(null);

  useEffect(() => {
    if (initialCode) {
      setSelectedCode(initialCode);
      setView('list');
    }
  }, [initialCode]);

  const togglePrivacy = () => {
    const next = !privacy;
    setPrivacy(next);
    try {
      localStorage.setItem('astock_holdings_privacy_v1', next ? '1' : '0');
    } catch {
      // ignore
    }
  };

  const holdingsQ = useQuery({
    queryKey: ['holdings'],
    queryFn: () => apiFetch<HoldingRow[]>('/api/holdings'),
    staleTime: 30_000,
  });

  const pnlQ = useQuery({
    queryKey: ['holdings-pnl'],
    queryFn: () => apiFetch<HoldingsPnlResponse>('/api/holdings/pnl'),
    staleTime: 30_000,
  });

  const calQ = useQuery({
    queryKey: ['holdings-calendar', calMonth],
    queryFn: () =>
      apiFetch<HoldingsCalendarResponse>(
        `/api/holdings/pnl/calendar${calMonth ? `?month=${encodeURIComponent(calMonth)}` : ''}`,
      ),
    enabled: view === 'calendar',
    staleTime: 60_000,
  });

  const realizedQ = useQuery({
    queryKey: ['holdings-realized'],
    queryFn: () => apiFetch<HoldingsRealizedResponse>('/api/holdings/realized'),
    enabled: view === 'realized',
    staleTime: 60_000,
  });

  const holdings = holdingsQ.data || [];

  const aliasMap = useMemo(() => {
    const map = new Map<string, string>();
    holdings.forEach((h, i) => {
      const letter = String.fromCharCode(65 + (i % 26)) + (i >= 26 ? Math.floor(i / 26) : '');
      map.set(h.code, `持仓${letter}`);
    });
    return map;
  }, [holdings]);

  const groupAliasMap = useMemo(() => {
    const map = new Map<string, string>();
    let idx = 0;
    holdings.forEach((h) => {
      const g = h.group || '未分组';
      if (!map.has(g)) {
        const letter = String.fromCharCode(65 + (idx % 26)) + (idx >= 26 ? Math.floor(idx / 26) : '');
        map.set(g, g === '未分组' ? '未分组' : `分组${letter}`);
        idx += 1;
      }
    });
    return map;
  }, [holdings]);

  const displayName = (h: HoldingRow) => (privacy ? aliasMap.get(h.code) || '持仓' : h.name);
  const displayCode = (code: string) => (privacy ? maskCode() : code);
  const displayGroup = (g: string) => (privacy ? groupAliasMap.get(g) || '分组' : g);
  const scrubText = (text?: string) => {
    if (!text) return '';
    if (!privacy) return text;
    let out = text.replace(/\b(?:sh|sz|bj)?\d{6}\b/gi, '••••••');
    for (const h of holdings) {
      if (h.name) out = out.split(h.name).join(aliasMap.get(h.code) || '持仓');
    }
    return out;
  };

  const groupNames = useMemo(() => {
    const set = new Set<string>();
    holdings.forEach((h) => set.add(h.group || '未分组'));
    return ['all', ...set];
  }, [holdings]);

  const shownHoldings = useMemo(
    () =>
      holdings.filter((h) => groupFilter === 'all' || (h.group || '未分组') === groupFilter),
    [holdings, groupFilter],
  );

  const activeHolding = useMemo(
    () => shownHoldings.find((h) => h.code === selectedCode) || shownHoldings[0] || null,
    [shownHoldings, selectedCode],
  );

  const notesQ = useQuery({
    queryKey: ['holding-notes', activeHolding?.code],
    queryFn: () =>
      apiFetch<HoldingNote[]>(`/api/holdings/${encodeURIComponent(activeHolding!.code)}/notes`),
    enabled: view === 'list' && Boolean(activeHolding?.code),
    staleTime: 30_000,
  });

  const saveHoldingMut = useMutation({
    mutationFn: async (body: {
      mode: 'add' | 'edit';
      code: string;
      cost?: number;
      quantity?: number;
      group?: string;
      note?: string;
    }) => {
      if (body.mode === 'add') {
        return apiFetch<{ list?: HoldingRow[] }>('/api/holdings', {
          method: 'POST',
          body: {
            code: body.code,
            cost: body.cost,
            quantity: body.quantity,
            group: body.group || undefined,
            note: body.note || undefined,
          },
        });
      }
      return apiFetch<{ list?: HoldingRow[] }>(`/api/holdings/${encodeURIComponent(body.code)}`, {
        method: 'PATCH',
        body: {
          cost: body.cost,
          quantity: body.quantity,
          group: body.group ?? '',
          note: body.note ?? undefined,
        },
      });
    },
    onSuccess: () => {
      setModalMode('none');
      setEditingRow(null);
      void qc.invalidateQueries({ queryKey: ['holdings'] });
      void qc.invalidateQueries({ queryKey: ['holdings-pnl'] });
      void qc.invalidateQueries({ queryKey: ['holdings-calendar'] });
      void qc.invalidateQueries({ queryKey: ['holding-notes'] });
      toast('持仓已保存');
    },
    onError: (e) => toast(e instanceof Error ? `保存失败：${e.message}` : '保存失败', true),
  });

  const deleteHoldingMut = useMutation({
    mutationFn: (code: string) =>
      apiFetch(`/api/holdings/${encodeURIComponent(code)}`, { method: 'DELETE' }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['holdings'] });
      void qc.invalidateQueries({ queryKey: ['holdings-pnl'] });
      void qc.invalidateQueries({ queryKey: ['holdings-calendar'] });
      void qc.invalidateQueries({ queryKey: ['holdings-realized'] });
      toast('已清仓并结转至已实现台账');
    },
    onError: (e) => toast(e instanceof Error ? `删除失败：${e.message}` : '删除失败', true),
  });

  const addNoteMut = useMutation({
    mutationFn: ({ code, text }: { code: string; text: string }) =>
      apiFetch<HoldingNote[]>(`/api/holdings/${encodeURIComponent(code)}/notes`, {
        method: 'POST',
        body: { text },
      }),
    onSuccess: (items, vars) => {
      setNoteInput('');
      qc.setQueryData(['holding-notes', vars.code], items);
      toast('持仓理由已记录');
    },
    onError: (e) => toast(e instanceof Error ? e.message : '保存失败', true),
  });

  const editNoteMut = useMutation({
    mutationFn: ({ code, id, text }: { code: string; id: string; text: string }) =>
      apiFetch<HoldingNote[]>(`/api/holdings/${encodeURIComponent(code)}/notes/${encodeURIComponent(id)}`, {
        method: 'PUT',
        body: { text },
      }),
    onSuccess: (items, vars) => {
      setEditNoteId(null);
      setEditNoteText('');
      qc.setQueryData(['holding-notes', vars.code], items);
      toast('持仓理由已更新');
    },
    onError: (e) => toast(e instanceof Error ? e.message : '更新失败', true),
  });

  const delNoteMut = useMutation({
    mutationFn: ({ code, id }: { code: string; id: string }) =>
      apiFetch<HoldingNote[]>(`/api/holdings/${encodeURIComponent(code)}/notes/${encodeURIComponent(id)}`, {
        method: 'DELETE',
      }),
    onSuccess: (items, vars) => {
      qc.setQueryData(['holding-notes', vars.code], items);
      toast('已删除该条记录');
    },
    onError: (e) => toast(e instanceof Error ? `删除失败：${e.message}` : '删除失败', true),
  });

  const saveRealizedNoteMut = useMutation({
    mutationFn: ({ key, note }: { key: string; note: string }) =>
      apiFetch('/api/holdings/realized/note', { method: 'PUT', body: { key, note } }),
    onSuccess: () => {
      setEditRealizedKey(null);
      setEditRealizedNote('');
      void qc.invalidateQueries({ queryKey: ['holdings-realized'] });
      toast('清仓笔记已保存');
    },
    onError: (e) => toast(e instanceof Error ? `保存失败：${e.message}` : '保存失败', true),
  });

  const stopPriceLines = useMemo<PriceLine[]>(() => {
    if (!activeHolding || privacy) return [];
    const lines: PriceLine[] = [];
    if (activeHolding.cost) {
      lines.push({
        price: activeHolding.cost,
        label: `成本 ${activeHolding.cost.toFixed(2)}`,
        tone: 'warn',
        dashed: true,
      });
    }
    const sd = activeHolding.stop_dyn;
    if (sd) {
      (
        [
          ['cost', sd.cost_stop],
          ['trail', sd.trail_stop],
          ['pivot', sd.pivot_stop],
        ] as const
      ).forEach(([k, val]) => {
        if (!val) return;
        const live = sd.rule === k;
        lines.push({
          price: val,
          label: `${live ? '生效止损' : STOP_RULE_NAME[k]} ${val.toFixed(2)}`,
          tone: live ? 'up' : STOP_RULE_TONE[k] || 'muted',
          dashed: !live,
        });
      });
    }
    return lines;
  }, [activeHolding, privacy]);

  const handleModalSubmit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (privacy && modalMode === 'edit') return;
    const fd = new FormData(e.currentTarget);
    const code = String(fd.get('code') || editingRow?.code || '').trim();
    const costRaw = String(fd.get('cost') || '').trim();
    const qtyRaw = String(fd.get('quantity') || '').trim();
    const group = String(fd.get('group') || '').trim();
    const note = String(fd.get('note') || '').trim();
    if (!code) return;
    saveHoldingMut.mutate({
      mode: modalMode === 'edit' ? 'edit' : 'add',
      code,
      cost: costRaw ? Number(costRaw) : undefined,
      quantity: qtyRaw ? Number(qtyRaw) : undefined,
      group,
      note,
    });
  };

  const sum = pnlQ.data?.summary;
  const allTotalPnl = sum?.all_total ?? sum?.total_pnl;
  const realizedList = realizedQ.data?.entries || realizedQ.data?.records || realizedQ.data?.items || [];
  const realizedTotal = realizedQ.data?.total ?? realizedQ.data?.total_pnl;
  const calDays = calQ.data?.days || [];
  const activeCalDayObj =
    calDays.find((d) => d.date === selectedCalDay) || calDays[calDays.length - 1] || null;

  return (
    <div className="page-frame space-y-5">
      {/* Top Broadsheet KPI Strip */}
      <div
        className="border-t-2 border-b border-line"
        style={{ borderTopColor: 'var(--line-strong)' }}
      >
        {pnlQ.isError && !privacy ? (
          <div className="py-2">
            <ErrorState
              title="盈亏统计读取失败"
              message={pnlQ.error instanceof Error ? pnlQ.error.message : '暂时无法获取账户盈亏'}
              onRetry={() => void pnlQ.refetch()}
            />
          </div>
        ) : (
        <MetricNumberGroup>
          <div className="grid grid-cols-1 divide-y sm:grid-cols-3 sm:divide-y-0 sm:divide-x divide-line">
            {[
              {
                label: '今日盈亏',
                loading: !privacy && pnlQ.isLoading,
                val: (
                  <MetricNumber
                    value={sum?.day_pnl}
                    mode="signed"
                    suffix=" 元"
                    masked={privacy}
                  />
                ),
                sub:
                  sum?.day_pct != null ? (
                    <MetricNumber value={sum.day_pct} mode="pct" masked={privacy} />
                  ) : privacy ? (
                    '****'
                  ) : (
                    '待收盘核算'
                  ),
                cls: privacy ? 'text-ink' : dirClass(sum?.day_pnl),
              },
              {
                label: '累计盈亏（含已清仓）',
                loading: !privacy && pnlQ.isLoading,
                val: (
                  <MetricNumber
                    value={allTotalPnl}
                    mode="signed"
                    suffix=" 元"
                    masked={privacy}
                  />
                ),
                sub: privacy ? (
                  sum?.total_pct != null ? (
                    <>
                      持仓收益率 <MetricNumber value={sum.total_pct} mode="pct" masked={privacy} />
                    </>
                  ) : (
                    '****'
                  )
                ) : (
                  <>
                    持仓 <MetricNumber value={sum?.total_pnl} mode="signed" digits={0} masked={privacy} /> · 已清仓{' '}
                    <MetricNumber value={sum?.realized_pnl ?? 0} mode="signed" digits={0} masked={privacy} />
                  </>
                ),
                cls: privacy ? 'text-ink' : dirClass(allTotalPnl),
              },
              {
                label: '当前持仓市值',
                loading: !privacy && pnlQ.isLoading,
                val: (
                  <MetricNumber
                    value={sum?.market_value}
                    mode="money"
                    masked={privacy}
                  />
                ),
                sub: holdingsQ.isLoading ? (
                  ''
                ) : (
                  <>
                    共 <MetricNumber value={holdings.length} mode="int" digits={0} masked={privacy} /> 只持仓
                  </>
                ),
                cls: 'text-ink',
              },
            ].map((card, ci) => (
              <div
                key={card.label}
                className={`py-4 ${ci === 0 ? 'sm:pr-6' : ci === 1 ? 'sm:px-6' : 'sm:pl-6'}`}
              >
                <div className="text-[11.5px] font-medium text-muted">{card.label}</div>
                {card.loading ? (
                  <>
                    <div className="skel mt-2 h-[28px] w-36" />
                    <div className="skel mt-2 h-3 w-24" />
                  </>
                ) : (
                  <>
                    <div className={`mt-1.5 font-display text-[30px] font-bold leading-none tracking-[-0.025em] tabular-nums ${card.cls}`}>
                      {card.val}
                    </div>
                    <div className="mt-1.5 text-[12px] text-muted">{card.sub || '—'}</div>
                  </>
                )}
              </div>
            ))}
          </div>
        </MetricNumberGroup>
        )}
      </div>

      {/* Controls Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <SegmentedControl
          value={view}
          onChange={setView}
          options={[
            { value: 'list', label: `当前持仓 (${holdings.length})` },
            { value: 'calendar', label: '盈亏日历' },
            { value: 'realized', label: '已清仓台账' },
          ]}
        />

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={togglePrivacy}
            className={`editorial-btn inline-flex h-8 items-center gap-1.5 border px-3 text-[12px] font-medium ${
              privacy
                ? 'border-warn/50 bg-warn/10 text-warn'
                : 'border-line text-metric hover:border-ink hover:text-ink'
            }`}
          >
            {privacy ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
            {privacy ? '隐私遮罩：开' : '隐私遮罩：关'}
          </button>
          <button
            type="button"
            onClick={() => {
              setEditingRow(null);
              setModalMode('add');
            }}
            className="editorial-btn inline-flex h-8 items-center gap-1.5 bg-action px-3.5 text-[12px] font-semibold text-action-ink hover:opacity-90"
          >
            <Plus className="h-3.5 w-3.5" />
            加入持仓
          </button>
        </div>
      </div>

      {/* VIEW 1: HOLDINGS LIST & DETAIL */}
      {view === 'list' && (
        <div className="grid grid-cols-1 items-start gap-5 xl:grid-cols-[minmax(460px,1.02fr)_minmax(0,1.15fr)]">
          <Panel>
            <FilterBar
              className="mb-3"
              label="分组"
              value={groupFilter}
              onChange={setGroupFilter}
              options={groupNames.map((g) => ({
                value: g,
                label: g === 'all' ? '全部' : displayGroup(g),
              }))}
            />

            {holdingsQ.isLoading ? (
              <LoadingBlock variant="table" label="正在加载持仓与动态止损…" />
            ) : holdingsQ.isError ? (
              <ErrorState
                title="持仓数据读取异常"
                message={holdingsQ.error instanceof Error ? holdingsQ.error.message : '暂时无法读取持仓列表'}
                onRetry={() => void holdingsQ.refetch()}
              />
            ) : shownHoldings.length === 0 ? (
              <EmptyState
                title="当前持仓为空"
                description="点击右上角「加入持仓」录入股票代码、成本价和股数，系统将自动计算动态保护止损位。"
              />
            ) : (
              <div className="overflow-x-auto">
                <table className="editorial-table min-w-[465px] [&_th]:px-1.5 [&_td]:px-1.5 [&_th:first-child]:pl-2 [&_td:first-child]:pl-2">
                  <thead>
                    <tr>
                      <th>股票</th>
                      <th className="text-right">成本 / 股数</th>
                      <th className="text-right">现价 / 涨跌</th>
                      <th className="text-right">浮盈 / 阶段</th>
                      <th className="min-w-[84px]">动态止损</th>
                      <th className="text-right">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {shownHoldings.map((h) => {
                      const active = activeHolding?.code === h.code;
                      const sd = h.stop_dyn;
                      return (
                        <tr
                          key={h.code}
                          onClick={() => setSelectedCode(h.code)}
                          className={`cursor-pointer ${active ? 'bg-panel2/85' : ''}`}
                        >
                          <td className={`whitespace-nowrap border-l-2 ${active ? 'border-l-ink' : 'border-l-transparent'}`}>
                            <div className="flex items-center gap-1.5 font-semibold text-ink">
                              <span>{displayName(h)}</span>
                              {h.group && (
                                <span className="rounded-[2px] border border-tdline bg-panel2/60 px-1 py-[1px] text-[10.5px] font-normal text-muted">
                                  {displayGroup(h.group)}
                                </span>
                              )}
                            </div>
                            <div className="text-[11px] text-muted">{displayCode(h.code)}</div>
                          </td>
                          <td className="text-right text-metric whitespace-nowrap">
                            <div>{privacy ? '****' : fmtNum(h.cost, 2)}</div>
                            <div className="text-[11px] text-muted">
                              {privacy ? '***' : h.quantity ? `${h.quantity.toLocaleString()}股` : '—'}
                            </div>
                          </td>
                          <td className="text-right whitespace-nowrap">
                            <div className={`font-semibold ${privacy ? 'text-ink' : dirClass(h.chg)}`}>
                              {privacy ? '****' : fmtNum(h.price, 2)}
                            </div>
                            <div className={`text-[11px] font-medium ${privacy ? 'text-muted' : dirClass(h.chg)}`}>
                              {privacy ? '***' : fmtPct(h.chg)}
                            </div>
                          </td>
                          <td className="text-right whitespace-nowrap">
                            <div className={`font-bold ${privacy ? 'text-ink' : dirClass(h.pnl)}`}>
                              {privacy ? '****' : fmtPct(h.pnl)}
                            </div>
                            <div className="mt-0.5 flex justify-end">
                              {h.stage ? (
                                <StageBadge stage={h.stage} sub={h.sub} confirmed={h.sub_confirmed} />
                              ) : null}
                            </div>
                          </td>
                          <td className="min-w-[84px] whitespace-nowrap">
                            {sd ? (
                              <div>
                                <span
                                  className="font-semibold"
                                  style={{
                                    color: privacy
                                      ? 'var(--text)'
                                      : sd.status === 'exit'
                                        ? 'var(--up)'
                                        : sd.status === 'warn'
                                          ? 'var(--warn)'
                                          : 'var(--text)',
                                  }}
                                >
                                  {privacy ? '****' : fmtNum(sd.stop, 2)}
                                </span>
                                <div className="text-[11px] text-muted">
                                  {STOP_RULE_NAME[sd.rule] || sd.rule}
                                  {!privacy && sd.distance_pct != null ? ` · ${sd.distance_pct.toFixed(1)}%` : ''}
                                </div>
                              </div>
                            ) : (
                              <span className="text-muted">{privacy ? '****' : fmtNum(h.stop, 2)}</span>
                            )}
                          </td>
                          <td className="text-right whitespace-nowrap">
                            <span className="inline-flex items-center justify-end gap-0.5 whitespace-nowrap">
                              <button
                                type="button"
                                title="编辑成本与数量"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setEditingRow(h);
                                  setModalMode('edit');
                                }}
                                className="editorial-btn inline-grid h-6 w-6 place-items-center text-muted hover:bg-panel2 hover:text-ink"
                              >
                                <Pencil className="h-3.5 w-3.5" />
                              </button>
                              <button
                                type="button"
                                title="清仓删除"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setConfirmState({
                                    kind: 'deleteHolding',
                                    code: h.code,
                                    label: displayName(h),
                                  });
                                }}
                                className="editorial-btn inline-grid h-6 w-6 place-items-center text-muted hover:bg-up/10 hover:text-up"
                              >
                                <Trash2 className="h-3.5 w-3.5" />
                              </button>
                            </span>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>

          {/* Right Detail Panel */}
          <div className="space-y-5 xl:sticky xl:top-[76px] xl:max-h-[calc(100dvh-96px)] xl:overflow-y-auto">
            <Panel className="space-y-4">
              {holdingsQ.isLoading && !activeHolding ? (
                <LoadingBlock variant="chart" label="正在绘制持仓 K 线与动态止损…" />
              ) : !activeHolding ? (
                <EmptyState ambient title="请选择一只持仓" description="点击左侧持仓查看 K 线（含动态止损四线）与持仓理由时间轴。" />
              ) : (
                <>
                  <div className="flex flex-wrap items-start justify-between gap-2 border-b border-tdline pb-3">
                    <div>
                      <div className="flex items-center gap-2">
                        <h2 className="font-display text-[20px] font-bold text-ink">
                          <ShuffleText
                            text={displayName(activeHolding)}
                            triggerKey={activeHolding?.code}
                            duration={0.28}
                            stagger={0.02}
                          />
                        </h2>
                        <span className="text-[12.5px] text-muted">{displayCode(activeHolding.code)}</span>
                        {activeHolding.stage && (
                          <StageBadge stage={activeHolding.stage} sub={activeHolding.sub} />
                        )}
                      </div>
                      <MetricNumberGroup>
                        <div className="mt-1 flex flex-wrap gap-x-3 text-[12px] text-muted">
                          <span>
                            成本{' '}
                            <b className="text-ink">
                              <MetricNumber value={activeHolding.cost} digits={2} masked={privacy} />
                            </b>
                          </span>
                          <span>
                            现价{' '}
                            <b className={privacy ? 'text-ink' : dirClass(activeHolding.chg)}>
                              <MetricNumber value={activeHolding.price} digits={2} masked={privacy} />
                            </b>
                          </span>
                          <span>
                            浮盈{' '}
                            <b className={privacy ? 'text-ink' : dirClass(activeHolding.pnl)}>
                              <MetricNumber value={activeHolding.pnl} mode="pct" masked={privacy} />
                            </b>
                          </span>
                        </div>
                      </MetricNumberGroup>
                    </div>
                    <div className="flex items-center gap-1.5">
                      <AiActionButton
                        onClick={() => onOpenAI({ code: activeHolding.code, name: displayName(activeHolding) })}
                      />
                      <button
                        type="button"
                        onClick={() => onOpenRisk(activeHolding.code)}
                        className="editorial-btn inline-flex h-8 items-center gap-1 border border-line bg-transparent px-2.5 text-[12px] text-metric hover:border-ink hover:text-ink"
                      >
                        <ShieldAlert className="h-3.5 w-3.5" />
                        风险
                      </button>
                    </div>
                  </div>

                  <KlineChart
                    code={activeHolding.code}
                    name={displayName(activeHolding)}
                    height={360}
                    priceLines={stopPriceLines}
                  />

                  {activeHolding.stop_dyn?.rationale && activeHolding.stop_dyn.rationale.length > 0 && (
                    <div className="editorial-notice space-y-1 text-[12.5px]">
                      <div className="font-semibold text-ink">动态止损口径说明</div>
                      {activeHolding.stop_dyn.rationale.map((line, i) => (
                        <div key={i}>· {line}</div>
                      ))}
                    </div>
                  )}
                </>
              )}
            </Panel>

            {/* Holding Notes Timeline */}
            {activeHolding && (
              <Panel>
                <PanelHeader title="持仓理由时间轴" hint="记录买入逻辑与持仓复盘，独立保存不污染成本真源" />
                <form
                  className="mb-3 flex gap-2"
                  onSubmit={(e) => {
                    e.preventDefault();
                    if (!noteInput.trim()) return;
                    addNoteMut.mutate({ code: activeHolding.code, text: noteInput.trim() });
                  }}
                >
                  <input
                    value={noteInput}
                    onChange={(e) => setNoteInput(e.target.value)}
                    placeholder="写一条新的持仓理由或复盘…"
                    className="editorial-input flex-1"
                  />
                  <button
                    type="submit"
                    disabled={addNoteMut.isPending}
                    className="editorial-btn h-[34px] bg-action px-3.5 text-[12px] font-semibold text-action-ink disabled:opacity-50"
                  >
                    记录
                  </button>
                </form>

                {notesQ.isLoading ? (
                  <LoadingBlock compact label="正在加载持仓理由…" />
                ) : notesQ.isError ? (
                  <ErrorState
                    title="持仓理由读取失败"
                    message={notesQ.error instanceof Error ? notesQ.error.message : '请求异常'}
                    onRetry={() => void notesQ.refetch()}
                  />
                ) : (notesQ.data || []).length === 0 ? (
                  <EmptyState title="暂无持仓理由记录" description="在上方记录建仓逻辑或复盘要点。" />
                ) : (
                  <div className="divide-y divide-tdline border-t border-tdline">
                    {(notesQ.data || []).map((n) => (
                      <div
                        key={n.id}
                        className="flex items-start justify-between gap-2 py-2.5 text-[12.5px]"
                      >
                        {editNoteId === n.id ? (
                          <form
                            className="flex flex-1 gap-2"
                            onSubmit={(e) => {
                              e.preventDefault();
                              if (!editNoteText.trim()) return;
                              editNoteMut.mutate({ code: activeHolding.code, id: n.id, text: editNoteText.trim() });
                            }}
                          >
                            <input
                              value={editNoteText}
                              onChange={(e) => setEditNoteText(e.target.value)}
                              className="editorial-input !h-8 flex-1 text-[12px]"
                            />
                            <button
                              type="submit"
                              disabled={editNoteMut.isPending}
                              className="editorial-btn h-8 bg-action px-2.5 text-[11.5px] font-semibold text-action-ink"
                            >
                              保存
                            </button>
                            <button
                              type="button"
                              onClick={() => setEditNoteId(null)}
                              className="editorial-btn h-8 border border-line px-2 text-[11.5px] text-muted hover:text-ink"
                            >
                              取消
                            </button>
                          </form>
                        ) : (
                          <>
                            <div className="min-w-0 flex-1">
                              <div className="text-ink whitespace-pre-wrap">{scrubText(n.text)}</div>
                              <div className="mt-1 text-[11.5px] text-muted">{n.updated_at || n.created_at}</div>
                            </div>
                            <div className="flex shrink-0 items-center gap-1.5">
                              <button
                                type="button"
                                onClick={() => {
                                  setEditNoteId(n.id);
                                  setEditNoteText(n.text);
                                }}
                                className="text-muted hover:text-ink"
                                title="编辑"
                              >
                                <Pencil className="h-3.5 w-3.5" />
                              </button>
                              <button
                                type="button"
                                onClick={() => {
                                  setConfirmState({
                                    kind: 'deleteNote',
                                    code: activeHolding.code,
                                    id: n.id,
                                  });
                                }}
                                className="text-muted hover:text-up"
                                title="删除"
                              >
                                <Trash2 className="h-3.5 w-3.5" />
                              </button>
                            </div>
                          </>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </Panel>
            )}
          </div>
        </div>
      )}

      {/* VIEW 2: PNL CALENDAR */}
      {view === 'calendar' && (
        <Panel className="space-y-4">
          <PanelHeader
            title="盈亏日历"
            hint={
              calQ.data?.month ? (
                <>
                  {calQ.data.month} · 月度盈亏{' '}
                  <MetricNumber value={calQ.data.month_pnl} mode="signed" masked={privacy} /> 元
                </>
              ) : (
                ''
              )
            }
            actions={
              calQ.data?.months && calQ.data.months.length > 0 && (
                <select
                  aria-label="选择月份"
                  value={calMonth || calQ.data.month}
                  onChange={(e) => setCalMonth(e.target.value)}
                  className="editorial-select"
                >
                  {calQ.data.months.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>
              )
            }
          />
          {calQ.isLoading ? (
            <LoadingBlock variant="table" label="正在加载盈亏日历…" />
          ) : calQ.isError ? (
            <ErrorState
              title="盈亏日历读取异常"
              message={calQ.error instanceof Error ? calQ.error.message : '暂时无法读取月度盈亏数据'}
              onRetry={() => void calQ.refetch()}
            />
          ) : calDays.length === 0 ? (
            <EmptyState title="暂无日历记录" description="每日收盘自动记账后展示月度每日盈亏明细。" />
          ) : (
            <>
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-5 md:grid-cols-7">
                {calDays.map((d) => {
                  const pos = (d.day_pnl || 0) > 0;
                  const neg = (d.day_pnl || 0) < 0;
                  const sel = activeCalDayObj?.date === d.date;
                  return (
                    <button
                      key={d.date}
                      type="button"
                      onClick={() => setSelectedCalDay(d.date)}
                      className={`rounded-[2px] p-3 text-left transition-colors ${
                        sel ? 'border-2 border-ink' : 'border border-tdline hover:border-line'
                      }`}
                      style={{
                        background: pos ? 'var(--up-wash)' : neg ? 'var(--down-wash)' : 'transparent',
                      }}
                    >
                      <div className="text-[11.5px] text-muted">{d.date.slice(5)}</div>
                      <div className={`mt-1 font-display text-[15px] font-bold ${dirClass(d.day_pnl)}`}>
                        {privacy ? '****' : d.day_pnl != null ? fmtSigned(d.day_pnl, 0) : '—'}
                      </div>
                    </button>
                  );
                })}
              </div>

              {activeCalDayObj?.items && activeCalDayObj.items.length > 0 && (
                <div className="border-t border-line pt-4">
                  <div className="mb-2.5 text-[13px] font-semibold text-ink">
                    {activeCalDayObj.date} 个股盈亏明细
                  </div>
                  <div className="grid grid-cols-2 gap-x-4 gap-y-2 border-y border-tdline py-2 sm:grid-cols-4">
                    {activeCalDayObj.items.map((it, idx) => (
                      <div key={`${it.code}-${idx}`} className="py-1 text-[12px]">
                        <div className="font-semibold text-ink">
                          {privacy ? aliasMap.get(it.code) || maskCode() : it.name || it.code}
                        </div>
                        <div className={`mt-0.5 font-semibold ${dirClass(it.day_pnl)}`}>
                          {privacy ? '****' : fmtSigned(it.day_pnl)} 元
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </>
          )}
        </Panel>
      )}

      {/* VIEW 3: REALIZED LEDGER */}
      {view === 'realized' && (
        <Panel>
          <PanelHeader
            title="已清仓台账"
            hint={
              <>
                共 {realizedList.length} 笔 · 累计已实现{' '}
                <MetricNumber value={realizedTotal} mode="signed" masked={privacy} /> 元
              </>
            }
          />
          {realizedQ.isLoading ? (
            <LoadingBlock variant="table" label="正在加载已清仓台账…" />
          ) : realizedQ.isError ? (
            <ErrorState
              title="已清仓台账读取异常"
              message={realizedQ.error instanceof Error ? realizedQ.error.message : '暂时无法读取已清仓台账'}
              onRetry={() => void realizedQ.refetch()}
            />
          ) : realizedList.length === 0 ? (
            <EmptyState title="暂无已清仓记录" description="在当前持仓中点击清仓删除后，系统会自动结转盈亏到本台账。" />
          ) : (
            <div className="overflow-x-auto">
              <table className="editorial-table min-w-[640px]">
                <thead>
                  <tr>
                    <th>股票</th>
                    <th className="text-right">清仓日</th>
                    <th className="text-right">成本 / 卖价</th>
                    <th className="text-right">数量</th>
                    <th className="text-right">已实现盈亏</th>
                    <th>笔记</th>
                  </tr>
                </thead>
                <tbody>
                  {realizedList.map((r, i) => {
                    const sellPx = r.price ?? r.sell_price;
                    const rPnl = r.realized_pnl ?? r.pnl;
                    const rPct = r.ret_pct ?? r.pnl_pct;
                    const rowKey = r.key || `${r.code}-${i}`;
                    return (
                      <tr key={rowKey}>
                        <td className="font-semibold text-ink whitespace-nowrap">
                          {privacy ? `清仓${i + 1}` : r.name || r.code}
                          <span className="ml-1.5 text-[11.5px] font-normal text-muted">
                            {displayCode(r.code)}
                          </span>
                        </td>
                        <td className="text-right text-muted whitespace-nowrap">{r.date || '—'}</td>
                        <td className="text-right text-metric whitespace-nowrap">
                          {privacy ? '**** → ****' : `${fmtNum(r.cost, 2)} → ${fmtNum(sellPx, 2)}`}
                        </td>
                        <td className="text-right text-muted whitespace-nowrap">
                          {privacy ? '***' : fmtLocale(r.quantity, 0)}
                        </td>
                        <td className={`text-right font-semibold whitespace-nowrap ${privacy ? 'text-ink' : dirClass(rPnl)}`}>
                          {privacy ? '**** 元 (****)' : `${fmtSigned(rPnl)} 元 (${fmtPct(rPct)})`}
                        </td>
                        <td className="text-metric">
                          {editRealizedKey === r.key && r.key ? (
                            <form
                              className="flex items-center gap-1.5"
                              onSubmit={(e) => {
                                e.preventDefault();
                                saveRealizedNoteMut.mutate({ key: r.key!, note: editRealizedNote });
                              }}
                            >
                              <input
                                value={editRealizedNote}
                                onChange={(e) => setEditRealizedNote(e.target.value)}
                                className="editorial-input !h-7 flex-1 text-[12px]"
                              />
                              <button
                                type="submit"
                                className="editorial-btn h-7 bg-action px-2 text-[11.5px] font-semibold text-action-ink"
                              >
                                保存
                              </button>
                              <button
                                type="button"
                                onClick={() => setEditRealizedKey(null)}
                                className="editorial-btn h-7 border border-line px-1.5 text-[11.5px] text-muted"
                              >
                                取消
                              </button>
                            </form>
                          ) : (
                            <div className="flex items-center justify-between gap-2">
                              <span>{scrubText(r.note) || '—'}</span>
                              {r.key && !privacy && (
                                <button
                                  type="button"
                                  onClick={() => {
                                    setEditRealizedKey(r.key!);
                                    setEditRealizedNote(r.note || '');
                                  }}
                                  className="shrink-0 text-muted hover:text-ink"
                                  title="编辑笔记"
                                >
                                  <Pencil className="h-3 w-3" />
                                </button>
                              )}
                            </div>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </Panel>
      )}

      {/* Add / Edit Holding Modal */}
      <ModalShell
        open={modalMode !== 'none'}
        onClose={() => setModalMode('none')}
        title={modalMode === 'edit' && editingRow ? `编辑持仓 · ${displayName(editingRow)}` : '加入持仓'}
        maxWidthClass="max-w-[440px]"
      >
        {privacy && modalMode === 'edit' ? (
          <div className="space-y-4">
            <div className="editorial-notice editorial-notice-warn text-[12.5px]">
              隐私遮罩已开启，为避免暴露成本、股数与分组，当前禁止编辑持仓。请先关闭隐私遮罩后再修改。
            </div>
            <div className="flex justify-end">
              <button
                type="button"
                onClick={() => setModalMode('none')}
                className="editorial-btn h-9 border border-line px-4 text-[13px] text-metric hover:border-ink hover:text-ink"
              >
                关闭
              </button>
            </div>
          </div>
        ) : (
          <form onSubmit={handleModalSubmit} className="space-y-3.5">
            {modalMode === 'add' && (
              <label className="block text-[12.5px] text-metric">
                股票代码（如 300750 或 sz300750）
                <input
                  name="code"
                  required
                  placeholder="6 位代码"
                  className="editorial-input mt-1 w-full"
                />
              </label>
            )}
            <div className="grid grid-cols-2 gap-3">
              <label className="block text-[12.5px] text-metric">
                成本价（元）
                <input
                  name="cost"
                  type="number"
                  min="0"
                  step="0.001"
                  defaultValue={editingRow?.cost ?? ''}
                  className="editorial-input mt-1 w-full"
                />
              </label>
              <label className="block text-[12.5px] text-metric">
                持股数量（股）
                <input
                  name="quantity"
                  type="number"
                  min="0"
                  step="100"
                  defaultValue={editingRow?.quantity ?? ''}
                  className="editorial-input mt-1 w-full"
                />
              </label>
            </div>
            <label className="block text-[12.5px] text-metric">
              分组（可选）
              <input
                name="group"
                defaultValue={editingRow?.group || ''}
                placeholder="如 主线龙头 / 埋伏"
                className="editorial-input mt-1 w-full"
              />
            </label>
            <label className="block text-[12.5px] text-metric">
              备注（可选）
              <textarea
                name="note"
                rows={2}
                defaultValue={editingRow?.note ?? ''}
                className="mt-1 w-full rounded-[2px] border border-line bg-canvas p-2.5 text-[13px] text-ink outline-none focus:border-ink"
              />
            </label>
            <div className="flex items-center justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={() => setModalMode('none')}
                className="editorial-btn h-9 border border-line px-4 text-[13px] text-metric hover:border-ink hover:text-ink"
              >
                取消
              </button>
              <button
                type="submit"
                disabled={saveHoldingMut.isPending}
                className="editorial-btn h-9 bg-action px-4 text-[13px] font-semibold text-action-ink disabled:opacity-50"
              >
                {saveHoldingMut.isPending ? '保存中…' : '保存持仓'}
              </button>
            </div>
          </form>
        )}
      </ModalShell>

      <ConfirmModal
        open={Boolean(confirmState)}
        title={confirmState?.kind === 'deleteHolding' ? '确认清仓' : '删除持仓理由'}
        message={
          confirmState?.kind === 'deleteHolding'
            ? `确认将「${confirmState.label}」清仓并结转已实现盈亏？`
            : '确认删除这条持仓理由记录？'
        }
        confirmLabel={confirmState?.kind === 'deleteHolding' ? '确认清仓' : '删除'}
        pending={deleteHoldingMut.isPending || delNoteMut.isPending}
        onCancel={() => setConfirmState(null)}
        onConfirm={() => {
          if (!confirmState) return;
          const target = confirmState;
          setConfirmState(null);
          if (target.kind === 'deleteHolding') deleteHoldingMut.mutate(target.code);
          else delNoteMut.mutate({ code: target.code, id: target.id });
        }}
      />
    </div>
  );
}
