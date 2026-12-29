export const LIVE_BAR_STORAGE_KEY = 'astock_kline_live_bar';

export function isCnTradingHours(now: Date = new Date()): boolean {
  const ms = now.getTime();
  if (!Number.isFinite(ms)) return false;
  const cn = new Date(ms + 8 * 3600_000);
  const day = cn.getUTCDay();
  if (day === 0 || day === 6) return false;
  const mins = cn.getUTCHours() * 60 + cn.getUTCMinutes();
  return (mins >= 9 * 60 + 30 && mins <= 11 * 60 + 30) || (mins >= 13 * 60 && mins < 15 * 60);
}

export function shouldRequestLiveBar({
  code,
  period,
  fq,
  liveBar,
}: {
  code: string;
  period: string;
  fq: string;
  liveBar: boolean;
}): boolean {
  return Boolean(code) && period === 'day' && !/^pt/i.test(code) && fq !== 'hfq' && liveBar;
}

export function buildChartQueryUrl(
  code: string,
  period: string,
  fq: string,
  wantLive: boolean,
): string {
  return `/api/chart/${encodeURIComponent(code)}?period=${period}&fq=${fq}${wantLive ? '&live=1' : ''}`;
}

export function shouldAutoRefreshLive({
  wantLive,
  tradingHours,
  sessionState,
  now,
}: {
  wantLive: boolean;
  tradingHours?: boolean;
  sessionState?: string;
  now?: Date;
}): boolean {
  if (!wantLive || sessionState === '休市' || sessionState === '盘后') return false;
  if (tradingHours === true) return true;
  if (tradingHours === false && sessionState !== '盘前' && sessionState !== '午休') return false;
  return isCnTradingHours(now);
}

export function readLiveBarPref(): boolean {
  try {
    if (typeof localStorage === 'undefined') return true;
    const raw = localStorage.getItem(LIVE_BAR_STORAGE_KEY);
    if (raw === '0' || raw === 'false') return false;
    if (raw === '1' || raw === 'true') return true;
    return true;
  } catch {
    return true;
  }
}

export function writeLiveBarPref(val: boolean): void {
  try {
    if (typeof localStorage === 'undefined') return;
    localStorage.setItem(LIVE_BAR_STORAGE_KEY, val ? '1' : '0');
  } catch {
    // Ignore storage restrictions
  }
}
