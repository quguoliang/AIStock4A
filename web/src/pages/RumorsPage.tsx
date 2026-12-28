import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Check, Copy, ExternalLink, RefreshCw } from 'lucide-react';
import { apiFetch } from '../lib/api';
import { safeExternalUrl } from '../lib/format';
import { EmptyState, Panel, PanelHeader, useToast } from '../components/ui';
import type { RumorDigestResponse, RumorIndexResponse, RumorItem } from '../types/api';

const RUMOR_CAT: Record<string, string> = {
  fund_flow: '资金/情绪',
  industry: '行业/板块',
  macro: '宏观政策',
  macro_policy: '宏观政策',
  stock: '个股',
  regulation: '监管',
  regulator: '监管',
  other: '其他',
};

const RUMOR_HEAT: Record<string, { label: string; color: string; bg: string }> = {
  high: { label: '高热', color: 'var(--up)', bg: 'var(--up-bg)' },
  mid: { label: '中热', color: 'var(--warn)', bg: 'var(--warn-bg)' },
  low: { label: '低热', color: 'var(--muted)', bg: 'var(--panel2)' },
};

function RumorCard({ item, unverified }: { item: RumorItem; unverified: boolean }) {
  const heat = item.heat ? RUMOR_HEAT[String(item.heat)] || null : null;
  const extUrl = safeExternalUrl(item.url);
  const meta = [item.source, item.time].filter(Boolean).join(' · ');

  return (
    <article className="border-b border-tdline py-4 first:pt-1 last:border-b-0">
      <div className="flex flex-wrap items-center gap-2">
        {extUrl ? (
          <a
            href={extUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-baseline gap-1 font-display text-[16px] font-bold leading-snug text-ink hover:text-accent"
          >
            <span>{item.title}</span>
            <ExternalLink className="h-3 w-3 shrink-0 opacity-70" />
          </a>
        ) : (
          <h4 className="font-display text-[16px] font-bold leading-snug text-ink">{item.title}</h4>
        )}
        {unverified && (
          <span
            className="rounded-[2px] border px-1.5 py-0.5 text-[10.5px] font-semibold leading-none"
            style={{
              color: 'var(--warn)',
              borderColor: 'color-mix(in srgb, var(--warn) 35%, transparent)',
              background: 'var(--warn-bg)',
            }}
          >
            未证实
          </span>
        )}
      </div>

      {item.summary && (
        <p className="mt-1.5 text-[13px] leading-relaxed text-metric">{item.summary}</p>
      )}
      {item.heat_evidence && (
        <p className="mt-1.5 text-[12px] text-muted">热度依据：{item.heat_evidence}</p>
      )}
      {item.related && (
        <p className="mt-0.5 text-[12px] text-muted">关联：{item.related}</p>
      )}

      <div className="mt-2.5 flex flex-wrap items-center gap-2 text-[11.5px] text-muted">
        {item.category && (
          <span className="rounded bg-panel2 px-1.5 py-0.5 font-medium text-metric">
            {RUMOR_CAT[item.category] || item.category}
          </span>
        )}
        {heat && (
          <span
            className="rounded px-1.5 py-0.5 font-semibold"
            style={{ color: heat.color, background: heat.bg }}
          >
            {heat.label}
          </span>
        )}
        {meta && <span className="ml-auto">{meta}</span>}
      </div>
    </article>
  );
}

export function RumorsPage() {
  const { toast } = useToast();
  const [selectedDate, setSelectedDate] = useState('');
  const [copied, setCopied] = useState(false);

  const idxQ = useQuery({
    queryKey: ['rumors-index'],
    queryFn: () => apiFetch<RumorIndexResponse>('/api/rumors/index'),
    staleTime: 60_000,
  });

  const dates = idxQ.data?.dates || [];
  const activeDay =
    selectedDate && dates.includes(selectedDate)
      ? selectedDate
      : idxQ.data?.latest || dates[0] || '';

  const digestQ = useQuery({
    queryKey: ['rumors-digest', activeDay],
    queryFn: () =>
      apiFetch<RumorDigestResponse>(`/api/rumors/digest?date=${encodeURIComponent(activeDay)}`),
    enabled: Boolean(activeDay),
    staleTime: 60_000,
  });

  const d: RumorDigestResponse = digestQ.data?.data || digestQ.data || {};
  const counts = d.counts || {};
  const top3 = d.top3 || [];
  const categories = d.categories || {};
  const debunked = d.debunked || [];
  const facts = d.facts || [];
  const markdown = digestQ.data?.markdown || d.markdown || '';

  const copyMarkdown = async () => {
    if (!markdown) {
      toast('早报原文为空', true);
      return;
    }
    try {
      await navigator.clipboard.writeText(markdown);
      setCopied(true);
      toast('早报全文已复制');
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      toast('无法访问剪贴板，请展开下方原文复制', true);
    }
  };

  return (
    <div className="mx-auto max-w-[1440px] space-y-4 px-3.5 py-4 md:px-7">
      {/* Top Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="text-[12.5px] text-muted">
          {d.date ? (
            <>
              <b className="text-ink">{d.date}</b>
              {d.generated_at ? ` · ${d.generated_at}` : ''}
              {d.rounds != null ? ` · ${d.rounds} 轮采集` : ''}
            </>
          ) : (
            <span>传闻与事实严格隔离 · 每日 08:30 汇总前一日市场传闻早报</span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label="早报日期"
            value={activeDay}
            disabled={!dates.length}
            onChange={(e) => setSelectedDate(e.target.value)}
            className="h-9 rounded-[10px] border border-line bg-panel px-3 text-[12.5px] font-medium text-ink"
          >
            {dates.length ? (
              dates.map((day) => (
                <option key={day} value={day}>
                  {day}
                </option>
              ))
            ) : (
              <option value="">暂无数据</option>
            )}
          </select>
          <button
            type="button"
            onClick={() => void copyMarkdown()}
            disabled={!markdown}
            className="inline-flex h-9 items-center gap-1.5 rounded-[10px] border border-line bg-panel px-3 text-[12.5px] font-medium text-metric hover:bg-panel2 hover:text-ink disabled:opacity-50"
          >
            {copied ? <Check className="h-3.5 w-3.5 text-down" /> : <Copy className="h-3.5 w-3.5" />}
            {copied ? '已复制' : '复制早报'}
          </button>
          {activeDay && (
            <button
              type="button"
              disabled={!markdown}
              onClick={() => {
                if (!markdown) return;
                const blob = new Blob([markdown], { type: 'text/markdown;charset=utf-8' });
                const url = URL.createObjectURL(blob);
                window.open(url, '_blank', 'noopener,noreferrer');
                window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
              }}
              className="inline-flex h-9 items-center gap-1.5 rounded-[10px] border border-line bg-panel px-3 text-[12.5px] font-medium text-metric hover:bg-panel2 hover:text-ink disabled:opacity-50"
            >
              Markdown 原文
              <ExternalLink className="h-3.5 w-3.5" />
            </button>
          )}
          <button
            type="button"
            onClick={() => {
              void idxQ.refetch();
              if (activeDay) void digestQ.refetch();
              toast('正在重新读取早报…');
            }}
            className="inline-flex h-9 items-center gap-1.5 rounded-[10px] border border-line bg-panel px-3 text-[12.5px] font-medium text-metric hover:bg-panel2 hover:text-ink"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${digestQ.isFetching ? 'animate-spin' : ''}`} />
            刷新
          </button>
        </div>
      </div>

      {idxQ.isError || digestQ.isError ? (
        <Panel>
          <EmptyState
            title="早报加载失败"
            description={
              (idxQ.error || digestQ.error) instanceof Error
                ? (idxQ.error || digestQ.error)!.message
                : '请稍后重试'
            }
          />
        </Panel>
      ) : !activeDay && !idxQ.isLoading ? (
        <Panel>
          <EmptyState
            title="还没有任何小作文早报"
            description="每半小时采集一次，每日 8:30 整理前一日传闻；首次产出后本页自动显示。"
          />
        </Panel>
      ) : digestQ.isLoading ? (
        <div className="space-y-4">
          <div className="desk-card h-24 animate-pulse bg-panel2/60" />
          <div className="desk-card h-64 animate-pulse bg-panel2/60" />
        </div>
      ) : (
        <>
          {/* KPI Strip */}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
            {[
              { k: '原始条目', v: counts.raw, cls: 'text-ink' },
              { k: '去重后', v: counts.unique, cls: 'text-ink' },
              { k: '未证实传闻', v: counts.rumors, cls: 'text-up' },
              { k: '已辟谣', v: counts.debunked, cls: 'text-warn' },
              { k: '消息面事实', v: counts.facts, cls: 'text-down' },
            ].map((cell) => (
              <div key={cell.k} className="desk-card px-4 py-3">
                <div className="text-[11.5px] text-muted">{cell.k}</div>
                <div className={`mt-0.5 font-display text-[24px] font-bold ${cell.cls}`}>
                  {cell.v ?? '—'}
                </div>
              </div>
            ))}
          </div>

          {/* TOP 3 Highlight */}
          <Panel>
            <PanelHeader title="热度 TOP 3 传闻" hint="仅反映市场讨论度，不代表事实真实性" />
            {top3.length === 0 ? (
              <p className="text-[12.5px] text-muted">今日暂无高热传闻</p>
            ) : (
              <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                {top3.map((it, i) => {
                  const heat = RUMOR_HEAT[String(it.heat || 'low')] || RUMOR_HEAT.low;
                  const extUrl = safeExternalUrl(it.url);
                  return (
                    <div
                      key={`${it.title}-${i}`}
                      className="rounded-xl border border-tdline bg-panel2 p-4"
                    >
                      <div className="flex items-center justify-between text-[11.5px]">
                        <span className="font-display font-bold text-ink">TOP {i + 1}</span>
                        <span
                          className="rounded px-1.5 py-0.5 font-semibold"
                          style={{ color: heat.color, background: heat.bg }}
                        >
                          {heat.label}
                        </span>
                      </div>
                      <h4 className="mt-2 font-display text-[14px] font-bold leading-snug text-ink">
                        {extUrl ? (
                          <a
                            href={extUrl}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="hover:text-accent"
                          >
                            {it.title} ↗
                          </a>
                        ) : (
                          it.title
                        )}
                      </h4>
                      {it.heat_evidence && (
                        <p className="mt-1.5 text-[12px] text-metric">{it.heat_evidence}</p>
                      )}
                      {it.related && (
                        <p className="mt-1 text-[11.5px] text-muted">关联：{it.related}</p>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </Panel>

          {/* Categorized Unverified Rumors */}
          <Panel>
            <PanelHeader title="未证实传闻（按类别）" hint="请务必与公告原文交叉核对" />
            {Object.values(categories).every((arr) => !arr?.length) ? (
              <p className="text-[12.5px] text-muted">今日未抓到未证实传闻</p>
            ) : (
              <div className="space-y-5">
                {Object.entries(categories).map(([catKey, arr]) => {
                  if (!arr || !arr.length) return null;
                  return (
                    <div key={catKey}>
                      <div className="mb-2.5 flex items-center gap-2 text-[13px] font-semibold text-ink">
                        <span>▸ {RUMOR_CAT[catKey] || catKey}</span>
                        <span className="text-[11.5px] font-normal text-muted">{arr.length} 条</span>
                      </div>
                      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                        {arr.map((it, i) => (
                          <RumorCard key={`${catKey}-${i}`} item={it} unverified />
                        ))}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </Panel>

          {/* Debunked & Facts */}
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <Panel>
              <PanelHeader title="已辟谣" hint={`${debunked.length} 条`} />
              {debunked.length === 0 ? (
                <p className="text-[12.5px] text-muted">无</p>
              ) : (
                <div className="space-y-3">
                  {debunked.map((it, i) => (
                    <RumorCard key={`db-${i}`} item={it} unverified={false} />
                  ))}
                </div>
              )}
            </Panel>

            <Panel>
              <PanelHeader title="消息面事实" hint={`${facts.length} 条`} />
              {facts.length === 0 ? (
                <p className="text-[12.5px] text-muted">无</p>
              ) : (
                <div className="space-y-3">
                  {facts.map((it, i) => (
                    <RumorCard key={`fc-${i}`} item={it} unverified={false} />
                  ))}
                </div>
              )}
            </Panel>
          </div>

          {/* Raw Markdown & Disclaimer */}
          {markdown && (
            <Panel>
              <details>
                <summary className="cursor-pointer font-display text-[14px] font-bold text-ink">
                  展开早报 Markdown 原文
                </summary>
                <pre className="mt-3 max-h-[420px] overflow-auto whitespace-pre-wrap rounded-xl border border-tdline bg-panel2 p-4 font-sans text-[12.5px] leading-relaxed text-metric">
                  {markdown}
                </pre>
              </details>
            </Panel>
          )}

          {d.disclaimer && (
            <p className="pb-2 text-center text-[12px] text-muted">{d.disclaimer}</p>
          )}
        </>
      )}
    </div>
  );
}
