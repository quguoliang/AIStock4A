import { useEffect, useMemo, useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  BookOpen,
  Eye,
  EyeOff,
  Pencil,
  Plus,
  ShieldAlert,
  Trash2,
  X,
} from 'lucide-react';
import { apiFetch } from '../lib/api';
import { dirClass, fmtLocale, fmtMoney, fmtNum, fmtPct, fmtSigned } from '../lib/format';
import { EmptyState, LoadingBlock, Panel, PanelHeader, SegmentedControl, StageBadge, useToast } from '../components/ui';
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

const STOP_RULE_COLOR: Record<string, string> = {
  cost: '#6f695d',
  trail: '#1d4e63',
  pivot: '#9a5b13',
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
    if (!activeHolding) return [];
    const lines: PriceLine[] = [];
    if (activeHolding.cost) {
      lines.push({
        price: activeHolding.cost,
        label: `成本 ${activeHolding.cost.toFixed(2)}`,
        color: '#ca8a04',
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
          color: live ? '#b42318' : STOP_RULE_COLOR[k] || '#6f695d',
          dashed: !live,
        });
      });
    }
    return lines;
  }, [activeHolding]);

  const handleModalSubmit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const fd = new FormData(e.currentTarget);
    const code = String(fd.get('code') || editingRow?.code || '').trim();
    const costRaw = String(fd.get('cost') || '').trim();
    const qtyRaw = String(fd.get('quantity') || '').trim();
    const group = privacy && modalMode === 'edit' ? editingRow?.group || '' : String(fd.get('group') || '').trim();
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
    <div className="mx-auto max-w-[1680px] space-y-5 px-4 py-4 md:px-8 md:py-5">
      {/* Top Broadsheet KPI Strip */}
      <div
        className="grid grid-cols-1 border-t border-b border-line divide-y sm:grid-cols-3 sm:divide-y-0 sm:divide-x divide-line"
        style={{ borderTopColor: 'var(--line-strong)' }}
      >
        {[
          {
            label: '今日盈亏',
            loading: !privacy && pnlQ.isLoading,
            val: privacy ? '****' : sum?.day_pnl != null ? `${fmtSigned(sum.day_pnl)} 元` : '—',
            sub: sum?.day_pct != null ? fmtPct(sum.day_pct) : '待收盘核算',
            cls: dirClass(sum?.day_pnl),
          },
          {
            label: '累计盈亏（含已清仓）',
            loading: !privacy && pnlQ.isLoading,
            val: privacy ? '****' : allTotalPnl != null ? `${fmtSigned(allTotalPnl)} 元` : '—',
            sub: privacy
              ? sum?.total_pct != null
                ? `持仓收益率 ${fmtPct(sum.total_pct)}`
                : '—'
              : `持仓 ${sum?.total_pnl != null ? fmtSigned(sum.total_pnl, 0) : '—'} · 已清仓 ${
                  sum?.realized_pnl != null ? fmtSigned(sum.realized_pnl, 0) : '0'
                }`,
            cls: dirClass(allTotalPnl),
          },
          {
            label: '当前持仓市值',
            loading: !privacy && pnlQ.isLoading,
            val: privacy ? '****' : sum?.market_value != null ? fmtMoney(sum.market_value) : '—',
            sub: holdingsQ.isLoading ? '' : `共 ${holdings.length} 只持仓`,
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
                <div className={`mt-1.5 font-display text-[30px] font-bold leading-none tracking-[-0.025em] ${card.cls}`}>
                  {card.val}
                </div>
                <div className="mt-1.5 text-[12px] text-muted">{card.sub || '—'}</div>
              </>
            )}
          </div>
        ))}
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
        <div className="grid grid-cols-1 items-start gap-4 xl:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
          <Panel>
            <div className="mb-3 flex flex-wrap items-center gap-1.5">
              <span className="text-[11.5px] text-muted">分组</span>
              {groupNames.map((g) => (
                <button
                  key={g}
                  type="button"
                  onClick={() => setGroupFilter(g)}
                  className={`rounded-lg border px-2.5 py-1 text-[12px] font-medium ${
                    groupFilter === g
                      ? 'border-action bg-action text-action-ink'
                      : 'border-line bg-panel2 text-metric hover:text-ink'
                  }`}
                >
                  {g === 'all' ? '全部' : displayGroup(g)}
                </button>
              ))}
            </div>

            {holdingsQ.isLoading ? (
              <LoadingBlock variant="table" label="正在加载持仓与动态止损…" />
            ) : shownHoldings.length === 0 ? (
              <EmptyState
                title="当前持仓为空"
                description="点击右上角「＋ 加入持仓」录入股票代码、成本价和股数，系统将自动计算动态保护止损位。"
              />
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[490px] border-collapse text-[12px]">
                  <thead className="bg-panel2 text-[11px] font-semibold text-muted">
                    <tr>
                      <th className="rounded-l-lg px-2 py-2 text-left">股票</th>
                      <th className="px-1.5 py-2 text-right">成本 / 股数</th>
                      <th className="px-1.5 py-2 text-right">现价 / 涨跌</th>
                      <th className="px-1.5 py-2 text-right">浮盈 / 阶段</th>
                      <th className="px-1.5 py-2 text-left">动态止损</th>
                      <th className="rounded-r-lg px-1.5 py-2 text-right">操作</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-tdline">
                    {shownHoldings.map((h) => {
                      const active = activeHolding?.code === h.code;
                      const sd = h.stop_dyn;
                      return (
                        <tr
                          key={h.code}
                          onClick={() => setSelectedCode(h.code)}
                          className={`cursor-pointer transition-colors ${
                            active ? 'bg-panel2 ring-1 ring-inset ring-accent/40' : 'hover:bg-panel2/60'
                          }`}
                        >
                          <td className="px-2 py-2.5 whitespace-nowrap">
                            <div className="flex items-center gap-1 font-semibold text-ink">
                              <span>{displayName(h)}</span>
                              {h.group && (
                                <span className="rounded bg-panel2 px-1 py-0.5 text-[10px] font-normal text-muted">
                                  {displayGroup(h.group)}
                                </span>
                              )}
                            </div>
                            <div className="text-[10.5px] text-muted">{displayCode(h.code)}</div>
                          </td>
                          <td className="px-1.5 py-2.5 text-right text-metric whitespace-nowrap">
                            <div>{fmtNum(h.cost, 2)}</div>
                            <div className="text-[10.5px] text-muted">
                              {privacy ? '***' : h.quantity ? `${h.quantity.toLocaleString()}股` : '—'}
                            </div>
                          </td>
                          <td className="px-1.5 py-2.5 text-right whitespace-nowrap">
                            <div className={`font-semibold ${dirClass(h.chg)}`}>{fmtNum(h.price, 2)}</div>
                            <div className={`text-[10.5px] font-medium ${dirClass(h.chg)}`}>{fmtPct(h.chg)}</div>
                          </td>
                          <td className="px-1.5 py-2.5 text-right whitespace-nowrap">
                            <div className={`font-bold ${dirClass(h.pnl)}`}>{fmtPct(h.pnl)}</div>
                            <div className="mt-0.5 flex justify-end">
                              {h.stage ? (
                                <StageBadge stage={h.stage} sub={h.sub} confirmed={h.sub_confirmed} />
                              ) : null}
                            </div>
                          </td>
                          <td className="px-1.5 py-2.5 whitespace-nowrap">
                            {sd ? (
                              <div>
                                <span
                                  className="font-semibold"
                                  style={{
                                    color:
                                      sd.status === 'exit'
                                        ? 'var(--up)'
                                        : sd.status === 'warn'
                                          ? 'var(--warn)'
                                          : 'var(--ink)',
                                  }}
                                >
                                  {fmtNum(sd.stop, 2)}
                                </span>
                                <div className="text-[10.5px] text-muted">
                                  {STOP_RULE_NAME[sd.rule] || sd.rule}
                                  {sd.distance_pct != null ? ` · ${sd.distance_pct.toFixed(1)}%` : ''}
                                </div>
                              </div>
                            ) : (
                              <span className="text-muted">{fmtNum(h.stop, 2)}</span>
                            )}
                          </td>
                          <td className="px-1.5 py-2.5 text-right whitespace-nowrap">
                            <button
                              type="button"
                              title="编辑成本与数量"
                              onClick={(e) => {
                                e.stopPropagation();
                                setEditingRow(h);
                                setModalMode('edit');
                              }}
                              className="inline-grid h-6 w-6 place-items-center rounded-md text-muted hover:bg-panel hover:text-ink"
                            >
                              <Pencil className="h-3.5 w-3.5" />
                            </button>
                            <button
                              type="button"
                              title="清仓删除"
                              onClick={(e) => {
                                e.stopPropagation();
                                if (window.confirm(`确认将「${displayName(h)}」清仓并结转已实现盈亏？`)) {
                                  deleteHoldingMut.mutate(h.code);
                                }
                              }}
                              className="inline-grid h-7 w-7 place-items-center rounded-md text-muted hover:bg-up/10 hover:text-up"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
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
          <div className="space-y-4 xl:sticky xl:top-[76px]">
            <Panel className="space-y-4">
              {holdingsQ.isLoading && !activeHolding ? (
                <LoadingBlock variant="chart" label="正在绘制持仓 K 线与动态止损…" />
              ) : !activeHolding ? (
                <EmptyState title="请选择一只持仓" description="查看持仓 K 线（含动态止损四线）与持仓理由时间轴。" />
              ) : (
                <>
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div>
                      <div className="flex items-center gap-2">
                        <h2 className="font-display text-[20px] font-bold text-ink">
                          {displayName(activeHolding)}
                        </h2>
                        <span className="text-[12.5px] text-muted">{displayCode(activeHolding.code)}</span>
                        {activeHolding.stage && (
                          <StageBadge stage={activeHolding.stage} sub={activeHolding.sub} />
                        )}
                      </div>
                      <div className="mt-1 flex flex-wrap gap-x-3 text-[12px] text-muted">
                        <span>成本 <b className="text-ink">{fmtNum(activeHolding.cost, 2)}</b></span>
                        <span>现价 <b className={dirClass(activeHolding.chg)}>{fmtNum(activeHolding.price, 2)}</b></span>
                        <span>浮盈 <b className={dirClass(activeHolding.pnl)}>{fmtPct(activeHolding.pnl)}</b></span>
                      </div>
                    </div>
                    <div className="flex items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => onOpenAI({ code: activeHolding.code, name: displayName(activeHolding) })}
                        className="editorial-btn inline-flex h-8 items-center gap-1 border border-line bg-panel2/70 px-2.5 text-[12px] font-semibold text-ink hover:border-muted hover:bg-panel2"
                      >
                        <BookOpen className="h-3.5 w-3.5 text-up" />
                        AI 研判
                      </button>
                      <button
                        type="button"
                        onClick={() => onOpenRisk(activeHolding.code)}
                        className="inline-flex h-8 items-center gap-1 rounded-lg border border-line bg-panel2 px-2.5 text-[12px] text-metric hover:text-ink"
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
                    <div className="rounded-xl border border-tdline bg-panel2 p-3 text-[12px] text-metric space-y-1">
                      <div className="font-semibold text-ink">动态止损口径说明</div>
                      {activeHolding.stop_dyn.rationale.map((line, i) => (
                        <div key={i}>• {line}</div>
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
                    className="h-9 flex-1 rounded-lg border border-line bg-panel2 px-3 text-[12.5px] text-ink outline-none focus:border-ink"
                  />
                  <button
                    type="submit"
                    disabled={addNoteMut.isPending}
                    className="h-9 rounded-lg bg-action px-3.5 text-[12px] font-semibold text-action-ink disabled:opacity-50"
                  >
                    记录
                  </button>
                </form>

                {notesQ.isLoading ? (
                  <LoadingBlock compact label="正在加载持仓理由…" />
                ) : (notesQ.data || []).length === 0 ? (
                  <p className="text-[12px] text-muted">暂无持仓理由记录</p>
                ) : (
                  <div className="space-y-2">
                    {(notesQ.data || []).map((n) => (
                      <div
                        key={n.id}
                        className="flex items-start justify-between gap-2 rounded-xl border border-tdline bg-panel2/60 p-3 text-[12.5px]"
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
                              className="h-8 flex-1 rounded-lg border border-line bg-panel px-2.5 text-[12px] text-ink"
                            />
                            <button
                              type="submit"
                              disabled={editNoteMut.isPending}
                              className="h-8 rounded-lg bg-action px-2.5 text-[11.5px] font-semibold text-action-ink"
                            >
                              保存
                            </button>
                            <button
                              type="button"
                              onClick={() => setEditNoteId(null)}
                              className="h-8 rounded-lg border border-line px-2 text-[11.5px] text-muted"
                            >
                              取消
                            </button>
                          </form>
                        ) : (
                          <>
                            <div className="min-w-0 flex-1">
                              <div className="text-ink whitespace-pre-wrap">{scrubText(n.text)}</div>
                              <div className="mt-1 text-[11px] text-muted">{n.updated_at || n.created_at}</div>
                            </div>
                            <div className="flex shrink-0 items-center gap-1">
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
                                  if (window.confirm('确认删除这条持仓理由记录？')) {
                                    delNoteMut.mutate({ code: activeHolding.code, id: n.id });
                                  }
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
            hint={calQ.data?.month ? `${calQ.data.month} · 月度盈亏 ${privacy ? '****' : fmtSigned(calQ.data.month_pnl)} 元` : ''}
            actions={
              calQ.data?.months && calQ.data.months.length > 0 && (
                <select
                  aria-label="选择月份"
                  value={calMonth || calQ.data.month}
                  onChange={(e) => setCalMonth(e.target.value)}
                  className="h-8 rounded-lg border border-line bg-panel2 px-2.5 text-[12px] text-ink"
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
          ) : calDays.length === 0 ? (
            <EmptyState title="暂无日历记录" description="每日收盘自动记账后展示月度每日盈亏明细。" />
          ) : (
            <>
              <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-5 md:grid-cols-7">
                {calDays.map((d) => {
                  const pos = (d.day_pnl || 0) > 0;
                  const neg = (d.day_pnl || 0) < 0;
                  const sel = activeCalDayObj?.date === d.date;
                  return (
                    <button
                      key={d.date}
                      type="button"
                      onClick={() => setSelectedCalDay(d.date)}
                      className={`rounded-xl border p-3 text-left transition-all ${
                        sel ? 'ring-2 ring-accent border-accent' : 'border-tdline'
                      }`}
                      style={{
                        background: pos ? 'var(--up-wash)' : neg ? 'var(--down-wash)' : 'var(--panel2)',
                      }}
                    >
                      <div className="text-[11px] text-muted">{d.date.slice(5)}</div>
                      <div className={`mt-1 font-display text-[15px] font-bold ${dirClass(d.day_pnl)}`}>
                        {privacy ? '****' : d.day_pnl != null ? fmtSigned(d.day_pnl, 0) : '—'}
                      </div>
                    </button>
                  );
                })}
              </div>

              {activeCalDayObj?.items && activeCalDayObj.items.length > 0 && (
                <div className="rounded-xl border border-line bg-panel2 p-4">
                  <div className="mb-2 text-[13px] font-semibold text-ink">
                    {activeCalDayObj.date} 个股盈亏明细
                  </div>
                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                    {activeCalDayObj.items.map((it, idx) => (
                      <div key={`${it.code}-${idx}`} className="rounded-lg bg-panel px-3 py-2 text-[12px]">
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
            hint={`共 ${realizedList.length} 笔 · 累计已实现 ${privacy ? '****' : fmtSigned(realizedTotal)} 元`}
          />
          {realizedQ.isLoading ? (
            <LoadingBlock variant="table" label="正在加载已清仓台账…" />
          ) : realizedList.length === 0 ? (
            <EmptyState title="暂无已清仓记录" description="在当前持仓中点击清仓删除后，系统会自动结转盈亏到本台账。" />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[640px] border-collapse text-[12.5px]">
                <thead className="bg-panel2 text-[11.5px] text-muted">
                  <tr>
                    <th className="rounded-l-lg px-3 py-2 text-left">股票</th>
                    <th className="px-2 py-2 text-right">清仓日</th>
                    <th className="px-2 py-2 text-right">成本 / 卖价</th>
                    <th className="px-2 py-2 text-right">数量</th>
                    <th className="px-2 py-2 text-right">已实现盈亏</th>
                    <th className="rounded-r-lg px-3 py-2 text-left">笔记</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-tdline">
                  {realizedList.map((r, i) => {
                    const sellPx = r.price ?? r.sell_price;
                    const rPnl = r.realized_pnl ?? r.pnl;
                    const rPct = r.ret_pct ?? r.pnl_pct;
                    const rowKey = r.key || `${r.code}-${i}`;
                    return (
                      <tr key={rowKey} className="hover:bg-panel2/60">
                        <td className="px-3 py-2.5 font-semibold text-ink whitespace-nowrap">
                          {privacy ? `清仓${i + 1}` : r.name || r.code}
                          <span className="ml-1.5 text-[11px] font-normal text-muted">
                            {displayCode(r.code)}
                          </span>
                        </td>
                        <td className="px-2 py-2.5 text-right text-muted whitespace-nowrap">{r.date || '—'}</td>
                        <td className="px-2 py-2.5 text-right text-metric whitespace-nowrap">
                          {fmtNum(r.cost, 2)} → {fmtNum(sellPx, 2)}
                        </td>
                        <td className="px-2 py-2.5 text-right text-muted whitespace-nowrap">
                          {privacy ? '***' : fmtLocale(r.quantity, 0)}
                        </td>
                        <td className={`px-2 py-2.5 text-right font-semibold whitespace-nowrap ${dirClass(rPnl)}`}>
                          {privacy ? '****' : fmtSigned(rPnl)} 元 ({fmtPct(rPct)})
                        </td>
                        <td className="px-3 py-2.5 text-metric">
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
                                className="h-7 flex-1 rounded border border-line bg-panel px-2 text-[12px] text-ink"
                              />
                              <button
                                type="submit"
                                className="h-7 rounded bg-action px-2 text-[11px] font-semibold text-action-ink"
                              >
                                保存
                              </button>
                              <button
                                type="button"
                                onClick={() => setEditRealizedKey(null)}
                                className="h-7 rounded border border-line px-1.5 text-[11px] text-muted"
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
      {modalMode !== 'none' && (
        <div
          className="fixed inset-0 z-[142] flex items-center justify-center bg-black/55 p-4 backdrop-blur-[2px]"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setModalMode('none');
          }}
        >
          <div className="desk-float w-full max-w-[420px] p-6">
            <div className="mb-4 flex items-center justify-between">
              <h3 className="font-display text-[17px] font-bold text-ink">
                {modalMode === 'edit' && editingRow ? `编辑持仓 · ${displayName(editingRow)}` : '加入持仓'}
              </h3>
              <button
                type="button"
                onClick={() => setModalMode('none')}
                className="grid h-7 w-7 place-items-center rounded-lg text-muted hover:bg-panel2 hover:text-ink"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <form onSubmit={handleModalSubmit} className="space-y-3">
              {modalMode === 'add' && (
                <label className="block text-[12.5px] text-metric">
                  股票代码（如 300750 或 sz300750）
                  <input
                    name="code"
                    required
                    placeholder="6 位代码"
                    className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink"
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
                    className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink"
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
                    className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink"
                  />
                </label>
              </div>
              <label className="block text-[12.5px] text-metric">
                分组（可选）
                <input
                  name="group"
                  defaultValue={editingRow?.group ? displayGroup(editingRow.group) : ''}
                  disabled={privacy}
                  placeholder="如 主线龙头 / 埋伏"
                  className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink disabled:opacity-60"
                />
              </label>
              <label className="block text-[12.5px] text-metric">
                备注（可选）
                <textarea
                  name="note"
                  rows={2}
                  defaultValue={editingRow?.note ?? ''}
                  className="mt-1 w-full rounded-lg border border-line bg-panel2 p-2.5 text-ink"
                />
              </label>
              <button
                type="submit"
                disabled={saveHoldingMut.isPending}
                className="h-9 w-full rounded-[10px] bg-action text-[13px] font-semibold text-action-ink disabled:opacity-50"
              >
                {saveHoldingMut.isPending ? '保存中…' : '保存持仓'}
              </button>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
