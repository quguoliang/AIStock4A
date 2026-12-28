import { createContext, use, useCallback, useRef, useState, type ReactNode } from 'react';
import { stageNum } from '../lib/format';

/* ---------- Toast ---------- */
interface ToastItem {
  id: number;
  message: string;
  tone: 'info' | 'error';
}

interface ToastContextValue {
  toast: (message: string, isError?: boolean) => void;
}

const ToastContext = createContext<ToastContextValue | null>(null);

export function ToastProvider({ children }: { children: ReactNode }) {
  const [item, setItem] = useState<ToastItem | null>(null);
  const timerRef = useRef<number | null>(null);

  const toast = useCallback((message: string, isError = false) => {
    if (timerRef.current) window.clearTimeout(timerRef.current);
    setItem({ id: Date.now(), message, tone: isError ? 'error' : 'info' });
    timerRef.current = window.setTimeout(() => setItem(null), 2600);
  }, []);

  return (
    <ToastContext value={{ toast }}>
      {children}
      {item && (
        <div
          role="status"
          aria-live="polite"
          className={`fixed bottom-7 left-1/2 z-[200] -translate-x-1/2 rounded-xl border px-4 py-2 text-[13px] font-medium shadow-lg transition-all ${
            item.tone === 'error'
              ? 'border-up/40 bg-panel text-up'
              : 'border-line bg-panel text-ink'
          }`}
          style={{ boxShadow: 'var(--float)' }}
        >
          {item.message}
        </div>
      )}
    </ToastContext>
  );
}

export function useToast(): ToastContextValue {
  const ctx = use(ToastContext);
  if (!ctx) throw new Error('useToast must be used within ToastProvider');
  return ctx;
}

/* ---------- Panel ---------- */
export function Panel({
  children,
  className = '',
}: {
  children: ReactNode;
  className?: string;
}) {
  return <section className={`desk-card p-4 sm:p-5 min-w-0 ${className}`}>{children}</section>;
}

export function PanelHeader({
  title,
  hint,
  actions,
  className = '',
}: {
  title: ReactNode;
  hint?: ReactNode;
  actions?: ReactNode;
  className?: string;
}) {
  return (
    <div className={`mb-3.5 flex flex-wrap items-center gap-2 ${className}`}>
      <h3 className="font-display text-[15px] font-bold tracking-[-0.02em] text-ink flex items-center gap-2">
        {title}
      </h3>
      {hint && <span className="text-[11.5px] font-normal text-muted">{hint}</span>}
      {actions && <div className="ml-auto flex items-center gap-2">{actions}</div>}
    </div>
  );
}

/* ---------- Stage Badge ---------- */
export function StageBadge({
  stage,
  sub,
  confirmed,
}: {
  stage?: number | null;
  sub?: string | null;
  confirmed?: string | null;
}) {
  const label = sub || (stage ? `S${stage}` : '无数据');
  const s = stageNum(stage, sub);
  const toneStyle: Record<number, { color: string; background: string }> = {
    1: { color: 'var(--s1)', background: 'color-mix(in srgb, var(--s1) 13%, transparent)' },
    2: { color: 'var(--s2)', background: 'var(--up-bg)' },
    3: { color: 'var(--s3)', background: 'var(--warn-bg)' },
    4: { color: 'var(--s4)', background: 'var(--down-bg)' },
    0: { color: 'var(--muted)', background: 'var(--panel2)' },
  };
  const pending = Boolean(confirmed && sub && confirmed !== sub);

  return (
    <span className="inline-flex items-center gap-1">
      <span
        className="inline-flex items-center rounded-md px-1.5 py-0.5 text-[11px] font-semibold leading-none whitespace-nowrap"
        style={toneStyle[s]}
      >
        {label}
      </span>
      {pending && (
        <span
          className="inline-flex items-center rounded px-1 py-0.5 text-[10px] font-semibold leading-none"
          style={{ color: 'var(--warn)', background: 'var(--warn-bg)' }}
          title={`当日原值 ${sub}，连续 3 日确认前仍按 ${confirmed}`}
        >
          待确认
        </span>
      )}
    </span>
  );
}

/* ---------- Directional Change Pill ---------- */
export function ChangePill({
  value,
  text,
  size = 'sm',
}: {
  value?: number | null;
  text: string;
  size?: 'xs' | 'sm';
}) {
  const n = value == null ? 0 : Number(value);
  const style =
    n > 0
      ? { color: 'var(--up)', background: 'var(--up-bg)' }
      : n < 0
        ? { color: 'var(--down)', background: 'var(--down-bg)' }
        : { color: 'var(--muted)', background: 'var(--panel2)' };
  return (
    <span
      className={`inline-flex items-center rounded-md font-bold tabular-nums whitespace-nowrap ${
        size === 'xs' ? 'px-1.5 py-0.5 text-[11px]' : 'px-2 py-0.5 text-[12.5px]'
      }`}
      style={style}
    >
      {text}
    </span>
  );
}

/* ---------- Segmented Control ---------- */
export function SegmentedControl<T extends string>({
  options,
  value,
  onChange,
  ariaLabel,
  className = '',
}: {
  options: { value: T; label: ReactNode }[];
  value: T;
  onChange: (next: T) => void;
  ariaLabel?: string;
  className?: string;
}) {
  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      className={`inline-flex items-center gap-0.5 rounded-[10px] border border-line bg-panel2 p-0.5 ${className}`}
    >
      {options.map((opt) => {
        const active = opt.value === value;
        return (
          <button
            key={opt.value}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(opt.value)}
            className={`rounded-[7px] px-3 py-1 text-[12.5px] transition-colors whitespace-nowrap ${
              active
                ? 'bg-panel text-ink font-semibold shadow-sm'
                : 'text-muted font-medium hover:text-ink'
            }`}
          >
            {opt.label}
          </button>
        );
      })}
    </div>
  );
}

/* ---------- Empty State ---------- */
export function EmptyState({ title, description }: { title: string; description?: string }) {
  return (
    <div className="py-10 px-4 text-center">
      <div className="text-[14px] font-semibold text-metric">{title}</div>
      {description && <p className="mt-1.5 text-[12.5px] text-muted">{description}</p>}
    </div>
  );
}
