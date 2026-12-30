import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type ComponentProps,
} from 'react';
import { cn } from '../../lib/utils';

export interface HexagonBackgroundProps extends ComponentProps<'div'> {
  hexagonProps?: ComponentProps<'div'>;
  hexagonSize?: number;
  hexagonMargin?: number;
  tone?: 'paper' | 'subtle' | 'accent';
  fade?: 'radial' | 'edges' | 'bottom' | 'none';
  interactive?: boolean;
}

const MAX_HEX_CELLS = 420;

const TONE_VARS: Record<NonNullable<HexagonBackgroundProps['tone']>, CSSProperties> = {
  subtle: {
    ['--hex-cell-fill' as string]: 'var(--hex-fill)',
    ['--hex-cell-hover' as string]: 'var(--hex-hover)',
  },
  paper: {
    ['--hex-cell-fill' as string]: 'var(--hex-fill-paper)',
    ['--hex-cell-hover' as string]: 'var(--hex-hover-paper)',
  },
  accent: {
    ['--hex-cell-fill' as string]: 'var(--hex-fill-accent)',
    ['--hex-cell-hover' as string]: 'var(--hex-hover-accent)',
  },
};

function getFadeMask(fade: NonNullable<HexagonBackgroundProps['fade']>): string | undefined {
  switch (fade) {
    case 'radial':
      return 'radial-gradient(circle at 50% 45%, rgba(0, 0, 0, 0.96) 24%, rgba(0, 0, 0, 0.36) 66%, transparent 100%)';
    case 'edges':
      return 'radial-gradient(ellipse 94% 88% at 50% 50%, rgba(0, 0, 0, 0.95) 42%, rgba(0, 0, 0, 0.44) 76%, transparent 100%)';
    case 'bottom':
      return 'linear-gradient(180deg, rgba(0, 0, 0, 0.92) 0%, rgba(0, 0, 0, 0.5) 64%, transparent 100%)';
    case 'none':
    default:
      return undefined;
  }
}

export function HexagonBackground({
  className,
  style,
  children,
  hexagonProps,
  hexagonSize = 64,
  hexagonMargin = 2,
  tone = 'subtle',
  fade = 'edges',
  interactive = false,
  ...rest
}: HexagonBackgroundProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const [box, setBox] = useState<{ width: number; height: number }>({ width: 0, height: 0 });
  const [hoverState, setHoverState] = useState<{
    activeKey: string | null;
    nearKeys: ReadonlySet<string>;
    pointer: { x: number; y: number } | null;
  }>({ activeKey: null, nearKeys: new Set(), pointer: null });

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const updateSize = () => {
      const rect = el.getBoundingClientRect();
      const w = Math.round(rect.width);
      const h = Math.round(rect.height);
      setBox((prev) => (prev.width === w && prev.height === h ? prev : { width: w, height: h }));
    };

    updateSize();

    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', updateSize, { passive: true });
      return () => window.removeEventListener('resize', updateSize);
    }

    const ro = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const w = Math.round(entry.contentRect.width);
        const h = Math.round(entry.contentRect.height);
        setBox((prev) => (prev.width === w && prev.height === h ? prev : { width: w, height: h }));
      }
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const grid = useMemo(() => {
    if (box.width <= 0 || box.height <= 0) {
      return { cols: 0, rows: 0, hexW: hexagonSize, hexH: Math.round(hexagonSize * 1.15), stepX: 0, stepY: 0 };
    }

    const baseSize = Math.max(24, hexagonSize);
    const margin = Math.max(1, hexagonMargin);
    let hexW = baseSize;
    let hexH = Math.round(hexW * 1.15);
    let stepX = hexW + margin;
    let stepY = hexH * 0.75 + margin;
    let cols = Math.ceil(box.width / stepX) + 2;
    let rows = Math.ceil(box.height / stepY) + 2;

    if (rows * cols > MAX_HEX_CELLS) {
      const scale = Math.sqrt((rows * cols) / MAX_HEX_CELLS);
      hexW = Math.ceil(baseSize * scale);
      hexH = Math.round(hexW * 1.15);
      stepX = hexW + margin;
      stepY = hexH * 0.75 + margin;
      cols = Math.max(1, Math.ceil(box.width / stepX) + 2);
      rows = Math.max(1, Math.ceil(box.height / stepY) + 2);
      while (rows * cols > MAX_HEX_CELLS && hexW < 10000) {
        hexW = Math.ceil(hexW * 1.08) + 1;
        hexH = Math.round(hexW * 1.15);
        stepX = hexW + margin;
        stepY = hexH * 0.75 + margin;
        cols = Math.max(1, Math.ceil(box.width / stepX) + 2);
        rows = Math.max(1, Math.ceil(box.height / stepY) + 2);
      }
      rows = Math.max(1, Math.min(rows, Math.floor(MAX_HEX_CELLS / cols)));
    }

    return { cols, rows, hexW, hexH, stepX, stepY };
  }, [box.width, box.height, hexagonSize, hexagonMargin]);

  useEffect(() => {
    const prefersReduced =
      typeof window !== 'undefined' &&
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (!interactive || prefersReduced || grid.rows <= 0 || grid.cols <= 0) {
      setHoverState((prev) =>
        prev.activeKey === null && prev.pointer === null && prev.nearKeys.size === 0
          ? prev
          : { activeKey: null, nearKeys: new Set(), pointer: null },
      );
      return;
    }

    const el = containerRef.current;
    const host = el?.parentElement ?? el;
    if (!el || !host) return;

    const { cols, rows, hexW, hexH, stepX, stepY } = grid;
    const top0 = -hexH * 0.25;
    let rafId: number | null = null;
    let pendingEvent: PointerEvent | null = null;

    const processPointer = (e: PointerEvent) => {
      const rect = el.getBoundingClientRect();
      const px = e.clientX - rect.left;
      const py = e.clientY - rect.top;
      if (px < 0 || py < 0 || px > rect.width || py > rect.height) {
        setHoverState((prev) =>
          prev.activeKey === null && prev.pointer === null && prev.nearKeys.size === 0
            ? prev
            : { activeKey: null, nearKeys: new Set(), pointer: null },
        );
        return;
      }

      const rApprox = Math.round((py - top0 - hexH * 0.5) / stepY);
      let bestKey: string | null = null;
      let bestDist = Infinity;
      const near = new Set<string>();

      for (let r = Math.max(0, rApprox - 2); r <= Math.min(rows - 1, rApprox + 2); r += 1) {
        const rowOffsetX = (r % 2 === 1 ? stepX * 0.5 : 0) - stepX * 0.5;
        const cApprox = Math.round((px - rowOffsetX - hexW * 0.5) / stepX);
        for (let c = Math.max(0, cApprox - 2); c <= Math.min(cols - 1, cApprox + 2); c += 1) {
          const cx = rowOffsetX + c * stepX + hexW * 0.5;
          const cy = top0 + r * stepY + hexH * 0.5;
          const dx = (px - cx) / (hexW * 0.5);
          const dy = (py - cy) / (hexH * 0.5);
          const d2 = dx * dx + dy * dy;
          const key = `${r}-${c}`;
          if (d2 <= 1.1 && d2 < bestDist) {
            bestDist = d2;
            bestKey = key;
          }
          if (d2 <= 4.4) {
            near.add(key);
          }
        }
      }
      if (bestKey) near.delete(bestKey);

      const qx = Math.round(px);
      const qy = Math.round(py);
      setHoverState((prev) => {
        if (
          prev.activeKey === bestKey &&
          prev.pointer &&
          Math.abs(prev.pointer.x - qx) < 4 &&
          Math.abs(prev.pointer.y - qy) < 4 &&
          prev.nearKeys.size === near.size
        ) {
          let same = true;
          for (const k of near) {
            if (!prev.nearKeys.has(k)) {
              same = false;
              break;
            }
          }
          if (same) return prev;
        }
        return { activeKey: bestKey, nearKeys: near, pointer: { x: qx, y: qy } };
      });
    };

    const onPointerMove = (e: PointerEvent) => {
      if (typeof window === 'undefined' || typeof window.requestAnimationFrame !== 'function') {
        processPointer(e);
        return;
      }
      pendingEvent = e;
      if (rafId != null) return;
      rafId = window.requestAnimationFrame(() => {
        rafId = null;
        if (pendingEvent) {
          const ev = pendingEvent;
          pendingEvent = null;
          processPointer(ev);
        }
      });
    };

    const onPointerLeave = () => {
      pendingEvent = null;
      if (rafId != null && typeof window !== 'undefined' && typeof window.cancelAnimationFrame === 'function') {
        window.cancelAnimationFrame(rafId);
        rafId = null;
      }
      setHoverState((prev) =>
        prev.activeKey === null && prev.pointer === null && prev.nearKeys.size === 0
          ? prev
          : { activeKey: null, nearKeys: new Set(), pointer: null },
      );
    };

    host.addEventListener('pointermove', onPointerMove, { passive: true });
    host.addEventListener('pointerleave', onPointerLeave, { passive: true });
    return () => {
      pendingEvent = null;
      if (rafId != null && typeof window !== 'undefined' && typeof window.cancelAnimationFrame === 'function') {
        window.cancelAnimationFrame(rafId);
      }
      host.removeEventListener('pointermove', onPointerMove);
      host.removeEventListener('pointerleave', onPointerLeave);
    };
  }, [interactive, grid]);

  const maskImage = getFadeMask(fade);
  const { className: hexClassName, style: hexStyle, ...restHexProps } = hexagonProps ?? {};

  return (
    <div
      ref={containerRef}
      aria-hidden="true"
      data-hexagon-bg="true"
      className={cn(
        'pointer-events-none absolute inset-0 z-0 overflow-hidden select-none',
        className,
      )}
      style={{
        ...TONE_VARS[tone],
        ...(maskImage ? { maskImage, WebkitMaskImage: maskImage } : undefined),
        ...style,
      }}
      {...rest}
    >
      {grid.rows > 0 && grid.cols > 0 && (
        <div
          className="relative h-full w-full"
          style={{ marginTop: -Math.round(grid.hexH * 0.25) }}
        >
          {Array.from({ length: grid.rows }).map((_, rowIdx) => {
            const rowOffsetX =
              (rowIdx % 2 === 1 ? grid.stepX * 0.5 : 0) - grid.stepX * 0.5;
            return (
              <div
                key={rowIdx}
                className="flex"
                style={{
                  marginLeft: rowOffsetX,
                  marginTop: rowIdx === 0 ? 0 : -(grid.hexH * 0.25) + Math.max(1, hexagonMargin),
                  gap: Math.max(1, hexagonMargin),
                }}
              >
                {Array.from({ length: grid.cols }).map((__, colIdx) => {
                  const key = `${rowIdx}-${colIdx}`;
                  const active = interactive && hoverState.activeKey === key;
                  const near = interactive && !active && hoverState.nearKeys.has(key);
                  return (
                    <div
                      key={colIdx}
                      data-hex-active={active ? 'true' : undefined}
                      data-hex-near={near ? 'true' : undefined}
                      className={cn('hexagon-cell shrink-0', hexClassName)}
                      style={{
                        width: grid.hexW,
                        height: grid.hexH,
                        ...hexStyle,
                      }}
                      {...restHexProps}
                    />
                  );
                })}
              </div>
            );
          })}
        </div>
      )}
      {interactive && hoverState.pointer && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 transition-opacity duration-300"
          style={{
            background: `radial-gradient(200px circle at ${hoverState.pointer.x}px ${hoverState.pointer.y}px, var(--hex-halo), transparent 72%)`,
          }}
        />
      )}
      {children}
    </div>
  );
}
