import { useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import gsap from 'gsap';
import { useGSAP } from '@gsap/react';

gsap.registerPlugin(useGSAP);

export interface ShuffleProps {
  text: string;
  className?: string;
  style?: CSSProperties;
  shuffleDirection?: 'left' | 'right' | 'up' | 'down';
  duration?: number;
  maxDelay?: number;
  ease?: string;
  threshold?: number;
  rootMargin?: string;
  tag?: 'h1' | 'h2' | 'h3' | 'h4' | 'h5' | 'h6' | 'p' | 'span' | 'div';
  textAlign?: 'left' | 'center' | 'right';
  shuffleTimes?: number;
  animationMode?: 'evenodd' | 'odd' | 'even' | 'sequence' | 'random';
  loop?: boolean;
  loopDelay?: number;
  stagger?: number;
  scrambleCharset?: string;
  colorFrom?: string;
  colorTo?: string;
  triggerOnce?: boolean;
  respectReducedMotion?: boolean;
  triggerOnHover?: boolean;
  triggerKey?: string | number;
  onShuffleComplete?: () => void;
}

const CJK_OR_FULLWIDTH_RE = /[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]/;
const DIGIT_POOL = '0123456789';
const UPPER_POOL = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ';
const LOWER_POOL = 'abcdefghijklmnopqrstuvwxyz';

function pickScrambleChar(ch: string, charset: string, step: number, index: number): string {
  if (CJK_OR_FULLWIDTH_RE.test(ch)) return ch;
  if (!/[A-Za-z0-9]/.test(ch)) return ch;
  const pool = charset
    ? charset
    : /[0-9]/.test(ch)
      ? DIGIT_POOL
      : /[A-Z]/.test(ch)
        ? UPPER_POOL
        : LOWER_POOL;
  if (!pool.length) return ch;
  const idx = Math.abs(step * 7 + index * 13) % pool.length;
  return pool[idx] ?? ch;
}

function getStaggerOffset(
  idx: number,
  total: number,
  mode: NonNullable<ShuffleProps['animationMode']>,
  stagger: number,
  maxDelay: number,
): number {
  const base = (() => {
    switch (mode) {
      case 'evenodd':
        return (idx % 2 === 0 ? Math.floor(idx / 2) : Math.ceil(total / 2) + Math.floor(idx / 2)) * stagger;
      case 'odd':
        return (idx % 2 === 1 ? Math.floor(idx / 2) : Math.ceil(total / 2) + Math.floor(idx / 2)) * stagger;
      case 'even':
        return (idx % 2 === 0 ? Math.floor(idx / 2) : Math.floor(idx / 2) + 0.5) * stagger;
      case 'random':
        return (((idx * 37 + 11) % Math.max(1, total)) * stagger) * 0.65;
      case 'sequence':
      default:
        return idx * stagger;
    }
  })();
  return maxDelay > 0 ? Math.min(base, maxDelay) : base;
}

export function Shuffle({
  text,
  className,
  style,
  shuffleDirection = 'up',
  duration = 0.32,
  maxDelay = 0,
  ease = 'power3.out',
  threshold,
  rootMargin,
  tag = 'span',
  textAlign,
  shuffleTimes = 1,
  animationMode = 'sequence',
  loop = false,
  loopDelay = 0,
  stagger = 0.024,
  scrambleCharset = '',
  colorFrom,
  colorTo,
  triggerOnce = true,
  respectReducedMotion = true,
  triggerOnHover = false,
  triggerKey,
  onShuffleComplete,
}: ShuffleProps) {
  void threshold;
  void rootMargin;
  void triggerOnce;

  const containerRef = useRef<HTMLElement | null>(null);
  const onCompleteRef = useRef(onShuffleComplete);
  onCompleteRef.current = onShuffleComplete;

  const [hoverNonce, setHoverNonce] = useState(0);
  const [prefersReducedMotion, setPrefersReducedMotion] = useState<boolean>(() => {
    if (typeof window === 'undefined' || !window.matchMedia) return false;
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  });

  useEffect(() => {
    if (typeof window === 'undefined' || !window.matchMedia) return;
    const mql = window.matchMedia('(prefers-reduced-motion: reduce)');
    const onChange = () => setPrefersReducedMotion(mql.matches);
    onChange();
    if (typeof mql.addEventListener === 'function') {
      mql.addEventListener('change', onChange);
      return () => mql.removeEventListener('change', onChange);
    }
    return undefined;
  }, []);

  const reduced = respectReducedMotion && prefersReducedMotion;
  const chars = useMemo(() => Array.from(text), [text]);

  useGSAP(
    () => {
      const root = containerRef.current;
      if (!root) return;

      const glyphs = Array.from(root.querySelectorAll<HTMLElement>('[data-shuffle-glyph="true"]'));
      if (!glyphs.length) return;

      const restoreAll = () => {
        for (const el of glyphs) {
          const orig = el.dataset.origChar;
          if (orig !== undefined) el.textContent = orig;
          gsap.set(el, { clearProps: 'transform,color' });
          if (el.style) el.style.willChange = '';
          const parent = el.parentElement as HTMLElement | null;
          if (parent?.style) parent.style.clipPath = '';
        }
      };

      if (reduced) {
        restoreAll();
        return;
      }

      for (const el of glyphs) {
        if (el.style) el.style.willChange = 'transform';
        const parent = el.parentElement as HTMLElement | null;
        if (parent?.style) parent.style.clipPath = 'inset(0)';
      }

      const axisProp =
        shuffleDirection === 'left' || shuffleDirection === 'right' ? 'xPercent' : 'yPercent';
      const axisFrom =
        shuffleDirection === 'up' || shuffleDirection === 'left' ? 105 : -105;

      const tl = gsap.timeline({
        repeat: loop ? -1 : 0,
        repeatDelay: loop ? Math.max(0.2, loopDelay) : 0,
        onComplete: () => {
          restoreAll();
          onCompleteRef.current?.();
        },
      });

      const total = glyphs.length;
      const clampedDuration = Math.max(0.14, duration);
      const cycles = Math.max(0, Math.min(4, Math.floor(shuffleTimes)));

      glyphs.forEach((el, idx) => {
        const orig = el.dataset.origChar ?? el.textContent ?? '';
        el.textContent = orig;
        const offset = getStaggerOffset(idx, total, animationMode, stagger, maxDelay);
        const canScramble = cycles > 0 && /[A-Za-z0-9]/.test(orig) && !CJK_OR_FULLWIDTH_RE.test(orig);
        let lastStep = -1;

        const fromVars: gsap.TweenVars = {
          [axisProp]: axisFrom,
          ...(colorFrom ? { color: colorFrom } : {}),
        };
        const toVars: gsap.TweenVars = {
          [axisProp]: 0,
          duration: clampedDuration,
          ease,
          ...(colorTo ? { color: colorTo } : colorFrom ? { clearProps: 'color' } : {}),
          onUpdate: canScramble
            ? function onTweenUpdate(this: gsap.core.Tween) {
                const p = this.progress();
                if (p >= 0.78) {
                  if (el.textContent !== orig) el.textContent = orig;
                  return;
                }
                const step = Math.floor(p * (cycles * 2 + 1));
                if (step !== lastStep) {
                  lastStep = step;
                  el.textContent = pickScrambleChar(orig, scrambleCharset, step, idx);
                }
              }
            : undefined,
          onComplete: () => {
            if (el.textContent !== orig) el.textContent = orig;
            gsap.set(el, { clearProps: 'transform,color' });
          },
        };

        tl.fromTo(el, fromVars, toVars, offset);
      });

      return () => {
        tl.kill();
        restoreAll();
      };
    },
    {
      scope: containerRef,
      revertOnUpdate: true,
      dependencies: [
        text,
        triggerKey,
        hoverNonce,
        reduced,
        shuffleDirection,
        duration,
        maxDelay,
        ease,
        shuffleTimes,
        animationMode,
        loop,
        loopDelay,
        stagger,
        scrambleCharset,
        colorFrom,
        colorTo,
      ],
    },
  );

  const Tag = tag;
  const mergedStyle: CSSProperties | undefined = textAlign
    ? { textAlign, ...style }
    : style;

  const setRef = (node: HTMLElement | null) => {
    containerRef.current = node;
  };

  return (
    <Tag
      ref={setRef as never}
      data-shuffle="true"
      aria-label={text}
      className={className}
      style={mergedStyle}
      onMouseEnter={triggerOnHover ? () => setHoverNonce((n) => n + 1) : undefined}
    >
      {reduced
        ? text
        : chars.map((ch, idx) =>
            ch === ' ' ? (
              <span key={idx} aria-hidden="true" className="whitespace-pre">
                {' '}
              </span>
            ) : (
              <span
                key={idx}
                aria-hidden="true"
                className="inline-block align-baseline"
              >
                <span
                  data-shuffle-glyph="true"
                  data-orig-char={ch}
                  className="inline-block align-baseline"
                >
                  {ch}
                </span>
              </span>
            ),
          )}
    </Tag>
  );
}

export { Shuffle as ShuffleText };
