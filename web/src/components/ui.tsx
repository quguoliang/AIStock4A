import {
  createContext,
  use,
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { BookOpen, X } from 'lucide-react';
import { stageNum } from '../lib/format';
import { HexagonBackground } from './animate-ui/HexagonBackground';
import { ShuffleText } from './reactbits/Shuffle';
import { MetricNumber, MetricNumberGroup, type MetricNumberProps } from './MetricNumber';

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
          className={`fixed bottom-7 left-1/2 z-[200] -translate-x-1/2 rounded-[2px] border border-t-2 px-4 py-2 text-[13px] font-medium ${
            item.tone === 'error'
              ? 'border-up/40 border-t-up bg-panel text-up'
              : 'border-line border-t-ink bg-panel text-ink'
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

/* ---------- Panel (Broadsheet Folio Section) ---------- */
export function Panel({
  children,
  className = '',
}: {
  children: ReactNode;
  className?: string;
}) {
  return <section className={`desk-card py-4 sm:py-5 min-w-0 ${className}`}>{children}</section>;
}

export function PanelHeader({
  title,
  hint,
  actions,
  className = '',
  shuffleTitle = false,
  shuffleKey,
}: {
  title: ReactNode;
  hint?: ReactNode;
  actions?: ReactNode;
  className?: string;
  shuffleTitle?: boolean;
  shuffleKey?: string | number;
}) {
  const renderedTitle =
    shuffleTitle && typeof title === 'string' ? (
      <ShuffleText text={title} triggerKey={shuffleKey} duration={0.28} stagger={0.02} />
    ) : (
      title
    );
  return (
    <div className={`mb-3.5 flex flex-wrap items-baseline gap-x-3 gap-y-1.5 border-b border-tdline pb-2.5 ${className}`}>
      <h3 className="font-display text-[17px] font-bold tracking-[-0.015em] text-ink flex items-center gap-2">
        {renderedTitle}
      </h3>
      {hint && <span className="text-[11.5px] font-normal text-muted">{hint}</span>}
      {actions && <div className="ml-auto flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}

export const SectionHeader = PanelHeader;

/* ---------- Broadsheet KPI Ribbon ---------- */
export interface KpiRibbonItem {
  label: ReactNode;
  value: ReactNode;
  numeric?: MetricNumberProps;
  hint?: ReactNode;
  tone?: 'up' | 'down' | 'warn' | 'accent' | 'neutral';
}

export function KpiRibbon({
  items,
  columnsClass,
  className = '',
}: {
  items: KpiRibbonItem[];
  columnsClass?: string;
  className?: string;
}) {
  const cols =
    columnsClass ||
    (items.length === 2
      ? 'grid-cols-1 sm:grid-cols-2'
      : items.length === 3
        ? 'grid-cols-1 sm:grid-cols-3'
        : items.length === 4
          ? 'grid-cols-2 lg:grid-cols-4'
          : items.length >= 5
            ? 'grid-cols-2 sm:grid-cols-3 lg:grid-cols-5'
            : 'grid-cols-1');

  const toneClass = (t?: KpiRibbonItem['tone']) =>
    t === 'up'
      ? 'text-up'
      : t === 'down'
        ? 'text-down'
        : t === 'warn'
          ? 'text-warn'
          : t === 'accent'
            ? 'text-accent'
            : 'text-ink';

  return (
    <MetricNumberGroup>
      <div className={`overflow-hidden border-y border-line ${className}`}>
        <div className={`grid ${cols} -ml-px -mt-px`}>
          {items.map((it, idx) => (
            <div
              key={idx}
              className="border-l border-t border-line px-3 py-2.5 sm:px-4"
            >
              <div className="text-[11.5px] font-medium text-muted">{it.label}</div>
              <div className={`mt-1 font-display text-[20px] font-bold leading-tight tabular-nums ${toneClass(it.tone)}`}>
                {it.numeric ? (
                  <MetricNumber {...it.numeric} />
                ) : typeof it.value === 'number' && Number.isFinite(it.value) ? (
                  <MetricNumber value={it.value} mode="int" digits={0} />
                ) : (
                  it.value
                )}
              </div>
              {it.hint && <div className="mt-1 text-[11.5px] text-muted">{it.hint}</div>}
            </div>
          ))}
        </div>
      </div>
    </MetricNumberGroup>
  );
}

/* ---------- Compact Editorial Filter Group ---------- */
export function FilterBar<T extends string>({
  label,
  options,
  value,
  onChange,
  className = '',
}: {
  label?: ReactNode;
  options: { value: T; label: ReactNode }[];
  value: T;
  onChange: (next: T) => void;
  className?: string;
}) {
  return (
    <div className={`flex flex-wrap items-center gap-1.5 ${className}`}>
      {label && <span className="mr-1 text-[11.5px] font-medium text-muted">{label}</span>}
      {options.map((opt) => {
        const active = opt.value === value;
        return (
          <button
            key={opt.value}
            type="button"
            aria-pressed={active}
            onClick={() => onChange(opt.value)}
            className={`editorial-btn h-7 border px-2.5 text-[12px] whitespace-nowrap ${
              active
                ? 'border-ink bg-action font-semibold text-action-ink'
                : 'border-line bg-transparent text-metric hover:border-ink hover:text-ink'
            }`}
          >
            {opt.label}
          </button>
        );
      })}
    </div>
  );
}

/* ---------- Modal Shell (Flat Paper Folio, Zero Blur) ---------- */
export function ModalShell({
  open,
  onClose,
  title,
  subtitle,
  children,
  footer,
  maxWidthClass = 'max-w-[540px]',
  dismissible = true,
  ariaLabel,
}: {
  open: boolean;
  onClose: () => void;
  title?: ReactNode;
  subtitle?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  maxWidthClass?: string;
  dismissible?: boolean;
  ariaLabel?: string;
}) {
  useEffect(() => {
    if (!open || !dismissible) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, dismissible, onClose]);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-[150] flex items-center justify-center bg-black/45 p-4"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && dismissible) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={ariaLabel || (typeof title === 'string' ? title : '对话窗口')}
        className={`desk-float relative flex max-h-[90dvh] w-full flex-col ${maxWidthClass}`}
      >
        {(title || dismissible) && (
          <div className="flex items-start justify-between gap-3 border-b border-line px-6 py-4">
            <div className="min-w-0">
              {title && (
                <h2 className="font-display text-[19px] font-bold tracking-[-0.02em] text-ink">
                  {typeof title === 'string' ? (
                    <ShuffleText text={title} duration={0.28} stagger={0.02} />
                  ) : (
                    title
                  )}
                </h2>
              )}
              {subtitle && <p className="mt-1 text-[12.5px] text-muted">{subtitle}</p>}
            </div>
            {dismissible && (
              <button
                type="button"
                onClick={onClose}
                aria-label="关闭"
                className="editorial-btn relative z-10 grid h-7 w-7 shrink-0 place-items-center border border-transparent text-muted hover:border-line hover:text-ink"
              >
                <X className="h-4 w-4" />
              </button>
            )}
          </div>
        )}
        <div className="min-h-0 flex-1 overflow-y-auto px-6 py-5">{children}</div>
        {footer && (
          <div className="flex items-center justify-end gap-2 border-t border-line bg-panel2/40 px-6 py-3">
            {footer}
          </div>
        )}
      </div>
    </div>
  );
}

export function ConfirmModal({
  open,
  title,
  message,
  confirmLabel = '确认',
  cancelLabel = '取消',
  tone = 'danger',
  pending = false,
  onConfirm,
  onCancel,
}: {
  open: boolean;
  title: string;
  message: ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  tone?: 'danger' | 'primary';
  pending?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <ModalShell
      open={open}
      onClose={onCancel}
      title={title}
      maxWidthClass="max-w-[420px]"
      footer={
        <>
          <button
            type="button"
            disabled={pending}
            onClick={onCancel}
            className="editorial-btn h-8 border border-line bg-transparent px-3.5 text-[12.5px] font-medium text-metric hover:border-ink hover:text-ink disabled:opacity-50"
          >
            {cancelLabel}
          </button>
          <button
            type="button"
            disabled={pending}
            onClick={onConfirm}
            className={`editorial-btn h-8 px-3.5 text-[12.5px] font-semibold disabled:opacity-50 ${
              tone === 'danger'
                ? 'border border-up bg-up text-action-ink hover:opacity-90'
                : 'bg-action text-action-ink hover:opacity-90'
            }`}
          >
            {confirmLabel}
          </button>
        </>
      }
    >
      <p className="text-[13px] leading-relaxed text-metric">{message}</p>
    </ModalShell>
  );
}

export function AiActionButton({
  onClick,
  label = 'AI 研判',
  compact = false,
  className = '',
  title,
}: {
  onClick: (e: React.MouseEvent<HTMLButtonElement>) => void;
  label?: string;
  compact?: boolean;
  className?: string;
  title?: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={title || '打开 AI 投研归因与多轮追问'}
      className={`editorial-btn inline-flex items-center border border-line bg-panel2/70 font-semibold text-ink hover:border-ink hover:bg-panel2 whitespace-nowrap ${
        compact ? 'h-6 gap-1 px-2 text-[11.5px]' : 'h-8 gap-1.5 px-2.5 text-[12px]'
      } ${className}`}
    >
      <BookOpen className={compact ? 'h-3 w-3 text-up' : 'h-3.5 w-3.5 text-up'} strokeWidth={1.8} />
      <span>{label}</span>
    </button>
  );
}

/* ---------- Stage Badge (Sharp Editorial Stamp) ---------- */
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
  const toneStyle: Record<number, { color: string; borderColor: string; background: string }> = {
    1: {
      color: 'var(--s1)',
      borderColor: 'color-mix(in srgb, var(--s1) 30%, transparent)',
      background: 'color-mix(in srgb, var(--s1) 7%, transparent)',
    },
    2: {
      color: 'var(--s2)',
      borderColor: 'color-mix(in srgb, var(--s2) 32%, transparent)',
      background: 'var(--up-bg)',
    },
    3: {
      color: 'var(--s3)',
      borderColor: 'color-mix(in srgb, var(--s3) 34%, transparent)',
      background: 'var(--warn-bg)',
    },
    4: {
      color: 'var(--s4)',
      borderColor: 'color-mix(in srgb, var(--s4) 30%, transparent)',
      background: 'var(--down-bg)',
    },
    0: {
      color: 'var(--muted)',
      borderColor: 'var(--line)',
      background: 'transparent',
    },
  };
  const pending = Boolean(confirmed && sub && confirmed !== sub);

  return (
    <span className="inline-flex items-center gap-1">
      <span
        className="inline-flex items-center rounded-[2px] border px-1.5 py-[2px] text-[11px] font-semibold leading-none whitespace-nowrap"
        style={toneStyle[s]}
      >
        {label}
      </span>
      {pending && (
        <span
          className="inline-flex items-center rounded-[2px] border px-1 py-[2px] text-[10.5px] font-semibold leading-none"
          style={{
            color: 'var(--warn)',
            borderColor: 'color-mix(in srgb, var(--warn) 34%, transparent)',
            background: 'var(--warn-bg)',
          }}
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
        : { color: 'var(--muted)', background: 'transparent' };
  return (
    <span
      className={`inline-flex items-center rounded-[2px] font-semibold tabular-nums whitespace-nowrap ${
        size === 'xs' ? 'px-1.5 py-[2px] text-[11.5px]' : 'px-1.5 py-[2px] text-[13px]'
      }`}
      style={style}
    >
      {text}
    </span>
  );
}

/* ---------- Segmented Control -> Editorial Underline Tab Bar ---------- */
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
      className={`inline-flex flex-wrap items-center gap-5 border-b border-line ${className}`}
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
            className={`-mb-px border-b-2 pb-2 pt-0.5 text-[13px] transition-colors whitespace-nowrap ${
              active
                ? 'border-ink font-semibold text-ink'
                : 'border-transparent font-normal text-muted hover:text-ink'
            }`}
          >
            {opt.label}
          </button>
        );
      })}
    </div>
  );
}

/* ---------- Empty, Error & Loading States ---------- */
export function EmptyState({
  title,
  description,
  action,
  ambient = false,
  className = '',
}: {
  title: string;
  description?: string;
  action?: ReactNode;
  ambient?: boolean;
  className?: string;
}) {
  return (
    <div
      className={`relative overflow-hidden px-4 ${ambient ? 'py-12' : 'py-8'} text-center ${className}`}
    >
      {ambient && <HexagonBackground hexagonSize={52} fade="radial" interactive />}
      <div className="relative z-10 mx-auto max-w-md">
        <div className="font-display text-[15px] font-bold text-metric">{title}</div>
        {description && <p className="mt-1.5 text-[12.5px] leading-relaxed text-muted">{description}</p>}
        {action && <div className="mt-3.5 flex justify-center">{action}</div>}
      </div>
    </div>
  );
}

export function ErrorState({
  title = '数据读取异常',
  message,
  onRetry,
  retryLabel = '重试',
  className = '',
}: {
  title?: string;
  message: string;
  onRetry?: () => void;
  retryLabel?: string;
  className?: string;
}) {
  return (
    <div
      role="alert"
      className={`border-l-2 border-up px-4 py-3 text-[13px] ${className}`}
      style={{ backgroundColor: 'var(--up-wash)' }}
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <div className="font-semibold text-up">{title}</div>
          <p className="mt-0.5 text-[12.5px] text-metric">{message}</p>
        </div>
        {onRetry && (
          <button
            type="button"
            onClick={onRetry}
            className="editorial-btn h-7 shrink-0 border border-up/40 bg-panel px-3 text-[12px] font-semibold text-up hover:border-up"
          >
            {retryLabel}
          </button>
        )}
      </div>
    </div>
  );
}

export type LoadingVariant = 'default' | 'feed' | 'table' | 'split' | 'cards' | 'chart';

const CANDLE_SPEC = [
  { wick: 13, body: 7, offset: 2, tone: 'var(--down)', delay: '0ms' },
  { wick: 15, body: 9, offset: 1, tone: 'var(--up)', delay: '110ms' },
  { wick: 18, body: 11, offset: 0, tone: 'var(--up)', delay: '220ms' },
  { wick: 14, body: 8, offset: 2, tone: 'var(--down)', delay: '330ms' },
  { wick: 16, body: 10, offset: 1, tone: 'var(--up)', delay: '440ms' },
] as const;

export function CandlestickPulse({ size = 'md' }: { size?: 'sm' | 'md' }) {
  const scale = size === 'sm' ? 0.82 : 1;
  return (
    <span
      aria-hidden="true"
      className="inline-flex shrink-0 items-center gap-[3px]"
      style={{ height: Math.round(18 * scale) }}
    >
      {CANDLE_SPEC.map((c, idx) => (
        <span
          key={idx}
          className="relative inline-flex items-center justify-center"
          style={{
            width: size === 'sm' ? 3 : 3.5,
            height: Math.round(c.wick * scale),
            transform: `translateY(${c.offset}px)`,
          }}
        >
          <span
            className="absolute inset-y-0 w-px opacity-30"
            style={{ backgroundColor: c.tone }}
          />
          <span
            className="kline-candle-body relative block w-full rounded-[0.5px]"
            style={{
              height: Math.round(c.body * scale),
              backgroundColor: c.tone,
              animationDelay: c.delay,
            }}
          />
        </span>
      ))}
    </span>
  );
}

const CHART_GHOST_CANDLES = [
  { lift: 14, body: 18, wu: 10, wd: 8, up: true },
  { lift: 22, body: 14, wu: 7, wd: 9, up: false },
  { lift: 20, body: 24, wu: 11, wd: 6, up: true },
  { lift: 32, body: 16, wu: 8, wd: 10, up: true },
  { lift: 28, body: 14, wu: 9, wd: 8, up: false },
  { lift: 34, body: 26, wu: 10, wd: 7, up: true },
  { lift: 44, body: 18, wu: 8, wd: 11, up: false },
  { lift: 40, body: 28, wu: 12, wd: 6, up: true },
  { lift: 52, body: 16, wu: 9, wd: 10, up: false },
  { lift: 48, body: 24, wu: 10, wd: 8, up: true },
  { lift: 58, body: 20, wu: 11, wd: 7, up: true },
  { lift: 54, body: 16, wu: 8, wd: 10, up: false },
  { lift: 60, body: 28, wu: 12, wd: 8, up: true },
  { lift: 72, body: 22, wu: 10, wd: 7, up: true },
  { lift: 66, body: 18, wu: 9, wd: 11, up: false },
  { lift: 74, body: 30, wu: 12, wd: 8, up: true },
] as const;

export function ChartSkeleton({
  label = '正在绘制图表…',
  height = 240,
  className = '',
}: {
  label?: string;
  height?: number | string;
  className?: string;
}) {
  return (
    <div
      role="status"
      aria-live="polite"
      className={`relative flex flex-col justify-between overflow-hidden border border-tdline bg-panel2/25 p-4 ${className}`}
      style={{ height }}
    >
      {/* Faint price gridlines */}
      <div className="pointer-events-none absolute inset-4 flex flex-col justify-between">
        {[0, 1, 2, 3, 4].map((row) => (
          <div key={row} className="border-t border-dashed border-tdline/80" />
        ))}
      </div>

      {/* Ghost K-line silhouette with stepped trend curve */}
      <div className="pointer-events-none relative flex flex-1 items-end justify-between gap-2 px-3 pb-2 pt-3 opacity-55">
        {CHART_GHOST_CANDLES.map((c, idx) => (
          <div key={idx} className="relative flex-1 h-full">
            <div
              className="absolute inset-x-0 mx-auto flex w-full max-w-[10px] flex-col items-center"
              style={{ bottom: `${Math.round(c.lift * 0.68)}%` }}
            >
              <span
                className="w-px opacity-55"
                style={{ height: c.wu, backgroundColor: c.up ? 'var(--up)' : 'var(--down)' }}
              />
              <span
                className="w-full rounded-[1px]"
                style={{
                  height: c.body,
                  backgroundColor: c.up ? 'var(--up-bg)' : 'var(--down-bg)',
                  border: `1px solid ${c.up ? 'color-mix(in srgb, var(--up) 36%, transparent)' : 'color-mix(in srgb, var(--down) 36%, transparent)'}`,
                }}
              />
              <span
                className="w-px opacity-55"
                style={{ height: c.wd, backgroundColor: c.up ? 'var(--up)' : 'var(--down)' }}
              />
            </div>
          </div>
        ))}
      </div>

      {/* Compositor-only silk sweep */}
      <div aria-hidden="true" className="chart-scan-overlay pointer-events-none absolute inset-0" />

      {/* Crisp centered status badge */}
      <div className="pointer-events-none absolute inset-0 flex items-center justify-center">
        <div className="inline-flex items-center gap-2.5 rounded-[2px] border border-line bg-panel px-3.5 py-2 text-[12px] font-medium text-metric">
          <CandlestickPulse size="sm" />
          <span>{label}</span>
        </div>
      </div>

      {/* Bottom axis ticks ghost */}
      <div className="relative flex items-center justify-between gap-6 border-t border-tdline pt-2">
        {[0, 1, 2, 3, 4].map((t) => (
          <span key={t} className="skel h-2 w-10" />
        ))}
      </div>
    </div>
  );
}

function StatusStrip({ label }: { label: string }) {
  return (
    <div className="mb-4 flex items-center gap-2.5 text-[12px] font-medium text-muted">
      <CandlestickPulse size="sm" />
      <span>{label}</span>
    </div>
  );
}

export function LoadingBlock({
  label = '数据加载中…',
  compact = false,
  variant = 'default',
  className = '',
}: {
  label?: string;
  compact?: boolean;
  variant?: LoadingVariant;
  className?: string;
}) {
  if (variant === 'chart') {
    return <ChartSkeleton label={label} height={compact ? 200 : 320} className={className} />;
  }

  if (compact) {
    return (
      <div role="status" aria-live="polite" className={`py-4 space-y-3 ${className}`}>
        <div className="flex items-center gap-2.5 text-[12px] text-muted">
          <CandlestickPulse size="sm" />
          <span>{label}</span>
        </div>
        <div className="space-y-2">
          <div className="flex items-center gap-3">
            <span className="skel h-2.5 w-20" />
            <span className="skel h-2.5 flex-1" />
            <span className="skel h-2.5 w-12" />
          </div>
          <div className="flex items-center gap-3">
            <span className="skel h-2.5 w-16" />
            <span className="skel h-2.5 w-3/5" />
            <span className="skel h-2.5 w-10 ml-auto" />
          </div>
        </div>
      </div>
    );
  }

  if (variant === 'cards') {
    return (
      <div role="status" aria-live="polite" className={`py-3 ${className}`}>
        <StatusStrip label={label} />
        <div className="overflow-hidden border-y border-line">
          <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 -ml-px -mt-px">
            {[0, 1, 2, 3].map((k) => (
              <div key={k} className="space-y-3.5 border-l border-t border-line px-4 py-4">
                <div className="flex items-center justify-between gap-2">
                  <span className="skel h-4 w-20" />
                  <span className="skel h-3.5 w-12" />
                </div>
                <div className="flex items-end justify-between gap-3">
                  <div className="space-y-2">
                    <span className="skel block h-7 w-24" />
                    <span className="skel block h-4 w-14" />
                  </div>
                  <span className="skel h-10 w-24" />
                </div>
                <div className="grid grid-cols-2 gap-2 border-t border-tdline pt-2.5">
                  <span className="skel h-2.5 w-full" />
                  <span className="skel h-2.5 w-full" />
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
    );
  }

  if (variant === 'feed') {
    return (
      <div role="status" aria-live="polite" className={`py-1 ${className}`}>
        <StatusStrip label={label} />
        {/* 5-column KPI ribbon */}
        <div className="mb-5 grid grid-cols-2 divide-y border-y border-tdline py-2.5 sm:grid-cols-5 sm:divide-y-0 sm:divide-x divide-line">
          {[0, 1, 2, 3, 4].map((i) => (
            <div key={i} className={`space-y-2 py-1 ${i === 0 ? 'sm:pr-4' : 'sm:px-4'}`}>
              <span className="skel block h-2.5 w-14" />
              <span className="skel block h-6 w-12" />
            </div>
          ))}
        </div>
        {/* 2-column broadsheet editorial feed */}
        <div className="grid grid-cols-1 gap-6 xl:grid-cols-[minmax(0,1.55fr)_minmax(280px,0.85fr)]">
          <div className="divide-y divide-tdline">
            {[0, 1, 2].map((row) => (
              <div key={row} className="space-y-2.5 py-4 first:pt-0 pl-3.5 border-l-2 border-line">
                <div className="flex items-center gap-2">
                  <span className="skel h-3 w-12" />
                  <span className="skel h-3 w-10" />
                  <span className="skel h-3 w-20" />
                  <span className="skel ml-auto h-3 w-24" />
                </div>
                <span className="skel block h-5 w-4/5" />
                <span className="skel block h-3 w-full" />
                <span className="skel block h-3 w-11/12" />
                <div className="flex gap-2 pt-1">
                  <span className="skel h-5 w-16" />
                  <span className="skel h-5 w-20" />
                  <span className="skel h-5 w-14" />
                </div>
              </div>
            ))}
          </div>
          <div className="space-y-3 border-t border-tdline pt-4 xl:border-t-0 xl:border-l xl:pl-6 xl:pt-0">
            <span className="skel block h-4 w-28" />
            {[86, 68, 56, 42, 34].map((w, idx) => (
              <div key={idx} className="grid grid-cols-[76px_1fr_32px] items-center gap-2.5 py-1">
                <span className="skel h-3 w-full" />
                <span className="skel h-2" style={{ width: `${w}%` }} />
                <span className="skel h-3 w-full" />
              </div>
            ))}
          </div>
        </div>
      </div>
    );
  }

  if (variant === 'table') {
    return (
      <div role="status" aria-live="polite" className={`py-2 ${className}`}>
        <StatusStrip label={label} />
        <div className="border-y border-tdline divide-y divide-tdline">
          <div className="grid grid-cols-[1.4fr_0.8fr_0.8fr_0.7fr_0.9fr] gap-3 py-2">
            {[0, 1, 2, 3, 4].map((c) => (
              <span key={c} className={`skel h-2.5 ${c === 0 ? 'w-14' : 'w-11 ml-auto'}`} />
            ))}
          </div>
          {[0, 1, 2, 3, 4, 5].map((r) => (
            <div key={r} className="grid grid-cols-[1.4fr_0.8fr_0.8fr_0.7fr_0.9fr] items-center gap-3 py-3">
              <div className="space-y-1.5">
                <span className="skel block h-3.5" style={{ width: `${58 + (r % 3) * 12}%` }} />
                <span className="skel block h-2.5 w-16" />
              </div>
              <span className="skel ml-auto h-3.5 w-14" />
              <span className="skel ml-auto h-3.5 w-12" />
              <span className="skel ml-auto h-4 w-11" />
              <span className="skel ml-auto h-3.5 w-16" />
            </div>
          ))}
        </div>
      </div>
    );
  }

  if (variant === 'split') {
    return (
      <div role="status" aria-live="polite" className={`py-1 ${className}`}>
        <StatusStrip label={label} />
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(300px,0.9fr)_minmax(0,1.3fr)]">
          {/* Left tabular column */}
          <div className="divide-y divide-tdline border-y border-tdline">
            {[0, 1, 2, 3, 4, 5].map((r) => (
              <div key={r} className="flex items-center justify-between gap-3 py-3">
                <div className="space-y-1.5 flex-1">
                  <span className="skel block h-3.5" style={{ width: `${46 + (r % 3) * 14}%` }} />
                  <span className="skel block h-2.5 w-24" />
                </div>
                <span className="skel h-4 w-12" />
                <span className="skel h-4 w-14" />
              </div>
            ))}
          </div>
          {/* Right detail + chart silhouette */}
          <div className="space-y-4">
            <div className="flex items-center justify-between gap-3">
              <div className="space-y-2">
                <span className="skel block h-5 w-36" />
                <span className="skel block h-3 w-56" />
              </div>
              <div className="flex gap-2">
                <span className="skel h-7 w-16" />
                <span className="skel h-7 w-14" />
              </div>
            </div>
            <ChartSkeleton label="准备行情结构…" height={230} />
            <div className="grid grid-cols-3 gap-3 border-t border-tdline pt-3">
              <span className="skel h-12 w-full" />
              <span className="skel h-12 w-full" />
              <span className="skel h-12 w-full" />
            </div>
          </div>
        </div>
      </div>
    );
  }

  /* Default structured editorial block */
  return (
    <div role="status" aria-live="polite" className={`py-4 space-y-3.5 ${className}`}>
      <StatusStrip label={label} />
      <div className="space-y-2.5 border-t border-tdline pt-3.5">
        <span className="skel block h-4 w-2/5" />
        <span className="skel block h-3 w-full" />
        <span className="skel block h-3 w-11/12" />
        <span className="skel block h-3 w-3/4" />
      </div>
    </div>
  );
}
