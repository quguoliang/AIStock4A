import { useMemo, useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Check,
  Copy,
  ExternalLink,
  FileText,
  FolderSync,
  Globe,
  Loader2,
  Plus,
  Settings2,
  ShieldAlert,
  X,
} from 'lucide-react';
import { apiFetch } from '../lib/api';
import { fmtPct, safeExternalUrl, shortDateTime } from '../lib/format';
import { EmptyState, LoadingBlock, Panel, SegmentedControl, useToast } from '../components/ui';
import type {
  IndustryEvidence,
  IndustryPending,
  IndustryTopic,
  IndustryWatchPayload,
} from '../types/api';

interface CompanyGroup {
  id: string;
  name: string;
  code: string;
  items: IndustryEvidence[];
}

const PENDING_STAGES = new Set(['关联待核', '风险', '撤销']);

function groupEvidence(records: IndustryEvidence[]): CompanyGroup[] {
  const map = new Map<string, CompanyGroup>();
  for (const e of records) {
    const k = e.code || e.name;
    if (!map.has(k)) map.set(k, { id: k, name: e.name, code: e.code, items: [] });
    map.get(k)!.items.push(e);
  }
  return [...map.values()];
}

function StageChip({ stage }: { stage: string }) {
  const warn = PENDING_STAGES.has(stage) || stage.startsWith('C ·');
  return (
    <span
      className="inline-flex items-center rounded-md px-2 py-0.5 text-[11px] font-semibold whitespace-nowrap"
      style={
        warn
          ? { color: 'var(--warn)', background: 'var(--warn-bg)' }
          : { color: 'var(--down)', background: 'var(--down-bg)' }
      }
    >
      {stage}
    </span>
  );
}

export function IndustryWatchPage({
  onOpenRisk,
  onCompareStocks,
}: {
  onOpenRisk: (code: string) => void;
  onCompareStocks: (codes: string[]) => void;
}) {
  const qc = useQueryClient();
  const { toast } = useToast();

  const [topicKey, setTopicKey] = useState('');
  const [linkFilter, setLinkFilter] = useState('');
  const [mode, setMode] = useState<'pool' | 'news'>('pool');
  const [selectedId, setSelectedId] = useState('');
  const [checkedCodes, setCheckedCodes] = useState<string[]>([]);
  const [statusMsg, setStatusMsg] = useState('');
  const [reportDay, setReportDay] = useState('');
  const [copied, setCopied] = useState(false);

  // Modals
  const [modalMode, setModalMode] = useState<'none' | 'daily' | 'topicNew' | 'topicEdit' | 'verify'>('none');
  const [modalError, setModalError] = useState('');
  const [verifySeed, setVerifySeed] = useState<{ ev?: Partial<IndustryEvidence>; hint?: IndustryPending }>({});
  const [scenarioInputs, setScenarioInputs] = useState<Record<number, { price: string; risk: boolean }>>({});

  const watchQ = useQuery({
    queryKey: ['industry-watch', reportDay],
    queryFn: () =>
      apiFetch<IndustryWatchPayload>(
        `/api/industry-watch${reportDay ? `?day=${encodeURIComponent(reportDay)}` : ''}`,
        { raw: true },
      ),
    staleTime: 60_000,
    refetchInterval: (query) =>
      !reportDay && query.state.data?.topics.some((t) => t.initializing) ? 5000 : false,
  });

  const model = watchQ.data;
  const activeTopic: IndustryTopic | undefined = useMemo(() => {
    if (!model?.topics?.length) return undefined;
    return model.topics.find((t) => t.key === topicKey) || model.topics[0];
  }, [model, topicKey]);

  const currentKey = activeTopic?.key || '';

  const actionMut = useMutation({
    mutationFn: ({ action, body }: { action: string; body?: Record<string, unknown> }) =>
      apiFetch<IndustryWatchPayload>(`/api/industry-watch/${action}`, {
        method: 'POST',
        body: body || {},
        raw: true,
      }),
    onMutate: ({ action }) => {
      setModalError('');
      if (action === 'sync') {
        setStatusMsg('正在检索行业资讯并核对公告原文…');
      } else if (action === 'collect') {
        setStatusMsg('正在整理本地行业资讯线索…');
      } else if (action === 'verify') {
        setStatusMsg('正在保存复核记录…');
      }
    },
    onSuccess: (payload, vars) => {
      setModalError('');
      setReportDay('');
      qc.setQueryData(['industry-watch', ''], payload);
      if (vars.action === 'topic' && typeof payload.result === 'string') {
        setTopicKey(payload.result);
        setMode('pool');
        setLinkFilter('');
        setSelectedId('');
        setCheckedCodes([]);
      }
      if (vars.action === 'verify' && vars.body?.code) {
        setMode('pool');
        setLinkFilter('');
        setSelectedId(String(vars.body.code));
      }
      if (vars.action !== 'freeze') setModalMode('none');

      const resMap =
        payload.result && typeof payload.result === 'object'
          ? (payload.result as Record<string, { accepted?: number }>)
          : null;
      if (vars.action === 'sync') {
        const cov = (payload.report?.topics || [])
          .map((r) => `${r.name} ${r.market.covered}/${r.market.size}`)
          .join('、');
        const msg = `联网同步完成。新增线索 ${payload.topics
          .map((t) => `${t.name} ${resMap?.[t.key]?.accepted ?? '已暂停'}`)
          .join('，')}${cov ? `；行情覆盖 ${cov}。` : '。'}`;
        setStatusMsg(msg);
        toast('联网同步完成');
      } else if (vars.action === 'collect') {
        const msg = `本地整理完成。各主题新增线索 ${payload.topics
          .map((t) => `${t.name} ${resMap?.[t.key]?.accepted ?? '已暂停'}`)
          .join('，')}。`;
        setStatusMsg(msg);
        toast('本地资讯整理完成');
      } else if (vars.action === 'verify') {
        setStatusMsg(payload.result ? '已保留复核记录。' : '相同证据已归档。');
        toast('复核记录已保存');
      } else if (vars.action === 'topic') {
        setStatusMsg('');
        toast('订阅已更新');
      } else if (vars.action === 'freeze') {
        toast('日报预览已归档');
      }
    },
    onError: (err) => {
      const msg = err instanceof Error ? err.message : '操作失败';
      setStatusMsg(msg);
      setModalError(msg);
      toast(msg, true);
    },
  });

  const topicRecords = useMemo(() => {
    if (!model || !activeTopic) return [];
    return model.evidence.filter((e) => e.topic === currentKey && !activeTopic.ignored.includes(e.code));
  }, [model, activeTopic, currentKey]);

  const latestInLinks = useMemo(() => {
    if (!activeTopic) return [];
    const dedup = [...new Map(topicRecords.slice().reverse().map((e) => [e.key, e])).values()].reverse();
    return dedup.filter((e) => activeTopic.links.includes(e.link));
  }, [topicRecords, activeTopic]);

  const allGroups = useMemo(() => groupEvidence(latestInLinks), [latestInLinks]);
  const aShareCount = useMemo(() => allGroups.filter((g) => Boolean(g.code)).length, [allGroups]);

  const pendingHints = useMemo(() => {
    if (!model || !activeTopic) return [];
    return model.pending.filter(
      (e) =>
        e.topic === currentKey &&
        (!e.codes.length || e.codes.some((c) => !activeTopic.ignored.includes(c))),
    );
  }, [model, activeTopic, currentKey]);

  const filteredCompanies = useMemo(() => {
    if (!activeTopic) return [];
    const links = ['', ...activeTopic.links];
    const list = groupEvidence(latestInLinks.filter((e) => !linkFilter || e.link === linkFilter));
    if (!linkFilter) {
      for (const code of activeTopic.pins) {
        if (!list.some((g) => g.code === code)) {
          list.push({ id: code, name: code, code, items: [] });
        }
      }
    }
    return list.sort(
      (a, b) =>
        Number(activeTopic.pins.includes(b.code)) - Number(activeTopic.pins.includes(a.code)) ||
        links.indexOf(a.items[0]?.link || '') - links.indexOf(b.items[0]?.link || ''),
    );
  }, [activeTopic, latestInLinks, linkFilter]);

  const activeCompany = useMemo(
    () =>
      mode === 'pool'
        ? filteredCompanies.find((g) => g.id === selectedId) || filteredCompanies[0] || null
        : null,
    [mode, filteredCompanies, selectedId],
  );

  const activeHint = useMemo(
    () =>
      mode === 'news'
        ? pendingHints.find((h) => String(h.id) === selectedId) || pendingHints[0] || null
        : null,
    [mode, pendingHints, selectedId],
  );

  const toggleCheck = (code: string) => {
    setCheckedCodes((prev) => {
      if (prev.includes(code)) return prev.filter((c) => c !== code);
      if (prev.length >= 8) {
        toast('最多选择 8 家公司进行多股比对', true);
        return prev;
      }
      return [...prev, code];
    });
  };

  const handleTopicSubmit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const fd = new FormData(e.currentTarget);
    const splitCsv = (name: string) =>
      String(fd.get(name) || '')
        .split(/[,，、\n]/)
        .map((x) => x.trim())
        .filter(Boolean);
    const name = String(fd.get('name') || '').trim();
    if (modalMode === 'topicNew') {
      actionMut.mutate({ action: 'topic', body: { name } });
      return;
    }
    const keywords = splitCsv('keywords');
    const body: Record<string, unknown> = {
      name,
      months: Number(fd.get('months') || 24),
      thesis: String(fd.get('thesis') || '').trim(),
      checkpoints: String(fd.get('checkpoints') || '').trim(),
      links: splitCsv('links'),
      routes: splitCsv('routes'),
      keywords: keywords.length ? keywords : [name],
      exclude: splitCsv('exclude'),
      pins: splitCsv('pins'),
      ignored: splitCsv('ignored'),
      reason: String(fd.get('reason') || '').trim(),
      active: fd.get('active') === 'on',
    };
    if (modalMode === 'topicEdit' && activeTopic) {
      body.key = activeTopic.key;
      body.id = activeTopic.id;
    }
    actionMut.mutate({ action: 'topic', body });
  };

  const handleVerifySubmit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const fd = new FormData(e.currentTarget);
    const body: Record<string, unknown> = { topic: currentKey };
    fd.forEach((v, k) => {
      const s = String(v).trim();
      if ((k === 'lower' || k === 'upper') && !s) return;
      body[k] = k === 'lower' || k === 'upper' ? Number(s) : s;
    });
    if (verifySeed.hint?.id) body.source_id = verifySeed.hint.id;
    actionMut.mutate({ action: 'verify', body });
  };

  if (watchQ.isLoading) {
    return (
      <div className="mx-auto max-w-[1440px] px-4 py-6 md:px-7">
        <Panel>
          <LoadingBlock label="正在读取行业追踪研究档案…" />
        </Panel>
      </div>
    );
  }

  if (watchQ.isError || !model || !activeTopic) {
    return (
      <div className="mx-auto max-w-[1440px] px-4 py-8 md:px-7">
        <Panel>
          <EmptyState
            title="暂时无法读取行业追踪档案"
            description={watchQ.error instanceof Error ? watchQ.error.message : '请稍后重试或确认已登录'}
          />
        </Panel>
      </div>
    );
  }

  const reportTopic = model.report?.topics?.find((t) => t.key === currentKey);
  const activeRun = model.runs.find((r) => r.key === currentKey);
  const auto = latestInLinks.filter((e) => e.kind === 'auto');
  const busy = actionMut.isPending;

  return (
    <div className="mx-auto max-w-[1440px] space-y-4 px-3.5 py-4 md:px-7">
      {/* Top Action Strip + Topic Tabs */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-1.5" role="tablist" aria-label="追踪主题">
          {model.topics.map((t) => {
            const active = t.key === currentKey;
            return (
              <button
                key={t.key}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => {
                  setTopicKey(t.key);
                  setLinkFilter('');
                  setMode('pool');
                  setSelectedId('');
                  setCheckedCodes([]);
                }}
                className={`rounded-[10px] px-3.5 py-1.5 text-[13.5px] transition-all ${
                  active
                    ? 'bg-action font-semibold text-action-ink shadow-sm'
                    : 'border border-line bg-panel font-medium text-metric hover:text-ink'
                }`}
              >
                {t.name}
                {!t.active && <span className="ml-1 text-[11px] opacity-75">· 暂停</span>}
              </button>
            );
          })}
          <button
            type="button"
            onClick={() => setModalMode('topicNew')}
            className="inline-flex items-center gap-1 rounded-[10px] border border-dashed border-line px-3 py-1.5 text-[12.5px] font-medium text-muted hover:border-ink hover:text-ink"
          >
            <Plus className="h-3.5 w-3.5" />
            新主题
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => actionMut.mutate({ action: 'sync' })}
            className="inline-flex h-9 items-center gap-1.5 rounded-[10px] border border-line bg-panel px-3 text-[12.5px] font-medium text-ink transition-colors hover:bg-panel2 disabled:opacity-50"
            title="联网拉取最新收盘日线、公告与公开主题资讯"
          >
            <Globe className={`h-3.5 w-3.5 ${busy && actionMut.variables?.action === 'sync' ? 'animate-spin' : ''}`} />
            联网同步
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => actionMut.mutate({ action: 'collect' })}
            className="inline-flex h-9 items-center gap-1.5 rounded-[10px] border border-line bg-panel px-3 text-[12.5px] font-medium text-metric transition-colors hover:bg-panel2 hover:text-ink disabled:opacity-50"
          >
            <FolderSync className={`h-3.5 w-3.5 ${busy && actionMut.variables?.action === 'collect' ? 'animate-spin' : ''}`} />
            整理本地资讯
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => setModalMode('daily')}
            className="inline-flex h-9 items-center gap-1.5 rounded-[10px] bg-action px-3.5 text-[12.5px] font-semibold text-action-ink shadow-sm hover:opacity-92 disabled:opacity-50"
          >
            <FileText className="h-3.5 w-3.5" />
            飞书日报预览
          </button>
        </div>
      </div>

      {statusMsg && (
        <div
          role="status"
          className="flex items-center justify-between gap-3 rounded-xl border border-line bg-panel px-4 py-2.5 text-[12.5px] text-metric"
        >
          <span className="inline-flex items-center gap-2">
            {busy && <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-muted" />}
            {statusMsg}
          </span>
          <button type="button" onClick={() => setStatusMsg('')} className="text-muted hover:text-ink">
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {/* Industry Chain Map Card */}
      <Panel>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0 flex-1">
            <p className="font-display text-[16px] font-semibold leading-snug text-ink">
              {activeTopic.thesis}
            </p>
            <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-muted">
              <span>{activeTopic.months} 个月观察期</span>
              <span>·</span>
              <span>{!model.started ? '初始样本' : activeTopic.active ? '追踪中' : '已暂停'}</span>
              <span>·</span>
              <span className="font-semibold text-metric">{aShareCount} 家 A 股</span>
              {activeTopic.routes.length > 0 && (
                <>
                  <span>·</span>
                  <span>{activeTopic.routes.join(' / ')}</span>
                </>
              )}
            </div>
            {activeTopic.active && (
              <div className="mt-2 space-y-1 text-[12px] text-muted" role="status">
                <p className={model.schedule?.enabled ? 'text-metric' : 'text-warn'}>
                  {model.schedule?.message}
                  {activeTopic.initializing && ' · 正在检索公司和核对首批公告…'}
                  {activeRun && ` · 上次更新 ${shortDateTime(activeRun.seen)}`}
                </p>
                {activeRun?.checked != null && (
                  <p>本轮核对 {activeRun.checked} 份公告 · 新发现 {activeRun.discovered} 家 · 更新 {activeRun.changes} 家</p>
                )}
                {activeRun?.gaps?.length ? (
                  <p className="text-warn">{activeRun.gaps.slice(0, 3).join(' · ')}{activeRun.gaps.length > 3 && ' · 详见采集状态'}</p>
                ) : null}
                <div className="flex flex-wrap gap-x-4 gap-y-1 pt-1">
                  {['A 商业进展', 'B 业务或研发', 'C 观察', '风险'].map((label) => (
                    <span key={label}>{label} <b className="text-ink">{auto.filter((e) => e.grade === label.split(' ')[0]).length}</b></span>
                  ))}
                  <span>仅统计自动档案，C 级与风险不计入主题表现</span>
                </div>
              </div>
            )}
          </div>
          <button
            type="button"
            onClick={() => setModalMode('topicEdit')}
            className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border border-line bg-panel2 px-3 text-[12px] font-medium text-metric hover:text-ink"
          >
            <Settings2 className="h-3.5 w-3.5" />
            管理订阅
          </button>
        </div>

        {/* Interactive Supply-Chain Node Stepper */}
        <div className="mt-5 flex overflow-x-auto pb-1 pt-2" aria-label="产业链环节筛选">
          {['', ...activeTopic.links].map((link, idx, arr) => {
            const count = link
              ? groupEvidence(latestInLinks.filter((e) => e.link === link)).length
              : allGroups.length;
            const active = mode === 'pool' && linkFilter === link;
            const isFirst = idx === 0;
            const isLast = idx === arr.length - 1;
            return (
              <button
                key={link || '__all'}
                type="button"
                aria-pressed={active}
                onClick={() => {
                  setMode('pool');
                  setLinkFilter(link);
                  setSelectedId('');
                }}
                className="group relative flex min-w-[116px] flex-1 flex-col items-center px-2 pb-1 text-center"
              >
                {/* Connector line */}
                <span
                  aria-hidden="true"
                  className="pointer-events-none absolute top-[11px] h-[2px] bg-line"
                  style={{ left: isFirst ? '50%' : 0, right: isLast ? '50%' : 0 }}
                />
                {/* Node Dot */}
                <span
                  aria-hidden="true"
                  className={`relative z-10 mb-2.5 h-4 w-4 rounded-full border-[3px] transition-all ${
                    active
                      ? 'scale-110 border-action bg-action shadow-[0_0_0_4px_rgba(128,128,128,0.16)]'
                      : count > 0
                        ? 'border-ink/70 bg-panel group-hover:border-action'
                        : 'border-dashed border-muted bg-panel'
                  }`}
                />
                <span
                  className={`flex items-center gap-1.5 text-[12.5px] whitespace-nowrap ${
                    active ? 'font-bold text-ink' : 'font-medium text-metric group-hover:text-ink'
                  }`}
                >
                  <span>{link || '全部环节'}</span>
                  <span className="rounded-md bg-panel2 px-1.5 py-0.5 text-[11px] font-semibold text-muted">
                    {count}
                  </span>
                </span>
              </button>
            );
          })}
        </div>
      </Panel>

      {/* Main Split: Left Company/Clue List | Right Evidence Detail */}
      <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-[minmax(310px,0.82fr)_minmax(0,1.65fr)]">
        <section className="desk-card overflow-hidden">
          <div className="flex items-center justify-between gap-2 border-b border-line px-4 py-3">
            <SegmentedControl
              ariaLabel="列表视图"
              value={mode}
              onChange={(v) => {
                setMode(v);
                setSelectedId('');
              }}
              options={[
                { value: 'pool', label: `公司档案 (${filteredCompanies.length})` },
                { value: 'news', label: `待核线索 (${pendingHints.length})` },
              ]}
            />
            {activeTopic.active && (
              <button
                type="button"
                onClick={() => {
                  setVerifySeed({ ev: { link: linkFilter || activeTopic.links[0] } });
                  setModalMode('verify');
                }}
                className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[12px] font-semibold text-accent hover:bg-panel2"
              >
                <Plus className="h-3.5 w-3.5" />
                录入
              </button>
            )}
          </div>

          <div className="max-h-[580px] overflow-y-auto divide-y divide-tdline">
            {mode === 'pool' ? (
              filteredCompanies.length === 0 ? (
                <EmptyState title="此环节暂无档案" description="系统会在采集后自动归档匹配的公司。" />
              ) : (
                filteredCompanies.map((g) => {
                  const selected = activeCompany?.id === g.id;
                  const first = g.items[0];
                  const linksText = [...new Set(g.items.map((x) => x.link))].join(' / ') || '固定关注';
                  return (
                    <div
                      key={g.id}
                      className={`flex items-center gap-2.5 border-l-[3px] px-3.5 py-3 transition-colors ${
                        selected
                          ? 'border-l-action bg-panel2/90'
                          : 'border-l-transparent hover:bg-panel2/50'
                      }`}
                    >
                      {g.code && (
                        <input
                          type="checkbox"
                          checked={checkedCodes.includes(g.code)}
                          onChange={() => toggleCheck(g.code)}
                          aria-label={`比对 ${g.name}`}
                          className="h-4 w-4 shrink-0 accent-[var(--action)] cursor-pointer"
                        />
                      )}
                      <button
                        type="button"
                        onClick={() => setSelectedId(g.id)}
                        className="flex min-w-0 flex-1 items-center justify-between gap-2 text-left"
                      >
                        <div className="min-w-0">
                          <div className="truncate font-display text-[14.5px] font-semibold text-ink">
                            {g.name}
                          </div>
                          <div className="mt-0.5 text-[11.5px] text-muted">
                            {g.code || '海外观察'}
                          </div>
                        </div>
                        <div className="shrink-0 text-right">
                          <div>{first ? <StageChip stage={first.grade && first.grade !== '风险' ? `${first.grade} · ${first.stage}` : first.stage} /> : <span className="text-[11px] text-muted">待核实</span>}</div>
                          <div className="mt-1 max-w-[120px] truncate text-[11px] text-muted">{linksText}</div>
                        </div>
                      </button>
                    </div>
                  );
                })
              )
            ) : pendingHints.length === 0 ? (
              <EmptyState title="暂无待核线索" description="可点击上方「联网同步」或「整理本地资讯」采集新线索。" />
            ) : (
              pendingHints.map((h) => {
                const selected = activeHint?.id === h.id;
                return (
                  <button
                    key={h.id}
                    type="button"
                    onClick={() => setSelectedId(String(h.id))}
                    className={`block w-full border-l-[3px] px-4 py-3 text-left transition-colors ${
                      selected
                        ? 'border-l-action bg-panel2/90'
                        : 'border-l-transparent hover:bg-panel2/50'
                    }`}
                  >
                    <div className="line-clamp-2 text-[13px] font-medium text-ink">{h.title}</div>
                    <div className="mt-1 text-[11.5px] text-muted">
                      {h.hit} · {shortDateTime(h.published)}
                    </div>
                  </button>
                );
              })
            )}
          </div>

          <div className="flex items-center justify-between border-t border-line bg-panel2/50 px-4 py-2.5 text-[12px] text-muted">
            {mode === 'news' ? (
              <span>媒体线索仅供观察，系统持续核对公告。</span>
            ) : (
              <>
                <span>勾选 2–8 家比对 · 已选 {checkedCodes.length}</span>
                {checkedCodes.length >= 2 && (
                  <button
                    type="button"
                    onClick={() => onCompareStocks(checkedCodes)}
                    className="inline-flex items-center gap-1 font-semibold text-accent hover:underline"
                  >
                    多股比对
                    <ExternalLink className="h-3 w-3" />
                  </button>
                )}
              </>
            )}
          </div>
        </section>

        {/* Right Detail Panel */}
        <Panel>
          {mode === 'pool' && activeCompany ? (
            (() => {
              const quoteDay = model.report.market_day || model.report.day;
              const priceRow = reportTopic?.market.stocks.find((s) => s.code === activeCompany.code);
              return (
                <div>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-baseline gap-2.5">
                      <h2 className="font-display text-[22px] font-bold tracking-[-0.025em] text-ink">
                        {activeCompany.name}
                      </h2>
                      <span className="text-[12.5px] font-medium text-muted">
                        {activeCompany.code || '海外需求'}
                      </span>
                    </div>
                    {activeCompany.code && (
                      <button
                        type="button"
                        onClick={() => onOpenRisk(activeCompany.code)}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-panel2 px-3 py-1.5 text-[12px] font-medium text-metric hover:text-ink"
                      >
                        <ShieldAlert className="h-3.5 w-3.5" />
                        个股风险评测
                      </button>
                    )}
                  </div>

                  <p className="mt-1.5 text-[12.5px] text-muted">
                    {priceRow
                      ? `${quoteDay} · 收盘 ${priceRow.close} · 涨跌 ${fmtPct(priceRow.chg)}${
                          priceRow.industry != null ? ` · 申万行业 ${fmtPct(priceRow.industry)}` : ''
                        }`
                      : '披露按原文时间展示，档案与当日候选分开记录。'}
                  </p>

                  {activeCompany.items.length === 0 ? (
                    <div
                      className="mt-4 rounded-xl px-4 py-3 text-[13px]"
                      style={{ color: 'var(--warn)', background: 'var(--warn-bg)' }}
                    >
                      已固定关注，尚无核实证据。暂不计入主题等权表现。
                    </div>
                  ) : (
                    <div className="mt-5 divide-y divide-line">
                      {activeCompany.items.map((ev) => {
                        const versions = topicRecords.filter((v) => v.key === ev.key);
                        const extUrl = safeExternalUrl(ev.url);
                        return (
                          <article key={ev.id} className="py-5 first:pt-0 last:pb-0">
                            <div className="flex flex-wrap items-center gap-2">
                              <StageChip stage={ev.stage} />
                              <strong className="text-[14px] font-semibold text-ink">{ev.product}</strong>
                              <span className="text-[12px] text-muted">{ev.route}</span>
                            </div>

                            <p className="mt-2.5 text-[15px] font-medium leading-relaxed text-ink">
                              {ev.fact}
                            </p>

                            <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[12px] text-muted">
                              <span>{ev.kind === 'auto' ? `自动分级 · ${ev.grade} · ${ev.source}` : ev.kind === 'sample' ? '历史披露' : '人工核实'}</span>
                              <span>·</span>
                              <span>{shortDateTime(ev.published)}</span>
                              {extUrl && (
                                <>
                                  <span>·</span>
                                  <a
                                    href={extUrl}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    className="inline-flex items-center gap-0.5 text-accent hover:underline"
                                  >
                                    查看原文
                                    <ExternalLink className="h-3 w-3" />
                                  </a>
                                </>
                              )}
                            </div>

                            <dl className="mt-3.5 grid grid-cols-[76px_1fr] gap-x-3 gap-y-2 text-[13px]">
                              <dt className="text-muted">影响路径</dt>
                              <dd className="text-metric">{ev.effect || '未披露'}</dd>
                              <dt className="text-muted">失效风险</dt>
                              <dd className="text-metric">{ev.risk || '未披露'}</dd>
                            </dl>

                            <div className="mt-3.5 rounded-xl bg-panel2 px-3.5 py-2.5 text-[13px] text-metric">
                              <strong className="mr-2 font-semibold text-ink">下一步</strong>
                              {ev.check} {ev.due}
                            </div>

                            <details className="mt-3 text-[12.5px]">
                              <summary className="cursor-pointer font-medium text-metric hover:text-ink">
                                项目资料与证据沿革 · {versions.length} 版
                              </summary>
                              <dl className="mt-2.5 grid grid-cols-[76px_1fr] gap-x-3 gap-y-1.5 rounded-lg bg-panel2/60 p-3">
                                {[
                                  ['场景', ev.scene],
                                  ['项目', ev.project],
                                  ['直接客户', ev.customer],
                                  ['收入占比', ev.share],
                                  ['毛利率', ev.margin],
                                  ['估值', ev.valuation],
                                  ['规划', ev.planned],
                                  ['建成产能', ev.capacity],
                                  ['实际出货', ev.shipment],
                                ].map(([k, v]) => (
                                  <div key={k} className="contents">
                                    <dt className="text-muted">{k}</dt>
                                    <dd className="text-metric">{v || '未披露'}</dd>
                                  </div>
                                ))}
                              </dl>
                              <div className="mt-2 space-y-2">
                                {versions.map((v) => {
                                  const vUrl = safeExternalUrl(v.url);
                                  return (
                                    <div key={v.id} className="rounded-lg border border-tdline p-3">
                                      <div className="flex items-center gap-2 text-[12px]">
                                        <b className="text-ink">{v.stage}</b>
                                        <span className="text-muted">{shortDateTime(v.published)}</span>
                                        {vUrl && (
                                          <a
                                            href={vUrl}
                                            target="_blank"
                                            rel="noopener noreferrer"
                                            className="text-accent hover:underline"
                                          >
                                            原文 ↗
                                          </a>
                                        )}
                                      </div>
                                      <p className="mt-1.5 text-metric">{v.fact}</p>
                                      {v.quote && <p className="mt-1 text-muted">{v.quote}</p>}
                                    </div>
                                  );
                                })}
                              </div>
                            </details>

                            {activeCompany.code && activeTopic.active && (
                              <button
                                type="button"
                                onClick={() => {
                                  setVerifySeed({ ev });
                                  setModalMode('verify');
                                }}
                                className="mt-3 text-[12.5px] font-semibold text-accent hover:underline"
                              >
                                更新项目进展
                              </button>
                            )}
                          </article>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })()
          ) : mode === 'news' && activeHint ? (
            <div>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <StageChip stage={`${activeHint.hit} · 待核`} />
                {safeExternalUrl(activeHint.url) && (
                  <a
                    href={safeExternalUrl(activeHint.url)!}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 text-[12.5px] font-medium text-accent hover:underline"
                  >
                    查看原文
                    <ExternalLink className="h-3.5 w-3.5" />
                  </a>
                )}
              </div>
              <h2 className="mt-3 font-display text-[19px] font-bold text-ink">{activeHint.title}</h2>
              <p className="mt-2 text-[13.5px] leading-relaxed text-metric">{activeHint.summary}</p>
              <dl className="mt-4 grid grid-cols-[84px_1fr] gap-x-3 gap-y-2 border-t border-line pt-4 text-[13px]">
                <dt className="text-muted">来源</dt>
                <dd className="text-metric">{activeHint.source || '未披露'}</dd>
                <dt className="text-muted">发布时间</dt>
                <dd className="text-metric">{shortDateTime(activeHint.published)}</dd>
                <dt className="text-muted">首次收录</dt>
                <dd className="text-metric">{shortDateTime(activeHint.first_seen)}</dd>
                <dt className="text-muted">修订版本</dt>
                <dd className="text-metric">v{activeHint.version}</dd>
                <dt className="text-muted">关联待核</dt>
                <dd className="text-metric">
                  {activeHint.companies?.map((c) => `${c.name} ${c.code}`).join(' / ') ||
                    activeHint.codes.join(' / ') ||
                    '未披露'}
                </dd>
              </dl>
              {activeTopic.active && (
                <button
                  type="button"
                  onClick={() => {
                    setVerifySeed({ hint: activeHint });
                    setModalMode('verify');
                  }}
                  className="mt-5 inline-flex h-9 items-center rounded-[10px] bg-action px-4 text-[13px] font-semibold text-action-ink hover:opacity-92"
                >
                  核对原文后录入
                </button>
              )}
            </div>
          ) : (
            <div>
              <h2 className="font-display text-[18px] font-bold text-ink">
                {linkFilter || activeTopic.name}
              </h2>
              <p className="mt-2 text-[13.5px] text-metric">{activeTopic.checkpoints}</p>
              <div className="mt-4 rounded-xl bg-panel2 px-4 py-3 text-[13px] text-muted">
                待核线索不会自动升级为订单或次日候选。
              </div>
            </div>
          )}
        </Panel>
      </div>

      {/* Collapsible Run & Subscription Ledger */}
      <details className="desk-card px-5 py-3.5 text-[12.5px]">
        <summary className="cursor-pointer font-semibold text-metric hover:text-ink">
          采集状态与订阅记录
        </summary>
        <div className="mt-3 space-y-1.5 border-t border-tdline pt-3 text-muted">
          <p className="text-metric">
            {activeRun
              ? `${shortDateTime(activeRun.seen)} · ${activeRun.source} · 检查 ${activeRun.scanned} 条 · 新增 ${activeRun.accepted} 条 · 无效 ${activeRun.invalid} 条 · ${
                  activeRun.healthy ? '来源已检查' : '主题来源未齐'
                }`
              : '等待首次采集。'}
          </p>
          {activeRun?.gaps?.length ? <p>{activeRun.gaps.join(' · ')}</p> : null}
          <p>持续核对 · {activeTopic.checkpoints} · 观察至 {shortDateTime(activeTopic.until)}</p>
          {model.changes && model.changes.length > 0 && (
            <div className="pt-1 space-y-0.5">
              <div className="font-medium text-metric">近期变更记录：</div>
              {model.changes.slice(0, 5).map((ch, idx) => (
                <div key={idx} className="text-[11.5px]">
                  {typeof ch === 'string' ? ch : JSON.stringify(ch)}
                </div>
              ))}
            </div>
          )}
        </div>
      </details>

      {/* Daily Feishu Preview Modal */}
      {modalMode === 'daily' && (
        <div
          className="fixed inset-0 z-[130] flex items-center justify-center bg-black/55 p-4 backdrop-blur-[2px]"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) {
              setModalMode('none');
              setReportDay('');
            }
          }}
        >
          <div className="desk-float flex max-h-[88vh] w-full max-w-[780px] flex-col overflow-hidden">
            <div className="flex items-center justify-between border-b border-line px-5 py-3.5">
              <h2 className="font-display text-[17px] font-bold text-ink">飞书日报预览</h2>
              <button
                type="button"
                onClick={() => {
                  setModalMode('none');
                  setReportDay('');
                }}
                className="grid h-7 w-7 place-items-center rounded-lg text-muted hover:bg-panel2 hover:text-ink"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto p-5 space-y-4">
              <div className="flex flex-wrap items-center gap-2">
                <select
                  aria-label="预览日期"
                  value={reportDay}
                  onChange={(e) => setReportDay(e.target.value)}
                  className="h-9 rounded-lg border border-line bg-panel2 px-3 text-[13px] text-ink"
                >
                  <option value="">当前日报</option>
                  {model.dates.map((d) => (
                    <option key={d} value={d}>
                      {d}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  onClick={async () => {
                    try {
                      await navigator.clipboard.writeText(model.report.preview);
                      setCopied(true);
                      window.setTimeout(() => setCopied(false), 1800);
                    } catch {
                      toast('无法访问剪贴板，请手动选中复制', true);
                    }
                  }}
                  className="ml-auto inline-flex h-9 items-center gap-1.5 rounded-lg border border-line bg-panel px-3 text-[12.5px] font-medium text-ink hover:bg-panel2"
                >
                  {copied ? <Check className="h-3.5 w-3.5 text-down" /> : <Copy className="h-3.5 w-3.5" />}
                  {copied ? '已复制' : '复制文本'}
                </button>
                {model.report.status === '草稿' &&
                  model.report.as_of.slice(0, 10) === model.report.day &&
                  model.report.as_of.slice(11, 16) >= '20:00' && (
                    <button
                      type="button"
                      onClick={() => actionMut.mutate({ action: 'freeze' })}
                      className="inline-flex h-9 items-center rounded-lg bg-action px-3.5 text-[12.5px] font-semibold text-action-ink"
                    >
                      归档预览
                    </button>
                  )}
              </div>

              <p className="text-[12px] text-muted">
                {model.report.status} · 交易日 20:00 截止 · 行情截至{' '}
                {model.report.market_day || model.report.market_date || '缺失'} · 观察目标{' '}
                {model.report.next || '—'} · 仅本地预览
              </p>

              <pre className="whitespace-pre-wrap break-words rounded-xl border border-tdline bg-panel2 p-4 font-sans text-[13.5px] leading-relaxed text-ink">
                {model.report.preview}
              </pre>

              {model.report.candidates.length > 0 && (
                <div className="space-y-3 border-t border-line pt-4">
                  <h3 className="font-display text-[15px] font-bold text-ink">开盘条件情景与核验</h3>
                  {model.report.candidates.map((c, idx) => {
                    const inp = scenarioInputs[idx] || { price: '', risk: false };
                    const pNum = Number(inp.price);
                    const state = model.recheck[idx]?.state || '';
                    const verdict = /撤销|暂停|已过/.test(state)
                      ? state
                      : inp.risk
                        ? '风险优先，停止观察。'
                        : !(pNum > 0)
                          ? '请输入正数报价试算（不保存）。'
                          : pNum < c.lower
                            ? '跌破下界，观察失效。'
                            : pNum > c.upper
                              ? '高于上界，放弃追价。'
                              : '区间内，仍需复核消息与可成交性。';
                    return (
                      <div key={idx} className="rounded-xl border border-line bg-panel2 p-3.5 text-[13px]">
                        <div className="font-semibold text-ink">
                          {c.name} · {c.lower}–{c.upper} 元
                        </div>
                        <div className="mt-2 flex flex-wrap items-center gap-3">
                          <label className="flex items-center gap-1.5 text-[12px] text-muted">
                            假设报价
                            <input
                              type="number"
                              step="0.01"
                              min="0"
                              value={inp.price}
                              onChange={(e) =>
                                setScenarioInputs((prev) => ({
                                  ...prev,
                                  [idx]: { ...inp, price: e.target.value },
                                }))
                              }
                              className="h-8 w-24 rounded-lg border border-line bg-panel px-2 text-ink"
                              placeholder="元"
                            />
                          </label>
                          <label className="flex items-center gap-1.5 text-[12px] text-muted">
                            <input
                              type="checkbox"
                              checked={inp.risk}
                              onChange={(e) =>
                                setScenarioInputs((prev) => ({
                                  ...prev,
                                  [idx]: { ...inp, risk: e.target.checked },
                                }))
                              }
                            />
                            出现风险或无法成交
                          </label>
                        </div>
                        <p className="mt-2 text-[12.5px] text-metric">{verdict}</p>
                      </div>
                    );
                  })}
                </div>
              )}

              <div className="space-y-3 border-t border-line pt-4">
                {model.report.topics.map((vt) => {
                  const initial = vt.market.pool_mode === 'initial_reference';
                  return (
                    <div key={vt.key} className="rounded-xl border border-tdline bg-panel2/50 p-4 text-[13px]">
                      <div className="font-semibold text-ink">
                        {vt.name}
                        {initial && (
                          <span className="ml-2 text-[11.5px] font-normal text-muted">
                            · 当前名单回看（非历史追踪业绩）
                          </span>
                        )}
                      </div>
                      {vt.market.missing.length > 0 && (
                        <p className="mt-1 text-[12px] text-warn">缺行情：{vt.market.missing.join(' / ')}</p>
                      )}
                      <details className="mt-2 text-[12.5px]">
                        <summary className="cursor-pointer text-metric">
                          成分表现与 5/20 日对照（覆盖 {vt.market.covered}/{vt.market.size}）
                        </summary>
                        <div className="mt-2 space-y-1 text-muted">
                          {['5', '20'].map((n) => {
                            const ref = vt.market.ref_windows?.[n];
                            if (initial && ref && ref.mean != null) {
                              return (
                                <p key={n}>
                                  参考回看 {n} 日 · 主题 {fmtPct(ref.mean)} · 沪深 300 {fmtPct(ref.index)}
                                </p>
                              );
                            }
                            const w = vt.market.windows?.[n];
                            return (
                              <p key={n}>
                                {n} 日 · 沪深 300 {fmtPct(w?.index)} · 申万加权 {fmtPct(w?.industry)}
                              </p>
                            );
                          })}
                        </div>
                      </details>
                    </div>
                  );
                })}
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Topic Edit / Create Modal */}
      {(modalMode === 'topicNew' || modalMode === 'topicEdit') && (
        <div
          className="fixed inset-0 z-[130] flex items-center justify-center bg-black/55 p-4 backdrop-blur-[2px]"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setModalMode('none');
          }}
        >
          <div className="desk-float flex max-h-[88vh] w-full max-w-[680px] flex-col overflow-hidden">
            <div className="flex items-center justify-between border-b border-line px-5 py-3.5">
              <h2 className="font-display text-[17px] font-bold text-ink">
                {modalMode === 'topicNew' ? '新增追踪主题' : '管理订阅'}
              </h2>
              <button
                type="button"
                onClick={() => setModalMode('none')}
                className="grid h-7 w-7 place-items-center rounded-lg text-muted hover:bg-panel2 hover:text-ink"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <form onSubmit={handleTopicSubmit} className="grid grid-cols-1 gap-3.5 overflow-y-auto p-5 sm:grid-cols-2">
              {modalMode === 'topicNew' ? (
                <>
                  <label className="text-[13px] text-metric sm:col-span-2">
                    行业名称
                    <input
                      name="name" autoFocus required maxLength={36} placeholder="例如 液冷、人形机器人"
                      className="mt-1.5 h-10 w-full rounded-lg border border-line bg-panel2 px-3 text-ink"
                    />
                  </label>
                  <p className="text-[13px] leading-relaxed text-muted sm:col-span-2">
                    保存后立即检索公司与公告。明确商业进展归为 A 级，业务或研发披露归为 B 级，其余线索进入 C 级观察池。
                  </p>
                  <p className="text-[12px] text-metric sm:col-span-2">{model.schedule?.message}</p>
                  <button disabled={busy} type="submit" className="h-10 rounded-[10px] bg-action px-5 text-[13px] font-semibold text-action-ink sm:col-span-2">
                    开始追踪
                  </button>
                </>
              ) : (() => {
                const t = activeTopic;
                return (
                  <>
                    <label className="text-[12.5px] text-metric">
                      主题名称
                      <input
                        name="name"
                        defaultValue={t.name}
                        required
                        className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink"
                      />
                    </label>
                    <label className="text-[12.5px] text-metric">
                      观察月数
                      <input
                        name="months"
                        type="number"
                        defaultValue={t.months}
                        required
                        className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink"
                      />
                    </label>
                    <label className="text-[12.5px] text-metric sm:col-span-2">
                      看好的理由
                      <textarea
                        name="thesis"
                        defaultValue={t.thesis}
                        required
                        rows={2}
                        className="mt-1 w-full rounded-lg border border-line bg-panel2 p-2.5 text-ink"
                      />
                    </label>
                    <label className="text-[12.5px] text-metric sm:col-span-2">
                      每月要验证什么
                      <textarea
                        name="checkpoints"
                        defaultValue={t.checkpoints}
                        required
                        rows={2}
                        className="mt-1 w-full rounded-lg border border-line bg-panel2 p-2.5 text-ink"
                      />
                    </label>
                    {(
                      [
                        ['links', '产业链环节（逗号分隔）', t.links.join('，'), true],
                        ['routes', '技术路线', t.routes.join('，'), false],
                        ['keywords', '检索词', t.keywords.join('，'), false],
                        ['exclude', '容易混淆的词', t.exclude.join('，'), false],
                        ['pins', '固定公司（如 sz300450）', t.pins.join('，'), false],
                        ['ignored', '排除公司', t.ignored.join('，'), false],
                      ] as const
                    ).map(([nm, lbl, val, req]) => (
                      <label key={nm} className="text-[12.5px] text-metric">
                        {lbl}
                        <input
                          name={nm}
                          defaultValue={val}
                          required={req}
                          className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink"
                        />
                      </label>
                    ))}
                    <label className="text-[12.5px] text-metric">
                      调整理由
                      <input
                        name="reason"
                        defaultValue="调整订阅"
                        required
                        className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink"
                      />
                    </label>
                    <label className="flex items-center gap-2 self-end pb-2 text-[13px] text-ink">
                      <input name="active" type="checkbox" defaultChecked={t.active} />
                      启用追踪
                    </label>
                    <div className="pt-2 sm:col-span-2">
                      <button
                        type="submit"
                        disabled={busy}
                        className="h-9 rounded-[10px] bg-action px-5 text-[13px] font-semibold text-action-ink hover:opacity-92 disabled:opacity-50"
                      >
                        保存订阅
                      </button>
                    </div>
                  </>
                );
              })()}
            </form>
          </div>
        </div>
      )}

      {/* Verify Evidence Modal */}
      {modalMode === 'verify' && (
        <div
          className="fixed inset-0 z-[130] flex items-center justify-center bg-black/55 p-4 backdrop-blur-[2px]"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setModalMode('none');
          }}
        >
          <div className="desk-float flex max-h-[88vh] w-full max-w-[680px] flex-col overflow-hidden">
            <div className="flex items-center justify-between border-b border-line px-5 py-3.5">
              <h2 className="font-display text-[17px] font-bold text-ink">录入核实证据</h2>
              <button
                type="button"
                onClick={() => setModalMode('none')}
                className="grid h-7 w-7 place-items-center rounded-lg text-muted hover:bg-panel2 hover:text-ink"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <form onSubmit={handleVerifySubmit} className="grid grid-cols-1 gap-3 overflow-y-auto p-5 sm:grid-cols-2">
              <label className="text-[12.5px] text-metric">
                证券代码（如 sz300450）
                <input
                  name="code"
                  defaultValue={verifySeed.ev?.code || verifySeed.hint?.codes?.[0] || ''}
                  required
                  className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink"
                />
              </label>
              <label className="text-[12.5px] text-metric">
                公司简称
                <input
                  name="name"
                  defaultValue={verifySeed.ev?.name || verifySeed.hint?.companies?.[0]?.name || ''}
                  required
                  className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink"
                />
              </label>
              <label className="text-[12.5px] text-metric">
                产业链环节
                <select
                  name="link"
                  defaultValue={verifySeed.ev?.link || linkFilter || activeTopic.links[0]}
                  className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink"
                >
                  {activeTopic.links.map((l) => (
                    <option key={l} value={l}>
                      {l}
                    </option>
                  ))}
                </select>
              </label>
              <label className="text-[12.5px] text-metric">
                核实阶段
                <select
                  name="stage"
                  defaultValue="关联待核"
                  className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink"
                >
                  {model.stages.map((st) => (
                    <option key={st} value={st}>
                      {st}
                    </option>
                  ))}
                </select>
              </label>
              <label className="text-[12.5px] text-metric">
                原文产品名
                <input
                  name="product"
                  defaultValue={verifySeed.ev?.product || ''}
                  required
                  className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink"
                />
              </label>
              <label className="text-[12.5px] text-metric">
                技术路线或接线
                <input
                  name="route"
                  defaultValue={verifySeed.ev?.route || ''}
                  required
                  className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink"
                />
              </label>
              <label className="text-[12.5px] text-metric">
                应用场景
                <input
                  name="scene"
                  defaultValue={verifySeed.ev?.scene || ''}
                  required
                  className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink"
                />
              </label>
              <label className="text-[12.5px] text-metric">
                具体项目
                <input
                  name="project"
                  defaultValue={verifySeed.ev?.project || ''}
                  required
                  className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink"
                />
              </label>
              <label className="text-[12.5px] text-metric">
                原文发布时间（北京时间）
                <input
                  name="published"
                  type="datetime-local"
                  defaultValue={verifySeed.hint?.published?.slice(0, 16) || ''}
                  required
                  className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink"
                />
              </label>
              <label className="text-[12.5px] text-metric">
                原文地址
                <input
                  name="url"
                  type="url"
                  defaultValue={verifySeed.hint?.url || ''}
                  required
                  className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink"
                />
              </label>
              <label className="text-[12.5px] text-metric sm:col-span-2">
                原文摘录
                <textarea
                  name="quote"
                  required
                  rows={2}
                  className="mt-1 w-full rounded-lg border border-line bg-panel2 p-2.5 text-ink"
                />
              </label>
              <label className="text-[12.5px] text-metric sm:col-span-2">
                本次新增事实
                <textarea
                  name="fact"
                  required
                  rows={2}
                  className="mt-1 w-full rounded-lg border border-line bg-panel2 p-2.5 text-ink"
                />
              </label>
              <label className="text-[12.5px] text-metric">
                影响路径
                <input name="effect" required className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink" />
              </label>
              <label className="text-[12.5px] text-metric">
                下一验证点
                <input name="check" required className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink" />
              </label>
              <label className="text-[12.5px] text-metric">
                失效风险
                <input name="risk" required className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink" />
              </label>
              <label className="text-[12.5px] text-metric">
                验证日期（可选）
                <input name="due" type="date" className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink" />
              </label>
              <label className="text-[12.5px] text-metric">
                下游客户（可选）
                <input name="customer" defaultValue={verifySeed.ev?.customer || ''} className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink" />
              </label>
              <label className="text-[12.5px] text-metric">
                供应份额（可选）
                <input name="share" defaultValue={verifySeed.ev?.share || ''} className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink" />
              </label>
              <label className="text-[12.5px] text-metric">
                毛利率（可选）
                <input name="margin" defaultValue={verifySeed.ev?.margin || ''} className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink" />
              </label>
              <label className="text-[12.5px] text-metric">
                估值锚（可选）
                <input name="valuation" defaultValue={verifySeed.ev?.valuation || ''} className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink" />
              </label>
              <label className="text-[12.5px] text-metric">
                产能与规划（可选）
                <input name="planned" defaultValue={verifySeed.ev?.planned || ''} className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink" />
              </label>
              <label className="text-[12.5px] text-metric">
                出货/交付量（可选）
                <input name="shipment" defaultValue={verifySeed.ev?.shipment || ''} className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink" />
              </label>
              <label className="text-[12.5px] text-metric">
                观察区间下沿（元，可选）
                <input name="lower" type="number" step="0.01" min="0" placeholder="供情景推演与候选入池" className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink" />
              </label>
              <label className="text-[12.5px] text-metric">
                观察区间上沿（元，可选）
                <input name="upper" type="number" step="0.01" min="0" placeholder="供情景推演与候选入池" className="mt-1 h-9 w-full rounded-lg border border-line bg-panel2 px-3 text-ink" />
              </label>
              {modalError && (
                <div className="rounded-lg border border-up/30 bg-up/10 px-3 py-2 text-[12px] text-up sm:col-span-2">
                  {modalError}
                </div>
              )}
              <div className="pt-2 sm:col-span-2">
                <button
                  type="submit"
                  disabled={busy}
                  className="h-9 rounded-[10px] bg-action px-5 text-[13px] font-semibold text-action-ink hover:opacity-92 disabled:opacity-50"
                >
                  保存复核记录
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
