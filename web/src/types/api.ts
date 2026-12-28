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

export const NATIVE_TABS: ReadonlySet<NavTabId> = new Set([
  'market',
  'radar',
  'sector',
  'industry',
  'moves',
  'lab',
  'risk',
  'news',
  'rumors',
  'hithink',
]);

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

/* ---------- News (市场消息) ---------- */
export interface NewsIndexRow {
  date: string;
  items?: number;
  generated_at?: string;
}

export interface NewsIndexResponse {
  dates: string[];
  latest?: string | null;
  total?: number;
  rows?: NewsIndexRow[];
}

export interface NewsSourceRef {
  title?: string;
  url?: string;
  time?: string;
  snippet?: string;
}

export interface NewsItem {
  title: string;
  url?: string;
  time?: string;
  source?: string;
  category?: string;
  category_name?: string;
  impact?: string;
  horizon?: string;
  confidence?: string;
  summary?: string;
  logic?: string;
  keywords?: string[];
  us_rss_source?: string;
  sources?: NewsSourceRef[];
  sectors?: { code?: string; name?: string; dir?: string; note?: string; linked?: boolean }[];
  stocks?: { code?: string; name?: string; dir?: string; note?: string }[];
}

export interface NewsHeatEntry {
  code?: string;
  name: string;
  count: number;
  net: number;
  titles?: string[];
}

export interface NewsDailyResponse {
  date: string;
  window?: string;
  generated_at?: string;
  summary?: string;
  counts?: Record<string, number>;
  items: NewsItem[];
  sector_heat?: NewsHeatEntry[];
  watch_hits?: NewsHeatEntry[];
  source_of_truth?: string;
  disclaimer?: string;
}

/* ---------- Rumors (小作文) ---------- */
export interface RumorIndexResponse {
  dates: string[];
  latest?: string | null;
}

export interface RumorItem {
  title: string;
  url?: string;
  summary?: string;
  heat?: 'high' | 'mid' | 'low' | string;
  heat_evidence?: string;
  related?: string;
  category?: string;
  source?: string;
  time?: string;
}

export interface RumorDigestResponse {
  date?: string;
  generated_at?: string;
  rounds?: number;
  counts?: {
    raw?: number;
    unique?: number;
    rumors?: number;
    debunked?: number;
    facts?: number;
  };
  top3?: RumorItem[];
  categories?: Record<string, RumorItem[]>;
  debunked?: RumorItem[];
  facts?: RumorItem[];
  markdown?: string;
  disclaimer?: string;
  data?: RumorDigestResponse;
}

/* ---------- Capital Radar (资金雷达) ---------- */
export interface RadarNewsHit {
  title?: string;
  url?: string;
  impact?: string;
  impact_note?: string;
  confidence?: string;
  horizon?: string;
  category_name?: string;
  time?: string;
  source?: string;
  summary?: string;
  logic?: string;
  note?: string;
  keywords?: string[];
  sources?: NewsSourceRef[];
}

export interface RadarLeader {
  code: string;
  name: string;
  chg?: number | null;
}

export interface RadarRow {
  bk: string;
  name: string;
  code?: string | null;
  stage?: number;
  sub?: string;
  position?: string;
  rs60?: number | null;
  chg?: number | null;
  main?: number | null;
  main5?: number | null;
  main20?: number | null;
  continuity?: string;
  diverge?: boolean;
  strong_count?: number;
  limit_count?: number;
  heat?: { count?: number };
  reason?: {
    kind?: 'hard' | 'soft' | 'headwind' | 'flow' | string;
    confidence?: 'high' | 'medium' | 'low' | string;
    headline?: string;
    causes?: { type: string; text: string }[];
  };
  news?: RadarNewsHit[];
  leaders?: RadarLeader[];
}

export interface FlowRadarResponse {
  date: string;
  count?: number;
  generated_at?: string;
  source?: {
    source?: string;
    stale?: boolean;
    screener?: string;
    news?: string;
  };
  rows: RadarRow[];
}

export interface M5Bar {
  time: string;
  o: number;
  h: number;
  l: number;
  c: number;
  v?: number;
}

export interface M5Response {
  code?: string;
  date?: string;
  label?: string;
  prev_close?: number | null;
  bars_used?: number;
  error?: string;
  metrics?: {
    early_ret?: number | null;
    open_gap?: number | null;
    pos_pc?: number | null;
    early_drop?: number | null;
    up_dn?: number | null;
    hang_price?: number | null;
  };
  reasons?: string[];
  bars?: M5Bar[];
}

/* ---------- Hithink (同花顺) ---------- */
export interface HithinkHotItem {
  rank: number;
  code: string;
  name: string;
  rank_change?: number | null;
  heat?: string | number;
  updated_at?: string;
}

export interface HithinkHotResponse {
  available?: boolean;
  reason?: string;
  error?: string;
  items?: HithinkHotItem[];
}

export interface HithinkDtStockRow {
  thscode?: string;
  ticker?: string;
  name: string;
  range_days?: number;
  change?: number | null;
  net_value?: number | null;
  org_net_value?: number | null;
  hot_rank?: number | null;
  limit_reason?: string;
}

export interface HithinkDtHotMoneyGroup {
  name: string;
  buying?: number | null;
  rows?: { thscode?: string; name: string; hot_money_item_net_value?: number | null; net_value?: number | null }[];
}

export interface HithinkDtResponse {
  available?: boolean;
  reason?: string;
  error?: string;
  trade_date?: string;
  stock_items?: HithinkDtStockRow[];
  hot_money_items?: HithinkDtHotMoneyGroup[];
}

export interface HithinkDtInstResponse {
  error?: string;
  items?: {
    range_days?: number;
    org_buy_num?: number;
    org_sell_num?: number;
    org_net_value?: number | null;
    buy_departments?: { department_id: string; name?: string }[];
    sell_departments?: { department_id: string; name?: string }[];
  }[];
}

export interface HithinkDeptResponse {
  classic?: {
    department_name?: string;
    classic_record?: { thscode?: string; name: string; board_pattern?: string };
  };
  history?: {
    item?: { trade_date: string; thscode?: string; name?: string; change_ratio?: number | null; net_buy_amount?: number | null }[];
  };
}

export interface HithinkConceptRow {
  thscode: string;
  name: string;
  price?: number | null;
  chg?: number | null;
  amount?: number | null;
}

export interface HithinkConceptListResponse {
  available?: boolean;
  reason?: string;
  error?: string;
  total?: number;
  quoted?: number;
  items?: HithinkConceptRow[];
}

export interface HithinkConceptStocksResponse {
  error?: string;
  total?: number;
  items?: { code: string; name: string; price?: number | null; chg?: number | null; amount?: number | null }[];
}

export interface HithinkTopicsResponse {
  items?: { title: string; url?: string; pin_label?: string; propagation_chain?: string; source_created_at?: string }[];
}

export interface HithinkStatusResponse {
  configured?: boolean;
  available?: boolean;
  base_url?: string;
  market_dump?: { engine?: string; has_data?: boolean };
  calendar?: { date?: string; is_trading_day?: boolean; holidays_count?: number };
}

/* ---------- K-Line & Intraday ---------- */
export interface KlineData {
  code: string;
  name?: string;
  chart_type?: 'kline' | 'close' | string;
  dates: string[];
  bars?: [number, number, number, number, number?][];
  close?: number[];
  volumes?: number[];
  turnover?: (number | null)[];
  ma30?: (number | null)[];
  ma60?: (number | null)[];
  ma120?: (number | null)[];
  ma250?: (number | null)[];
  pivot_line?: (number | null)[];
  pivots?: { date: string; price: number; kind?: string }[];
  signals?: { date: string; type: string; price?: number; grade?: string }[];
  bands?: { from: string; to: string; stage: number; sub?: string }[];
  last?: {
    date?: string;
    price?: number;
    chg?: number;
    stage?: number;
    sub?: string;
    rs60?: number;
    dist52?: number;
    pivot?: number;
    stop?: number;
  } | null;
}

export interface IntradayPoint {
  time: string;
  price: number;
  avg?: number;
  vol?: number;
}

export interface IntradayResponse {
  code: string;
  name?: string;
  date?: string;
  prev_close?: number;
  points: IntradayPoint[];
}

/* ---------- Industry Sectors (行业板块) ---------- */
export interface SectorRow {
  code: string;
  name: string;
  stage?: number;
  sub?: string;
  sub_confirmed?: string;
  changed?: string;
  changed_from?: string;
  chg?: number | null;
  rs60?: number | null;
  dev250?: number | null;
  slope_5w?: number | null;
  price?: number | null;
  data_status?: string;
  as_of?: string;
  chart_type?: string;
}

export interface StageTransition {
  code: string;
  name: string;
  date: string;
  close?: number | null;
  frm?: string;
  frm_stage?: number;
  to?: string;
  to_stage?: number;
}

export interface MemberIndexEntry {
  total?: number;
  sector_stage?: number;
  sector_sub?: string;
  dist?: Record<string, number>;
}

export interface SectorMemberRow {
  code: string;
  name: string;
  price?: number | null;
  chg?: number | null;
  stage?: number;
  sub?: string;
  sub_confirmed?: string;
  rs60?: number | null;
  dist52?: number | null;
  pivot?: number | null;
  stop?: number | null;
  last_date?: string;
}

export interface SectorMembersResponse {
  code: string;
  name: string;
  analyzed?: number;
  excluded?: number;
  sector_stage?: number;
  sector_sub?: string;
  sector_as_of?: string;
  dist?: Record<string, number>;
  members: SectorMemberRow[];
}

/* ---------- Market Moves (市场异动 / Screener) ---------- */
export interface ScreenerItem {
  code: string;
  name: string;
  price?: number | null;
  chg?: number | null;
  vol_ratio?: number | null;
  turnover?: number | null;
  amount?: number | null;
  tag: string;
  extra?: string[];
  ind_pt?: string | null;
  industry?: string;
  stage?: number;
  sub?: string;
  rs60?: number | null;
}

export interface ScreenerSnapshot {
  date: string;
  scanned_at?: string;
  universe?: number;
  stats: { total: number; up?: number; down?: number; stall?: number };
  items: ScreenerItem[];
}

export interface ScreenerResponse {
  dates: string[];
  current: ScreenerSnapshot | null;
}

/* ---------- AI Brief & Chat ---------- */
export interface AiCause {
  type: string;
  text: string;
  weight?: number;
  evidence?: string[];
}

export interface AiBriefResponse {
  code?: string;
  date?: string;
  mode?: 'rule' | 'pregen' | 'llm' | string;
  model?: string;
  confidence?: 'high' | 'medium' | 'low' | string;
  headline?: string;
  summary?: string;
  causes?: AiCause[];
  counters?: { text: string }[];
  risks?: string[];
  watch?: string[];
  source_status?: Record<string, boolean>;
  quote?: { price?: number; chg?: number; name?: string };
  industry?: { name?: string; stage?: number; sub?: string };
}
