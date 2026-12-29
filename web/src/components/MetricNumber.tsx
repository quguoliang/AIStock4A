import { type CSSProperties } from 'react';
import NumberFlow, { NumberFlowGroup, type Format } from '@number-flow/react';
import { cn } from '../lib/utils';

export type MetricNumberMode = 'number' | 'pct' | 'signed' | 'money' | 'billion' | 'int';

export interface MetricNumberProps {
  value: number | null | undefined;
  digits?: number;
  mode?: MetricNumberMode;
  prefix?: string;
  suffix?: string;
  fallback?: string;
  masked?: boolean;
  maskText?: string;
  format?: Format;
  locales?: Intl.LocalesArgument;
  animated?: boolean;
  willChange?: boolean;
  className?: string;
  style?: CSSProperties;
}

const TRANSFORM_TIMING: EffectTiming = {
  duration: 420,
  easing: 'cubic-bezier(0.22, 1, 0.36, 1)',
};

const OPACITY_TIMING: EffectTiming = {
  duration: 220,
  easing: 'ease-out',
};

function normalizeZero(raw: number, fractionDigits: number): number {
  if (Object.is(raw, -0) || raw === 0) return 0;
  const factor = 10 ** Math.max(0, fractionDigits);
  const rounded = Math.round(raw * factor) / factor;
  if (Object.is(rounded, -0) || rounded === 0) return 0;
  return raw;
}

export function MetricNumber({
  value,
  digits = 2,
  mode = 'number',
  prefix,
  suffix,
  fallback = '—',
  masked = false,
  maskText = '****',
  format,
  locales = 'zh-CN',
  animated = true,
  willChange = false,
  className,
  style,
}: MetricNumberProps) {
  if (masked) {
    return (
      <span
        data-metric-number="true"
        className={cn('inline-block align-baseline font-sans tabular-nums', className)}
        style={{ fontVariantNumeric: 'tabular-nums lining-nums', ...style }}
      >
        {maskText}
      </span>
    );
  }

  if (value == null || !Number.isFinite(Number(value))) {
    return (
      <span
        data-metric-number="true"
        className={cn('inline-block align-baseline font-sans tabular-nums', className)}
        style={{ fontVariantNumeric: 'tabular-nums lining-nums', ...style }}
      >
        {fallback}
      </span>
    );
  }

  const raw = Number(value);
  const safeDigits = Math.max(0, Math.min(6, Math.floor(digits)));

  let displayValue = raw;
  let resolvedPrefix = prefix;
  let resolvedSuffix = suffix;
  let baseFormat: Format;

  switch (mode) {
    case 'int':
      displayValue = normalizeZero(raw, 0);
      baseFormat = {
        minimumFractionDigits: 0,
        maximumFractionDigits: 0,
        useGrouping: true,
      };
      break;
    case 'pct':
      displayValue = normalizeZero(raw, safeDigits);
      resolvedSuffix = suffix ?? '%';
      baseFormat = {
        minimumFractionDigits: safeDigits,
        maximumFractionDigits: safeDigits,
        signDisplay: 'exceptZero',
        useGrouping: false,
      };
      break;
    case 'signed':
      displayValue = normalizeZero(raw, safeDigits);
      baseFormat = {
        minimumFractionDigits: safeDigits,
        maximumFractionDigits: safeDigits,
        signDisplay: 'exceptZero',
        useGrouping: true,
      };
      break;
    case 'money':
      displayValue = normalizeZero(raw, 2);
      resolvedPrefix = prefix ?? '¥';
      baseFormat = {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
        useGrouping: true,
      };
      break;
    case 'billion':
      displayValue = normalizeZero(raw / 1e8, 2);
      resolvedSuffix = suffix ?? '亿';
      baseFormat = {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
        signDisplay: 'always',
        useGrouping: false,
      };
      break;
    case 'number':
    default:
      displayValue = normalizeZero(raw, safeDigits);
      baseFormat = {
        minimumFractionDigits: safeDigits,
        maximumFractionDigits: safeDigits,
        useGrouping: false,
      };
      break;
  }

  const mergedFormat: Format = format ? { ...baseFormat, ...format } : baseFormat;

  return (
    <span
      data-metric-number="true"
      className={cn('inline-block align-baseline font-sans tabular-nums', className)}
      style={{ fontVariantNumeric: 'tabular-nums lining-nums', ...style }}
    >
      <NumberFlow
        value={displayValue}
        locales={locales}
        format={mergedFormat}
        prefix={resolvedPrefix}
        suffix={resolvedSuffix}
        animated={animated}
        willChange={willChange}
        respectMotionPreference={true}
        transformTiming={TRANSFORM_TIMING}
        spinTiming={TRANSFORM_TIMING}
        opacityTiming={OPACITY_TIMING}
      />
    </span>
  );
}

export { NumberFlowGroup as MetricNumberGroup };
