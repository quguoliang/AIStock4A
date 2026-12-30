import { useMemo, useRef, useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Bell,
  BookOpen,
  Check,
  Copy,
  ExternalLink,
  FileText,
  FolderSync,
  Globe,
  Plus,
  Search,
  Send,
  Settings2,
  ShieldAlert,
  Star,
  TrendingUp,
  X,
} from 'lucide-react';
import { ApiError, apiFetch } from '../lib/api';
import { dirClass, fmtNum, fmtPct, safeExternalUrl, shortDateTime } from '../lib/format';
import { useAuth } from '../context/AuthContext';
import { ShuffleText } from '../components/reactbits/Shuffle';
import { MetricNumber, MetricNumberGroup } from '../components/MetricNumber';
import { KlineChart, type PriceLine } from '../components/KlineChart';
import {
  CandlestickPulse,
  EmptyState,
  ErrorState,
  KpiRibbon,
  LoadingBlock,
  ModalShell,
  Panel,
  PanelHeader,
  SegmentedControl,
  useToast,
} from '../components/ui';
import type {
  IndustryBreakout,
  IndustryEvidence,
  IndustryMarketStock,
  IndustryPending,
  IndustryPushStatus,
  IndustryPushTriggerResult,
  IndustryTopic,
  IndustryWatchPayload,
  WatchItem,
} from '../types/api';

interface CompanyGroup {
  id: string;
  name: string;
  code: string;
  items: IndustryEvidence[];
}

const PENDING_STAGES = new Set(['关联待核', '风险', '撤销']);
const A_SHARE_CODE_RE = /^(sh|sz|bj)\d{6}$/i;

function isAShareCode(code?: string | null): boolean {
  return Boolean(code && A_SHARE_CODE_RE.test(code.trim()));
}

function groupEvidence(records: IndustryEvidence[]): CompanyGroup[] {
  const map = new Map<string, CompanyGroup>();
  for (const e of records) {
    const k = e.code || e.name;
    if (!map.has(k)) map.set(k, { id: k, name: e.name, code: e.code, items: [] });
    map.get(k)!.items.push(e);
  }
  return [...map.values()];
}

function companyStage(group: CompanyGroup, grade?: string, breakout?: IndustryBreakout) {
  const rank = grade || breakout?.grade;
  if (rank === '风险') return '风险';
  if (rank === 'pin') return '固定关注';
  const record = group.items.find((ev) => ev.grade === rank) || group.items[0];
  const stage = record?.stage || breakout?.stage;
  return [rank, stage].filter(Boolean).join(' · ');
}

function StageChip({ stage }: { stage: string }) {
  const warn = PENDING_STAGES.has(stage) || stage.startsWith('C ·');
  return (
    <span
      className="inline-flex items-center rounded-[2px] px-1.5 py-[2px] text-[11px] font-semibold leading-none whitespace-nowrap"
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

function regimeMeta(regime?: string): { label: string; style: Record<string, string> } {
  switch (regime) {
    case 'strong':
      return {
        label: '整体强势',
        style: { color: 'var(--up)', background: 'var(--up-bg)' },
      };
    case 'divergent':
      return {
        label: '龙头分化',
        style: { color: 'var(--warn)', background: 'var(--warn-bg)' },
      };
    case 'weak':
      return {
        label: '整体承压',
        style: { color: 'var(--down)', background: 'var(--down-bg)' },
      };
    case 'neutral':
      return {
        label: '结构震荡',
        style: { color: 'var(--accent)', background: 'var(--tint)' },
      };
    default:
      return {
        label: '行情待补',
        style: { color: 'var(--muted)', background: 'var(--panel2)' },
      };
  }
}

function pushStatusMeta(status?: IndustryPushStatus | null): {
  label: string;
  tone: 'up' | 'down' | 'warn' | 'muted';
} {
  if (!status) return { label: '飞书推送', tone: 'muted' };
  if (!status.feishu_configured) return { label: '飞书未配置', tone: 'warn' };
  if (status.owner_resolved === false) return { label: '推送账户未确认', tone: 'warn' };
  if (status.disabled_by_env) return { label: '环境已关闭推送', tone: 'muted' };
  if (!status.push_enabled) return { label: '推送已停用', tone: 'muted' };
  if (status.dry_run) return { label: '演练模式', tone: 'warn' };
  switch (status.today_status) {
    case 'sent':
      return { label: '今日已推送', tone: 'down' };
    case 'sending':
    case 'unknown':
      return { label: '推送结果待确认', tone: 'warn' };
    case 'failed':
      return { label: '今日推送失败', tone: 'up' };
    case 'skipped':
      return { label: '今日已跳过', tone: 'muted' };
    case 'dry_run':
      return { label: '演练未发', tone: 'warn' };
    default:
      if (!status.scheduler_enabled) return { label: '调度未运行', tone: 'muted' };
      return { label: `每日 ${status.schedule_time || '19:10'} 推送`, tone: 'down' };
  }
}

function formatTopicChange(
  ch: IndustryWatchPayload['changes'][number] | string,
  topicNames: Map<string, string>,
): string {
  if (typeof ch === 'string') return ch;
  const parts: string[] = [];
  if (ch.seen) parts.push(shortDateTime(ch.seen));
  const title = ch.name || topicNames.get(ch.key) || ch.key;
  if (title) parts.push(title);
  if (typeof ch.active === 'boolean') parts.push(ch.active ? '启用追踪' : '已暂停');
  if (ch.reason) parts.push(ch.reason);
  if (Array.isArray(ch.links) && ch.links.length > 0) parts.push(`${ch.links.length} 个环节`);
  return parts.join(' · ') || '订阅变更记录';
}

export function IndustryWatchPage({
  onOpenRisk,
  onCompareStocks,
  onOpenStock,
  onOpenAI,
}: {
  onOpenRisk: (code: string) => void;
  onCompareStocks: (codes: string[]) => void;
  onOpenStock?: (code: string) => void;
  onOpenAI?: (target: { code: string; name?: string }) => void;
}) {
  const qc = useQueryClient();
  const { isLoggedIn, openLoginModal } = useAuth();
  const { toast } = useToast();

  const [topicKey, setTopicKey] = useState('');
  const [linkFilter, setLinkFilter] = useState('');
  const [gradeFilter, setGradeFilter] = useState<'all' | 'A' | 'B' | 'C' | '风险'>('all');
  const [search, setSearch] = useState('');
  const [mode, setMode] = useState<'pool' | 'breakouts' | 'news'>('pool');
  const [selectedId, setSelectedId] = useState('');
  const [checkedCodes, setCheckedCodes] = useState<string[]>([]);
  const [statusMsg, setStatusMsg] = useState('');
  const [reportDay, setReportDay] = useState('');
  const [copied, setCopied] = useState(false);

  // Modals & Push controls
  const [modalMode, setModalMode] = useState<'none' | 'daily' | 'topicNew' | 'topicEdit' | 'verify'>('none');
  const [modalError, setModalError] = useState('');
  const [verifySeed, setVerifySeed] = useState<{ ev?: Partial<IndustryEvidence>; hint?: IndustryPending }>({});
  const [scenarioInputs, setScenarioInputs] = useState<Record<number, { price: string; risk: boolean }>>({});
  const [cardPreview, setCardPreview] = useState<IndustryPushTriggerResult | null>(null);
  const [confirmLivePush, setConfirmLivePush] = useState(false);
  const previewVersion = useRef(0);

  function resetPreview(day: string) {
    previewVersion.current += 1;
    setCardPreview(null);
    setConfirmLivePush(false);
    setReportDay(day);
    setCopied(false);
  }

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

  const watchlistQ = useQuery({
    queryKey: ['watchlist'],
    queryFn: () => apiFetch<WatchItem[]>('/api/watchlist').catch(() => []),
    staleTime: 30_000,
  });

  const pushStatusQ = useQuery({
    queryKey: ['industry-watch-push-status'],
    queryFn: () =>
      apiFetch<IndustryPushStatus>('/api/industry-watch/push/status', {
        skipAuthIntercept: true,
      }),
    enabled: modalMode === 'daily',
    staleTime: 15_000,
    retry: false,
  });

  const toggleWatchMut = useMutation({
    mutationFn: ({ code, name, watched }: { code: string; name: string; watched: boolean }) =>
      watched
        ? apiFetch<{ list?: WatchItem[] }>(`/api/watchlist/${encodeURIComponent(code)}`, { method: 'DELETE' })
        : apiFetch<{ list?: WatchItem[] }>('/api/watchlist', { method: 'POST', body: { code, name } }),
    onSuccess: (res, vars) => {
      if (res?.list) qc.setQueryData(['watchlist'], res.list);
      else void qc.invalidateQueries({ queryKey: ['watchlist'] });
      toast(vars.watched ? `已移出自选：${vars.name}` : `已加入自选：${vars.name}`);
    },
    onError: (err) => toast(err instanceof Error ? err.message : '操作失败', true),
  });

  const pushConfigMut = useMutation({
    mutationFn: (push_enabled: boolean) =>
      apiFetch<IndustryPushStatus>('/api/industry-watch/push/config', {
        method: 'POST',
        body: { push_enabled },
        skipAuthIntercept: true,
      }),
    onSuccess: (next) => {
      qc.setQueryData(['industry-watch-push-status'], next);
      void qc.invalidateQueries({ queryKey: ['industry-watch'] });
      toast(next.push_enabled ? '已开启每日盘后飞书推送' : '已暂停每日盘后飞书推送');
    },
    onError: (err) => toast(err instanceof Error ? err.message : '更新推送开关失败', true),
  });

  const pushTriggerMut = useMutation({
    mutationFn: ({ dryRun, day, reportDate, marketDate }: {
      dryRun: boolean;
      version: number;
      day: string;
      reportDate: string;
      marketDate: string;
    }) =>
      apiFetch<IndustryPushTriggerResult>('/api/industry-watch/push/trigger', {
        method: 'POST',
        body: {
          dry_run: dryRun,
          force: !dryRun,
          expected_day: reportDate,
          expected_market_day: marketDate,
          ...(day ? { day } : {}),
        },
        skipAuthIntercept: true,
      }),
    onSuccess: (res, vars) => {
      if (vars.version !== previewVersion.current && vars.dryRun) return;
      if (vars.version === previewVersion.current) setConfirmLivePush(false);
      if (res.skipped || !res.ok) {
        if (vars.dryRun) setCardPreview(null);
        toast(res.reason || '本次未发送', !res.ok);
      } else if (vars.dryRun && res.dry_run && res.markdown) {
        setCardPreview(res);
        toast('飞书卡片预览已生成（未发送）');
      } else if (!vars.dryRun && res.status === 'sent') {
        toast('飞书测试推送已发送，不影响正式日报');
      } else {
        toast(res.reason || '未收到有效结果', true);
      }
    },
    onError: (err, vars) => {
      if (vars.version !== previewVersion.current && vars.dryRun) return;
      if (vars.version === previewVersion.current) setConfirmLivePush(false);
      toast(err instanceof Error ? err.message : '飞书推送调用失败', true);
    },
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
        setStatusMsg('正在检索行业资讯、收盘行情并生成盘后分析…');
      } else if (action === 'collect') {
        setStatusMsg('正在整理本地行业资讯线索…');
      } else if (action === 'verify') {
        setStatusMsg('正在保存复核记录…');
      }
    },
    onSuccess: (payload, vars) => {
      setModalError('');
      resetPreview('');
      qc.setQueryData(['industry-watch', ''], payload);
      if (vars.action === 'topic' && typeof payload.result === 'string') {
        setTopicKey(payload.result);
        setMode('pool');
        setLinkFilter('');
        setGradeFilter('all');
        setSearch('');
        setSelectedId('');
        setCheckedCodes([]);
      }
      if (vars.action === 'verify' && vars.body?.code) {
        setMode('pool');
        setLinkFilter('');
        setGradeFilter('all');
        setSearch('');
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

  const reportTopic = useMemo(
    () => model?.report?.topics?.find((t) => t.key === currentKey),
    [model, currentKey],
  );

  const topicBreakouts = useMemo<IndustryBreakout[]>(
    () => reportTopic?.breakouts || (model?.report?.breakouts || []).filter((b) => b.topic === currentKey),
    [reportTopic, model, currentKey],
  );

  const breakoutByCode = useMemo(() => {
    const map = new Map<string, IndustryBreakout>();
    for (const b of topicBreakouts) {
      if (b.code && !map.has(b.code)) map.set(b.code, b);
    }
    return map;
  }, [topicBreakouts]);

  const stockQuoteMap = useMemo(() => {
    const map = new Map<string, IndustryMarketStock>();
    for (const s of reportTopic?.market?.stocks || []) {
      if (s.code) map.set(s.code, s);
    }
    for (const s of reportTopic?.watch_stocks || []) {
      if (s.code && !map.has(s.code)) map.set(s.code, s);
    }
    return map;
  }, [reportTopic]);

  // 主题级公司分级由后端跨环节去重，旧原稿保留已有记录的显式等级。
  const companyGrades = useMemo(() => {
    const grades = new Map(Object.entries(reportTopic?.industry_analysis?.company_grades || {}));
    for (const ev of latestInLinks) {
      if (!ev.code || grades.has(ev.code)) continue;
      if (ev.stage === '撤销' || ev.stage === '风险') grades.set(ev.code, '风险');
      else if (ev.grade) grades.set(ev.code, ev.grade);
    }
    return grades;
  }, [latestInLinks, reportTopic]);

  const pendingHints = useMemo(() => {
    if (!model || !activeTopic) return [];
    return model.pending.filter(
      (e) =>
        e.topic === currentKey &&
        (!e.codes.length || e.codes.some((c) => !activeTopic.ignored.includes(c))),
    );
  }, [model, activeTopic, currentKey]);

  const allPoolCompanies = useMemo(() => {
    if (!activeTopic) return [];
    const links = ['', ...activeTopic.links];
    const list = groupEvidence(latestInLinks);
    for (const code of activeTopic.pins) {
      if (!list.some((g) => g.code === code)) {
        const b = breakoutByCode.get(code);
        const q = stockQuoteMap.get(code);
        list.push({ id: code, name: b?.name || q?.name || code, code, items: [] });
      }
    }
    for (const b of topicBreakouts) {
      if (b.code && !list.some((g) => g.code === b.code || g.id === b.code)) {
        list.push({ id: b.code, name: b.name, code: b.code, items: [] });
      }
    }
    return list.sort(
      (a, b) =>
        Number(breakoutByCode.has(b.code)) - Number(breakoutByCode.has(a.code)) ||
        Number(activeTopic.pins.includes(b.code)) - Number(activeTopic.pins.includes(a.code)) ||
        links.indexOf(a.items[0]?.link || breakoutByCode.get(a.code)?.link || '') -
          links.indexOf(b.items[0]?.link || breakoutByCode.get(b.code)?.link || ''),
    );
  }, [activeTopic, latestInLinks, breakoutByCode, stockQuoteMap, topicBreakouts]);

  const filteredCompanies = useMemo(() => {
    const q = search.trim().toLowerCase();
    return allPoolCompanies.filter((g) => {
      const bo = breakoutByCode.get(g.code);
      if (mode === 'breakouts' && !bo) return false;

      if (linkFilter) {
        const linkMatch = g.items.some((x) => x.link === linkFilter) || bo?.link === linkFilter;
        if (!linkMatch) return false;
      }

      if (gradeFilter !== 'all') {
        const grade = companyGrades.get(g.code) ?? bo?.grade;
        if (grade !== gradeFilter && !(gradeFilter === '风险' && bo?.has_risk)) return false;
      }

      if (q) {
        const hit =
          g.name.toLowerCase().includes(q) ||
          g.code.toLowerCase().includes(q) ||
          (bo?.link || '').toLowerCase().includes(q) ||
          (bo?.breakout_label || '').toLowerCase().includes(q) ||
          g.items.some(
            (x) =>
              x.link.toLowerCase().includes(q) ||
              x.product.toLowerCase().includes(q) ||
              x.fact.toLowerCase().includes(q),
          );
        if (!hit) return false;
      }
      return true;
    });
  }, [allPoolCompanies, breakoutByCode, companyGrades, mode, linkFilter, gradeFilter, search]);

  const filteredHints = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return pendingHints;
    return pendingHints.filter(
      (h) =>
        h.title.toLowerCase().includes(q) ||
        h.hit.toLowerCase().includes(q) ||
        h.summary.toLowerCase().includes(q) ||
        h.codes.some((c) => c.toLowerCase().includes(q)),
    );
  }, [pendingHints, search]);

  const activeCompany = useMemo(() => {
    if (mode === 'news') return null;
    if (selectedId) {
      const fromFiltered = filteredCompanies.find((g) => g.id === selectedId || g.code === selectedId);
      if (fromFiltered) return fromFiltered;
      const fromAll = allPoolCompanies.find((g) => g.id === selectedId || g.code === selectedId);
      if (fromAll) return fromAll;
    }
    return filteredCompanies[0] || null;
  }, [mode, selectedId, filteredCompanies, allPoolCompanies]);

  const activeHint = useMemo(
    () =>
      mode === 'news'
        ? filteredHints.find((h) => String(h.id) === selectedId) || filteredHints[0] || null
        : null,
    [mode, filteredHints, selectedId],
  );

  const watchedSet = useMemo(
    () => new Set((watchlistQ.data || []).map((w) => w.code.toLowerCase())),
    [watchlistQ.data],
  );

  const activeBreakout = activeCompany?.code ? breakoutByCode.get(activeCompany.code) : undefined;
  const activeQuote = activeCompany?.code ? stockQuoteMap.get(activeCompany.code) : undefined;

  const activePriceLines = useMemo<PriceLine[]>(() => {
    if (!activeCompany || !isAShareCode(activeCompany.code)) return [];
    const lines: PriceLine[] = [];
    const pivot = activeBreakout?.pivot_price ?? activeQuote?.pivot60 ?? activeQuote?.pivot20;
    if (pivot != null && Number.isFinite(pivot) && pivot > 0) {
      lines.push({
        price: pivot,
        label: `${activeBreakout?.lookback || 60}日关键点 ${pivot.toFixed(2)}`,
        tone: 'warn',
        dashed: true,
      });
    }
    const cand = (model?.report?.candidates || []).find(
      (c) => (c.code && c.code === activeCompany.code) || c.name === activeCompany.name,
    );
    if (cand) {
      if (cand.lower > 0) {
        lines.push({
          price: cand.lower,
          label: `观察下沿 ${cand.lower.toFixed(2)}`,
          tone: 'accent',
          dashed: true,
        });
      }
      if (cand.upper > 0) {
        lines.push({
          price: cand.upper,
          label: `观察上沿 ${cand.upper.toFixed(2)}`,
          tone: 'up',
          dashed: true,
        });
      }
    }
    return lines;
  }, [activeCompany, activeBreakout, activeQuote, model?.report?.candidates]);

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

  const selectBreakoutCard = (b: IndustryBreakout) => {
    if (b.topic && b.topic !== currentKey) {
      setTopicKey(b.topic);
    }
    setMode('pool');
    setLinkFilter('');
    setGradeFilter('all');
    setSearch('');
    setSelectedId(b.code);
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
      <div className="page-frame">
        <Panel>
          <LoadingBlock variant="split" label="正在读取行业追踪研究档案…" />
        </Panel>
      </div>
    );
  }

  if (watchQ.isError || !model || !activeTopic) {
    return (
      <div className="page-frame">
        <Panel>
          <ErrorState
            title="行业追踪档案读取异常"
            message={watchQ.error instanceof Error ? watchQ.error.message : '暂时无法读取研究档案'}
            onRetry={() => void watchQ.refetch()}
          />
        </Panel>
      </div>
    );
  }

  const activeRun = model.runs.find((r) => r.key === currentKey);
  const grades = Array.from(companyGrades.values());
  const aCount = grades.filter((g) => g === 'A').length;
  const bCount = grades.filter((g) => g === 'B').length;
  const busy = actionMut.isPending;

  const effectivePushStatus = pushStatusQ.data ?? model.push_status ?? null;
  const pushBadge = pushStatusMeta(effectivePushStatus);
  const pushAuthRestricted =
    pushStatusQ.error instanceof ApiError &&
    (pushStatusQ.error.status === 401 || pushStatusQ.error.status === 403);

  const reportDate = model.report.day;
  const marketDate = model.report.market_day || reportDate;
  const sendCard = (dryRun: boolean) => {
    pushTriggerMut.mutate({ dryRun, day: reportDay, reportDate, marketDate, version: previewVersion.current });
  };
  const m = reportTopic?.market;
  const ia = reportTopic?.industry_analysis;
  const screened = reportTopic?.screened_count ?? model.report.analysis_meta?.screened_count;
  const noQuote = screened === 0;
  const emptyBreakouts = noQuote ? '有效行情不足，尚无法判断是否有突破' : '当前主题暂无突破命中';
  const initialRef = m?.pool_mode === 'initial_reference';
  const w5Val =
    (initialRef ? m?.ref_windows : m?.windows)?.['5']?.mean ?? null;
  const w20Val =
    (initialRef ? m?.ref_windows : m?.windows)?.['20']?.mean ?? null;

  const topicNameMap = new Map(model.topics.map((t) => [t.key, t.name]));
  const crossBreakoutTopics = (model.report?.breakouts || []).filter(
    (b) => b.topic && b.topic !== currentKey,
  );
  const regimeInfo = regimeMeta(ia?.trend_regime);

  return (
    <div className="page-frame space-y-5">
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
                  setGradeFilter('all');
                  setSearch('');
                  setMode('pool');
                  setSelectedId('');
                  setCheckedCodes([]);
                }}
                className={`editorial-btn h-8 border px-3 text-[13px] ${
                  active
                    ? 'border-ink bg-action font-semibold text-action-ink'
                    : 'border-line bg-transparent font-medium text-metric hover:border-ink hover:text-ink'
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
            className="editorial-btn inline-flex h-8 items-center gap-1 border border-dashed border-line px-3 text-[12.5px] font-medium text-muted hover:border-ink hover:text-ink"
          >
            <Plus className="h-3.5 w-3.5" />
            新主题
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => {
              resetPreview('');
              setModalMode('daily');
            }}
            className="editorial-btn inline-flex h-8 items-center gap-1.5 border border-line bg-panel2/60 px-2.5 text-[11.5px] font-medium hover:border-ink"
            style={{
              color:
                pushBadge.tone === 'up'
                  ? 'var(--up)'
                  : pushBadge.tone === 'down'
                    ? 'var(--down)'
                    : pushBadge.tone === 'warn'
                      ? 'var(--warn)'
                      : 'var(--muted)',
            }}
            title="点击查看飞书日报预览与推送状态"
          >
            <Bell className="h-3.5 w-3.5" />
            <span>{pushBadge.label}</span>
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => actionMut.mutate({ action: 'sync' })}
            className="editorial-btn inline-flex h-8 items-center gap-1.5 border border-line bg-transparent px-3 text-[12px] font-medium text-ink hover:border-ink disabled:opacity-50"
            title="联网拉取最新收盘日线、公告与公开主题资讯"
          >
            <Globe className="h-3.5 w-3.5" />
            {busy && actionMut.variables?.action === 'sync' ? '同步中…' : '联网同步'}
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => actionMut.mutate({ action: 'collect' })}
            className="editorial-btn inline-flex h-8 items-center gap-1.5 border border-line bg-transparent px-3 text-[12px] font-medium text-metric hover:border-ink hover:text-ink disabled:opacity-50"
          >
            <FolderSync className="h-3.5 w-3.5" />
            {busy && actionMut.variables?.action === 'collect' ? '整理中…' : '整理本地资讯'}
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => {
              resetPreview('');
              setModalMode('daily');
            }}
            className="editorial-btn inline-flex h-8 items-center gap-1.5 bg-action px-3.5 text-[12px] font-semibold text-action-ink hover:opacity-90 disabled:opacity-50"
          >
            <FileText className="h-3.5 w-3.5" />
            飞书日报预览
          </button>
        </div>
      </div>

      {statusMsg && (
        <div role="status" className="editorial-notice flex items-center justify-between gap-3">
          <span className="inline-flex items-center gap-2.5">
            {busy && <CandlestickPulse size="sm" />}
            {statusMsg}
          </span>
          <button
            type="button"
            onClick={() => setStatusMsg('')}
            className="text-muted hover:text-ink"
            aria-label="关闭提示"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {/* Industry Overall Analysis + KPI Ribbon + Supply Chain Map */}
      <Panel className="space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0 flex-1">
            <div className="mb-1 flex flex-wrap items-baseline gap-2.5">
              <ShuffleText
                tag="h2"
                text={activeTopic.name}
                triggerKey={currentKey}
                duration={0.28}
                stagger={0.02}
                className="font-display text-[19px] font-bold tracking-[-0.02em] text-ink"
              />
              <span className="text-[11.5px] font-medium text-muted">
                产业链追踪图谱 · {model.report.market_day || model.report.day}
              </span>
              {ia && (
                <span
                  className="inline-flex items-center rounded-[2px] px-1.5 py-[2px] text-[11px] font-semibold leading-none"
                  style={regimeInfo.style}
                >
                  {regimeInfo.label}
                </span>
              )}
            </div>
            <p className="font-display text-[15.5px] font-semibold leading-snug text-ink">
              {activeTopic.thesis}
            </p>
            <MetricNumberGroup>
              <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-muted">
                <span>
                  <MetricNumber value={activeTopic.months} mode="int" digits={0} /> 个月观察期
                </span>
                <span>·</span>
                <span>{!model.started ? '初始样本' : activeTopic.active ? '追踪中' : '已暂停'}</span>
                <span>·</span>
                <span className="font-semibold text-metric">
                  <MetricNumber value={aShareCount} mode="int" digits={0} /> 家 A 股
                </span>
                {activeTopic.routes.length > 0 && (
                  <>
                    <span>·</span>
                    <span>{activeTopic.routes.join(' / ')}</span>
                  </>
                )}
              </div>
              {activeTopic.active && (
                <div className="mt-1.5 space-y-1 text-[12px] text-muted" role="status">
                  <p className={model.schedule?.enabled ? 'text-metric' : 'text-warn'}>
                    {model.schedule?.message}
                    {activeTopic.initializing && ' · 正在检索公司和核对首批公告…'}
                    {activeRun && ` · 上次更新 ${shortDateTime(activeRun.seen)}`}
                    {activeRun?.checked != null &&
                      ` · 本轮核对 ${activeRun.checked} 份公告 · 新发现 ${activeRun.discovered} 家 · 更新 ${activeRun.changes} 家`}
                  </p>
                  {activeRun?.gaps?.length ? (
                    <p className="text-warn">
                      {activeRun.gaps.slice(0, 3).join(' · ')}
                      {activeRun.gaps.length > 3 && ' · 详见采集状态'}
                    </p>
                  ) : null}
                </div>
              )}
            </MetricNumberGroup>
          </div>
          <button
            type="button"
            onClick={() => setModalMode('topicEdit')}
            className="editorial-btn inline-flex h-7 shrink-0 items-center gap-1.5 border border-line bg-transparent px-3 text-[12px] font-medium text-metric hover:border-ink hover:text-ink"
          >
            <Settings2 className="h-3.5 w-3.5" />
            管理订阅
          </button>
        </div>

        {/* Theme Market KPI Ribbon */}
        <KpiRibbon
          columnsClass="grid-cols-2 sm:grid-cols-3 lg:grid-cols-6"
          items={[
            {
              label: '主题等权涨跌',
              value: fmtPct(m?.mean),
              tone: m?.mean == null ? 'neutral' : m.mean > 0 ? 'up' : m.mean < 0 ? 'down' : 'neutral',
              hint: m?.leader
                ? `${(m.leader_chg ?? 0) < 0 ? '抗跌' : '领涨'} ${m.leader} ${fmtPct(m.leader_chg)}`
                : '等待收盘覆盖',
            },
            {
              label: '上涨 / 覆盖',
              value: m?.covered ? `${m.up ?? 0} / ${m.covered}` : '—',
              hint: m?.size ? `基准池 ${m.size} 家` : '等待前一日名单',
            },
            {
              label: '沪深 300 对照',
              value: fmtPct(m?.index),
              tone: m?.index == null ? 'neutral' : m.index > 0 ? 'up' : m.index < 0 ? 'down' : 'neutral',
              hint:
                ia?.excess_vs_index != null
                  ? `超额 ${fmtPct(ia.excess_vs_index)}`
                  : m?.industry != null
                    ? `申万 ${fmtPct(m.industry)}`
                    : '基准收益',
            },
            {
              label: '5日 / 20日',
              value: `${fmtPct(w5Val, 1)} / ${fmtPct(w20Val, 1)}`,
              tone: w5Val == null ? 'neutral' : w5Val > 0 ? 'up' : w5Val < 0 ? 'down' : 'neutral',
              hint: initialRef ? '参考回看窗口' : '连续追踪复合',
            },
            {
              label: '近期突破',
              value: noQuote ? '—' : `${topicBreakouts.length} 家`,
              tone: topicBreakouts.length > 0 ? 'up' : 'neutral',
              hint: topicBreakouts.length > 0 ? '客观行情已筛选' : emptyBreakouts,
            },
            {
              label: 'A / B 级核实',
              value: `${aCount + bCount} 家`,
              hint: `A 级 ${aCount} · B 级 ${bCount} · C ${grades.filter((g) => g === 'C').length}`,
            },
          ]}
        />

        {/* Industry Overall Analysis Summary Block */}
        {ia && (
          <div className="editorial-notice space-y-2.5">
            <div className="flex flex-wrap items-center gap-2">
              <span
                className="rounded-[2px] px-1.5 py-[2px] text-[11px] font-semibold"
                style={regimeInfo.style}
              >
                行业整体分析 · {regimeInfo.label}
              </span>
              <strong className="text-[13.5px] font-semibold text-ink">{ia.headline}</strong>
            </div>
            <p className="text-[13px] leading-relaxed text-metric">{ia.summary}</p>
            {ia.key_drivers && ia.key_drivers.length > 0 && (
              <ul className="grid grid-cols-1 gap-1 pt-0.5 text-[12px] text-metric md:grid-cols-2">
                {ia.key_drivers.map((drv, idx) => (
                  <li key={idx} className="flex items-start gap-1.5">
                    <span className="mt-[6px] h-1 w-1 shrink-0 bg-ink/60" />
                    <span>{drv}</span>
                  </li>
                ))}
              </ul>
            )}
            {ia.link_breakdown && ia.link_breakdown.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5 border-t border-tdline pt-2.5">
                <span className="mr-1 text-[11.5px] font-medium text-muted">环节强弱：</span>
                {ia.link_breakdown.map((lb) => {
                  const active = mode === 'pool' && linkFilter === lb.link;
                  return (
                    <button
                      key={lb.link}
                      type="button"
                      onClick={() => {
                        setMode('pool');
                        setLinkFilter(active ? '' : lb.link);
                        setSelectedId('');
                      }}
                      className={`editorial-btn inline-flex items-center gap-1.5 border px-2 py-1 text-[11.5px] tabular-nums ${
                        active
                          ? 'border-ink bg-action font-semibold text-action-ink'
                          : 'border-line bg-panel text-metric hover:border-ink hover:text-ink'
                      }`}
                    >
                      <span>{lb.link}</span>
                      <span className={active ? 'opacity-90' : dirClass(lb.mean_chg)}>
                        {lb.mean_chg != null ? fmtPct(lb.mean_chg) : `${lb.total}家`}
                      </span>
                      <span className="opacity-70 text-[10.5px]">
                        {lb.covered > 0 ? `${lb.up}/${lb.covered}涨` : `A${lb.a_count}·B${lb.b_count}`}
                      </span>
                    </button>
                  );
                })}
              </div>
            )}
          </div>
        )}

        {/* Interactive Supply-Chain Node Stepper */}
        <div className="flex overflow-x-auto border-t border-tdline pb-1 pt-4" aria-label="产业链环节筛选">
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
                className="group relative flex min-w-[110px] flex-1 flex-col items-center px-2 pb-1 text-center"
              >
                <span
                  aria-hidden="true"
                  className="pointer-events-none absolute top-[6px] h-[2px] bg-line"
                  style={{ left: isFirst ? '50%' : 0, right: isLast ? '50%' : 0 }}
                />
                <span
                  aria-hidden="true"
                  className={`relative z-10 mb-2.5 h-3.5 w-3.5 rounded-[2px] border-2 transition-colors ${
                    active
                      ? 'border-ink bg-action'
                      : count > 0
                        ? 'border-ink/70 bg-panel group-hover:border-ink'
                        : 'border-dashed border-muted bg-panel'
                  }`}
                />
                <span
                  className={`flex items-center gap-1.5 text-[12.5px] whitespace-nowrap ${
                    active ? 'font-bold text-ink' : 'font-medium text-metric group-hover:text-ink'
                  }`}
                >
                  <span>{link || '全部环节'}</span>
                  <span className="rounded-[2px] border border-tdline bg-panel2/60 px-1.5 py-[1px] text-[11px] font-semibold text-muted">
                    {count}
                  </span>
                </span>
              </button>
            );
          })}
        </div>
      </Panel>

      {/* Recent Breakouts Highlight Strip (aligned with SectorPage 阶段变化重点区) */}
      <Panel>
        <PanelHeader
          title={
            <span className="inline-flex items-center gap-1.5">
              <TrendingUp className="h-4 w-4 text-up" />
              近期突破重点区
            </span>
          }
          hint={
            model.report.analysis_meta
              ? `当前主题已筛 ${screened} 家 · 点击查看 K 线与聚焦摘要`
              : '基于收盘与放量客观筛选近期突破标的 · 点击直达 K 线与聚焦摘要'
          }
          actions={
            crossBreakoutTopics.length > 0 ? (
              <span className="text-[11.5px] text-muted">
                其他主题突破：
                {Array.from(new Set(crossBreakoutTopics.map((b) => b.topic))).map((tk) => (
                  <button
                    key={tk}
                    type="button"
                    onClick={() => {
                      setTopicKey(tk);
                      setMode('breakouts');
                      setSelectedId('');
                    }}
                    className="ml-2 font-medium text-accent hover:underline"
                  >
                    {topicNameMap.get(tk) || tk}
                  </button>
                ))}
              </span>
            ) : undefined
          }
        />

        {topicBreakouts.length === 0 ? (
          <p className="text-[12.5px] text-muted">
            {emptyBreakouts}。可在下方公司档案中查看 K 线，或点击「联网同步」更新收盘日线。
          </p>
        ) : (
          <div className="border-y border-line">
            <div className="grid grid-cols-1 gap-px bg-tdline sm:grid-cols-2 lg:grid-cols-4">
              {topicBreakouts.map((b) => {
                const selected = activeCompany?.code === b.code;
                return (
                  <button
                    key={`${b.topic}-${b.code}`}
                    type="button"
                    onClick={() => selectBreakoutCard(b)}
                    className={`bg-canvas/80 px-3.5 py-2.5 text-left transition-colors hover:bg-panel2/80 ${
                      selected ? 'border-l-2 border-l-ink bg-panel2/75' : 'border-l-2 border-l-up'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-semibold text-[13.5px] text-ink">
                        {b.name}
                        <span className="ml-1.5 text-[11px] font-normal text-muted">{b.code}</span>
                      </span>
                      <span
                        className="shrink-0 rounded-[2px] px-1.5 py-0.5 text-[10.5px] font-semibold"
                        style={{ color: 'var(--up)', background: 'var(--up-bg)' }}
                      >
                        {b.breakout_label || '近期突破'}
                      </span>
                    </div>
                    <div className="mt-1 flex items-center justify-between gap-2 text-[12px] tabular-nums">
                      <span className={`font-semibold ${dirClass(b.chg)}`}>
                        收 {fmtNum(b.close, 2)} · {fmtPct(b.chg)}
                      </span>
                      <span className="text-metric">
                        {b.vol_ratio != null ? `量比 ${fmtNum(b.vol_ratio, 2)}×` : '—'}
                      </span>
                    </div>
                    <div className="mt-0.5 flex items-center justify-between gap-2 text-[11px] text-muted tabular-nums">
                      <span className="truncate">
                        {b.link || '未分类'}
                        {b.grade === 'pin' ? ' · 固定关注' : b.grade ? ` · ${b.grade}级` : ''}
                        {b.stage ? `(${b.stage})` : ''}
                        {b.source_kind === 'sample' ? ' · 历史披露' : b.source_kind === 'review' ? ' · 人工核实' : b.source_kind === 'auto' ? ' · 自动核验' : ''}
                      </span>
                      <span>
                        {b.pivot_price != null ? `突破位 ${fmtNum(b.pivot_price, 2)}` : b.breakout_date || ''}
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        )}
      </Panel>

      {/* Main Split Workstation: Left Filtered Table | Right Sticky K-Line & Evidence */}
      <div className="grid grid-cols-1 items-start gap-6 lg:grid-cols-[minmax(330px,0.85fr)_minmax(0,1.3fr)] xl:grid-cols-[minmax(400px,0.92fr)_minmax(0,1.25fr)]">
        {/* Left List Panel */}
        <section className="desk-card overflow-hidden">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-3 pt-2.5">
            <SegmentedControl
              ariaLabel="列表视图"
              value={mode}
              onChange={(v) => {
                setMode(v);
                setSelectedId('');
              }}
              className="border-b-0"
              options={[
                { value: 'pool', label: `公司档案 (${allPoolCompanies.length})` },
                { value: 'breakouts', label: `近期突破 (${topicBreakouts.length})` },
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
                className="editorial-btn mb-1.5 inline-flex h-7 items-center gap-1 px-2 text-[12px] font-semibold text-accent hover:bg-panel2"
              >
                <Plus className="h-3.5 w-3.5" />
                录入
              </button>
            )}
          </div>

          {/* Search & Filters */}
          <div className="space-y-2 border-b border-tdline bg-panel2/25 px-3 py-2.5">
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
              <input
                type="search"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder={
                  mode === 'news' ? '搜待核线索标题 / 命中词 / 代码…' : '搜公司名称 / 代码 / 产品 / 环节…'
                }
                style={{ paddingLeft: 30, paddingRight: 12 }}
                className="editorial-input h-8 w-full text-[12.5px]"
              />
            </div>

            {mode !== 'news' && (
              <div className="flex flex-wrap items-center gap-2">
                <div className="flex items-center gap-1.5">
                  <label htmlFor="industry-grade-filter" className="text-[11.5px] text-muted">
                    档位
                  </label>
                  <select
                    id="industry-grade-filter"
                    aria-label="档位筛选"
                    value={gradeFilter}
                    onChange={(e) => {
                      setGradeFilter(e.target.value as 'all' | 'A' | 'B' | 'C' | '风险');
                      setSelectedId('');
                    }}
                    className="editorial-select !h-7 text-[11.5px]"
                  >
                    <option value="all">全部档位</option>
                    <option value="A">A 级</option>
                    <option value="B">B 级</option>
                    <option value="C">C 级</option>
                    <option value="风险">风险</option>
                  </select>
                </div>
                <div className="flex items-center gap-1.5">
                  <label htmlFor="industry-link-filter" className="text-[11.5px] text-muted">
                    环节
                  </label>
                  <select
                    id="industry-link-filter"
                    aria-label="环节筛选"
                    value={linkFilter}
                    onChange={(e) => {
                      setLinkFilter(e.target.value);
                      setSelectedId('');
                    }}
                    className="editorial-select !h-7 text-[11.5px]"
                  >
                    <option value="">全部环节</option>
                    {activeTopic.links.map((l) => (
                      <option key={l} value={l}>
                        {l}
                      </option>
                    ))}
                  </select>
                </div>
              </div>
            )}
          </div>

          <div className="max-h-[600px] overflow-y-auto divide-y divide-tdline">
            {mode !== 'news' ? (
              filteredCompanies.length === 0 ? (
                <EmptyState
                  title={mode === 'breakouts' && !topicBreakouts.length ? emptyBreakouts : '此筛选条件下暂无公司'}
                  description={
                    mode === 'breakouts'
                      ? '可切换至「公司档案」查看全部追踪标的，或点击「联网同步」更新收盘行情。'
                      : '请调整搜索词、等级或环节筛选条件。'
                  }
                />
              ) : (
                filteredCompanies.map((g) => {
                  const selected = activeCompany?.id === g.id;
                  const bo = g.code ? breakoutByCode.get(g.code) : undefined;
                  const q = g.code ? stockQuoteMap.get(g.code) : undefined;
                  const closeVal = q?.close ?? bo?.close ?? null;
                  const chgVal = q?.chg ?? bo?.chg ?? null;
                  const linksText =
                    [...new Set(g.items.map((x) => x.link))].join(' / ') || bo?.link || '固定关注';
                  const stageText = companyStage(g, companyGrades.get(g.code), bo);
                  return (
                    <div
                      key={g.id}
                      className={`flex items-center gap-2.5 border-l-2 px-3 py-2.5 transition-colors ${
                        selected
                          ? 'border-l-ink bg-panel2/80'
                          : 'border-l-transparent hover:bg-panel2/45'
                      }`}
                    >
                      {isAShareCode(g.code) && (
                        <input
                          type="checkbox"
                          checked={checkedCodes.includes(g.code)}
                          onChange={() => toggleCheck(g.code)}
                          aria-label={`比对 ${g.name}`}
                          className="h-4 w-4 shrink-0 cursor-pointer accent-[var(--action)]"
                        />
                      )}
                      <button
                        type="button"
                        onClick={() => setSelectedId(g.id)}
                        className="flex min-w-0 flex-1 items-center justify-between gap-2 text-left"
                      >
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="truncate font-display text-[14px] font-semibold text-ink">
                              {g.name}
                            </span>
                            {bo && (
                              <span
                                className="rounded-[2px] px-1 py-[1px] text-[10.5px] font-semibold leading-tight"
                                style={{ color: 'var(--up)', background: 'var(--up-bg)' }}
                              >
                                突破
                              </span>
                            )}
                          </div>
                          <div className="mt-0.5 flex items-center gap-1.5 text-[11.5px] text-muted">
                            <span>{g.code || '海外观察'}</span>
                            <span>·</span>
                            <span className="truncate">{linksText}</span>
                          </div>
                        </div>

                        <div className="shrink-0 text-right tabular-nums">
                          <div className="flex items-center justify-end gap-1.5">
                            {closeVal != null && (
                              <span className={`text-[12.5px] font-semibold ${dirClass(chgVal)}`}>
                                {fmtNum(closeVal, 2)}
                              </span>
                            )}
                            {chgVal != null ? (
                              <span className={`text-[12px] font-semibold ${dirClass(chgVal)}`}>
                                {fmtPct(chgVal)}
                              </span>
                            ) : (
                              <span className="text-[11.5px] text-muted">—</span>
                            )}
                          </div>
                          <div className="mt-1">
                            {stageText ? (
                              <StageChip stage={stageText} />
                            ) : (
                              <span className="text-[11px] text-muted">待核实</span>
                            )}
                          </div>
                        </div>
                      </button>
                    </div>
                  );
                })
              )
            ) : filteredHints.length === 0 ? (
              <EmptyState title="暂无待核线索" description="可点击上方「联网同步」或「整理本地资讯」采集新线索。" />
            ) : (
              filteredHints.map((h) => {
                const selected = activeHint?.id === h.id;
                return (
                  <button
                    key={h.id}
                    type="button"
                    onClick={() => setSelectedId(String(h.id))}
                    className={`block w-full border-l-2 px-4 py-3 text-left transition-colors ${
                      selected
                        ? 'border-l-ink bg-panel2/80'
                        : 'border-l-transparent hover:bg-panel2/45'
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

          <div className="flex items-center justify-between border-t border-line bg-panel2/40 px-4 py-2.5 text-[12px] text-muted">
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

        {/* Right Sticky Workstation Panel */}
        <Panel className="space-y-4 lg:sticky lg:top-[76px] lg:max-h-[calc(100dvh-96px)] lg:overflow-y-auto">
          {mode !== 'news' && activeCompany ? (
            (() => {
              const quoteDay = model.report.market_day || model.report.day;
              const validCode = isAShareCode(activeCompany.code);
              const isWatched = validCode && watchedSet.has(activeCompany.code.toLowerCase());
              const chipText = companyStage(activeCompany, companyGrades.get(activeCompany.code), activeBreakout);
              const closeVal = activeQuote?.close ?? activeBreakout?.close ?? null;
              const chgVal = activeQuote?.chg ?? activeBreakout?.chg ?? null;
              const chg5Val = activeQuote?.chg5 ?? activeBreakout?.chg5 ?? null;
              const chg20Val = activeQuote?.chg20 ?? activeBreakout?.chg20 ?? null;
              const pivotVal =
                activeBreakout?.pivot_price ?? activeQuote?.pivot60 ?? activeQuote?.pivot20 ?? null;
              const volRatioVal = activeBreakout?.vol_ratio ?? activeQuote?.vol_ratio ?? null;

              return (
                <>
                  {/* Workstation Header (aligned with FocusPage) */}
                  <div className="border-b border-tdline pb-3">
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div>
                        <div className="flex flex-wrap items-center gap-2">
                          <h2 className="font-display text-[20px] font-bold text-ink">
                            <ShuffleText
                              text={activeCompany.name}
                              triggerKey={activeCompany.id}
                              duration={0.28}
                              stagger={0.02}
                            />
                          </h2>
                          <span className="text-[12.5px] text-muted">
                            <ShuffleText
                              text={activeCompany.code || '海外需求'}
                              triggerKey={activeCompany.id}
                              duration={0.28}
                              stagger={0.018}
                            />
                          </span>
                          {chipText && <StageChip stage={chipText} />}
                          {activeBreakout && (
                            <span
                              className="inline-flex items-center rounded-[2px] px-1.5 py-[2px] text-[11px] font-semibold leading-none"
                              style={{ color: 'var(--up)', background: 'var(--up-bg)' }}
                            >
                              {activeBreakout.breakout_label || '近期突破'}
                            </span>
                          )}
                        </div>

                        <MetricNumberGroup>
                          <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-muted tabular-nums">
                            {closeVal != null ? (
                              <>
                                <span>{quoteDay}</span>
                                <span>
                                  收盘{' '}
                                  <b className={dirClass(chgVal)}>
                                    <MetricNumber value={closeVal} digits={2} />
                                  </b>
                                </span>
                                {chgVal != null && (
                                  <span>
                                    涨跌{' '}
                                    <b className={dirClass(chgVal)}>
                                      <MetricNumber value={chgVal} mode="pct" />
                                    </b>
                                  </span>
                                )}
                                {chg5Val != null && (
                                  <span>
                                    5日{' '}
                                    <b className={dirClass(chg5Val)}>
                                      <MetricNumber value={chg5Val} mode="pct" />
                                    </b>
                                  </span>
                                )}
                                {chg20Val != null && (
                                  <span>
                                    20日{' '}
                                    <b className={dirClass(chg20Val)}>
                                      <MetricNumber value={chg20Val} mode="pct" />
                                    </b>
                                  </span>
                                )}
                                {pivotVal != null && (
                                  <span>
                                    关键点{' '}
                                    <b className="text-ink">
                                      <MetricNumber value={pivotVal} digits={2} />
                                    </b>
                                  </span>
                                )}
                                {volRatioVal != null && (
                                  <span>
                                    量比{' '}
                                    <b className="text-ink">
                                      <MetricNumber value={volRatioVal} digits={2} suffix="×" />
                                    </b>
                                  </span>
                                )}
                                {activeQuote?.industry != null && (
                                  <span>
                                    申万行业{' '}
                                    <b className={dirClass(activeQuote.industry)}>
                                      <MetricNumber value={activeQuote.industry} mode="pct" />
                                    </b>
                                  </span>
                                )}
                              </>
                            ) : (
                              <span>披露按原文时间展示，档案与当日候选分开记录。</span>
                            )}
                          </div>
                        </MetricNumberGroup>
                      </div>

                      {validCode && (
                        <div className="flex flex-wrap items-center gap-1.5">
                          {onOpenStock && (
                            <button
                              type="button"
                              onClick={() => onOpenStock(activeCompany.code)}
                              className="editorial-btn inline-flex h-8 items-center gap-1 border border-line bg-transparent px-2.5 text-[12px] font-medium text-metric hover:border-ink hover:text-ink"
                            >
                              <ExternalLink className="h-3.5 w-3.5" />
                              个股详情
                            </button>
                          )}
                          {onOpenAI && (
                            <button
                              type="button"
                              onClick={() =>
                                onOpenAI({ code: activeCompany.code, name: activeCompany.name })
                              }
                              className="editorial-btn inline-flex h-8 items-center gap-1 border border-line bg-panel2/70 px-2.5 text-[12px] font-semibold text-ink hover:border-ink"
                            >
                              <BookOpen className="h-3.5 w-3.5 text-up" />
                              AI 研判
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => {
                              if (!isLoggedIn) {
                                openLoginModal();
                                return;
                              }
                              toggleWatchMut.mutate({
                                code: activeCompany.code,
                                name: activeCompany.name,
                                watched: isWatched,
                              });
                            }}
                            className={`editorial-btn inline-flex h-8 items-center gap-1 border px-2.5 text-[12px] font-medium ${
                              isWatched
                                ? 'border-warn/50 bg-warn/10 text-warn'
                                : 'border-line bg-transparent text-metric hover:border-ink hover:text-ink'
                            }`}
                          >
                            <Star className="h-3.5 w-3.5" fill={isWatched ? 'currentColor' : 'none'} />
                            {isWatched ? '已自选' : '加自选'}
                          </button>
                          <button
                            type="button"
                            onClick={() => onOpenRisk(activeCompany.code)}
                            className="editorial-btn inline-flex h-8 items-center gap-1 border border-line bg-transparent px-2.5 text-[12px] text-metric hover:border-ink hover:text-ink"
                          >
                            <ShieldAlert className="h-3.5 w-3.5" />
                            风险评测
                          </button>
                        </div>
                      )}
                    </div>
                  </div>

                  {/* K-Line Chart (A-share codes only; overseas entities show explicit empty card) */}
                  {validCode ? (
                    <KlineChart
                      code={activeCompany.code}
                      name={activeCompany.name}
                      height={360}
                      priceLines={activePriceLines}
                    />
                  ) : (
                    <div className="border-y border-tdline bg-panel2/30 px-4 py-8 text-center">
                      <div className="font-display text-[14.5px] font-bold text-ink">
                        海外需求 / 暂无 A 股证券代码
                      </div>
                      <p className="mt-1 text-[12.5px] text-muted">
                        该主体未绑定 A 股六位证券代码（sh/sz/bj），暂不展示 A 股 K 线走势，可在下方查看产业链关联证据。
                      </p>
                    </div>
                  )}

                  {/* Breakout Focus Summary */}
                  {activeBreakout && (
                    <div className="editorial-notice editorial-notice-up space-y-1.5">
                      <div className="flex flex-wrap items-center justify-between gap-2 text-[12.5px]">
                        <span className="font-semibold text-up">
                          突破聚焦 · {activeBreakout.breakout_label || '客观行情突破'}
                        </span>
                        <span className="text-[11.5px] text-muted tabular-nums">
                          {activeBreakout.breakout_date || quoteDay}
                          {activeBreakout.ma_status ? ` · ${activeBreakout.ma_status}` : ''}
                          {activeBreakout.dist_to_pivot_pct != null
                            ? ` · 距关键点 ${fmtPct(activeBreakout.dist_to_pivot_pct)}`
                            : ''}
                        </span>
                      </div>
                      {activeBreakout.summary_source === 'model' && (
                        <span className="text-[11.5px] text-muted">AI 摘要 · 请结合原始披露核对</span>
                      )}
                      {activeBreakout.focus_summary && (
                        <p className="text-[13px] leading-relaxed text-ink">
                          {activeBreakout.focus_summary}
                        </p>
                      )}
                    </div>
                  )}

                  {/* Verification Evidence Cards */}
                  {activeCompany.items.length === 0 ? (
                    <div className="editorial-notice editorial-notice-warn text-warn">
                      已纳入重点/固定关注，尚无核实公告证据。暂不计入主题基本面核实计数。
                    </div>
                  ) : (
                    <div className="divide-y divide-line pt-1">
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
                              <span>
                                {ev.kind === 'auto'
                                  ? `自动分级 · ${ev.grade} · ${ev.source}`
                                  : ev.kind === 'sample'
                                    ? '历史披露'
                                    : '人工核实'}
                              </span>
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

                            <div className="editorial-notice mt-3.5">
                              <strong className="mr-2 font-semibold text-ink">下一步</strong>
                              {ev.check} {ev.due}
                            </div>

                            <details className="mt-3.5 border-t border-tdline pt-3 text-[12.5px]">
                              <summary className="cursor-pointer font-medium text-metric hover:text-ink">
                                项目资料与证据沿革 · {versions.length} 版
                              </summary>
                              <dl className="mt-2.5 grid grid-cols-[76px_1fr] gap-x-3 gap-y-1.5 border-l-2 border-line py-1 pl-3">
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
                              <div className="mt-3 divide-y divide-tdline border-t border-tdline">
                                {versions.map((v) => {
                                  const vUrl = safeExternalUrl(v.url);
                                  return (
                                    <div key={v.id} className="py-2.5">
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
                                      <p className="mt-1 text-metric">{v.fact}</p>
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
                </>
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
                  className="editorial-btn mt-5 inline-flex h-9 items-center bg-action px-4 text-[13px] font-semibold text-action-ink hover:opacity-90"
                >
                  核对原文后录入
                </button>
              )}
            </div>
          ) : (
            <EmptyState
              ambient
              title={linkFilter || activeTopic.name}
              description={`${activeTopic.checkpoints}。待核线索不会自动升级为订单或次日候选。`}
            />
          )}
        </Panel>
      </div>

      {/* Collapsible Run & Subscription Ledger */}
      <details className="desk-card py-3.5 text-[12.5px]">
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
          <p>
            持续核对 · {activeTopic.checkpoints} · 观察至 {shortDateTime(activeTopic.until)}
          </p>
          {model.changes && model.changes.length > 0 && (
            <div className="space-y-1 pt-1">
              <div className="font-medium text-metric">近期变更记录：</div>
              {model.changes.slice(0, 6).map((ch, idx) => (
                <div key={idx} className="text-[11.5px] text-metric">
                  {formatTopicChange(ch, topicNameMap)}
                </div>
              ))}
            </div>
          )}
        </div>
      </details>

      {/* Daily Feishu Preview & Push Control Modal */}
      <ModalShell
        open={modalMode === 'daily'}
        onClose={() => {
          setModalMode('none');
          resetPreview('');
        }}
        title="飞书日报预览与推送控制"
        maxWidthClass="max-w-[820px]"
      >
        <div className="space-y-4">
          {/* Feishu Push Status & Safe Test-Send Section */}
          <div className="border border-line bg-panel2/30 p-3.5 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Bell className="h-4 w-4 text-accent" />
                <span className="font-display text-[14.5px] font-bold text-ink">
                  飞书推送状态与安全试发
                </span>
              </div>
              {effectivePushStatus && (
                <span
                  className="rounded-[2px] px-2 py-0.5 text-[11.5px] font-semibold"
                  style={{
                    color:
                      pushBadge.tone === 'up'
                        ? 'var(--up)'
                        : pushBadge.tone === 'down'
                          ? 'var(--down)'
                          : pushBadge.tone === 'warn'
                            ? 'var(--warn)'
                            : 'var(--muted)',
                    background:
                      pushBadge.tone === 'up'
                        ? 'var(--up-bg)'
                        : pushBadge.tone === 'down'
                          ? 'var(--down-bg)'
                          : pushBadge.tone === 'warn'
                            ? 'var(--warn-bg)'
                            : 'var(--panel2)',
                  }}
                >
                  {pushBadge.label}
                </span>
              )}
            </div>

            {pushAuthRestricted ? (
              <div className="editorial-notice editorial-notice-warn text-[12px]">
                推送配置与测试发送需本机或管理员权限；当前仍可完整预览并复制下方行业追踪日报。
              </div>
            ) : pushStatusQ.isError ? (
              <p className="text-[12px] text-warn">推送状态暂时不可用，请稍后重试。</p>
            ) : pushStatusQ.isLoading && !effectivePushStatus ? (
              <p className="text-[12px] text-muted">正在读取飞书推送配置…</p>
            ) : (
              <>
                <div className="grid grid-cols-1 gap-2 text-[12px] text-metric sm:grid-cols-2">
                  <div>
                    Webhook：
                    <b className="text-ink">
                      {effectivePushStatus?.feishu_configured
                        ? effectivePushStatus.masked_webhook || '已配置'
                        : '未配置'}
                    </b>
                    {effectivePushStatus?.feishu_configured && (
                      <span className="ml-1.5 text-muted">
                        ({effectivePushStatus.has_secret ? '已签名' : '无签名'})
                      </span>
                    )}
                  </div>
                  <div>
                    自动调度：
                    <b className="text-ink">
                      {effectivePushStatus?.scheduler_enabled ? '已启用' : '未运行'} ·{' '}
                      {effectivePushStatus?.schedule_time || '19:10'}
                    </b>
                    {effectivePushStatus?.dry_run && (
                      <span className="ml-1.5 text-warn">(演练模式)</span>
                    )}
                  </div>
                  {effectivePushStatus?.owner_resolved === false && (
                    <p className="sm:col-span-2 text-warn">无法确认推送账户，请核对管理员归属或指定 INDUSTRY_WATCH_PUSH_OWNER。</p>
                  )}
                  {effectivePushStatus?.last_push && (
                    <div className="sm:col-span-2 text-muted">
                      最近记录：{effectivePushStatus.last_push.day} ·{' '}
                      {shortDateTime(effectivePushStatus.last_push.at)} ·{' '}
                      {effectivePushStatus.last_push.status}
                      {effectivePushStatus.last_push.reason
                        ? ` (${effectivePushStatus.last_push.reason})`
                        : ''}
                    </div>
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-2 pt-1">
                  {effectivePushStatus && (
                    <button
                      type="button"
                      disabled={pushConfigMut.isPending}
                      onClick={() => pushConfigMut.mutate(!effectivePushStatus.push_enabled)}
                      className={`editorial-btn h-8 border px-3 text-[12px] font-medium ${
                        effectivePushStatus.push_enabled
                          ? 'border-down/40 bg-down/10 text-down'
                          : 'border-line bg-panel text-muted hover:border-ink hover:text-ink'
                      }`}
                    >
                      {pushConfigMut.isPending
                        ? '保存中…'
                        : effectivePushStatus.push_enabled
                          ? '每日自动推送：开'
                          : '每日自动推送：关'}
                    </button>
                  )}

                  <button
                    type="button"
                    disabled={pushTriggerMut.isPending || effectivePushStatus?.owner_resolved === false}
                    onClick={() => sendCard(true)}
                    className="editorial-btn inline-flex h-8 items-center gap-1.5 border border-line bg-panel px-3 text-[12px] font-medium text-ink hover:border-ink disabled:opacity-50"
                  >
                    <FileText className="h-3.5 w-3.5" />
                    预览飞书卡片
                  </button>

                  {effectivePushStatus?.feishu_configured ? (
                    <button
                      type="button"
                      disabled={pushTriggerMut.isPending || effectivePushStatus.dry_run ||
                        effectivePushStatus.disabled_by_env || effectivePushStatus.owner_resolved === false}
                      onClick={() => setConfirmLivePush((v) => !v)}
                      className="editorial-btn inline-flex h-8 items-center gap-1.5 border border-up/40 bg-panel px-3 text-[12px] font-medium text-up hover:border-up disabled:opacity-50"
                    >
                      <Send className="h-3.5 w-3.5" />
                      安全测试发送
                    </button>
                  ) : (
                    <a
                      href="/static/config.html#notify"
                      className="inline-flex h-8 items-center gap-1 px-2 text-[12px] font-medium text-accent hover:underline"
                    >
                      前往配置飞书 Webhook
                      <ExternalLink className="h-3 w-3" />
                    </a>
                  )}
                </div>

                {confirmLivePush && (
                  <div className="editorial-notice editorial-notice-warn flex flex-wrap items-center justify-between gap-2 text-[12px]">
                    <span>
                      确认向 {effectivePushStatus?.masked_webhook || '飞书群'} 发送 {reportDate} 的测试卡片？
                      行情截至 {marketDate} 收盘，测试不占用正式日报。
                    </span>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        disabled={pushTriggerMut.isPending}
                        onClick={() => sendCard(false)}
                        className="editorial-btn h-7 bg-action px-3 text-[11.5px] font-semibold text-action-ink disabled:opacity-50"
                      >
                        {pushTriggerMut.isPending ? '发送中…' : '确认发送'}
                      </button>
                      <button
                        type="button"
                        onClick={() => setConfirmLivePush(false)}
                        className="editorial-btn h-7 border border-line px-2.5 text-[11.5px] text-metric"
                      >
                        取消
                      </button>
                    </div>
                  </div>
                )}

                {cardPreview && (
                  <div className="space-y-2 border-t border-tdline pt-2.5">
                    <div className="flex flex-wrap items-center justify-between gap-2 text-[12px]">
                      <strong className="text-ink">
                        卡片报文预览（干跑 · 未发送）：{cardPreview.title || '行业追踪盘后分析'}
                      </strong>
                      {cardPreview.stats && (
                        <span className="text-muted">
                          {cardPreview.stats.topics ?? 0} 个主题 · 突破{' '}
                          {cardPreview.stats.breakouts ?? 0} 家
                        </span>
                      )}
                    </div>
                    {cardPreview.markdown && (
                      <pre className="max-h-[220px] overflow-auto whitespace-pre-wrap break-words rounded-[2px] border border-line bg-canvas p-3 font-sans text-[12px] leading-relaxed text-metric">
                        {cardPreview.markdown}
                      </pre>
                    )}
                  </div>
                )}
              </>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="预览日期"
              value={reportDay}
              onChange={(e) => resetPreview(e.target.value)}
              className="editorial-select"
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
              className="editorial-btn ml-auto inline-flex h-8 items-center gap-1.5 border border-line bg-transparent px-3 text-[12px] font-medium text-ink hover:border-ink"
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
                  className="editorial-btn inline-flex h-8 items-center bg-action px-3.5 text-[12px] font-semibold text-action-ink"
                >
                  归档预览
                </button>
              )}
          </div>

          <p className="text-[12px] text-muted">
            {model.report.status} · 交易日 20:00 截止 · 行情截至{' '}
            {model.report.market_day || model.report.market_date || '缺失'} · 观察目标{' '}
            {model.report.next || '—'} · 预览区仅本地渲染
          </p>

          <pre className="whitespace-pre-wrap break-words rounded-[2px] border border-line bg-panel2/40 p-4 font-sans text-[13.5px] leading-relaxed text-ink">
            {model.report.preview}
          </pre>

          {model.report.candidates.length > 0 && (
            <div className="space-y-3 border-t border-line pt-4">
              <h3 className="font-display text-[15px] font-bold text-ink">开盘条件情景与核验</h3>
              <div className="divide-y divide-tdline border-y border-tdline">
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
                    <div key={idx} className="py-3 text-[13px]">
                      <div className="font-semibold text-ink">
                        {c.name} {c.code ? `(${c.code})` : ''} · {c.lower}–{c.upper} 元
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
                            className="editorial-input !h-8 w-24"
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
            </div>
          )}

          <div className="divide-y divide-tdline border-t border-line">
            {model.report.topics.map((vt) => {
              const initial = vt.market.pool_mode === 'initial_reference';
              return (
                <div key={vt.key} className="py-3 text-[13px]">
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
      </ModalShell>

      {/* Topic Edit / Create Modal */}
      <ModalShell
        open={modalMode === 'topicNew' || modalMode === 'topicEdit'}
        onClose={() => {
          setModalError('');
          setModalMode('none');
        }}
        title={modalMode === 'topicNew' ? '新增追踪主题' : '管理订阅'}
        maxWidthClass="max-w-[680px]"
      >
        <form onSubmit={handleTopicSubmit} className="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
          {modalError && (
            <div className="editorial-notice editorial-notice-up text-[12px] sm:col-span-2">
              {modalError}
            </div>
          )}
          {modalMode === 'topicNew' ? (
            <>
              <label className="text-[13px] text-metric sm:col-span-2">
                行业名称
                <input
                  name="name"
                  autoFocus
                  required
                  maxLength={36}
                  placeholder="例如 液冷、人形机器人"
                  className="editorial-input mt-1.5 !h-10 w-full"
                />
              </label>
              <p className="text-[13px] leading-relaxed text-muted sm:col-span-2">
                保存后立即检索公司与公告。明确商业进展归为 A 级，业务或研发披露归为 B 级，其余线索进入 C 级观察池。
              </p>
              <p className="text-[12px] text-metric sm:col-span-2">{model.schedule?.message}</p>
              <button
                disabled={busy}
                type="submit"
                className="editorial-btn h-10 bg-action px-5 text-[13px] font-semibold text-action-ink sm:col-span-2"
              >
                开始追踪
              </button>
            </>
          ) : (
            (() => {
              const t = activeTopic;
              return (
                <>
                  <label className="text-[12.5px] text-metric">
                    主题名称
                    <input
                      name="name"
                      defaultValue={t.name}
                      required
                      className="editorial-input mt-1 w-full"
                    />
                  </label>
                  <label className="text-[12.5px] text-metric">
                    观察月数
                    <input
                      name="months"
                      type="number"
                      defaultValue={t.months}
                      required
                      className="editorial-input mt-1 w-full"
                    />
                  </label>
                  <label className="text-[12.5px] text-metric sm:col-span-2">
                    看好的理由
                    <textarea
                      name="thesis"
                      defaultValue={t.thesis}
                      required
                      rows={2}
                      className="mt-1 w-full rounded-[2px] border border-line bg-canvas p-2.5 text-[13px] text-ink outline-none focus:border-ink"
                    />
                  </label>
                  <label className="text-[12.5px] text-metric sm:col-span-2">
                    每月要验证什么
                    <textarea
                      name="checkpoints"
                      defaultValue={t.checkpoints}
                      required
                      rows={2}
                      className="mt-1 w-full rounded-[2px] border border-line bg-canvas p-2.5 text-[13px] text-ink outline-none focus:border-ink"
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
                        className="editorial-input mt-1 w-full"
                      />
                    </label>
                  ))}
                  <label className="text-[12.5px] text-metric">
                    调整理由
                    <input
                      name="reason"
                      defaultValue="调整订阅"
                      required
                      className="editorial-input mt-1 w-full"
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
                      className="editorial-btn h-9 bg-action px-5 text-[13px] font-semibold text-action-ink hover:opacity-90 disabled:opacity-50"
                    >
                      保存订阅
                    </button>
                  </div>
                </>
              );
            })()
          )}
        </form>
      </ModalShell>

      {/* Verify Evidence Modal */}
      <ModalShell
        open={modalMode === 'verify'}
        onClose={() => {
          setModalError('');
          setModalMode('none');
        }}
        title="录入核实证据"
        maxWidthClass="max-w-[680px]"
      >
        <form onSubmit={handleVerifySubmit} className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <label className="text-[12.5px] text-metric">
            证券代码（如 sz300450）
            <input
              name="code"
              defaultValue={verifySeed.ev?.code || verifySeed.hint?.codes?.[0] || ''}
              required
              className="editorial-input mt-1 w-full"
            />
          </label>
          <label className="text-[12.5px] text-metric">
            公司简称
            <input
              name="name"
              defaultValue={verifySeed.ev?.name || verifySeed.hint?.companies?.[0]?.name || ''}
              required
              className="editorial-input mt-1 w-full"
            />
          </label>
          <label className="text-[12.5px] text-metric">
            产业链环节
            <select
              name="link"
              defaultValue={verifySeed.ev?.link || linkFilter || activeTopic.links[0]}
              className="editorial-select mt-1 w-full"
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
            <select name="stage" defaultValue="关联待核" className="editorial-select mt-1 w-full">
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
              className="editorial-input mt-1 w-full"
            />
          </label>
          <label className="text-[12.5px] text-metric">
            技术路线或接线
            <input
              name="route"
              defaultValue={verifySeed.ev?.route || ''}
              required
              className="editorial-input mt-1 w-full"
            />
          </label>
          <label className="text-[12.5px] text-metric">
            应用场景
            <input
              name="scene"
              defaultValue={verifySeed.ev?.scene || ''}
              required
              className="editorial-input mt-1 w-full"
            />
          </label>
          <label className="text-[12.5px] text-metric">
            具体项目
            <input
              name="project"
              defaultValue={verifySeed.ev?.project || ''}
              required
              className="editorial-input mt-1 w-full"
            />
          </label>
          <label className="text-[12.5px] text-metric">
            原文发布时间（北京时间）
            <input
              name="published"
              type="datetime-local"
              defaultValue={verifySeed.hint?.published?.slice(0, 16) || ''}
              required
              className="editorial-input mt-1 w-full"
            />
          </label>
          <label className="text-[12.5px] text-metric">
            原文地址
            <input
              name="url"
              type="url"
              defaultValue={verifySeed.hint?.url || ''}
              required
              className="editorial-input mt-1 w-full"
            />
          </label>
          <label className="text-[12.5px] text-metric sm:col-span-2">
            原文摘录
            <textarea
              name="quote"
              required
              rows={2}
              className="mt-1 w-full rounded-[2px] border border-line bg-canvas p-2.5 text-[13px] text-ink outline-none focus:border-ink"
            />
          </label>
          <label className="text-[12.5px] text-metric sm:col-span-2">
            本次新增事实
            <textarea
              name="fact"
              required
              rows={2}
              className="mt-1 w-full rounded-[2px] border border-line bg-canvas p-2.5 text-[13px] text-ink outline-none focus:border-ink"
            />
          </label>
          <label className="text-[12.5px] text-metric">
            影响路径
            <input name="effect" required className="editorial-input mt-1 w-full" />
          </label>
          <label className="text-[12.5px] text-metric">
            下一验证点
            <input name="check" required className="editorial-input mt-1 w-full" />
          </label>
          <label className="text-[12.5px] text-metric">
            失效风险
            <input name="risk" required className="editorial-input mt-1 w-full" />
          </label>
          <label className="text-[12.5px] text-metric">
            验证日期（可选）
            <input name="due" type="date" className="editorial-input mt-1 w-full" />
          </label>
          <label className="text-[12.5px] text-metric">
            下游客户（可选）
            <input
              name="customer"
              defaultValue={verifySeed.ev?.customer || ''}
              className="editorial-input mt-1 w-full"
            />
          </label>
          <label className="text-[12.5px] text-metric">
            供应份额（可选）
            <input
              name="share"
              defaultValue={verifySeed.ev?.share || ''}
              className="editorial-input mt-1 w-full"
            />
          </label>
          <label className="text-[12.5px] text-metric">
            毛利率（可选）
            <input
              name="margin"
              defaultValue={verifySeed.ev?.margin || ''}
              className="editorial-input mt-1 w-full"
            />
          </label>
          <label className="text-[12.5px] text-metric">
            估值锚（可选）
            <input
              name="valuation"
              defaultValue={verifySeed.ev?.valuation || ''}
              className="editorial-input mt-1 w-full"
            />
          </label>
          <label className="text-[12.5px] text-metric">
            产能与规划（可选）
            <input
              name="planned"
              defaultValue={verifySeed.ev?.planned || ''}
              className="editorial-input mt-1 w-full"
            />
          </label>
          <label className="text-[12.5px] text-metric">
            出货/交付量（可选）
            <input
              name="shipment"
              defaultValue={verifySeed.ev?.shipment || ''}
              className="editorial-input mt-1 w-full"
            />
          </label>
          <label className="text-[12.5px] text-metric">
            观察区间下沿（元，可选）
            <input
              name="lower"
              type="number"
              step="0.01"
              min="0"
              placeholder="供情景推演与候选入池"
              className="editorial-input mt-1 w-full"
            />
          </label>
          <label className="text-[12.5px] text-metric">
            观察区间上沿（元，可选）
            <input
              name="upper"
              type="number"
              step="0.01"
              min="0"
              placeholder="供情景推演与候选入池"
              className="editorial-input mt-1 w-full"
            />
          </label>
          {modalError && (
            <div className="editorial-notice editorial-notice-up text-up sm:col-span-2">
              {modalError}
            </div>
          )}
          <div className="pt-2 sm:col-span-2">
            <button
              type="submit"
              disabled={busy}
              className="editorial-btn h-9 bg-action px-5 text-[13px] font-semibold text-action-ink hover:opacity-90 disabled:opacity-50"
            >
              保存复核记录
            </button>
          </div>
        </form>
      </ModalShell>
    </div>
  );
}
