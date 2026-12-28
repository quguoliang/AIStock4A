export function fmtNum(v: number | null | undefined, digits = 2): string {
  if (v == null || !Number.isFinite(Number(v))) return '—';
  return Number(v).toFixed(digits);
}

export function fmtLocale(v: number | null | undefined, digits = 2): string {
  if (v == null || !Number.isFinite(Number(v))) return '—';
  return Number(v).toLocaleString('zh-CN', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

export function fmtPct(v: number | null | undefined, digits = 2): string {
  if (v == null || !Number.isFinite(Number(v))) return '—';
  const n = Number(v);
  return `${n > 0 ? '+' : ''}${n.toFixed(digits)}%`;
}

export function fmtSigned(v: number | null | undefined, digits = 2): string {
  if (v == null || !Number.isFinite(Number(v))) return '—';
  const n = Number(v);
  return `${n > 0 ? '+' : ''}${fmtLocale(n, digits)}`;
}

export function fmtMoney(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(Number(v))) return '—';
  return `¥${fmtLocale(v, 2)}`;
}

export function fmtBillion(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(Number(v))) return '—';
  const n = Number(v) / 1e8;
  return `${n >= 0 ? '+' : ''}${n.toFixed(2)}亿`;
}

export function dirClass(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(Number(v)) || Number(v) === 0) return 'text-muted';
  return Number(v) > 0 ? 'text-up' : 'text-down';
}

export function shortDate(day?: string | null): string {
  if (!day) return '—';
  return day.slice(5).replace('-', '/');
}

export function shortDateTime(iso?: string | null): string {
  if (!iso) return '—';
  return iso.slice(0, 16).replace('T', ' ');
}

export function stageNum(stage?: number | null, sub?: string | null): 1 | 2 | 3 | 4 | 0 {
  if (stage && stage >= 1 && stage <= 4) return stage as 1 | 2 | 3 | 4;
  if (sub && /^S[1-4]/.test(sub)) return Number(sub[1]) as 1 | 2 | 3 | 4;
  return 0;
}

export interface StagePosAdvice {
  stage: 1 | 2 | 3 | 4;
  pct: string;
  act: string;
  summary: string;
}

export const STAGE_POSITIONS: Record<1 | 2 | 3 | 4, StagePosAdvice> = {
  1: { stage: 1, pct: '20–40%', act: '试探布局 / 控仓观察', summary: '筑底试探' },
  2: { stage: 2, pct: '60–80%', act: '顺势持仓 / 突破加仓', summary: '顺势偏多' },
  3: { stage: 3, pct: '30–50%', act: '逢高减仓 / 收紧止损', summary: '高位防震' },
  4: { stage: 4, pct: '0–20%', act: '空仓防守 / 严控回撤', summary: '防守为主' },
};

export function stagePosAdvice(stage?: number | null): StagePosAdvice {
  const s = stageNum(stage);
  return STAGE_POSITIONS[s === 0 ? 4 : s];
}

export function parseStockCode(raw: string): string {
  const s = raw.trim();
  if (/^(sh|sz|bj)\d{6}$/i.test(s)) return s.toLowerCase();
  if (/^\d{6}$/.test(s)) {
    if (/^(92|8|4)/.test(s)) return `bj${s}`;
    return `${/^[659]/.test(s) ? 'sh' : 'sz'}${s}`;
  }
  return '';
}

export function safeExternalUrl(url?: string | null): string | null {
  if (!url) return null;
  const s = url.trim();
  return /^https?:\/\//i.test(s) ? s : null;
}
