const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const vm = require('node:vm');
const esbuild = require(path.resolve(__dirname, '../../web/node_modules/esbuild'));

const ROOT = path.resolve(__dirname, '../..');
const PAGE_TSX = path.join(ROOT, 'web/src/pages/IndustryWatchPage.tsx');

async function compileIndustryWatchBundle() {
  const stubTargets = new Map([
    [path.join(ROOT, 'web/src/lib/api'), 'api'],
    [path.join(ROOT, 'web/src/context/AuthContext'), 'auth'],
    [path.join(ROOT, 'web/src/context/ThemeContext'), 'theme'],
    [path.join(ROOT, 'web/src/components/ui'), 'ui'],
    [path.join(ROOT, 'web/src/components/KlineChart'), 'kline'],
    [path.join(ROOT, 'web/src/components/MetricNumber'), 'metric'],
    [path.join(ROOT, 'web/src/components/reactbits/Shuffle'), 'shuffle'],
    [path.join(ROOT, 'web/src/components/EChart'), 'echart'],
  ]);

  const plugin = {
    name: 'industry-watch-test-stubs',
    setup(build) {
      build.onResolve({ filter: /.*/ }, (args) => {
        if (args.path === 'react') return { path: 'react', namespace: 'iw-stub' };
        if (args.path === 'react/jsx-runtime') return { path: 'react/jsx-runtime', namespace: 'iw-stub' };
        if (args.path === '@tanstack/react-query') return { path: '@tanstack/react-query', namespace: 'iw-stub' };
        if (args.path === 'lucide-react') return { path: 'lucide-react', namespace: 'iw-stub' };
        if (args.path.startsWith('.')) {
          const resolved = path.resolve(args.resolveDir, args.path).replace(/\.(ts|tsx|js|jsx)$/, '');
          const key = stubTargets.get(resolved);
          if (key) return { path: key, namespace: 'iw-stub' };
        }
        return null;
      });
      build.onLoad({ filter: /.*/, namespace: 'iw-stub' }, (args) => ({
        contents: `module.exports = globalThis.__IW_TEST_STUBS__[${JSON.stringify(args.path)}];`,
        loader: 'js',
      }));
    },
  };

  const out = await esbuild.build({
    entryPoints: [PAGE_TSX],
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

let bundlePromise = null;
function getBundle() {
  if (!bundlePromise) {
    bundlePromise = compileIndustryWatchBundle();
  }
  return bundlePromise;
}

function makePayload(overrides = {}) {
  return {
    schedule: { enabled: true, message: '每天 19:10 自动追踪（北京时间）' },
    push_status: {
      feishu_configured: true,
      masked_webhook: 'https://open.feishu.cn/…1234',
      has_secret: true,
      push_enabled: true,
      schedule_time: '19:10',
      scheduler_enabled: true,
      dry_run: false,
      today_status: 'pending',
      last_push: null,
    },
    now: '2026-12-28T16:30:00+08:00',
    started: true,
    stages: ['研发', '小试', '中试', '送样', '订单披露', '交付'],
    dates: ['2026-12-28'],
    topics: [
      {
        id: 1,
        key: 'solid',
        name: '固态电池',
        thesis: '全固态硫化物路线进入中试及设备招标窗口期。',
        checkpoints: '跟踪干法电极与等静压设备订单落地。',
        months: 24,
        active: true,
        links: ['材料', '工艺设备', '电芯', '待分类'],
        routes: ['硫化物'],
        keywords: ['固态电池'],
        exclude: ['固态硬盘'],
        pins: ['sz300450'],
        ignored: [],
        review: '2027-01-28',
        until: '2028-12-28',
      },
    ],
    evidence: [
      {
        id: 101,
        key: 'ev-lead',
        topic: 'solid',
        code: 'sz300450',
        name: '先导智能',
        link: '工艺设备',
        stage: '订单披露',
        grade: 'A',
        kind: 'auto',
        source: '巨潮公告原文',
        product: '干法电极设备',
        route: '硫化物',
        scene: '固态电池整线',
        project: '全固态电池设备项目',
        fact: '公告披露取得全固态电池核心工艺设备订单。',
        quote: '公司取得全固态电池工艺设备订单。',
        effect: '设备端率先兑现收入增量。',
        risk: '客户量产延期风险',
        check: '跟踪验收与交付节奏',
        due: '2027-03-31',
        published: '2026-12-28T16:00:00+08:00',
        seen: '2026-12-28T16:05:00+08:00',
        url: 'https://example.org/lead.pdf',
      },
      {
        id: 102,
        key: 'ev-mat',
        topic: 'solid',
        code: 'sz002460',
        name: '赣锋锂业',
        link: '材料',
        stage: '中试',
        grade: 'B',
        kind: 'auto',
        source: '巨潮公告原文',
        product: '硫化锂电解质',
        route: '硫化物',
        scene: '固态电解质',
        project: '硫化物中试线',
        fact: '推进高纯度硫化锂中试产线建设。',
        quote: '硫化锂中试推进中。',
        effect: '上游核心材料降本。',
        risk: '良率爬坡不及预期',
        check: '跟踪百吨级出货',
        due: '2027-06-30',
        published: '2026-12-27T16:00:00+08:00',
        seen: '2026-12-27T16:05:00+08:00',
        url: 'https://example.org/mat.pdf',
      },
      {
        id: 103,
        key: 'ev-overseas',
        topic: 'solid',
        code: '',
        name: 'NVIDIA',
        link: '电芯',
        stage: '研发',
        grade: 'B',
        kind: 'sample',
        source: '公开报道',
        product: '海外产业需求观察',
        route: '海外路线',
        scene: '终端应用',
        project: '海外观察项目',
        fact: '海外主体无 A 股证券代码，仅作需求对照观察。',
        quote: '海外需求观察。',
        effect: '需求映射参考。',
        risk: '技术路径变更',
        check: '跟踪供应链导入',
        due: '2027-06-30',
        published: '2026-12-26T16:00:00+08:00',
        seen: '2026-12-26T16:05:00+08:00',
        url: 'https://example.org/us.html',
      },
    ],
    pending: [],
    runs: [
      {
        key: 'solid',
        seen: '2026-12-28T16:10:00+08:00',
        source: '每日追踪',
        scanned: 25,
        accepted: 2,
        invalid: 0,
        healthy: true,
        gaps: [],
        checked: 12,
        discovered: 1,
        changes: 1,
      },
    ],
    changes: [
      {
        key: 'solid',
        seen: '2026-12-28T10:00:00+08:00',
        reason: '新增工艺设备突破跟踪',
        active: true,
        links: ['材料', '工艺设备', '电芯', '待分类'],
      },
    ],
    recheck: [],
    report: {
      day: '2026-12-28',
      as_of: '2026-12-28T16:30:00+08:00',
      status: '草稿',
      market_day: '2026-12-28',
      market_date: '2026-12-28',
      next: '2026-12-29',
      preview: '行业追踪 · 2026-12-28 · 固态电池整体强势，先导智能放量突破。',
      candidates: [
        { code: 'sz300450', name: '先导智能', lower: 26.8, upper: 30.2 },
      ],
      overall_summary: {
        headline: '1 个活跃主题整体强势，筛选出 1 家近期突破标的。',
        topics_up: 1,
        topics_total: 1,
        breakout_total: 1,
        highlights: ['先导智能(sz300450) 放量突破60日关键点'],
      },
      analysis_meta: {
        screened_count: 2,
        breakout_count: 1,
        focused_count: 1,
        indiscriminate_full_scan: false,
      },
      breakouts: [
        {
          code: 'sz300450',
          name: '先导智能',
          topic: 'solid',
          topic_name: '固态电池',
          link: '工艺设备',
          grade: 'A',
          stage: '订单披露',
          close: 28.4,
          chg: 5.62,
          chg5: 11.3,
          chg20: 18.45,
          pivot_price: 27.6,
          lookback: 60,
          breakout_type: 'pivot_breakout',
          breakout_label: '放量突破60日关键点',
          breakout_date: '2026-12-28',
          breakout_days_ago: 0,
          vol_ratio: 1.85,
          dist_to_pivot_pct: 2.9,
          ma_status: '站上MA20/MA60',
          has_risk: false,
          focus_summary: '放量1.85x突破60日关键点27.60(+5.62%，5日+11.30%)；工艺设备环节[订单披露]。',
        },
      ],
      topics: [
        {
          key: 'solid',
          name: '固态电池',
          market: {
            size: 2,
            covered: 2,
            up: 2,
            mean: 3.21,
            index: 0.45,
            industry: 1.8,
            leader: '先导智能',
            leader_chg: 5.62,
            ex_leader: 0.8,
            pool_mode: 'prior_day',
            missing: [],
            stocks: [
              { code: 'sz300450', name: '先导智能', close: 28.4, chg: 5.62, chg5: 11.3, chg20: 18.45, sector: '锂电设备', industry: 1.8, pivot60: 27.6, vol_ratio: 1.85 },
              { code: 'sz002460', name: '赣锋锂业', close: 36.1, chg: 0.8, chg5: 2.1, chg20: 4.5, sector: '能源金属', industry: 0.9, pivot60: 40.0, vol_ratio: 0.92 },
            ],
            windows: { '5': { mean: 6.7, index: 0.9, industry: 2.1 }, '20': { mean: 11.4, index: 1.8, industry: 3.5 } },
            ref_windows: { '5': { mean: 6.7, index: 0.9 }, '20': { mean: 11.4, index: 1.8 } },
          },
          industry_analysis: {
            headline: '固态电池今日等权 +3.21%，跑赢沪深300 2.76%，工艺设备领涨',
            trend_regime: 'strong',
            breadth_ratio: 1.0,
            excess_vs_index: 2.76,
            excess_vs_sw: 1.41,
            link_breakdown: [
              { link: '工艺设备', total: 1, a_count: 1, b_count: 0, covered: 1, up: 1, mean_chg: 5.62 },
              { link: '材料', total: 1, a_count: 0, b_count: 1, covered: 1, up: 1, mean_chg: 0.8 },
            ],
            key_drivers: ['涨跌广度 2/2 家上涨', '超额沪深300 +2.76%', '工艺设备环节 A 级订单催化'],
            summary: '固态电池今日整体表现强势，等权上涨 +3.21%，大幅跑赢沪深300。工艺设备环节领涨且有 A 级订单落地。',
          },
          breakouts: [
            {
              code: 'sz300450',
              name: '先导智能',
              topic: 'solid',
              topic_name: '固态电池',
              link: '工艺设备',
              grade: 'A',
              stage: '订单披露',
              close: 28.4,
              chg: 5.62,
              chg5: 11.3,
              chg20: 18.45,
              pivot_price: 27.6,
              lookback: 60,
              breakout_type: 'pivot_breakout',
              breakout_label: '放量突破60日关键点',
              breakout_date: '2026-12-28',
              breakout_days_ago: 0,
              vol_ratio: 1.85,
              dist_to_pivot_pct: 2.9,
              ma_status: '站上MA20/MA60',
              has_risk: false,
              focus_summary: '放量1.85x突破60日关键点27.60(+5.62%，5日+11.30%)；工艺设备环节[订单披露]。',
            },
          ],
          analysis: [],
          risks: [],
          news: [],
          recent_news: [],
        },
      ],
    },
    ...overrides,
  };
}

async function mountIndustryWatchPage({
  onApiFetch,
  callbacks = {},
} = {}) {
  const bundleCode = await getBundle();

  let states = [];
  let memos = [];
  let effects = [];
  let refs = [];
  let stateIdx = 0;
  let memoIdx = 0;
  let effectIdx = 0;
  let refIdx = 0;
  let queryIdx = 0;
  const queries = new Map();
  let mounted = true;
  let tree = null;
  let rendering = false;
  let pendingRender = false;

  const apiCalls = [];
  const klineMounts = [];
  const toastCalls = [];

  class MockApiError extends Error {
    constructor(message, status = 0) {
      super(message);
      this.name = 'ApiError';
      this.status = status;
    }
  }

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

  const queryClientStub = {
    setQueryData(key, updater) {
      const keyStr = JSON.stringify(key);
      for (const entry of queries.values()) {
        if (entry.keyStr === keyStr) {
          entry.data = typeof updater === 'function' ? updater(entry.data) : updater;
          entry.error = null;
          entry.isLoading = false;
          scheduleRender();
        }
      }
    },
    invalidateQueries(filter) {
      const prefix = filter && filter.queryKey ? JSON.stringify(filter.queryKey).slice(0, -1) : null;
      for (const entry of queries.values()) {
        if (!prefix || (entry.keyStr && entry.keyStr.startsWith(prefix))) {
          void entry.refetch();
        }
      }
    },
  };

  function makeElement(type, props) {
    return { type, props: props || {} };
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
        effects[idx] = { create, deps, cleanup: prev ? prev.cleanup : null, pending: true };
      } else {
        effects[idx].create = create;
      }
    },
    useCallback(fn) {
      return fn;
    },
    useRef(init) {
      const idx = refIdx++;
      if (!(idx in refs)) refs[idx] = { current: init };
      return refs[idx];
    },
    createContext(defVal) {
      return { _default: defVal };
    },
    useContext(ctx) {
      return ctx._default;
    },
    use(ctx) {
      return ctx._default;
    },
  };

  const reactQueryStub = {
    useQueryClient: () => queryClientStub,
    useQuery(opts) {
      const idx = queryIdx++;
      const keyStr = JSON.stringify(opts.queryKey);
      const enabled = opts.enabled !== false;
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
      if (enabled && entry.keyStr !== keyStr) {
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
      }
      return {
        data: entry.data,
        error: entry.error,
        isError: Boolean(entry.error),
        isLoading: entry.isLoading,
        refetch: entry.refetch,
      };
    },
    useMutation(opts) {
      const [state, setState] = reactStub.useState({ isPending: false, variables: undefined, data: undefined, error: null });
      const run = async (vars) => {
        setState({ isPending: true, variables: vars, data: undefined, error: null });
        try {
          await opts.onMutate?.(vars);
          const res = await opts.mutationFn(vars);
          setState({ isPending: false, variables: vars, data: res, error: null });
          await opts.onSuccess?.(res, vars);
          return res;
        } catch (err) {
          setState({ isPending: false, variables: vars, data: undefined, error: err });
          await opts.onError?.(err, vars);
          return undefined;
        }
      };
      return {
        mutate: (vars) => { void run(vars); },
        mutateAsync: run,
        isPending: state.isPending,
        variables: state.variables,
        data: state.data,
        error: state.error,
      };
    },
  };

  const lucideProxy = new Proxy(
    {},
    {
      get(_t, prop) {
        return function IconStub(p) {
          return makeElement(String(prop), p);
        };
      },
    },
  );

  const uiStub = {
    Panel: ({ children, ...rest }) => makeElement('section', { ...rest, children }),
    PanelHeader: ({ title, hint, actions, children }) =>
      makeElement('header', { children: [title, hint, actions, children] }),
    SectionHeader: ({ title, hint, actions, children }) =>
      makeElement('header', { children: [title, hint, actions, children] }),
    KpiRibbon: ({ items = [] }) =>
      makeElement('div', {
        'data-testid': 'kpi-ribbon',
        children: items.map((it, idx) =>
          makeElement('div', {
            key: idx,
            children: [
              it.label,
              it.numeric ? uiStub._renderMetric(it.numeric) : it.value,
              it.hint,
            ],
          }),
        ),
      }),
    _renderMetric(n) {
      if (n.value == null || !Number.isFinite(Number(n.value))) return n.fallback ?? '—';
      const val = Number(n.value);
      const digits = n.digits ?? 2;
      if (n.mode === 'pct') return `${val > 0 ? '+' : ''}${val.toFixed(digits)}%`;
      if (n.mode === 'int') return String(Math.round(val));
      return `${n.prefix || ''}${val.toFixed(digits)}${n.suffix || ''}`;
    },
    FilterBar: ({ label, options = [], onChange }) =>
      makeElement('div', {
        children: [
          label,
          ...options.map((opt) =>
            makeElement('button', {
              key: opt.value,
              type: 'button',
              onClick: () => onChange(opt.value),
              children: opt.label,
            }),
          ),
        ],
      }),
    ModalShell: ({ open, title, subtitle, children, footer }) =>
      open
        ? makeElement('div', {
            role: 'dialog',
            children: [title, subtitle, children, footer],
          })
        : null,
    StageBadge: ({ stage, sub }) => makeElement('span', { children: sub || (stage ? `S${stage}` : '无数据') }),
    ChangePill: ({ text }) => makeElement('span', { children: text }),
    SegmentedControl: ({ options = [], onChange, ariaLabel }) =>
      makeElement('div', {
        role: 'tablist',
        'aria-label': ariaLabel,
        children: options.map((opt) =>
          makeElement('button', {
            key: opt.value,
            type: 'button',
            role: 'tab',
            onClick: () => onChange(opt.value),
            children: opt.label,
          }),
        ),
      }),
    EmptyState: ({ title, description, action }) =>
      makeElement('div', { 'data-testid': 'empty-state', children: [title, description, action] }),
    ErrorState: ({ title, message }) =>
      makeElement('div', { role: 'alert', children: [title, message] }),
    LoadingBlock: ({ label }) => makeElement('div', { children: label }),
    ChartSkeleton: ({ label }) => makeElement('div', { children: label }),
    CandlestickPulse: () => makeElement('span', {}),
    useToast: () => ({
      toast: (msg, isError = false) => toastCalls.push({ msg, isError }),
    }),
  };

  const stubs = {
    react: reactStub,
    'react/jsx-runtime': {
      jsx: makeElement,
      jsxs: makeElement,
      Fragment: Symbol('Fragment'),
    },
    '@tanstack/react-query': reactQueryStub,
    'lucide-react': lucideProxy,
    api: {
      ApiError: MockApiError,
      async apiFetch(url, opts = {}) {
        apiCalls.push({ url, method: opts.method || 'GET', body: opts.body, raw: Boolean(opts.raw) });
        return onApiFetch(url, opts, MockApiError);
      },
    },
    auth: {
      useAuth: () => ({
        isLoggedIn: true,
        openLoginModal: () => {},
        user: { username: 'admin', role: 'admin' },
      }),
    },
    theme: {
      useTheme: () => ({ theme: 'light' }),
    },
    ui: uiStub,
    kline: {
      KlineChart: function KlineChart(props) {
        klineMounts.push(props);
        return makeElement('KlineChart', props);
      },
    },
    metric: {
      MetricNumber: (props) => makeElement('span', { children: uiStub._renderMetric(props) }),
      MetricNumberGroup: ({ children }) => makeElement('span', { children }),
    },
    shuffle: {
      ShuffleText: ({ text }) => makeElement('span', { children: text }),
      Shuffle: ({ text }) => makeElement('span', { children: text }),
    },
    echart: {
      EChart: (props) => makeElement('EChart', props),
      getBroadsheetChartPalette: () => ({}),
    },
  };

  globalThis.__IW_TEST_STUBS__ = stubs;
  const mod = { exports: {} };
  vm.runInThisContext(
    `(function(exports, require, module){ ${bundleCode}\n})`,
    { filename: PAGE_TSX },
  )(mod.exports, require, mod);
  const { IndustryWatchPage } = mod.exports;

  const pageProps = {
    onOpenRisk: callbacks.onOpenRisk || (() => {}),
    onCompareStocks: callbacks.onCompareStocks || (() => {}),
    onOpenStock: callbacks.onOpenStock || (() => {}),
    onOpenAI: callbacks.onOpenAI || (() => {}),
  };

  function expand(node) {
    if (node == null || typeof node === 'boolean') return node;
    if (Array.isArray(node)) return node.map(expand);
    if (typeof node === 'object' && typeof node.type === 'function') {
      return expand(node.type(node.props));
    }
    if (typeof node === 'object' && node.props && node.props.children !== undefined) {
      return { ...node, props: { ...node.props, children: expand(node.props.children) } };
    }
    return node;
  }

  function renderNow() {
    if (!mounted) return;
    do {
      pendingRender = false;
      rendering = true;
      stateIdx = 0;
      memoIdx = 0;
      effectIdx = 0;
      refIdx = 0;
      queryIdx = 0;
      try {
        tree = expand(IndustryWatchPage(pageProps));
      } finally {
        rendering = false;
      }
      flushEffects();
    } while (pendingRender && mounted);
  }

  renderNow();

  async function flushPromises() {
    for (let i = 0; i < 8; i += 1) {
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
    if (Array.isArray(node)) return node.map(collectText).join(' ');
    if (typeof node === 'object' && node.props) return collectText(node.props.children);
    return '';
  }

  function findButtons(label) {
    return findAll(tree, (n) => n.type === 'button' && collectText(n).includes(label));
  }

  return {
    getTree: () => tree,
    collectText: () => collectText(tree),
    findAll: (pred) => findAll(tree, pred),
    findButtons,
    apiCalls,
    klineMounts,
    toastCalls,
    flushPromises,
    cleanup() {
      mounted = false;
      for (const slot of effects) {
        if (typeof slot.cleanup === 'function') {
          slot.cleanup();
          slot.cleanup = null;
        }
      }
      delete globalThis.__IW_TEST_STUBS__;
    },
  };
}

test('IndustryWatchPage renders industry analysis, KPI ribbon, breakout cards, stock price/chg, and readable changes', async () => {
  const payload = makePayload();
  const h = await mountIndustryWatchPage({
    onApiFetch: async (url) => {
      if (url.startsWith('/api/industry-watch/push/status')) return payload.push_status;
      if (url.startsWith('/api/industry-watch')) return payload;
      if (url === '/api/watchlist') return [];
      return {};
    },
  });
  try {
    await h.flushPromises();
    const text = h.collectText();

    // 行业整体分析与 KPI 指标条
    assert.match(text, /固态电池今日等权 \+3\.21%/);
    assert.match(text, /工艺设备环节领涨/);
    assert.match(text, /放量突破60日关键点/);

    // 列表中呈现收盘价与涨跌幅
    assert.match(text, /先导智能/);
    assert.match(text, /28\.40/);
    assert.match(text, /\+5\.62%/);

    // 订阅变更记录可读展示，禁止原始 JSON 字符串泄漏
    assert.match(text, /新增工艺设备突破跟踪/);
    assert.doesNotMatch(text, /\{"key":/);
    assert.doesNotMatch(text, /"links":\[/);
  } finally {
    h.cleanup();
  }
});

test('IndustryWatchPage mounts KlineChart for A-share breakout/company and shows empty state for overseas without code', async () => {
  const openedStocks = [];
  const openedAI = [];
  const openedRisk = [];
  const payload = makePayload();

  const h = await mountIndustryWatchPage({
    callbacks: {
      onOpenStock: (c) => openedStocks.push(c),
      onOpenAI: (t) => openedAI.push(t),
      onOpenRisk: (c) => openedRisk.push(c),
    },
    onApiFetch: async (url) => {
      if (url.startsWith('/api/industry-watch/push/status')) return payload.push_status;
      if (url.startsWith('/api/industry-watch')) return payload;
      if (url === '/api/watchlist') return [];
      return {};
    },
  });

  try {
    await h.flushPromises();

    // 选中 A 股标的 先导智能（或点击突破卡片）应挂载 KlineChart 并传递 code/name/priceLines
    const leadBtn = h.findButtons('先导智能')[0];
    assert.ok(leadBtn, 'should render 先导智能 selectable button');
    leadBtn.props.onClick?.();
    await h.flushPromises();

    assert.ok(h.klineMounts.length >= 1, 'KlineChart should mount for A-share stock');
    const latestKline = h.klineMounts[h.klineMounts.length - 1];
    assert.equal(latestKline.code, 'sz300450');
    assert.equal(latestKline.name, '先导智能');
    assert.ok(Array.isArray(latestKline.priceLines) && latestKline.priceLines.length >= 1, 'priceLines should carry pivot/bounds');

    // 标准个股动作按钮（个股详情 / AI 研判 / 风险评测）可交互
    const detailBtn = h.findButtons('个股详情')[0];
    assert.ok(detailBtn, 'should render 个股详情 button');
    detailBtn.props.onClick?.();
    assert.deepEqual(openedStocks, ['sz300450']);

    const aiBtn = h.findButtons('AI 研判')[0];
    assert.ok(aiBtn, 'should render AI 研判 button');
    aiBtn.props.onClick?.();
    assert.deepEqual(openedAI, [{ code: 'sz300450', name: '先导智能' }]);

    const riskBtn = h.findButtons('风险')[0];
    assert.ok(riskBtn, 'should render 风险 button');
    riskBtn.props.onClick?.();
    assert.deepEqual(openedRisk, ['sz300450']);

    // 选中无 A 股代码的海外观察公司（NVIDIA）不可挂载 KlineChart，也不可触发 /api/chart 请求
    const mountsBeforeOverseas = h.klineMounts.length;
    const nvidiaBtn = h.findButtons('NVIDIA')[0];
    assert.ok(nvidiaBtn, 'should render NVIDIA row');
    nvidiaBtn.props.onClick?.();
    await h.flushPromises();

    assert.equal(h.klineMounts.length, mountsBeforeOverseas, 'should NOT mount KlineChart for overseas entity without A-share code');
    assert.ok(!h.apiCalls.some((c) => c.url.startsWith('/api/chart/')), 'should NOT call /api/chart for overseas entity');
    assert.match(h.collectText(), /海外|无.*A\s*股|暂无.*K\s*线/);
  } finally {
    h.cleanup();
  }
});

test('IndustryWatchPage Feishu preview modal triggers dry_run=true preview and degrades gracefully on 401/403', async () => {
  const payload = makePayload();
  let denyPush = false;

  const h = await mountIndustryWatchPage({
    onApiFetch: async (url, opts, MockApiError) => {
      if (url === '/api/industry-watch/push/status') {
        if (denyPush) throw new MockApiError('推送配置需本机或管理员权限', 403);
        return payload.push_status;
      }
      if (url === '/api/industry-watch/push/trigger') {
        if (denyPush) throw new MockApiError('未登录或无权限', 401);
        return {
          ok: true,
          dry_run: true,
          title: '【行业追踪盘后分析】2026-12-28',
          markdown: '**固态电池** +3.21%，突破：先导智能',
          card: { schema: '2.0', header: { title: { content: '【行业追踪盘后分析】2026-12-28' } } },
        };
      }
      if (url.startsWith('/api/industry-watch')) return payload;
      if (url === '/api/watchlist') return [];
      return {};
    },
  });

  try {
    await h.flushPromises();

    // 打开飞书日报预览弹窗
    const modalBtn = h.findButtons('飞书日报预览')[0] || h.findButtons('飞书')[0];
    assert.ok(modalBtn, 'should render Feishu daily preview button');
    modalBtn.props.onClick?.();
    await h.flushPromises();

    const modalText = h.collectText();
    assert.match(modalText, /19:10/);
    assert.match(modalText, /open\.feishu\.cn/);

    // 触发安全预览（dry_run: true）
    const previewCardBtn = h.findButtons('预览飞书卡片')[0];
    assert.ok(previewCardBtn, 'should render 预览飞书卡片 button in modal');
    previewCardBtn.props.onClick?.();
    await h.flushPromises();

    const triggerCall = h.apiCalls.find((c) => c.url === '/api/industry-watch/push/trigger');
    assert.ok(triggerCall, 'should call /api/industry-watch/push/trigger');
    assert.equal(triggerCall.method, 'POST');
    assert.equal(triggerCall.body.dry_run, true);
    assert.match(h.collectText(), /先导智能/);

    // 模拟 401/403 鉴权降级：关闭再重开弹窗（或触发状态刷新）不崩溃、不阻断主页面
    denyPush = true;
    const hDenied = await mountIndustryWatchPage({
      onApiFetch: async (url, _opts, MockApiError) => {
        if (url === '/api/industry-watch/push/status') {
          throw new MockApiError('推送配置需本机或管理员权限', 403);
        }
        if (url.startsWith('/api/industry-watch')) return payload;
        if (url === '/api/watchlist') return [];
        return {};
      },
    });
    try {
      await hDenied.flushPromises();
      const btn2 = hDenied.findButtons('飞书日报预览')[0] || hDenied.findButtons('飞书')[0];
      btn2.props.onClick?.();
      await hDenied.flushPromises();
      const txt2 = hDenied.collectText();
      // 主页面内容仍在，弹窗内降级提示权限说明而非崩溃
      assert.match(txt2, /固态电池/);
      assert.match(txt2, /本机|管理员|权限/);
    } finally {
      hDenied.cleanup();
    }
  } finally {
    h.cleanup();
  }
});

async function mountDailyModal(trigger) {
  const payload = makePayload({ dates: ['2026-12-25'] });
  const h = await mountIndustryWatchPage({
    onApiFetch: async (url, opts) => {
      if (url.endsWith('/push/status')) return payload.push_status;
      if (url.endsWith('/push/trigger')) return trigger(opts.body);
      if (url.endsWith('?day=2026-12-25')) {
        return { ...payload, report: { ...payload.report, day: '2026-12-25', market_day: '2026-12-25' } };
      }
      if (url.startsWith('/api/industry-watch')) return payload;
      return [];
    },
  });
  await h.flushPromises();
  h.findButtons('飞书日报预览')[0].props.onClick();
  await h.flushPromises();
  return h;
}

function selectOption(h, label, value) {
  h.findAll((n) => n.type === 'select' && n.props['aria-label'] === label)[0]
    .props.onChange({ target: { value } });
}

test('Changing report day clears the preview and confirmation, and a skipped test never claims delivery', async () => {
  const h = await mountDailyModal((body) => body.dry_run
    ? { ok: true, dry_run: true, markdown: '旧日报卡片' }
    : { ok: true, skipped: 'dry_run', reason: '演练模式已跳过' });
  try {
    h.findButtons('预览飞书卡片')[0].props.onClick();
    await h.flushPromises();
    h.findButtons('安全测试发送')[0].props.onClick();
    await h.flushPromises();
    assert.match(h.collectText(), /旧日报卡片/);
    assert.equal(h.findButtons('确认发送').length, 1);
    selectOption(h, '预览日期', '2026-12-25');
    await h.flushPromises();
    assert.doesNotMatch(h.collectText(), /旧日报卡片/);
    assert.equal(h.findButtons('确认发送').length, 0);
    h.findButtons('安全测试发送')[0].props.onClick();
    await h.flushPromises();
    assert.match(h.collectText(), /行情截至\s*2026-12-25/);
    h.findButtons('确认发送')[0].props.onClick();
    await h.flushPromises();
    const body = h.apiCalls.filter((call) => call.url.endsWith('/push/trigger')).at(-1).body;
    assert.equal(body.force, true);
    assert.equal(body.day, '2026-12-25');
    assert.equal(body.expected_day, body.day);
    assert.equal(body.expected_market_day, body.day);
    assert.ok(h.toastCalls.some((t) => t.msg === '演练模式已跳过'));
    assert.ok(!h.toastCalls.some((t) => t.msg.includes('已发送')));
  } finally {
    h.cleanup();
  }
});

test('A late preview response for the previous date cannot repopulate the card', async () => {
  let resolveOld;
  const h = await mountDailyModal(() => new Promise((resolve) => { resolveOld = resolve; }));
  try {
    h.findButtons('预览飞书卡片')[0].props.onClick();
    await h.flushPromises();
    selectOption(h, '预览日期', '2026-12-25');
    await h.flushPromises();
    resolveOld({ ok: true, dry_run: true, markdown: '延迟返回的旧卡片' });
    await h.flushPromises();
    assert.doesNotMatch(h.collectText(), /延迟返回的旧卡片/);
    assert.ok(!h.toastCalls.some((t) => t.msg.includes('预览已生成')));
  } finally {
    h.cleanup();
  }
});

test('Company filters use topic grades and watch-only quotes without requiring a breakout', async () => {
  const payload = makePayload();
  const topic = payload.report.topics[0];
  payload.report.breakouts = topic.breakouts = [];
  topic.industry_analysis.company_grades = { sz300450: 'A', sz002460: 'C' };
  payload.evidence[0].grade = payload.evidence[1].grade = undefined;
  payload.evidence[0].kind = payload.evidence[1].kind = 'sample';
  payload.evidence[1].stage = '关联待核';
  topic.watch_stocks = [topic.market.stocks.pop()];
  topic.market.size = topic.market.covered = 1;
  topic.screened_count = 2;
  const h = await mountIndustryWatchPage({
    onApiFetch: async (url) => url.startsWith('/api/industry-watch') ? payload : [],
  });
  try {
    await h.flushPromises();
    assert.match(h.collectText(), /A 级 1 · B 级 0 · C 1/);
    selectOption(h, '档位筛选', 'A');
    await h.flushPromises();
    assert.ok(h.findButtons('先导智能').length);
    assert.equal(h.findButtons('赣锋锂业').length, 0);
    assert.match(h.collectText(), /A · 订单披露/);
    selectOption(h, '档位筛选', 'C');
    await h.flushPromises();
    assert.ok(h.findButtons('赣锋锂业').length);
    assert.equal(h.findButtons('先导智能').length, 0);
    assert.match(h.collectText(), /C · 关联待核/);
    assert.match(h.collectText(), /36\.10/);
  } finally {
    h.cleanup();
  }
});
