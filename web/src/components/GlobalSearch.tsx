import { useEffect, useRef, useState } from 'react';
import { Search, ArrowUpRight } from 'lucide-react';
import { apiFetch } from '../lib/api';
import type { SearchItem } from '../types/api';

export function GlobalSearch({
  onSelectStock,
  onSelectSector,
}: {
  onSelectStock: (code: string) => void;
  onSelectSector: (code: string) => void;
}) {
  const [query, setQuery] = useState('');
  const [items, setItems] = useState<SearchItem[]>([]);
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [activeIdx, setActiveIdx] = useState(-1);
  const inputRef = useRef<HTMLInputElement>(null);
  const wrapRef = useRef<HTMLDivElement>(null);
  const seqRef = useRef(0);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (
        e.key === '/' &&
        !e.metaKey &&
        !e.ctrlKey &&
        !e.altKey &&
        document.activeElement?.tagName !== 'INPUT' &&
        document.activeElement?.tagName !== 'TEXTAREA' &&
        document.activeElement?.tagName !== 'SELECT'
      ) {
        e.preventDefault();
        inputRef.current?.focus();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  useEffect(() => {
    const onClick = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', onClick);
    return () => document.removeEventListener('mousedown', onClick);
  }, []);

  useEffect(() => {
    const q = query.trim();
    if (!q) {
      setItems([]);
      setOpen(false);
      setLoading(false);
      setActiveIdx(-1);
      return;
    }
    const seq = ++seqRef.current;
    setLoading(true);
    const timer = window.setTimeout(async () => {
      try {
        const res = await apiFetch<{ items?: SearchItem[] }>(
          `/api/search?q=${encodeURIComponent(q)}&limit=20`,
        );
        if (seq !== seqRef.current) return;
        setItems(res?.items || []);
        setOpen(true);
        setActiveIdx(-1);
      } catch {
        if (seq === seqRef.current) setItems([]);
      } finally {
        if (seq === seqRef.current) setLoading(false);
      }
    }, 150);
    return () => window.clearTimeout(timer);
  }, [query]);

  const pick = (it: SearchItem) => {
    setOpen(false);
    setQuery('');
    if (it.kind === 'sector') onSelectSector(it.code);
    else onSelectStock(it.code);
  };

  return (
    <div ref={wrapRef} className="relative flex-1 max-w-[290px] min-w-0">
      <Search className="pointer-events-none absolute left-1 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
      <input
        ref={inputRef}
        type="text"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        onFocus={() => query.trim() && setOpen(true)}
        onKeyDown={(e) => {
          if (!open || !items.length) return;
          if (e.key === 'ArrowDown') {
            e.preventDefault();
            setActiveIdx((i) => (i + 1) % items.length);
          } else if (e.key === 'ArrowUp') {
            e.preventDefault();
            setActiveIdx((i) => (i <= 0 ? items.length - 1 : i - 1));
          } else if (e.key === 'Enter' && activeIdx >= 0) {
            e.preventDefault();
            pick(items[activeIdx]);
          } else if (e.key === 'Escape') {
            setOpen(false);
          }
        }}
        placeholder="检索股票 / 代码 / 行业"
        aria-label="全平台搜索"
        className="h-8 w-full border-0 border-b border-line bg-transparent pl-6 pr-6 text-[13px] text-ink placeholder:text-muted/80 outline-none transition-colors focus:border-ink"
      />
      <kbd className="pointer-events-none absolute right-0.5 top-1/2 -translate-y-1/2 border border-line px-1 text-[10px] text-muted">
        /
      </kbd>

      {open && (
        <div className="desk-float absolute right-0 top-[calc(100%+8px)] z-50 w-[min(420px,calc(100vw-24px))] max-h-[420px] overflow-auto p-1.5">
          <div className="border-b border-tdline px-2.5 py-1.5 text-[11px] font-medium text-muted">
            {loading ? '检索中…' : `检索结果（${items.length}）`}
          </div>
          {!items.length && !loading ? (
            <div className="py-6 text-center text-[12.5px] text-muted">
              未找到匹配「{query}」的股票或行业
            </div>
          ) : (
            <div className="divide-y divide-tdline">
              {items.map((it, idx) => (
                <button
                  key={`${it.kind}-${it.code}`}
                  type="button"
                  onMouseDown={(e) => {
                    e.preventDefault();
                    pick(it);
                  }}
                  className={`flex w-full items-center gap-2 px-2.5 py-2 text-left text-[13px] transition-colors ${
                    idx === activeIdx ? 'bg-panel2' : 'hover:bg-panel2'
                  }`}
                >
                  <span
                    className="shrink-0 rounded-[2px] border px-1 py-0.5 text-[10px] font-semibold leading-none"
                    style={
                      it.kind === 'sector'
                        ? { color: 'var(--warn)', borderColor: 'color-mix(in srgb, var(--warn) 35%, transparent)', background: 'var(--warn-bg)' }
                        : { color: 'var(--accent)', borderColor: 'color-mix(in srgb, var(--accent) 30%, transparent)', background: 'var(--tint)' }
                    }
                  >
                    {it.kind === 'sector' ? '行业' : '个股'}
                  </span>
                  <span className="truncate font-semibold text-ink">{it.name || it.code}</span>
                  <span className="shrink-0 text-[11.5px] text-muted">{it.code}</span>
                  {it.kind !== 'sector' && it.sector_name && it.sector_name !== it.name && (
                    <span className="ml-auto truncate text-[11px] text-muted">{it.sector_name}</span>
                  )}
                  {it.price != null && (
                    <span className="shrink-0 text-[12px] font-semibold text-metric">
                      {Number(it.price).toFixed(2)}
                    </span>
                  )}
                  <ArrowUpRight className="h-3.5 w-3.5 shrink-0 text-muted" />
                </button>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
