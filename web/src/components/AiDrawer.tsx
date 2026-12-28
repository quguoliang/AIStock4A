import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  Check,
  Copy,
  Maximize2,
  Minimize2,
  RefreshCw,
  Search,
  Send,
  Sparkles,
  X,
} from 'lucide-react';
import { apiFetch, readStoredAuth, refreshAuthToken } from '../lib/api';
import { useToast } from './ui';
import type { AiBriefResponse, SearchItem } from '../types/api';

const QUICK_PROMPTS = [
  '今天异动的核心驱动是什么？',
  '量价结构和关键支撑位怎么看？',
  '主要风险和反证点有哪些？',
];

const SRC_NAMES: Record<string, string> = {
  zt: '涨停/连板',
  intraday: '分时',
  hist: '历史行情',
  flow: '资金流',
  dragon: '龙虎榜',
  anomaly: '盘中异动',
  hot: '人气热榜',
  notice: '公告',
  news: '资讯',
  quote: '行情',
  tech: '技术面',
  notices: '公告',
  lhb: '龙虎榜',
  sector: '板块',
};

interface ChatMsg {
  role: 'user' | 'assistant';
  content: string;
  err?: boolean;
}

export function AiDrawer({
  open,
  target,
  onClose,
  onChangeTarget,
}: {
  open: boolean;
  target: { code: string; name?: string } | null;
  onClose: () => void;
  onChangeTarget: (next: { code: string; name?: string }) => void;
}) {
  const { toast } = useToast();
  const [fullscreen, setFullscreen] = useState(false);
  const [refreshNonce, setRefreshNonce] = useState(0);
  const [copied, setCopied] = useState(false);
  const [msgs, setMsgs] = useState<ChatMsg[]>([]);
  const [input, setInput] = useState('');
  const [streaming, setStreaming] = useState(false);

  // Stock quick-picker inside drawer when user wants to switch stock directly
  const [pickQuery, setPickQuery] = useState('');
  const [pickItems, setPickItems] = useState<SearchItem[]>([]);
  const ctrlRef = useRef<AbortController | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);

  // Reset conversation when target stock changes
  useEffect(() => {
    ctrlRef.current?.abort();
    ctrlRef.current = null;
    setMsgs([]);
    setStreaming(false);
    setRefreshNonce(0);
  }, [target?.code]);

  // Esc closes fullscreen first, then drawer
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (fullscreen) setFullscreen(false);
        else onClose();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, fullscreen, onClose]);

  useEffect(() => {
    const q = pickQuery.trim();
    if (!q) {
      setPickItems([]);
      return;
    }
    const timer = window.setTimeout(async () => {
      try {
        const res = await apiFetch<{ items?: SearchItem[] }>(
          `/api/search?q=${encodeURIComponent(q)}&limit=8`,
        );
        setPickItems((res?.items || []).filter((x) => x.kind === 'stock'));
      } catch {
        setPickItems([]);
      }
    }, 150);
    return () => window.clearTimeout(timer);
  }, [pickQuery]);

  const briefQ = useQuery({
    queryKey: ['ai-brief', target?.code, refreshNonce],
    queryFn: () =>
      apiFetch<AiBriefResponse>(
        `/api/ai/brief/${encodeURIComponent(target!.code)}${refreshNonce > 0 ? '?refresh=1' : ''}`,
      ),
    enabled: open && Boolean(target?.code),
    staleTime: 180_000,
  });

  const brief = briefQ.data;

  const scrollToBottom = () => {
    window.requestAnimationFrame(() => {
      if (scrollRef.current) {
        scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
      }
    });
  };

  const ask = async (raw: string) => {
    const q = raw.trim();
    if (!q || streaming || !target?.code) return;
    setInput('');
    const nextMsgs: ChatMsg[] = [...msgs, { role: 'user', content: q }];
    setMsgs([...nextMsgs, { role: 'assistant', content: '' }]);
    setStreaming(true);
    scrollToBottom();

    const ctrl = new AbortController();
    ctrlRef.current = ctrl;
    let acc = '';
    const payloadMessages = nextMsgs
      .filter((m) => !m.err && m.content.trim())
      .map((m) => ({ role: m.role, content: m.content }));
    try {
      const sendChat = async (allowRetry: boolean): Promise<Response> => {
        const auth = readStoredAuth();
        const token = auth?.access_token || '';
        const headers: Record<string, string> = { 'Content-Type': 'application/json' };
        if (token) headers['Authorization'] = `Bearer ${token}`;
        const r = await fetch(`/api/ai/chat/${encodeURIComponent(target.code)}`, {
          method: 'POST',
          headers,
          body: JSON.stringify({
            messages: payloadMessages,
            date: brief?.date || null,
          }),
          signal: ctrl.signal,
        });
        if (r.status === 401 && allowRetry) {
          const refreshed = await refreshAuthToken(token);
          if (refreshed) return sendChat(false);
        }
        return r;
      };

      const res = await sendChat(true);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const reader = res.body?.getReader();
      if (!reader) throw new Error('浏览器不支持流式响应');
      const dec = new TextDecoder();
      let buf = '';
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        const parts = buf.split('\n\n');
        buf = parts.pop() || '';
        for (const part of parts) {
          const line = part.trim();
          if (!line.startsWith('data:')) continue;
          const payload = line.slice(5).trim();
          if (payload === '[DONE]') break;
          try {
            const j = JSON.parse(payload) as { delta?: string; error?: string };
            if (j.error) throw new Error(j.error);
            if (j.delta) {
              acc += j.delta;
              setMsgs([...nextMsgs, { role: 'assistant', content: acc }]);
              scrollToBottom();
            }
          } catch (e) {
            if (e instanceof SyntaxError) continue;
            throw e;
          }
        }
      }
      if (!acc) {
        setMsgs([...nextMsgs, { role: 'assistant', content: '（模型未返回内容）' }]);
      }
    } catch (e) {
      if ((e as Error).name === 'AbortError') {
        if (acc) setMsgs([...nextMsgs, { role: 'assistant', content: `${acc}\n（已中断）` }]);
      } else {
        setMsgs([
          ...nextMsgs,
          { role: 'assistant', content: `对话失败：${e instanceof Error ? e.message : '未知错误'}`, err: true },
        ]);
      }
    } finally {
      setStreaming(false);
      ctrlRef.current = null;
    }
  };

  const copyContext = async () => {
    if (!brief || !target) return;
    const lines = [
      `${target.name || target.code}(${target.code}) ${brief.date || ''} AI 解读`,
      brief.headline || '',
      ...(brief.causes || []).map((c, i) => `${i + 1}. ${c.type}：${c.text}`),
      ...(brief.counters || []).map((c) => `反证：${c.text}`),
      ...(brief.risks || []).map((x) => `风险：${x}`),
      ...(brief.watch || []).map((x) => `观察：${x}`),
    ].filter(Boolean);
    try {
      await navigator.clipboard.writeText(lines.join('\n'));
      setCopied(true);
      toast('解读上下文已复制到剪贴板');
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      toast('复制失败，请手动选中复制', true);
    }
  };

  if (!open) return null;

  const modeLabel =
    brief?.mode === 'rule'
      ? '规则归因'
      : brief?.mode === 'pregen'
        ? '盘后预生成'
        : brief?.model || brief?.mode || '';
  const confLabel =
    brief?.confidence === 'high' ? '高' : brief?.confidence === 'medium' ? '中' : brief?.confidence === 'low' ? '低' : '—';

  return (
    <div
      className="fixed inset-0 z-[148] flex justify-end bg-black/35 backdrop-blur-[1px]"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !fullscreen) onClose();
      }}
    >
      <aside
        role="dialog"
        aria-modal="true"
        aria-label="AI 解读与对话"
        className={`flex flex-col border-l border-line bg-panel shadow-2xl transition-all ${
          fullscreen ? 'w-full' : 'w-full max-w-[540px]'
        }`}
      >
        {/* Header */}
        <div className="flex items-center justify-between gap-2 border-b border-line px-4 py-3">
          <div className="flex items-center gap-2 min-w-0">
            <span className="grid h-7 w-7 shrink-0 place-items-center rounded-lg bg-action text-action-ink">
              <Sparkles className="h-3.5 w-3.5" />
            </span>
            <div className="min-w-0">
              <div className="truncate font-display text-[15px] font-bold text-ink">
                AI 解读
                {target && (
                  <span className="ml-2 text-[12.5px] font-medium text-muted">
                    {target.name || ''} {target.code}
                  </span>
                )}
              </div>
              {brief && (
                <div className="text-[11px] text-muted">
                  {modeLabel} · 证据覆盖 {confLabel}（非预测概率）
                </div>
              )}
            </div>
          </div>

          <div className="flex items-center gap-1">
            {brief && (
              <>
                <button
                  type="button"
                  onClick={() => void copyContext()}
                  title="复制上下文"
                  className="grid h-8 w-8 place-items-center rounded-lg text-muted hover:bg-panel2 hover:text-ink"
                >
                  {copied ? <Check className="h-4 w-4 text-down" /> : <Copy className="h-4 w-4" />}
                </button>
                <button
                  type="button"
                  onClick={() => setRefreshNonce((n) => n + 1)}
                  title="重新取证解读"
                  className="grid h-8 w-8 place-items-center rounded-lg text-muted hover:bg-panel2 hover:text-ink"
                >
                  <RefreshCw className={`h-4 w-4 ${briefQ.isFetching ? 'animate-spin' : ''}`} />
                </button>
              </>
            )}
            <button
              type="button"
              onClick={() => setFullscreen((v) => !v)}
              title={fullscreen ? '退出全屏' : '全屏'}
              className="grid h-8 w-8 place-items-center rounded-lg text-muted hover:bg-panel2 hover:text-ink"
            >
              {fullscreen ? <Minimize2 className="h-4 w-4" /> : <Maximize2 className="h-4 w-4" />}
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="关闭 AI 面板"
              className="grid h-8 w-8 place-items-center rounded-lg text-muted hover:bg-panel2 hover:text-ink"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Stock Switcher Bar */}
        <div className="relative border-b border-line bg-panel2/50 px-4 py-2">
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
            <input
              type="text"
              value={pickQuery}
              onChange={(e) => setPickQuery(e.target.value)}
              placeholder="输入股票代码或名称切换解读对象…"
              className="h-8 w-full rounded-lg border border-line bg-panel pl-8 pr-3 text-[12.5px] text-ink outline-none focus:border-ink"
            />
          </div>
          {pickItems.length > 0 && (
            <div className="desk-float absolute left-4 right-4 top-[calc(100%-2px)] z-30 max-h-56 overflow-auto p-1">
              {pickItems.map((it) => (
                <button
                  key={it.code}
                  type="button"
                  onClick={() => {
                    onChangeTarget({ code: it.code, name: it.name });
                    setPickQuery('');
                    setPickItems([]);
                  }}
                  className="flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-[12.5px] hover:bg-panel2"
                >
                  <span className="font-semibold text-ink">{it.name || it.code}</span>
                  <span className="text-[11.5px] text-muted">{it.code}</span>
                </button>
              ))}
            </div>
          )}
        </div>

        {/* Body */}
        <div ref={scrollRef} className="flex-1 space-y-4 overflow-y-auto p-4">
          {!target?.code ? (
            <div className="py-12 text-center text-[13px] text-muted">
              请先在上方搜索一只股票，或在任意页面点击标的打开 AI 证据解读与多轮追问。
            </div>
          ) : briefQ.isLoading ? (
            <div className="space-y-3 py-4">
              <div className="text-[12.5px] text-muted">
                正在取证：公告 / 龙虎榜 / 资金流 / 分时 / 板块共振 逐项核对中…
              </div>
              <div className="h-24 animate-pulse rounded-xl bg-panel2" />
              <div className="h-32 animate-pulse rounded-xl bg-panel2" />
            </div>
          ) : briefQ.isError ? (
            <div className="rounded-xl border border-line bg-panel2 p-4 text-[13px] text-up">
              取证失败：{briefQ.error instanceof Error ? briefQ.error.message : '请求异常'}
            </div>
          ) : brief ? (
            <>
              <div className="rounded-xl border border-line bg-panel2 p-4 space-y-3">
                {brief.headline && (
                  <div className="font-display text-[15px] font-bold leading-snug text-ink">
                    {brief.headline}
                  </div>
                )}

                {(brief.causes || []).map((c, i) => (
                  <div key={i} className="rounded-lg bg-panel p-3 text-[12.5px]">
                    <div className="flex items-center justify-between font-semibold text-ink">
                      <span>
                        {i + 1}. {c.type}
                      </span>
                      {c.weight != null && (
                        <span className="text-[11px] font-normal text-muted">
                          强度 {c.weight.toFixed(2)}
                        </span>
                      )}
                    </div>
                    <p className="mt-1 leading-relaxed text-metric">{c.text}</p>
                    {c.evidence && c.evidence.length > 0 && (
                      <div className="mt-1.5 flex flex-wrap gap-1">
                        {c.evidence.map((ev, ei) => (
                          <span key={ei} className="rounded bg-panel2 px-1.5 py-0.5 text-[11px] text-muted">
                            {ev}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                ))}

                {brief.summary && (
                  <div className="whitespace-pre-wrap text-[13px] leading-relaxed text-metric">
                    {brief.summary}
                  </div>
                )}

                {(brief.counters || []).length > 0 && (
                  <div className="rounded-lg bg-panel px-3 py-2 text-[12.5px] text-metric">
                    <b className="mr-1.5 text-warn">反证</b>
                    {brief.counters!.map((c) => c.text).join(' ')}
                  </div>
                )}

                {(brief.risks || []).length > 0 && (
                  <div className="rounded-lg bg-panel px-3 py-2 text-[12.5px] text-metric">
                    <b className="mr-1.5 text-up">风险</b>
                    {brief.risks!.join('；')}
                  </div>
                )}

                {(brief.watch || []).length > 0 && (
                  <div className="rounded-lg bg-panel px-3 py-2 text-[12.5px] text-metric">
                    <b className="mr-1.5 text-accent">观察</b>
                    {brief.watch!.join('；')}
                  </div>
                )}

                {brief.source_status && (
                  <div className="flex flex-wrap gap-1.5 border-t border-line pt-2 text-[11px] text-muted">
                    <span>证据源：</span>
                    {Object.entries(brief.source_status).map(([k, ok]) => (
                      <span key={k} className={ok ? 'text-down font-medium' : 'opacity-50'}>
                        {SRC_NAMES[k] || k}
                      </span>
                    ))}
                  </div>
                )}
              </div>

              {/* Quick Prompts */}
              <div className="flex flex-wrap gap-1.5">
                {QUICK_PROMPTS.map((q) => (
                  <button
                    key={q}
                    type="button"
                    disabled={streaming}
                    onClick={() => void ask(q)}
                    className="rounded-lg border border-line bg-panel2 px-2.5 py-1 text-[11.5px] text-metric hover:border-accent hover:text-ink disabled:opacity-50"
                  >
                    {q}
                  </button>
                ))}
              </div>

              {/* Conversation Thread */}
              {msgs.length > 0 && (
                <div className="space-y-2.5">
                  {msgs.map((m, i) => (
                    <div
                      key={i}
                      className={`rounded-xl px-3.5 py-2.5 text-[13px] leading-relaxed whitespace-pre-wrap ${
                        m.role === 'user'
                          ? 'ml-10 bg-action text-action-ink'
                          : m.err
                            ? 'mr-6 border border-up/30 bg-up/10 text-up'
                            : 'mr-6 border border-tdline bg-panel2 text-ink'
                      }`}
                    >
                      {m.content || (streaming ? '思考中…' : '')}
                    </div>
                  ))}
                </div>
              )}
            </>
          ) : null}
        </div>

        {/* Chat Composer */}
        {target?.code && (
          <form
            className="flex items-end gap-2 border-t border-line bg-panel px-4 py-3"
            onSubmit={(e) => {
              e.preventDefault();
              void ask(input);
            }}
          >
            <textarea
              rows={2}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault();
                  void ask(input);
                }
              }}
              placeholder="继续追问，Enter 发送，Shift+Enter 换行"
              className="flex-1 resize-none rounded-xl border border-line bg-panel2 px-3 py-2 text-[13px] text-ink outline-none focus:border-ink"
            />
            <button
              type="submit"
              disabled={streaming || !input.trim()}
              className="inline-flex h-10 shrink-0 items-center gap-1.5 rounded-xl bg-action px-4 text-[12.5px] font-semibold text-action-ink disabled:opacity-50"
            >
              <Send className="h-3.5 w-3.5" />
              发送
            </button>
          </form>
        )}
      </aside>
    </div>
  );
}
