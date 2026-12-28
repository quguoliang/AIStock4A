export type IndicatorType = 'VOL' | 'MACD' | 'KDJ' | 'RSI' | 'BOLL';
export type SortOrder = 'desc' | 'asc';
export interface SortRule {
  key: string;
  order: SortOrder;
}

export function boardOf(code?: string): '主板' | '创业板' | '科创板' | '北交所' | '其他' {
  const c = String(code || '').toLowerCase();
  if (/^sh68[89]/.test(c)) return '科创板';
  if (/^sz30/.test(c)) return '创业板';
  if (/^(bj|sh8|sz8)/.test(c)) return '北交所';
  if (/^(sh(60|900)|sz(00|200))/.test(c)) return '主板';
  return '其他';
}

export function applySortClick(sorts: SortRule[], key: string): SortRule[] {
  const idx = sorts.findIndex((s) => s.key === key);
  if (idx < 0) return [...sorts, { key, order: 'desc' }];
  if (sorts[idx].order === 'desc') {
    return sorts.map((s, i) => (i === idx ? { ...s, order: 'asc' } : s));
  }
  return sorts.filter((_, i) => i !== idx);
}

export function multiSort<T extends Record<string, unknown>>(rows: T[], sorts: SortRule[]): T[] {
  if (!sorts.length) return rows.slice();
  return rows.slice().sort((a, b) => {
    for (const { key, order } of sorts) {
      const av = a[key];
      const bv = b[key];
      const na = av == null || av === '' || (typeof av === 'number' && Number.isNaN(av));
      const nb = bv == null || bv === '' || (typeof bv === 'number' && Number.isNaN(bv));
      if (na && nb) continue;
      if (na) return 1;
      if (nb) return -1;
      const dir = order === 'asc' ? 1 : -1;
      const numA = typeof av === 'number' ? av : Number(av);
      const numB = typeof bv === 'number' ? bv : Number(bv);
      if (Number.isFinite(numA) && Number.isFinite(numB)) {
        const diff = numA - numB;
        if (diff !== 0) return diff * dir;
      } else {
        const cmp = String(av).localeCompare(String(bv), 'zh');
        if (cmp !== 0) return cmp * dir;
      }
    }
    return 0;
  });
}

function ema(values: number[], n: number): number[] {
  if (!values.length) return [];
  let v = values[0];
  return values.map((x) => {
    v += ((x - v) * 2) / (n + 1);
    return v;
  });
}

export function calcMACD(closes: number[]) {
  const slow = ema(closes, 26);
  const fast = ema(closes, 12);
  const DIF = fast.map((v, i) => v - slow[i]);
  const DEA = ema(DIF, 9);
  const MACD = DIF.map((v, i) => 2 * (v - DEA[i]));
  return { DIF, DEA, MACD };
}

export function calcKDJ(bars: [number, number, number, number, number?][]) {
  const K: (number | null)[] = [];
  const D: (number | null)[] = [];
  const J: (number | null)[] = [];
  let k = 50;
  let d = 50;
  bars.forEach((bar, i) => {
    if (i < 8) {
      K.push(null);
      D.push(null);
      J.push(null);
      return;
    }
    const win = bars.slice(i - 8, i + 1);
    const high = Math.max(...win.map((b) => b[3]));
    const low = Math.min(...win.map((b) => b[2]));
    const rsv = high === low ? 50 : ((bar[1] - low) * 100) / (high - low);
    k = (2 * k + rsv) / 3;
    d = (2 * d + k) / 3;
    K.push(k);
    D.push(d);
    J.push(3 * k - 2 * d);
  });
  return { K, D, J };
}

export function calcRSI(closes: number[]) {
  const run = (n: number): (number | null)[] => {
    let gain = 0;
    let total = 0;
    return closes.map((v, i) => {
      if (i === 0) return null;
      const delta = v - closes[i - 1];
      gain = (i <= n ? gain : (gain * (n - 1)) / n) + Math.max(delta, 0);
      total = (i <= n ? total : (total * (n - 1)) / n) + Math.abs(delta);
      return i < n || !total ? null : (gain * 100) / total;
    });
  };
  return { RSI6: run(6), RSI12: run(12), RSI24: run(24) };
}

export function calcBOLL(closes: number[]) {
  const MID: (number | null)[] = [];
  const UP: (number | null)[] = [];
  const LOW: (number | null)[] = [];
  closes.forEach((_, i) => {
    if (i < 19) {
      MID.push(null);
      UP.push(null);
      LOW.push(null);
      return;
    }
    const sample = closes.slice(i - 19, i + 1);
    const mean = sample.reduce((a, b) => a + b, 0) / 20;
    const width = 2 * Math.sqrt(sample.reduce((a, b) => a + (b - mean) ** 2, 0) / 20);
    MID.push(mean);
    UP.push(mean + width);
    LOW.push(mean - width);
  });
  return { MID, UP, LOW };
}

export function calcMA(closes: number[], n: number): (number | null)[] {
  let sum = 0;
  return closes.map((v, i) => {
    sum += v;
    if (i >= n) sum -= closes[i - n];
    return i < n - 1 ? null : sum / n;
  });
}
