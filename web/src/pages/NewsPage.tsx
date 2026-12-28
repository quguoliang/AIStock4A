import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ExternalLink, RefreshCw } from 'lucide-react';
import { apiFetch } from '../lib/api';
import { safeExternalUrl } from '../lib/format';
import { EmptyState, LoadingBlock, Panel, PanelHeader, useToast } from '../components/ui';
import type { NewsDailyResponse, NewsIndexResponse, NewsItem, NewsSourceRef } from '../types/api';

const NEWS_CATS = [
  ['all', '全部'],
  ['us_stock', '美股'],
  ['fed', '美联储'],
  ['us_gov', '美国政府'],
  ['cn_policy', '国内政策'],
  ['commodity', '商品/汇率'],
  ['other', '其他'],
] as const;

const NEWS_IMPACTS = [
  ['all', '全部'],
  ['利多', '利多'],
  ['利空', '利空'],
  ['中性', '中性'],
  ['分化', '分化'],
] as const;

const NEWS_LANGS = [
  ['all', '全部'],
  ['en', '英文原文'],
] as const;

function isEnglishEvidence(s?: NewsSourceRef): boolean {
  const t = String(s?.snippet || s?.title || '');
  const en = (t.match(/[A-Za-z]/g) || []).length;
  const zh = (t.match(/[\u4e00-\u9fa5]/g) || []).length;
  return en >= 12 && en > zh;
}

function itemHasEnglish(it: NewsItem): boolean {
  return (it.sources || []).some(isEnglishEvidence);
}

function newsTimeMs(it: NewsItem): number {
  const raw = String(it.time || '').trim();
  if (!raw) return 0;
  const t = Date.parse(raw.replace(' ', 'T'));
  return Number.isFinite(t) ? t : 0;
}

function impactTone(impact?: string): { color: string; bg: string; bar: string } {
  if (impact === '利多') return { color: 'var(--up)', bg: 'var(--up-bg)', bar: 'var(--up)' };
  if (impact === '利空') return { color: 'var(--down)', bg: 'var(--down-bg)', bar: 'var(--down)' };
  if (impact === '分化') return { color: 'var(--warn)', bg: 'var(--warn-bg)', bar: 'var(--warn)' };
  return { color: 'var(--muted)', bg: 'var(--panel2)', bar: 'var(--line)' };
}

function newsSig(idx?: NewsIndexResponse): string {
  if (!idx) return '';
  const row = (idx.rows || []).find((r) => r.date === idx.latest);
  return [idx.latest || '', idx.total || 0, row?.generated_at || '', row?.items || 0].join('|');
}

export function NewsPage({
  onOpenStock,
  onOpenSector,
}: {
  onOpenStock: (code: string) => void;
  onOpenSector: (code: string) => void;
}) {
  const { toast } = useToast();
  const [selectedDate, setSelectedDate] = useState('');
  const [cat, setCat] = useState('all');
  const [impact, setImpact] = useState('all');
  const [lang, setLang] = useState('all');
  const lastSigRef = useRef('');

  const idxQ = useQuery({
    queryKey: ['news-index'],
    queryFn: () => apiFetch<NewsIndexResponse>('/api/news/index'),
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false,
  });

  const dates = idxQ.data?.dates || [];
  const activeDay =
    selectedDate && dates.includes(selectedDate)
      ? selectedDate
      : idxQ.data?.latest || dates[0] || '';

  const dailyQ = useQuery({
    queryKey: ['news-daily', activeDay],
    queryFn: () => apiFetch<NewsDailyResponse>(`/api/news?date=${encodeURIComponent(activeDay)}`),
    enabled: Boolean(activeDay),
    staleTime: 60_000,
  });

  const { refetch: refetchDaily } = dailyQ;

  // Notify cleanly when background 30-min news index updates
  useEffect(() => {
    const sig = newsSig(idxQ.data);
    if (!sig) return;
    if (lastSigRef.current && sig !== lastSigRef.current) {
      const latestRow = (idxQ.data?.rows || []).find((r) => r.date === idxQ.data?.latest);
      if (activeDay && activeDay === idxQ.data?.latest) {
        void refetchDaily();
      }
      toast(`消息已更新，当前 ${latestRow?.items ?? 0} 条`);
    }
    lastSigRef.current = sig;
  }, [idxQ.data, activeDay, refetchDaily, toast]);

  const d = dailyQ.data;
  const items = d?.items || [];

  const availableCats = useMemo(
    () => NEWS_CATS.filter(([k]) => k === 'all' || items.some((x) => x.category === k)),
    [items],
  );

  useEffect(() => {
    if (cat !== 'all' && !availableCats.some(([k]) => k === cat)) {
      setCat('all');
    }
  }, [availableCats, cat]);
  const enCount = useMemo(() => items.filter(itemHasEnglish).length, [items]);

  const shown = useMemo(
    () =>
      items
        .filter(
          (x) =>
            (cat === 'all' || x.category === cat) &&
            (impact === 'all' || x.impact === impact) &&
            (lang === 'all' || (lang === 'en' && itemHasEnglish(x))),
        )
        .slice()
        .sort((a, b) => newsTimeMs(b) - newsTimeMs(a)),
    [items, cat, impact, lang],
  );

  const heat = (d?.sector_heat || []).slice(0, 14);
  const maxHeat = Math.max(1, ...heat.map((x) => x.count));
  const watchHits = d?.watch_hits || [];
  const maxHits = Math.max(1, ...watchHits.map((x) => x.count));

  return (
    <div className="mx-auto max-w-[1640px] space-y-4 px-3.5 py-4 md:px-7">
      {/* Top Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="text-[12.5px] text-muted">
          {d ? (
            <>
              数据日 <b className="text-ink">{d.date}</b>
              {d.window ? ` · ${d.window}` : ''}
              {d.generated_at ? ` · 生成 ${d.generated_at.replace('T', ' ').slice(0, 16)}` : ''}
            </>
          ) : idxQ.isLoading || dailyQ.isLoading ? (
            <span>正在读取市场消息简报…</span>
          ) : (
            <span>每 30 分钟增量检索美股 / 美联储 / 国内政策要闻并做影响分析</span>
          )}
        </div>
        <div className="flex items-center gap-2">
          <select
            aria-label="消息日期"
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
            onClick={() => {
              void idxQ.refetch();
              if (activeDay) void dailyQ.refetch();
              toast('正在重新读取消息文件…');
            }}
            className="inline-flex h-9 items-center gap-1.5 rounded-[10px] border border-line bg-panel px-3 text-[12.5px] font-medium text-metric hover:bg-panel2 hover:text-ink"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${idxQ.isFetching || dailyQ.isFetching ? 'animate-spin' : ''}`} />
            刷新
          </button>
        </div>
      </div>

      {idxQ.isError || dailyQ.isError ? (
        <Panel>
          <EmptyState
            title="消息简报加载失败"
            description={
              (idxQ.error || dailyQ.error) instanceof Error
                ? (idxQ.error || dailyQ.error)!.message
                : '请稍后重试'
            }
          />
        </Panel>
      ) : idxQ.isLoading || (Boolean(activeDay) && dailyQ.isLoading && !d) ? (
        <Panel>
          <LoadingBlock variant="feed" label="正在加载市场消息与影响分析…" />
        </Panel>
      ) : !activeDay ? (
        <Panel>
          <EmptyState
            title="还没有任何资讯简报"
            description="自动化任务每 30 分钟检索一次最近的重要资讯（美股 / 美联储 / 美国政府 / 国内政策）并做影响分析；首次运行后本页即有内容，仅保留最近 30 天。"
          />
        </Panel>
      ) : (
        <>
          {/* Broadsheet Lead Summary + 5-Column Hairline KPI Ribbon */}
          {d && (
            <Panel>
              {d.summary && (
                <div className="mb-4 border-l-2 border-up/75 pl-4 py-1 text-[14px] leading-relaxed text-ink">
                  <span className="mr-2 font-display text-[12px] font-bold tracking-[0.04em] text-up">
                    本期结论
                  </span>
                  {d.summary}
                </div>
              )}
              <div className="grid grid-cols-2 divide-y sm:grid-cols-5 sm:divide-y-0 sm:divide-x divide-line border-t border-tdline pt-3">
                {[
                  { k: '资讯条数', v: items.length, cls: 'text-ink' },
                  { k: '利多', v: d.counts?.['利多'] || 0, cls: 'text-up' },
                  { k: '利空', v: d.counts?.['利空'] || 0, cls: 'text-down' },
                  { k: '命中板块', v: (d.sector_heat || []).length, cls: 'text-ink' },
                  { k: '命中我的池子', v: watchHits.length, cls: 'text-accent' },
                ].map((box, bi) => (
                  <div key={box.k} className={`py-1.5 ${bi === 0 ? 'sm:pr-4' : 'sm:px-4'}`}>
                    <div className="text-[11px] text-muted">{box.k}</div>
                    <div className={`mt-0.5 font-display text-[24px] font-bold leading-tight ${box.cls}`}>
                      {box.v}
                    </div>
                  </div>
                ))}
              </div>
            </Panel>
          )}

          {/* Main 2-Column Workspace */}
          <div className="grid grid-cols-1 items-start gap-4 xl:grid-cols-[minmax(0,1.55fr)_minmax(320px,0.85fr)]">
            {/* Left Feed */}
            <Panel>
              <PanelHeader
                title="要闻与影响拆解"
                hint={`共 ${items.length} 条 · 当前显示 ${shown.length} 条${enCount ? ` · 含英文原文 ${enCount} 条` : ''}`}
              />

              {/* Filters */}
              <div className="mb-4 space-y-2 border-b border-line pb-3">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="mr-1 text-[11.5px] font-medium text-muted">类别</span>
                  {availableCats.map(([k, label]) => (
                    <button
                      key={k}
                      type="button"
                      onClick={() => setCat(k)}
                      className={`rounded-lg border px-2.5 py-1 text-[12px] font-medium transition-colors ${
                        cat === k
                          ? 'border-action bg-action text-action-ink'
                          : 'border-line bg-panel2 text-metric hover:text-ink'
                      }`}
                    >
                      {label}
                    </button>
                  ))}
                </div>
                <div className="flex flex-wrap items-center gap-3">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="mr-1 text-[11.5px] font-medium text-muted">影响</span>
                    {NEWS_IMPACTS.map(([k, label]) => (
                      <button
                        key={k}
                        type="button"
                        onClick={() => setImpact(k)}
                        className={`rounded-lg border px-2.5 py-1 text-[12px] font-medium transition-colors ${
                          impact === k
                            ? 'border-action bg-action text-action-ink'
                            : 'border-line bg-panel2 text-metric hover:text-ink'
                        }`}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="mr-1 text-[11.5px] font-medium text-muted">原文</span>
                    {NEWS_LANGS.map(([k, label]) => (
                      <button
                        key={k}
                        type="button"
                        onClick={() => setLang(k)}
                        className={`rounded-lg border px-2.5 py-1 text-[12px] font-medium transition-colors ${
                          lang === k
                            ? 'border-action bg-action text-action-ink'
                            : 'border-line bg-panel2 text-metric hover:text-ink'
                        }`}
                      >
                        {label}
                        {k === 'en' ? ` ${enCount}` : ''}
                      </button>
                    ))}
                  </div>
                </div>
              </div>

              {dailyQ.isLoading ? (
                <LoadingBlock variant="feed" label="正在加载当日要闻…" />
              ) : shown.length === 0 ? (
                <EmptyState title="当前筛选下没有资讯" description="换个类别或影响方向试试。" />
              ) : (
                <div className="divide-y divide-line">
                  {shown.map((it, idx) => {
                    const tone = impactTone(it.impact);
                    const extUrl = safeExternalUrl(it.url);
                    const enSrcs = (it.sources || []).filter(isEnglishEvidence);
                    return (
                      <article
                        key={`${it.title}-${idx}`}
                        className="relative py-4 pl-4 first:pt-1"
                      >
                        <span
                          className="absolute bottom-4 left-0 top-4 w-[2.5px] first:top-1"
                          style={{ background: tone.bar }}
                        />
                        <div className="flex flex-wrap items-center gap-2 text-[11.5px] text-muted">
                          <span className="font-medium text-metric">
                            {it.category_name || '其他'}
                          </span>
                          {enSrcs.length > 0 && (
                            <span
                              className="rounded-[2px] px-1.5 py-0.5 text-[10.5px] font-semibold"
                              style={{ color: 'var(--accent)', background: 'var(--tint)' }}
                            >
                              EN 原文
                            </span>
                          )}
                          <span
                            className="rounded-[2px] px-1.5 py-0.5 text-[10.5px] font-semibold"
                            style={{ color: tone.color, background: tone.bg }}
                          >
                            {it.impact || '中性'}
                          </span>
                          <span>
                            {it.horizon || ''}
                            {it.horizon ? ' · ' : ''}置信 {it.confidence || '中'}
                          </span>
                          <span className="ml-auto">{it.time || ''}</span>
                        </div>

                        <div className="mt-1.5">
                          {extUrl ? (
                            <a
                              href={extUrl}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex items-baseline gap-1 font-display text-[17px] font-bold leading-snug text-ink hover:text-accent"
                            >
                              <span>{it.title}</span>
                              <ExternalLink className="h-3 w-3 shrink-0 opacity-70" />
                            </a>
                          ) : (
                            <h4 className="font-display text-[17px] font-bold leading-snug text-ink">{it.title}</h4>
                          )}
                        </div>

                        {(it.source || (it.keywords && it.keywords.length > 0)) && (
                          <div className="mt-1 text-[11.5px] text-muted">
                            {it.source || ''}
                            {it.keywords?.length ? ` · ${it.keywords.join(' / ')}` : ''}
                          </div>
                        )}

                        {it.summary && (
                          <p className="mt-2 text-[13px] leading-relaxed text-metric">{it.summary}</p>
                        )}

                        {it.logic && (
                          <div className="mt-2.5 rounded-lg bg-panel2 px-3 py-2 text-[12.5px] leading-relaxed text-metric">
                            <b className="mr-2 font-semibold text-ink">传导逻辑</b>
                            {it.logic}
                          </div>
                        )}

                        {enSrcs.length > 0 && (
                          <div className="mt-2.5 rounded-lg border border-tdline bg-panel2/60 p-3">
                            <div className="flex items-center justify-between text-[11px] font-semibold text-muted">
                              <span>EN 原文</span>
                              <span>{it.us_rss_source || enSrcs[0].title || ''}</span>
                            </div>
                            <div className="mt-1.5 space-y-1.5">
                              {enSrcs.map((s, si) => (
                                <p key={si} className="whitespace-pre-wrap text-[12px] leading-relaxed text-metric">
                                  {s.snippet || s.title}
                                </p>
                              ))}
                            </div>
                          </div>
                        )}

                        {((it.sectors && it.sectors.length > 0) || (it.stocks && it.stocks.length > 0)) && (
                          <div className="mt-3 flex flex-wrap gap-1.5">
                            {(it.sectors || []).map((s, si) => {
                              const dt = impactTone(s.dir);
                              const clickable = Boolean(s.code && s.linked !== false);
                              return (
                                <button
                                  key={`sec-${si}`}
                                  type="button"
                                  title={s.note || ''}
                                  onClick={() => {
                                    if (clickable && s.code) onOpenSector(s.code);
                                    else toast('该板块不在本地申万二级清单，暂不能定位', true);
                                  }}
                                  className={`inline-flex items-center gap-1 rounded-md border border-line bg-panel2 px-2 py-0.5 text-[11.5px] font-medium ${
                                    clickable ? 'text-ink hover:border-accent' : 'text-muted opacity-75'
                                  }`}
                                >
                                  <span>{s.name}</span>
                                  {s.dir && (
                                    <span className="font-semibold" style={{ color: dt.color }}>
                                      {s.dir}
                                    </span>
                                  )}
                                </button>
                              );
                            })}
                            {(it.stocks || []).map((s, si) => {
                              const dt = impactTone(s.dir);
                              return (
                                <button
                                  key={`stk-${si}`}
                                  type="button"
                                  title={s.note || ''}
                                  onClick={() => s.code && onOpenStock(s.code)}
                                  className="inline-flex items-center gap-1 rounded-md border border-accent/25 bg-panel px-2 py-0.5 text-[11.5px] font-medium text-accent hover:bg-panel2"
                                >
                                  <span>{s.name || s.code}</span>
                                  {s.dir && (
                                    <span className="font-semibold" style={{ color: dt.color }}>
                                      {s.dir}
                                    </span>
                                  )}
                                </button>
                              );
                            })}
                          </div>
                        )}
                      </article>
                    );
                  })}
                </div>
              )}
            </Panel>

            {/* Right Impact Map */}
            <div className="space-y-4">
              <Panel>
                <PanelHeader title="板块影响热度" hint="净影响 = 利多条数 − 利空条数" />
                {heat.length === 0 ? (
                  <p className="text-[12.5px] text-muted">本期未标注影响板块</p>
                ) : (
                  <div className="space-y-2">
                    {heat.map((x) => {
                      const col =
                        x.net > 0 ? 'var(--up)' : x.net < 0 ? 'var(--down)' : 'var(--muted)';
                      return (
                        <button
                          key={`${x.code || x.name}`}
                          type="button"
                          onClick={() => {
                            if (x.code && (x as { linked?: boolean }).linked !== false) onOpenSector(x.code);
                            else toast('该板块没有本地代码，暂不能定位', true);
                          }}
                          className="grid w-full grid-cols-[minmax(76px,104px)_1fr_40px_34px] items-center gap-2 rounded-lg px-2 py-1.5 text-left text-[12.5px] transition-colors hover:bg-panel2"
                        >
                          <span className="truncate font-medium text-ink">{x.name}</span>
                          <span className="h-2 overflow-hidden rounded-full bg-panel2">
                            <span
                              className="block h-full rounded-full"
                              style={{
                                width: `${Math.max(8, (x.count / maxHeat) * 100)}%`,
                                background: col,
                              }}
                            />
                          </span>
                          <span className="text-right text-[11.5px] text-muted">{x.count} 条</span>
                          <span className="text-right font-semibold" style={{ color: col }}>
                            {x.net > 0 ? `+${x.net}` : x.net}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                )}
              </Panel>

              <Panel>
                <PanelHeader title="命中我的自选 / 持仓" hint="点击直接跳转 K 线档案" />
                {watchHits.length === 0 ? (
                  <p className="text-[12.5px] text-muted">本期没有命中自选 / 持仓个股</p>
                ) : (
                  <div className="space-y-2">
                    {watchHits.map((x) => {
                      const col =
                        x.net > 0 ? 'var(--up)' : x.net < 0 ? 'var(--down)' : 'var(--muted)';
                      return (
                        <button
                          key={x.code || x.name}
                          type="button"
                          title={(x.titles || []).join(' / ')}
                          onClick={() => x.code && onOpenStock(x.code)}
                          className="grid w-full grid-cols-[minmax(76px,104px)_1fr_40px_34px] items-center gap-2 rounded-lg px-2 py-1.5 text-left text-[12.5px] transition-colors hover:bg-panel2"
                        >
                          <span className="truncate font-semibold text-ink">{x.name}</span>
                          <span className="h-2 overflow-hidden rounded-full bg-panel2">
                            <span
                              className="block h-full rounded-full"
                              style={{
                                width: `${Math.max(8, (x.count / maxHits) * 100)}%`,
                                background: col,
                              }}
                            />
                          </span>
                          <span className="text-right text-[11.5px] text-muted">{x.count} 条</span>
                          <span className="text-right font-semibold" style={{ color: col }}>
                            {x.net > 0 ? `+${x.net}` : x.net}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                )}
              </Panel>

              <Panel className="text-[12px] leading-relaxed text-muted space-y-1.5">
                <div>
                  <b className="text-ink">口径</b>：{d?.source_of_truth || '公开报道摘录 + 影响推断'}
                </div>
                <div>
                  <b className="text-ink">更新</b>：每 30 分钟自动检索增量资讯并按原文发布时间倒序展示，保留最近 30 天。
                </div>
                <div>
                  <b className="text-ink">颜色</b>：A 股口径红=利多 / 绿=利空；「净影响」仅为条数差，不构成买卖建议。
                </div>
                {d?.disclaimer && <div className="pt-1 text-[11.5px] opacity-85">{d.disclaimer}</div>}
              </Panel>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
