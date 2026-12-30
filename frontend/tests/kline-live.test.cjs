const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const vm = require('node:vm');
const esbuild = require(path.resolve(__dirname, '../../web/node_modules/esbuild'));

const ROOT = path.resolve(__dirname, '../..');
const KLINE_LIVE_TS = path.join(ROOT, 'web/src/lib/klineLive.ts');
const KLINE_CHART_TSX = path.join(ROOT, 'web/src/components/KlineChart.tsx');

function loadKlineLive() {
  const out = esbuild.buildSync({
    entryPoints: [KLINE_LIVE_TS],
    bundle: true,
    write: false,
    format: 'cjs',
    platform: 'node',
    target: 'node20',
  });
  const mod = { exports: {} };
  const fn = new vm.Script(out.outputFiles[0].text, { filename: KLINE_LIVE_TS });
  const wrapper = `(function(exports, require, module){ ${out.outputFiles[0].text}\n})`;
  vm.runInThisContext(wrapper, { filename: KLINE_LIVE_TS })(mod.exports, require, mod);
  void fn;
  return mod.exports;
}

const klineLive = loadKlineLive();

async function compileKlineChartBundle() {
  const stubTargets = new Map([
    [path.join(ROOT, 'web/src/lib/api'), 'api'],
    [path.join(ROOT, 'web/src/context/ThemeContext'), 'theme'],
    [path.join(ROOT, 'web/src/components/EChart'), 'echart'],
    [path.join(ROOT, 'web/src/components/ui'), 'ui'],
  ]);

  const plugin = {
    name: 'kline-test-stubs',
    setup(build) {
      build.onResolve({ filter: /.*/ }, (args) => {
        if (args.path === 'react') return { path: 'react', namespace: 'kline-stub' };
        if (args.path === 'react/jsx-runtime') return { path: 'react/jsx-runtime', namespace: 'kline-stub' };
        if (args.path === '@tanstack/react-query') return { path: '@tanstack/react-query', namespace: 'kline-stub' };
        if (args.path === 'lucide-react') return { path: 'lucide-react', namespace: 'kline-stub' };
        if (args.path.startsWith('.')) {
          const resolved = path.resolve(args.resolveDir, args.path).replace(/\.(ts|tsx|js|jsx)$/, '');
          const key = stubTargets.get(resolved);
          if (key) return { path: key, namespace: 'kline-stub' };
        }
        return null;
      });
      build.onLoad({ filter: /.*/, namespace: 'kline-stub' }, (args) => ({
        contents: `module.exports = globalThis.__KLINE_TEST_STUBS__[${JSON.stringify(args.path)}];`,
        loader: 'js',
      }));
    },
  };

  const out = await esbuild.build({
    entryPoints: [KLINE_CHART_TSX],
    bundle: true,
    write: false,
    format: 'cjs',
    platform: 'node',
    target: 'node20',
    jsx: 'automatic',
    plugins: [plugin],
  });
  return out.outputFiles[0].text;
}

let klineChartBundlePromise = null;
function getKlineChartBundle() {
  if (!klineChartBundlePromise) {
    klineChartBundlePromise = compileKlineChartBundle();
  }
  return klineChartBundlePromise;
}

function createStorageMock(initial = {}) {
  const store = new Map(Object.entries(initial));
  return {
    getItem(k) {
      return store.has(k) ? store.get(k) : null;
    },
    setItem(k, v) {
      store.set(k, String(v));
    },
    removeItem(k) {
      store.delete(k);
    },
  };
}

function makeDailyPayload(code, overrides = {}) {
  const dates = Array.from({ length: 65 }, (_, i) => `2026-10-${String((i % 28) + 1).padStart(2, '0')}`);
  const bars = dates.map((_, i) => [10 + i * 0.1, 10.1 + i * 0.1, 9.9 + i * 0.1, 10.2 + i * 0.1]);
  return {
    code,
    name: '测试标的',
    fq: 'qfq',
    dates,
    bars,
    volumes: dates.map((_, i) => 1000 + i * 10),
    is_live: false,
    live_bar: null,
    session_state: '盘中',
    trading_hours: true,
    ...overrides,
  };
}

async function mountKlineChart(initialProps, { onApiFetch, initialStorage } = {}) {
  const bundleCode = await getKlineChartBundle();
  const prevStorage = globalThis.localStorage;
  const prevSetInterval = globalThis.setInterval;
  const prevClearInterval = globalThis.clearInterval;

  globalThis.localStorage = createStorageMock(initialStorage);

  let nextTimerId = 1;
  const activeTimers = new Map();
  const intervalCalls = [];
  const clearedIds = [];

  globalThis.setInterval = (fn, ms) => {
    const id = nextTimerId++;
    activeTimers.set(id, { fn, ms });
    intervalCalls.push({ id, ms });
    return id;
  };
  globalThis.clearInterval = (id) => {
    if (id != null && activeTimers.has(id)) {
      activeTimers.delete(id);
      clearedIds.push(id);
    }
  };

  let states = [];
  let memos = [];
  let effects = [];
  let queries = new Map();
  let stateIdx = 0;
  let memoIdx = 0;
  let effectIdx = 0;
  let queryIdx = 0;
  let currentProps = { ...initialProps };
  let mounted = true;
  let tree = null;
  let rendering = false;
  let pendingRender = false;
  const apiCalls = [];

  function depsChanged(a, b) {
    if (!a || !b || a.length !== b.length) return true;
    for (let i = 0; i < a.length; i += 1) {
      if (!Object.is(a[i], b[i])) return true;
    }
    return false;
  }

  function scheduleRender() {
    if (!mounted) return;
    if (rendering) {
      pendingRender = true;
      return;
    }
    renderNow();
  }

  function flushEffects() {
    for (let i = 0; i < effects.length; i += 1) {
      const slot = effects[i];
      if (!slot.pending) continue;
      slot.pending = false;
      if (typeof slot.cleanup === 'function') {
        slot.cleanup();
        slot.cleanup = null;
      }
      const cleanup = slot.create();
      slot.cleanup = typeof cleanup === 'function' ? cleanup : null;
    }
  }

  function renderNow() {
    if (!mounted) return;
    do {
      pendingRender = false;
      rendering = true;
      stateIdx = 0;
      memoIdx = 0;
      effectIdx = 0;
      queryIdx = 0;
      try {
        tree = KlineChart(currentProps);
      } finally {
        rendering = false;
      }
      flushEffects();
    } while (pendingRender && mounted);
  }

  const reactStub = {
    useState(init) {
      const idx = stateIdx++;
      if (!(idx in states)) {
        states[idx] = typeof init === 'function' ? init() : init;
      }
      const setState = (updater) => {
        const prev = states[idx];
        const next = typeof updater === 'function' ? updater(prev) : updater;
        if (!Object.is(prev, next)) {
          states[idx] = next;
          scheduleRender();
        }
      };
      return [states[idx], setState];
    },
    useMemo(factory, deps) {
      const idx = memoIdx++;
      const prev = memos[idx];
      if (!prev || depsChanged(prev.deps, deps)) {
        memos[idx] = { value: factory(), deps };
      }
      return memos[idx].value;
    },
    useEffect(create, deps) {
      const idx = effectIdx++;
      const prev = effects[idx];
      if (!prev || !deps || depsChanged(prev.deps, deps)) {
        effects[idx] = {
          create,
          deps,
          cleanup: prev ? prev.cleanup : null,
          pending: true,
        };
      } else {
        effects[idx].create = create;
      }
    },
  };

  function makeElement(type, props) {
    return { type, props: props || {} };
  }

  const jsxStub = {
    jsx: makeElement,
    jsxs: makeElement,
    Fragment: Symbol('Fragment'),
  };

  const reactQueryStub = {
    useQuery(opts) {
      const idx = queryIdx++;
      const keyStr = JSON.stringify(opts.queryKey);
      let entry = queries.get(idx);
      if (!entry) {
        entry = {
          keyStr: null,
          data: undefined,
          error: null,
          isLoading: false,
          seq: 0,
          opts,
          refetch: async () => {
            const callSeq = ++entry.seq;
            try {
              const res = await entry.opts.queryFn();
              if (mounted && entry.seq === callSeq) {
                entry.data = res;
                entry.error = null;
                entry.isLoading = false;
                scheduleRender();
              }
              return { data: res, error: null };
            } catch (err) {
              if (mounted && entry.seq === callSeq) {
                entry.error = err;
                entry.isLoading = false;
                scheduleRender();
              }
              return { data: entry.data, error: err };
            }
          },
        };
        queries.set(idx, entry);
      }
      entry.opts = opts;
      if (opts.enabled && entry.keyStr !== keyStr) {
        entry.keyStr = keyStr;
        entry.error = null;
        if (entry.data === undefined) entry.isLoading = true;
        const callSeq = ++entry.seq;
        Promise.resolve()
          .then(() => entry.opts.queryFn())
          .then(
            (res) => {
              if (mounted && entry.seq === callSeq) {
                entry.data = res;
                entry.error = null;
                entry.isLoading = false;
                scheduleRender();
              }
            },
            (err) => {
              if (mounted && entry.seq === callSeq) {
                entry.error = err;
                entry.isLoading = false;
                scheduleRender();
              }
            },
          );
      } else if (!opts.enabled && opts.staleTime === 0) {
        entry.keyStr = null;
      }
      return {
        data: entry.data,
        error: entry.error,
        isLoading: entry.isLoading,
        refetch: entry.refetch,
      };
    },
  };

  const stubs = {
    react: reactStub,
    'react/jsx-runtime': jsxStub,
    '@tanstack/react-query': reactQueryStub,
    'lucide-react': {
      Maximize2: function Maximize2(p) { return makeElement('Maximize2', p); },
      Minimize2: function Minimize2(p) { return makeElement('Minimize2', p); },
    },
    api: {
      async apiFetch(url) {
        apiCalls.push(url);
        return onApiFetch(url);
      },
    },
    theme: {
      useTheme: () => ({ theme: 'light' }),
    },
    echart: {
      EChart: function EChart(p) { return makeElement('EChart', p); },
      getBroadsheetChartPalette: (theme) => {
        const isDark = theme === 'dark';
        return {
          isDark,
          bg: isDark ? '#121210' : '#f6f3ec',
          panel: isDark ? '#161613' : '#faf8f2',
          line: isDark ? '#25231e' : '#ddd7c9',
          lineStrong: isDark ? '#3d3930' : '#686154',
          tdline: isDark ? '#1d1b17' : '#e9e4d9',
          split: isDark ? 'rgba(243,239,230,0.07)' : '#e9e4d9',
          text: isDark ? '#f3efe6' : '#161512',
          metric: isDark ? '#d4cec0' : '#2f2c26',
          muted: isDark ? '#a8a090' : '#5d574c',
          accent: isDark ? '#8ec2d8' : '#1d4e63',
          up: isDark ? '#ef6c59' : '#b42318',
          down: isDark ? '#4ab888' : '#126b48',
          warn: isDark ? '#e6aa4c' : '#9a5b13',
          seriesColors: isDark ? ['#8ec2d8', '#ef6c59', '#e6aa4c', '#4ab888'] : ['#1d4e63', '#b42318', '#9a5b13', '#126b48'],
          maColors: isDark ? ['#e6aa4c', '#8ec2d8', '#b692d4', '#a8a090'] : ['#9a5b13', '#1d4e63', '#6b468c', '#5d574c'],
          bookColors: {},
          tooltip: {},
        };
      },
    },
    ui: {
      ChartSkeleton: function ChartSkeleton(p) { return makeElement('ChartSkeleton', p); },
      CandlestickPulse: function CandlestickPulse(p) { return makeElement('CandlestickPulse', p); },
      EmptyState: function EmptyState(p) { return makeElement('EmptyState', p); },
      ErrorState: function ErrorState(p) { return makeElement('ErrorState', p); },
    },
  };

  globalThis.__KLINE_TEST_STUBS__ = stubs;
  const mod = { exports: {} };
  vm.runInThisContext(
    `(function(exports, require, module){ ${bundleCode}\n})`,
    { filename: KLINE_CHART_TSX },
  )(mod.exports, require, mod);
  const { KlineChart } = mod.exports;

  renderNow();

  async function flushPromises() {
    for (let i = 0; i < 6; i += 1) {
      await new Promise((r) => setImmediate(r));
    }
  }

  function findAll(node, pred, out = []) {
    if (node == null || typeof node === 'boolean') return out;
    if (Array.isArray(node)) {
      for (const child of node) findAll(child, pred, out);
      return out;
    }
    if (typeof node === 'object') {
      if (pred(node)) out.push(node);
      if (node.props && node.props.children !== undefined) {
        findAll(node.props.children, pred, out);
      }
    }
    return out;
  }

  function collectText(node) {
    if (node == null || typeof node === 'boolean') return '';
    if (typeof node === 'string' || typeof node === 'number') return String(node);
    if (Array.isArray(node)) return node.map(collectText).join('');
    if (typeof node === 'object' && node.props) return collectText(node.props.children);
    return '';
  }

  function findButton(label) {
    return findAll(tree, (n) => n.type === 'button' && collectText(n).includes(label))[0] || null;
  }

  return {
    getTree: () => tree,
    collectText: () => collectText(tree),
    findAll: (pred) => findAll(tree, pred),
    findButton,
    apiCalls,
    activeTimers,
    intervalCalls,
    clearedIds,
    flushPromises,
    rerender(nextProps) {
      currentProps = { ...currentProps, ...nextProps };
      renderNow();
    },
    async triggerLatestInterval() {
      const ids = Array.from(activeTimers.keys());
      assert.ok(ids.length > 0, 'expected an active interval timer');
      const timer = activeTimers.get(ids[ids.length - 1]);
      await timer.fn();
      await flushPromises();
    },
    unmount() {
      mounted = false;
      for (const slot of effects) {
        if (typeof slot.cleanup === 'function') {
          slot.cleanup();
          slot.cleanup = null;
        }
      }
    },
    cleanup() {
      if (mounted) {
        mounted = false;
        for (const slot of effects) {
          if (typeof slot.cleanup === 'function') {
            slot.cleanup();
            slot.cleanup = null;
          }
        }
      }
      delete globalThis.__KLINE_TEST_STUBS__;
      globalThis.localStorage = prevStorage;
      globalThis.setInterval = prevSetInterval;
      globalThis.clearInterval = prevClearInterval;
    },
  };
}

test('klineLive.isCnTradingHours handles China market boundary timestamps', () => {
  const { isCnTradingHours } = klineLive;
  const cases = [
    ['2026-12-29T09:29:00+08:00', false],
    ['2026-12-29T09:30:00+08:00', true],
    ['2026-12-29T11:30:00+08:00', true],
    ['2026-12-29T11:31:00+08:00', false],
    ['2026-12-29T12:59:00+08:00', false],
    ['2026-12-29T13:00:00+08:00', true],
    ['2026-12-29T14:59:00+08:00', true],
    ['2026-12-29T15:00:00+08:00', false],
    ['2026-12-26T10:30:00+08:00', false], // Saturday
    ['2026-12-27T10:30:00+08:00', false], // Sunday
  ];
  for (const [iso, expected] of cases) {
    assert.equal(isCnTradingHours(new Date(iso)), expected, iso);
  }
  assert.equal(isCnTradingHours(new Date('invalid')), false);
});

test('klineLive.shouldRequestLiveBar, buildChartQueryUrl, shouldAutoRefreshLive, and storage prefs', () => {
  const {
    LIVE_BAR_STORAGE_KEY,
    shouldRequestLiveBar,
    buildChartQueryUrl,
    shouldAutoRefreshLive,
    readLiveBarPref,
    writeLiveBarPref,
  } = klineLive;

  assert.equal(shouldRequestLiveBar({ code: 'sh600519', period: 'day', fq: 'qfq', liveBar: true }), true);
  assert.equal(shouldRequestLiveBar({ code: 'sh600519', period: 'day', fq: 'bfq', liveBar: true }), true);
  assert.equal(shouldRequestLiveBar({ code: 'sh600519', period: 'day', fq: 'hfq', liveBar: true }), false);
  assert.equal(shouldRequestLiveBar({ code: 'sh600519', period: 'week', fq: 'qfq', liveBar: true }), false);
  assert.equal(shouldRequestLiveBar({ code: 'sh600519', period: 'month', fq: 'qfq', liveBar: true }), false);
  assert.equal(shouldRequestLiveBar({ code: 'sh600519', period: 'year', fq: 'qfq', liveBar: true }), false);
  assert.equal(shouldRequestLiveBar({ code: 'sh600519', period: 'intraday', fq: 'qfq', liveBar: true }), false);
  assert.equal(shouldRequestLiveBar({ code: 'pt0001', period: 'day', fq: 'qfq', liveBar: true }), false);
  assert.equal(shouldRequestLiveBar({ code: 'PT8801', period: 'day', fq: 'qfq', liveBar: true }), false);
  assert.equal(shouldRequestLiveBar({ code: 'sh600519', period: 'day', fq: 'qfq', liveBar: false }), false);
  assert.equal(shouldRequestLiveBar({ code: '', period: 'day', fq: 'qfq', liveBar: true }), false);

  assert.equal(buildChartQueryUrl('sh600519', 'day', 'qfq', true), '/api/chart/sh600519?period=day&fq=qfq&live=1');
  assert.equal(buildChartQueryUrl('sh600519', 'day', 'qfq', false), '/api/chart/sh600519?period=day&fq=qfq');
  assert.equal(buildChartQueryUrl('sh 600519', 'week', 'bfq', false), '/api/chart/sh%20600519?period=week&fq=bfq');

  const tradingNow = new Date('2026-12-29T10:30:00+08:00');
  const lunchNow = new Date('2026-12-29T12:00:00+08:00');
  assert.equal(shouldAutoRefreshLive({ wantLive: false, tradingHours: true, sessionState: '盘中', now: tradingNow }), false);
  assert.equal(shouldAutoRefreshLive({ wantLive: true, tradingHours: true, sessionState: '休市', now: tradingNow }), false);
  assert.equal(shouldAutoRefreshLive({ wantLive: true, tradingHours: true, sessionState: '盘后', now: tradingNow }), false);
  assert.equal(shouldAutoRefreshLive({ wantLive: true, tradingHours: true, sessionState: '盘中', now: lunchNow }), true);
  assert.equal(shouldAutoRefreshLive({ wantLive: true, tradingHours: false, sessionState: '休市', now: tradingNow }), false);
  assert.equal(shouldAutoRefreshLive({ wantLive: true, tradingHours: false, sessionState: '盘前', now: tradingNow }), true);
  assert.equal(shouldAutoRefreshLive({ wantLive: true, tradingHours: false, sessionState: '午休', now: lunchNow }), false);
  assert.equal(shouldAutoRefreshLive({ wantLive: true, tradingHours: false, sessionState: '午休', now: tradingNow }), true);
  assert.equal(shouldAutoRefreshLive({ wantLive: true, now: tradingNow }), true);

  const prevStorage = globalThis.localStorage;
  try {
    globalThis.localStorage = createStorageMock();
    assert.equal(readLiveBarPref(), true);
    writeLiveBarPref(false);
    assert.equal(globalThis.localStorage.getItem(LIVE_BAR_STORAGE_KEY), '0');
    assert.equal(readLiveBarPref(), false);
    writeLiveBarPref(true);
    assert.equal(globalThis.localStorage.getItem(LIVE_BAR_STORAGE_KEY), '1');
    assert.equal(readLiveBarPref(), true);
  } finally {
    globalThis.localStorage = prevStorage;
  }
});

test('KlineChart renders 盘中实时柱 on daily K-line, hides on week/intraday/sector, disables on hfq, and toggles live=1/0', async () => {
  const h = await mountKlineChart(
    { code: 'sh600519', name: '贵州茅台' },
    {
      onApiFetch: async (url) => {
        if (url.startsWith('/api/intraday/')) {
          return {
            code: 'sh600519',
            prev_close: 100,
            points: [{ hm: '09:30', p: 100.5, avg: 100.2, v: 500 }],
          };
        }
        return makeDailyPayload('sh600519', {
          is_live: url.includes('live=1'),
          trading_hours: false,
          session_state: '盘后',
          live_bar: url.includes('live=1')
            ? { date: '2026-12-29', open: 100, close: 101, low: 99, high: 102, quote_time: '20261229145500' }
            : null,
        });
      },
    },
  );
  try {
    await h.flushPromises();

    // Daily K-line shows enabled toggle button and requests live=1
    let btn = h.findButton('盘中实时柱');
    assert.ok(btn, 'daily view should render 盘中实时柱');
    assert.equal(btn.props['aria-pressed'], true);
    assert.equal(btn.props.disabled, false);
    assert.equal(h.apiCalls[0], '/api/chart/sh600519?period=day&fq=qfq&live=1');
    assert.match(h.collectText(), /盘中实时/);
    assert.match(h.collectText(), /14:55/);

    // Clicking toggle turns off live=1 and persists preference
    btn.props.onClick();
    await h.flushPromises();
    btn = h.findButton('盘中实时柱');
    assert.equal(btn.props['aria-pressed'], false);
    assert.equal(globalThis.localStorage.getItem('astock_kline_live_bar'), '0');
    assert.equal(h.apiCalls[h.apiCalls.length - 1], '/api/chart/sh600519?period=day&fq=qfq');

    // Re-enable toggle
    btn.props.onClick();
    await h.flushPromises();
    assert.equal(h.findButton('盘中实时柱').props['aria-pressed'], true);
    assert.equal(globalThis.localStorage.getItem('astock_kline_live_bar'), '1');

    // Switching to hfq disables button and omits live=1
    h.findButton('后复权').props.onClick();
    await h.flushPromises();
    btn = h.findButton('盘中实时柱');
    assert.equal(btn.props.disabled, true);
    assert.equal(h.apiCalls[h.apiCalls.length - 1], '/api/chart/sh600519?period=day&fq=hfq');

    // Switching back to qfq then week hides the toggle button
    h.findButton('前复权').props.onClick();
    await h.flushPromises();
    h.findButton('周K').props.onClick();
    await h.flushPromises();
    assert.equal(h.findButton('盘中实时柱'), null);
    assert.equal(h.apiCalls[h.apiCalls.length - 1], '/api/chart/sh600519?period=week&fq=qfq');

    // Switching to intraday hides the toggle button and preserves intraday chart rendering
    h.findButton('分时').props.onClick();
    await h.flushPromises();
    assert.equal(h.findButton('盘中实时柱'), null);
    assert.equal(h.apiCalls[h.apiCalls.length - 1], '/api/intraday/sh600519?days=1');
    const echarts = h.findAll((n) => n.type && n.type.name === 'EChart');
    assert.equal(echarts.length, 1);
    assert.equal(echarts[0].props.option.series[0].name, '分时');
    assert.equal(echarts[0].props.option.series[1].name, '均价');

    // Sector code pt* hides 盘中实时柱 even on daily K-line
    h.rerender({ code: 'pt0001', name: '半导体' });
    await h.flushPromises();
    assert.equal(h.findButton('盘中实时柱'), null);
    assert.equal(h.apiCalls[h.apiCalls.length - 1], '/api/chart/pt0001?period=day&fq=qfq');
  } finally {
    h.cleanup();
  }
});

test('KlineChart manages 30s interval during trading hours and clears on toggle-off, code/period/fq change, and unmount', async () => {
  const h = await mountKlineChart(
    { code: 'sh600519', name: '贵州茅台' },
    {
      onApiFetch: async (url) => {
        if (url.startsWith('/api/intraday/')) {
          return { code: 'sh600519', prev_close: 100, points: [{ hm: '10:30', p: 101, v: 200 }] };
        }
        const code = url.split('/api/chart/')[1].split('?')[0];
        return makeDailyPayload(code, {
          is_live: url.includes('live=1'),
          trading_hours: true,
          session_state: '盘中',
          live_bar: url.includes('live=1')
            ? { date: '2026-12-29', open: 100, close: 101.5, low: 99.5, high: 102, quote_time: '20261229103000' }
            : null,
        });
      },
    },
  );
  try {
    await h.flushPromises();

    // 1. Interval started at 30_000ms and triggers refetch
    assert.equal(h.intervalCalls.length, 1);
    assert.equal(h.intervalCalls[0].ms, 30_000);
    assert.equal(h.activeTimers.size, 1);
    const firstId = h.intervalCalls[0].id;
    const callsBeforeTick = h.apiCalls.length;
    await h.triggerLatestInterval();
    assert.equal(h.apiCalls.length, callsBeforeTick + 1);
    assert.equal(h.apiCalls[h.apiCalls.length - 1], '/api/chart/sh600519?period=day&fq=qfq&live=1');

    // 2. Toggle off clears timer
    h.findButton('盘中实时柱').props.onClick();
    await h.flushPromises();
    assert.ok(h.clearedIds.includes(firstId), 'toggle-off must clearInterval');
    assert.equal(h.activeTimers.size, 0);

    // Re-enable -> new timer started
    h.findButton('盘中实时柱').props.onClick();
    await h.flushPromises();
    assert.equal(h.activeTimers.size, 1);
    const secondId = h.intervalCalls[h.intervalCalls.length - 1].id;

    // 3. Symbol (code) change clears previous timer and restarts for new symbol
    h.rerender({ code: 'sz000001', name: '平安银行' });
    await h.flushPromises();
    assert.ok(h.clearedIds.includes(secondId), 'code change must clearInterval');
    assert.equal(h.activeTimers.size, 1);
    const thirdId = h.intervalCalls[h.intervalCalls.length - 1].id;

    // 4. Period change to intraday clears timer and keeps it stopped
    h.findButton('分时').props.onClick();
    await h.flushPromises();
    assert.ok(h.clearedIds.includes(thirdId), 'period=intraday change must clearInterval');
    assert.equal(h.activeTimers.size, 0);

    // Back to day -> starts new timer
    h.findButton('日K').props.onClick();
    await h.flushPromises();
    assert.equal(h.activeTimers.size, 1);
    const fourthId = h.intervalCalls[h.intervalCalls.length - 1].id;

    // 5. Period change to week clears timer
    h.findButton('周K').props.onClick();
    await h.flushPromises();
    assert.ok(h.clearedIds.includes(fourthId), 'period=week change must clearInterval');
    assert.equal(h.activeTimers.size, 0);

    // Back to day -> starts new timer
    h.findButton('日K').props.onClick();
    await h.flushPromises();
    assert.equal(h.activeTimers.size, 1);
    const fifthId = h.intervalCalls[h.intervalCalls.length - 1].id;

    // 6. fq change to hfq clears timer
    h.findButton('后复权').props.onClick();
    await h.flushPromises();
    assert.ok(h.clearedIds.includes(fifthId), 'fq=hfq change must clearInterval');
    assert.equal(h.activeTimers.size, 0);

    // Back to qfq -> starts new timer, then unmount clears it
    h.findButton('前复权').props.onClick();
    await h.flushPromises();
    assert.equal(h.activeTimers.size, 1);
    const sixthId = h.intervalCalls[h.intervalCalls.length - 1].id;
    h.unmount();
    assert.ok(h.clearedIds.includes(sixthId), 'unmount must clearInterval');
    assert.equal(h.activeTimers.size, 0);
  } finally {
    h.cleanup();
  }
});

test('KlineChart preserves existing rendered chart when background 30s refetch fails', async () => {
  let failNext = false;
  const h = await mountKlineChart(
    { code: 'sh600519', name: '贵州茅台' },
    {
      onApiFetch: async () => {
        if (failNext) throw new Error('network timeout');
        return makeDailyPayload('sh600519', {
          is_live: true,
          trading_hours: true,
          session_state: '盘中',
          live_bar: { date: '2026-12-29', open: 100, close: 101, low: 99, high: 102, quote_time: '20261229103000' },
        });
      },
    },
  );
  try {
    await h.flushPromises();
    let charts = h.findAll((n) => n.type && n.type.name === 'EChart');
    assert.equal(charts.length, 1);
    const beforeDatesLen = charts[0].props.option.xAxis[0].data.length;

    failNext = true;
    await h.triggerLatestInterval();

    charts = h.findAll((n) => n.type && n.type.name === 'EChart');
    assert.equal(charts.length, 1, 'existing EChart must remain mounted on background refetch error');
    assert.equal(charts[0].props.option.xAxis[0].data.length, beforeDatesLen);
    assert.match(h.collectText(), /实时刷新暂不可用/);
    assert.doesNotMatch(h.collectText(), /暂无可用图表数据/);
  } finally {
    h.cleanup();
  }
});
