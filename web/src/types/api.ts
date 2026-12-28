export type ThemeMode = 'light' | 'dark';

export type NavTabId =
  | 'market'
  | 'radar'
  | 'sector'
  | 'industry'
  | 'focus'
  | 'moves'
  | 'dragon'
  | 'holdings'
  | 'risk'
  | 'lab'
  | 'news'
  | 'rumors'
  | 'hithink';

export const NATIVE_TABS: ReadonlySet<NavTabId> = new Set(['market', 'industry', 'lab', 'risk']);

export interface AuthUser {
  username: string;
  role?: string;
}

export interface StoredAuth {
  access_token: string;
  refresh_token?: string;
  user?: AuthUser | null;
  saved_at?: number;
}

export interface HealthData {
  ok?: boolean;
  auth_enabled?: boolean;
  auth_required?: boolean;
  allow_register?: boolean;
  boot_at?: string;
  stale?: boolean;
  code_file?: string;
  snapshot?: boolean;
}

/* ---------- Market Overview ---------- */
export interface MarketIndex {
  code: string;
  name: string;
  price?: number | null;
  chg?: number | null;
  stage?: number;
  sub?: string;
  sub_confirmed?: string;
  stage_name?: string;
  dev250?: number | null;
  slope_5w?: number | null;
  rs60?: number | null;
  dist52?: number | null;
  no_data?: boolean;
}

export interface MarketSentiment {
  status?: string;
  date?: string;
  up?: number;
  flat?: number;
  down?: number;
  total?: number;
  up_ratio?: number;
  down_ratio?: number;
  updown_ratio?: number;
  limit_up?: number;
  limit_down?: number;
}

export interface StageDistItem {
  stage: number;
  name: string;
  count: number;
}

export interface MarketData {
  date?: string;
  generated_at?: string;
  indices: MarketIndex[];
  sentiment?: MarketSentiment;
  distribution?: StageDistItem[];
  coverage?: {
    sectors_current?: number;
    quotes_current?: number;
    sectors_total?: number;
  };
  s2_list?: string[];
  health?: {
    expected?: string;
    ok?: boolean;
    status?: string;
    summary?: string;
    issues?: string[];
    lines?: string[];
  };
}

export interface ChartResponse {
  code: string;
  name?: string;
  dates: string[];
  bars: [number, number, number, number, number][];
}

export interface WatchItem {
  code: string;
  name?: string;
  price?: number | null;
  chg?: number | null;
  stage?: number;
  sub?: string;
  sub_confirmed?: string;
  dist52?: number | null;
  rs60?: number | null;
  pivot?: number | null;
  pending?: boolean;
  alert?: { type: string; date?: string; pivot?: number };
  last_signal?: { type: string; date?: string; pivot?: number };
}

export interface FlowRow {
  bk: string;
  name: string;
  chg?: number | null;
  main?: number | null;
  main_pct?: number | null;
  stage?: number | null;
  approx?: boolean;
  code?: string | null;
  local_name?: string | null;
  match?: string;
  via?: string;
}

export interface FlowResponse {
  rows: FlowRow[];
  source?: string;
  asof?: string;
  stale?: boolean;
  note?: string;
}

export interface FlowHistoryDay {
  date: string;
  chg?: number | null;
  main?: number | null;
  main_pct?: number | null;
  super?: number | null;
  big?: number | null;
}

export interface FlowHistoryResponse {
  days: FlowHistoryDay[];
}

export interface SearchItem {
  kind: 'stock' | 'sector' | string;
  code: string;
  name?: string;
  sector_name?: string;
  price?: number | null;
  sub?: string;
}

/* ---------- Industry Watch ---------- */
export interface IndustryTopic {
  id: number;
  key: string;
  name: string;
  thesis: string;
  checkpoints: string;
  months: number;
  active: boolean;
  links: string[];
  routes: string[];
  keywords: string[];
  exclude: string[];
  pins: string[];
  ignored: string[];
  review: string;
  until: string;
}

export interface IndustryEvidence {
  id: number;
  key: string;
  topic: string;
  code: string;
  name: string;
  link: string;
  stage: string;
  product: string;
  route: string;
  scene: string;
  project: string;
  fact: string;
  quote: string;
  effect: string;
  risk: string;
  check: string;
  due: string;
  published: string;
  seen: string;
  first_seen?: string;
  url: string;
  kind?: string;
  customer?: string;
  share?: string;
  margin?: string;
  valuation?: string;
  planned?: string;
  capacity?: string;
  shipment?: string;
}

export interface IndustryPending {
  id: number;
  topic: string;
  title: string;
  summary: string;
  source: string;
  hit: string;
  url: string;
  published: string;
  first_seen: string;
  version: number;
  codes: string[];
  companies?: { name: string; code: string }[];
  history?: { seen: string; title: string; summary: string }[];
}

export interface IndustryRun {
  key: string;
  seen: string;
  source: string;
  scanned: number;
  accepted: number;
  invalid: number;
  healthy: boolean;
  gaps: string[];
}

export interface IndustryReportTopic {
  key: string;
  name: string;
  market: {
    size: number;
    covered: number;
    pool_mode?: string;
    missing: string[];
    stocks: { code: string; name: string; close?: number; chg?: number; sector?: string; industry?: number | null }[];
    windows: Record<string, { index?: number | null; industry?: number | null }>;
    ref_windows?: Record<string, { mean?: number | null; index?: number | null }>;
  };
  analysis: { name: string; reaction: string; blocked: string[]; risk: string }[];
  risks: { title: string; url: string }[];
  news: { title: string; url: string }[];
  recent_news?: { published?: string; hit?: string; title: string; url: string }[];
}

export interface IndustryWatchPayload {
  now: string;
  started: boolean;
  stages: string[];
  dates: string[];
  topics: IndustryTopic[];
  evidence: IndustryEvidence[];
  pending: IndustryPending[];
  runs: IndustryRun[];
  changes: { key: string; seen: string; reason: string; active: boolean; links: string[] }[];
  recheck: { code: string; state: string }[];
  result?: Record<string, { accepted?: number }> | string | boolean;
  report: {
    day: string;
    as_of: string;
    status: string;
    market_day?: string;
    market_date?: string;
    next?: string;
    preview: string;
    candidates: { name: string; lower: number; upper: number }[];
    topics: IndustryReportTopic[];
  };
}

/* ---------- Risk Review ---------- */
export interface RiskCategory {
  label: string;
  score: number | null;
  coverage: number;
  observations: string[];
  missing: string[];
  source: string;
}

export interface RiskReason {
  category: string;
  name: string;
  value: string;
  rule: string;
}

export interface RiskRow {
  code: string;
  name: string;
  close?: number | null;
  sources: string[];
  signal_date?: string;
  grade?: string;
  score: number | null;
  coverage: number;
  level: 'high' | 'mid' | 'normal' | 'unknown';
  enough: boolean;
  tail_risk?: { hit: boolean; tags?: string[] };
  reasons: RiskReason[];
  categories: RiskCategory[];
  context: string[];
  prior?: { day: string; score: number | null; coverage: number };
}

export interface RiskManifest {
  latest: string;
  days: string[];
  delivery: boolean;
  held: Record<string, [string, number | null, number][]>;
}

export interface RiskReport {
  day: string;
  preview?: boolean;
  generated: string;
  rows: RiskRow[];
  digest: string[];
}

/* ---------- Strategy Lab ---------- */
export type BookKey = 'follow' | 'early_one' | 'tail_guard' | 'profit_guard' | 'filtered' | 'core';

export interface StrategyCandidate {
  code: string;
  source: string;
  ceiling: number;
  block?: string;
  estimate?: {
    short_lot?: boolean;
    short_reason?: string;
    min_lot?: number;
    min_cost?: number;
    ref_price?: number;
    shares?: number;
    amount?: number;
  };
}

export interface StrategyCheck {
  code: string;
  source: string;
  origin: string;
  veto: boolean;
  eligible?: boolean;
  score?: number | null;
  coverage?: number;
  reasons?: string[];
  hit?: boolean;
  vr20?: number | null;
  amp?: number | null;
}

export interface StrategyHolding {
  source: string;
  entry: string;
  shares: number;
  amount: number;
  pnl: number;
  change: number;
  peak: number;
  action?: string;
  qty?: number;
  reason?: string;
}

export interface StrategyFill {
  code: string;
  source: string;
  action: string;
  qty: number;
  raw_open: number;
  pnl?: number | null;
  reason?: string;
}

export interface StrategyBookState {
  day: string;
  initial?: boolean;
  equity: number;
  cash: number;
  total: number;
  dd: number;
  max_dd: number;
  exposure: number;
  count: number;
  drawdown_stop?: boolean;
  pause?: number;
  late?: boolean;
  stale: string[];
  events: string[];
  orders: { code: string; decision: string }[];
  exits: { action: string; code: string; qty: number; reason: string }[];
  candidates: StrategyCandidate[];
  checks?: StrategyCheck[];
  holdings: Record<string, StrategyHolding>;
  fills: StrategyFill[];
}

export interface StrategyDay {
  day: string;
  next: string;
  delivery: string;
  revised?: boolean;
  market: { close: number; ma60: number; turnover: number; coverage: number };
  books: Partial<Record<BookKey, StrategyBookState>>;
}

export interface StrategyLabPayload {
  start: string;
  closed: string;
  next: string;
  updated: string;
  opened?: string;
  phase: 'initial' | 'close' | 'open' | 'waiting';
  failed?: boolean;
  names: Record<string, string>;
  capitals: Partial<Record<BookKey, number>>;
  current: Partial<Record<BookKey, StrategyBookState>>;
  days: StrategyDay[];
}

export interface FilterCase {
  signal: string;
  code: string;
  source: string;
  status: 'waiting' | 'no_fill' | 'other' | 'matched';
  date?: string;
  exit?: string;
  pnl: number;
  low: number;
  peak: number;
  days: number;
  ready: boolean;
  missing?: number;
  locked?: number;
  severe?: boolean;
  winner?: boolean;
  score?: number;
  coverage?: number;
  reasons?: string[];
  zha?: boolean;
  vr20?: number | null;
  amp?: number | null;
  upper_sh?: number | null;
}

export interface FilterExtraBook {
  start: string;
  closed: string;
  rule: string;
  capital: number;
  names?: Record<string, string>;
  current: StrategyBookState;
  days: { day: string; reference: number; book: StrategyBookState }[];
  analysis: {
    difference: number | null;
    saved_dd: number | null;
    avoided: number;
    missed: number;
    realized: number;
    checked: number;
    eligible: number;
    covered: number;
    late?: number;
    original: { total: number; ready: number; severe: number; winners: number };
    skipped: { total: number; ready: number; severe: number; winners: number };
    ref: { trades: number; streak: number };
    filtered: { trades: number; streak: number };
    cases: FilterCase[];
  };
  tail_guard?: FilterExtraBook;
}

export interface ProfitGuardPayload {
  start: string;
  closed: string;
  rule: string;
  capital: number;
  names?: Record<string, string>;
  current: StrategyBookState;
  days: { day: string; reference: number; book: StrategyBookState }[];
  analysis: {
    difference: number | null;
    saved_dd: number | null;
    armed: number;
    exits: number;
    pending: number;
  };
}
