import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Check, Copy, ExternalLink, RefreshCw } from 'lucide-react';
import { apiFetch } from '../lib/api';
import { safeExternalUrl } from '../lib/format';
import { ShuffleText } from '../components/reactbits/Shuffle';
import {
  EmptyState,
  ErrorState,
  KpiRibbon,
  LoadingBlock,
  Panel,
  PanelHeader,
  useToast,
} from '../components/ui';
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
    <article className="border-b border-tdline py-4">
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
          <span className="rounded-[2px] border border-line bg-panel2/50 px-1.5 py-0.5 font-medium text-metric">
            {RUMOR_CAT[item.category] || item.category}
          </span>
        )}
        {heat && (
          <span
            className="rounded-[2px] px-1.5 py-0.5 font-semibold"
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
    placeholderData: (prev) => prev,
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

  const isRefreshing = idxQ.isFetching || digestQ.isFetching;

  return (
    <div className="page-frame space-y-5">
      {/* Top Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="text-[12.5px] text-muted">
          {d.date ? (
            <>
              <b className="text-ink">
                <ShuffleText text={d.date} triggerKey={activeDay} duration={0.28} stagger={0.02} />
              </b>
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
            className="editorial-select font-medium"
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
            className="editorial-btn inline-flex h-8 items-center gap-1.5 border border-line bg-transparent px-3 text-[12px] font-medium text-metric hover:border-ink hover:text-ink disabled:opacity-50"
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
              className="editorial-btn inline-flex h-8 items-center gap-1.5 border border-line bg-transparent px-3 text-[12px] font-medium text-metric hover:border-ink hover:text-ink disabled:opacity-50"
            >
              Markdown 原文
              <ExternalLink className="h-3.5 w-3.5" />
            </button>
          )}
          <button
            type="button"
            disabled={isRefreshing}
            onClick={() => {
              void idxQ.refetch();
              if (activeDay) void digestQ.refetch();
              toast('正在重新读取早报…');
            }}
            className="editorial-btn inline-flex h-8 items-center gap-1.5 border border-line bg-transparent px-3 text-[12px] font-medium text-metric hover:border-ink hover:text-ink disabled:opacity-60"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            {isRefreshing ? '读取中…' : '刷新'}
          </button>
        </div>
      </div>

      {idxQ.isError || digestQ.isError ? (
        <Panel>
          <ErrorState
            title="早报读取异常"
            message={
              (idxQ.error || digestQ.error) instanceof Error
                ? (idxQ.error || digestQ.error)!.message
                : '暂时无法读取传闻早报数据'
            }
            onRetry={() => {
              void idxQ.refetch();
              if (activeDay) void digestQ.refetch();
            }}
          />
        </Panel>
      ) : idxQ.isLoading || (Boolean(activeDay) && digestQ.isLoading) ? (
        <Panel>
          <LoadingBlock variant="feed" label="正在加载小作文早报…" />
        </Panel>
      ) : !activeDay ? (
        <Panel>
          <EmptyState
            className="border-y-0"
            title="暂无市场传闻早报"
            description="系统每半小时采集一次公开舆情，每日 08:30 汇总前一日早报；首次生成后将在此呈现。"
          />
        </Panel>
      ) : (
        <>
          {/* Unified Broadsheet KPI Ribbon */}
          <KpiRibbon
            items={[
              {
                label: '原始条目',
                value: counts.raw ?? '—',
                numeric: { value: counts.raw, mode: 'int', digits: 0 },
              },
              {
                label: '去重后',
                value: counts.unique ?? '—',
                numeric: { value: counts.unique, mode: 'int', digits: 0 },
              },
              {
                label: '未证实传闻',
                value: counts.rumors ?? '—',
                numeric: { value: counts.rumors, mode: 'int', digits: 0 },
                tone: 'up',
              },
              {
                label: '已辟谣',
                value: counts.debunked ?? '—',
                numeric: { value: counts.debunked, mode: 'int', digits: 0 },
                tone: 'warn',
              },
              {
                label: '消息面事实',
                value: counts.facts ?? '—',
                numeric: { value: counts.facts, mode: 'int', digits: 0 },
                tone: 'down',
              },
            ]}
          />

          {/* Ranked Editorial Top 3 Dispatch */}
          <Panel>
            <div>
              <PanelHeader title="市场关注度前三" hint="仅反映讨论热度，不代表事实真伪" />
              {top3.length === 0 ? (
                <p className="text-[12.5px] text-muted">本期未收录高热传闻</p>
              ) : (
                <div className="grid grid-cols-1 divide-y divide-line border-y border-line md:grid-cols-3 md:divide-y-0 md:divide-x">
                  {top3.map((it, i) => {
                    const heat = RUMOR_HEAT[String(it.heat || 'low')] || RUMOR_HEAT.low;
                    const extUrl = safeExternalUrl(it.url);
                    const rankNo = String(i + 1).padStart(2, '0');
                    return (
                      <div
                        key={`${it.title}-${i}`}
                        className={`py-4 ${
                          i === 0 ? 'md:pr-5' : i === top3.length - 1 ? 'md:pl-5' : 'md:px-5'
                        }`}
                      >
                        <div className="flex items-center justify-between text-[11.5px]">
                          <ShuffleText
                            text={rankNo}
                            triggerKey={activeDay}
                            duration={0.28}
                            stagger={0.02}
                            shuffleTimes={2}
                            className="font-display text-[15px] font-bold tracking-tight text-ink"
                          />
                          <span
                            className="rounded-[2px] px-1.5 py-0.5 font-semibold"
                            style={{ color: heat.color, background: heat.bg }}
                          >
                            {heat.label}
                          </span>
                        </div>
                        <h4 className="mt-2 font-display text-[15px] font-bold leading-snug text-ink">
                          {extUrl ? (
                            <a
                              href={extUrl}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex items-baseline gap-1 hover:text-accent"
                            >
                              <span>{it.title}</span>
                              <ExternalLink className="h-3 w-3 shrink-0 opacity-70" />
                            </a>
                          ) : (
                            it.title
                          )}
                        </h4>
                        {it.heat_evidence && (
                          <p className="mt-1.5 text-[12.5px] leading-relaxed text-metric">{it.heat_evidence}</p>
                        )}
                        {it.related && (
                          <p className="mt-1 text-[11.5px] text-muted">关联：{it.related}</p>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </Panel>

          {/* Categorized Unverified Rumors */}
          <Panel>
            <PanelHeader title="未证实传闻（按类别）" hint="请务必与公告原文交叉核对" />
            {Object.values(categories).every((arr) => !arr?.length) ? (
              <p className="text-[12.5px] text-muted">本期未收录未证实传闻</p>
            ) : (
              <div className="space-y-6">
                {Object.entries(categories).map(([catKey, arr]) => {
                  if (!arr || !arr.length) return null;
                  return (
                    <div key={catKey}>
                      <div className="mb-2 flex items-baseline justify-between border-b border-line pb-1.5">
                        <h4 className="font-display text-[14px] font-bold text-ink">
                          {RUMOR_CAT[catKey] || catKey}
                        </h4>
                        <span className="text-[11.5px] text-muted">{arr.length} 条</span>
                      </div>
                      <div className="overflow-hidden">
                        <div className="grid grid-cols-1 gap-x-6 lg:grid-cols-2 -mb-px">
                          {arr.map((it, i) => (
                            <RumorCard key={`${catKey}-${i}`} item={it} unverified />
                          ))}
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </Panel>

          {/* Debunked & Facts */}
          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
            <Panel>
              <PanelHeader title="已辟谣" hint={`${debunked.length} 条`} />
              {debunked.length === 0 ? (
                <p className="text-[12.5px] text-muted">本期无辟谣条目</p>
              ) : (
                <div>
                  {debunked.map((it, i) => (
                    <RumorCard key={`db-${i}`} item={it} unverified={false} />
                  ))}
                </div>
              )}
            </Panel>

            <Panel>
              <PanelHeader title="消息面事实" hint={`${facts.length} 条`} />
              {facts.length === 0 ? (
                <p className="text-[12.5px] text-muted">本期无消息面事实条目</p>
              ) : (
                <div>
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
                <pre className="mt-3 max-h-[420px] overflow-auto whitespace-pre-wrap rounded-[2px] border border-line bg-panel2/40 p-4 font-sans text-[12.5px] leading-relaxed text-metric">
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
