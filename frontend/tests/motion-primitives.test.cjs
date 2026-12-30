const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const esbuild = require(path.resolve(__dirname, '../../web/node_modules/esbuild'));

const ROOT = path.resolve(__dirname, '../..');
const FORMAT_TS = path.join(ROOT, 'web/src/lib/format.ts');
const METRIC_NUMBER_TSX = path.join(ROOT, 'web/src/components/MetricNumber.tsx');
const SHUFFLE_TSX = path.join(ROOT, 'web/src/components/reactbits/Shuffle.tsx');
const HEXAGON_TSX = path.join(ROOT, 'web/src/components/animate-ui/HexagonBackground.tsx');
const UI_TSX = path.join(ROOT, 'web/src/components/ui.tsx');
const HOLDINGS_TSX = path.join(ROOT, 'web/src/pages/HoldingsPage.tsx');

async function loadModuleFromFile(filePath, stubMap = {}) {
  const plugin = {
    name: 'motion-test-stubs',
    setup(build) {
      build.onResolve({ filter: /.*/ }, (args) => {
        if (args.path in stubMap) {
          return { path: args.path, namespace: 'test-stub' };
        }
        if (args.path.startsWith('.')) {
          const resolved = path.resolve(args.resolveDir, args.path).replace(/\.(ts|tsx|js|jsx)$/, '');
          if (resolved in stubMap) {
            return { path: resolved, namespace: 'test-stub' };
          }
        }
        return null;
      });
      build.onLoad({ filter: /.*/, namespace: 'test-stub' }, (args) => ({
        contents: `module.exports = globalThis.__MOTION_TEST_STUBS__[${JSON.stringify(args.path)}];`,
        loader: 'js',
      }));
    },
  };

  const out = await esbuild.build({
    entryPoints: [filePath],
    bundle: true,
    write: false,
    format: 'cjs',
    platform: 'node',
    target: 'node20',
    jsx: 'automatic',
    plugins: [plugin],
  });
  const mod = { exports: {} };
  const wrapper = `(function(exports, require, module){ ${out.outputFiles[0].text}\n})`;
  vm.runInThisContext(wrapper, { filename: filePath })(mod.exports, require, mod);
  return mod.exports;
}

function makeElement(type, props) {
  return { type, props: props || {} };
}

function collectNodes(node, pred, out = []) {
  if (node == null || typeof node === 'boolean') return out;
  if (Array.isArray(node)) {
    for (const c of node) collectNodes(c, pred, out);
    return out;
  }
  if (typeof node === 'object') {
    if (pred(node)) out.push(node);
    if (node.props && node.props.children !== undefined) {
      collectNodes(node.props.children, pred, out);
    }
  }
  return out;
}

function extractText(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(extractText).join('');
  if (typeof node === 'object' && node.props) return extractText(node.props.children);
  return '';
}

function createHooksHarness(extraReact = {}) {
  let states = [];
  let refs = [];
  let memos = [];
  let effects = [];
  let stateIdx = 0;
  let refIdx = 0;
  let memoIdx = 0;
  let effectIdx = 0;
  let mounted = true;
  let renderFn = null;
  let tree = null;

  function depsChanged(a, b) {
    if (!a || !b || a.length !== b.length) return true;
    for (let i = 0; i < a.length; i += 1) {
      if (!Object.is(a[i], b[i])) return true;
    }
    return false;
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

  function render() {
    if (!mounted) return tree;
    stateIdx = 0;
    refIdx = 0;
    memoIdx = 0;
    effectIdx = 0;
    tree = renderFn();
    return tree;
  }

  const react = {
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
          if (mounted && renderFn) {
            render();
            flushEffects();
          }
        }
      };
      return [states[idx], setState];
    },
    useRef(init) {
      const idx = refIdx++;
      if (!(idx in refs)) refs[idx] = { current: init };
      return refs[idx];
    },
    useMemo(factory, deps) {
      const idx = memoIdx++;
      const prev = memos[idx];
      if (!prev || depsChanged(prev.deps, deps)) {
        memos[idx] = { value: factory(), deps };
      }
      return memos[idx].value;
    },
    useCallback(fn, deps) {
      return react.useMemo(() => fn, deps);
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
    useLayoutEffect(create, deps) {
      return react.useEffect(create, deps);
    },
    ...extraReact,
  };

  return {
    react,
    jsx: {
      jsx: makeElement,
      jsxs: makeElement,
      Fragment: Symbol('Fragment'),
    },
    mount(fn, onRendered) {
      renderFn = fn;
      render();
      if (onRendered) onRendered(tree);
      flushEffects();
      return tree;
    },
    rerender(fn, onRendered) {
      if (fn) renderFn = fn;
      render();
      if (onRendered) onRendered(tree);
      flushEffects();
      return tree;
    },
    getTree: () => tree,
    unmount() {
      mounted = false;
      for (let i = effects.length - 1; i >= 0; i -= 1) {
        if (typeof effects[i].cleanup === 'function') {
          effects[i].cleanup();
          effects[i].cleanup = null;
        }
      }
    },
  };
}

function createFakeDomElement(tag = 'div', attrs = {}) {
  const listeners = new Map();
  const el = {
    nodeType: 1,
    tagName: tag.toUpperCase(),
    offsetWidth: 20,
    offsetHeight: 20,
    get offsetParent() {
      return el.parentElement;
    },
    dataset: {},
    style: {
      transform: '',
      transformOrigin: '',
      perspective: '',
      color: '',
      display: '',
      cssText: '',
      getPropertyValue(k) {
        return this[k] || '';
      },
      setProperty(k, v) {
        this[k] = v;
      },
      removeProperty(k) {
        delete this[k];
      },
    },
    children: [],
    parentElement: null,
    get parentNode() {
      return el.parentElement;
    },
    _text: '',
    _rect: { left: 0, top: 0, width: 0, height: 0 },
    setAttribute(k, v) {
      attrs[k] = String(v);
      if (k.startsWith('data-')) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        el.dataset[camel] = String(v);
      }
    },
    getAttribute(k) {
      return k in attrs ? attrs[k] : null;
    },
    getBoundingClientRect() {
      return { ...el._rect };
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type).add(fn);
    },
    removeEventListener(type, fn) {
      listeners.get(type)?.delete(fn);
    },
    dispatch(type, evt = {}) {
      for (const fn of listeners.get(type) || []) fn(evt);
    },
    listenerCount(type) {
      return listeners.get(type)?.size || 0;
    },
    appendChild(child) {
      child.parentElement = el;
      el.children.push(child);
      return child;
    },
    removeChild(child) {
      el.children = el.children.filter((c) => c !== child);
      child.parentElement = null;
      return child;
    },
    querySelectorAll(selector) {
      const m = selector.match(/^\[([^=\]]+)="([^"]*)"\]$/);
      const out = [];
      const walk = (node) => {
        for (const c of node.children) {
          if (m && c.getAttribute(m[1]) === m[2]) out.push(c);
          walk(c);
        }
      };
      walk(el);
      return out;
    },
    get textContent() {
      if (el.children.length === 0) return el._text;
      return el.children.map((c) => c.textContent).join('');
    },
    set textContent(v) {
      el.children = [];
      el._text = v == null ? '' : String(v);
    },
  };
  for (const [k, v] of Object.entries(attrs)) {
    el.setAttribute(k, v);
  }
  return el;
}

function hydrateFakeDom(vnode, target = createFakeDomElement('div')) {
  if (vnode == null || typeof vnode === 'boolean') return target;
  if (typeof vnode === 'string' || typeof vnode === 'number') {
    const t = createFakeDomElement('#text');
    t._text = String(vnode);
    target.appendChild(t);
    return target;
  }
  if (Array.isArray(vnode)) {
    for (const c of vnode) hydrateFakeDom(c, target);
    return target;
  }
  if (typeof vnode === 'object') {
    const tag = typeof vnode.type === 'string' ? vnode.type : 'div';
    const attrs = {};
    for (const [k, v] of Object.entries(vnode.props || {})) {
      if (k === 'children' || k === 'ref' || k === 'style' || typeof v === 'function') continue;
      if (v !== undefined && v !== null) attrs[k] = v;
    }
    const el = createFakeDomElement(tag, attrs);
    if (typeof vnode.props?.ref === 'function') vnode.props.ref(el);
    else if (vnode.props?.ref && typeof vnode.props.ref === 'object') vnode.props.ref.current = el;
    hydrateFakeDom(vnode.props?.children, el);
    target.appendChild(el);
    return el;
  }
  return target;
}

/* ============================================================================
 * 1. MetricNumber formatting & edge-case parity against web/src/lib/format.ts
 * ========================================================================== */

test('MetricNumber matches format.ts across finite, non-finite, -0, -0.0001, 0, billion, and masked edge cases', async () => {
  const { formatToData } = await import(
    path.join(ROOT, 'web/node_modules/number-flow/dist/index.mjs')
  );
  const formatMod = await loadModuleFromFile(FORMAT_TS);

  const NumberFlowStub = function NumberFlowStub() {
    return null;
  };
  const NumberFlowGroupStub = function NumberFlowGroupStub({ children }) {
    return children;
  };

  const nfExport = Object.assign(NumberFlowStub, {
    __esModule: true,
    default: NumberFlowStub,
    NumberFlowGroup: NumberFlowGroupStub,
  });

  globalThis.__MOTION_TEST_STUBS__ = {
    react: { createElement: makeElement },
    'react/jsx-runtime': { jsx: makeElement, jsxs: makeElement, Fragment: Symbol('Fragment') },
    '@number-flow/react': nfExport,
  };

  const { MetricNumber } = await loadModuleFromFile(METRIC_NUMBER_TSX, globalThis.__MOTION_TEST_STUBS__);

  function renderMetric(props) {
    const tree = MetricNumber(props);
    assert.equal(tree.props['data-metric-number'], 'true');
    assert.match(tree.props.className, /\btabular-nums\b/);
    const nfNodes = collectNodes(tree, (n) => typeof n.type === 'function');
    if (nfNodes.length === 0) {
      return { mountedFlow: false, text: extractText(tree), flowProps: null };
    }
    assert.equal(nfNodes.length, 1);
    const p = nfNodes[0].props;
    const formatted = formatToData(
      p.value,
      new Intl.NumberFormat(p.locales, p.format),
      p.prefix,
      p.suffix,
    );
    return { mountedFlow: true, text: formatted.valueAsString, flowProps: p };
  }

  // Non-finite inputs never mount NumberFlow and render fallback '—'
  for (const bad of [null, undefined, Number.NaN, Infinity, -Infinity]) {
    for (const mode of ['number', 'pct', 'signed', 'money', 'billion', 'int']) {
      const res = renderMetric({ value: bad, mode });
      assert.equal(res.mountedFlow, false, `mode=${mode} val=${String(bad)} must not mount NumberFlow`);
      assert.equal(res.text, '—');
    }
    assert.equal(renderMetric({ value: bad, fallback: 'N/A' }).text, 'N/A');
  }

  // Privacy masking takes precedence over finite, zero, and null/NaN values
  for (const val of [12345.67, 0, -0, null, Number.NaN]) {
    const maskedDefault = renderMetric({ value: val, mode: 'money', masked: true });
    assert.equal(maskedDefault.mountedFlow, false);
    assert.equal(maskedDefault.text, '****');

    const maskedCustom = renderMetric({ value: val, mode: 'pct', masked: true, maskText: '***' });
    assert.equal(maskedCustom.mountedFlow, false);
    assert.equal(maskedCustom.text, '***');
  }

  // -0 and -0.0001 normalize cleanly to positive zero across all modes (eliminating '-0.00' artifacts)
  for (const nearZero of [-0, 0, -0.0001, -0.004]) {
    const numRes = renderMetric({ value: nearZero, mode: 'number', digits: 2 });
    assert.equal(Object.is(numRes.flowProps.value, -0), false);
    assert.equal(numRes.text, '0.00');

    const pctRes = renderMetric({ value: nearZero, mode: 'pct', digits: 2 });
    assert.equal(pctRes.text, '0.00%');

    const signedRes = renderMetric({ value: nearZero, mode: 'signed', digits: 2 });
    assert.equal(signedRes.text, '0.00');

    const moneyRes = renderMetric({ value: nearZero, mode: 'money' });
    assert.equal(moneyRes.text, '¥0.00');

    const intRes = renderMetric({ value: nearZero, mode: 'int' });
    assert.equal(intRes.text, '0');

    const billionRes = renderMetric({ value: nearZero, mode: 'billion' });
    assert.equal(billionRes.text, '+0.00亿');
  }

  // Exact parity against format.ts on representative positive, zero, negative, and billion values
  const samples = [0, 1.234, -1.234, 1234.5, -1234.5, 1e8, -1e8, 2.56e8, -3.45e8];
  for (const v of samples) {
    assert.equal(renderMetric({ value: v, mode: 'number', digits: 2 }).text, formatMod.fmtNum(v, 2));
    assert.equal(renderMetric({ value: v, mode: 'int' }).text, formatMod.fmtLocale(v, 0));
    assert.equal(renderMetric({ value: v, mode: 'pct', digits: 2 }).text, formatMod.fmtPct(v, 2));
    assert.equal(renderMetric({ value: v, mode: 'signed', digits: 2 }).text, formatMod.fmtSigned(v, 2));
    assert.equal(renderMetric({ value: v, mode: 'money' }).text, formatMod.fmtMoney(v));
    if (Math.abs(v) >= 0.005e8 || v === 0) {
      assert.equal(renderMetric({ value: v, mode: 'billion' }).text, formatMod.fmtBillion(v));
    } else {
      // Near-zero negative inputs normalize to +0.00亿 instead of format.ts '-0.00亿'
      assert.equal(renderMetric({ value: v, mode: 'billion' }).text, '+0.00亿');
    }
  }

  // Digits clamping and custom prefix/suffix overrides
  assert.equal(renderMetric({ value: 12.3456, mode: 'number', digits: -3 }).text, '12');
  assert.equal(renderMetric({ value: 1.2, mode: 'number', digits: 9 }).text, '1.200000');
  assert.equal(renderMetric({ value: 3.21, mode: 'signed', suffix: ' 个百分点' }).text, '+3.21 个百分点');
  assert.equal(renderMetric({ value: 12.5, mode: 'money', prefix: '$' }).text, '$12.50');
});

/* ============================================================================
 * 2. Shuffle CJK vs ASCII handling, reduced-motion, textContent & cleanup
 * ========================================================================== */

test('Shuffle preserves exact textContent, never scrambles CJK to ASCII, respects reduced motion, and cleans up on unmount', async () => {
  const gsapPath = require.resolve(path.join(ROOT, 'web/node_modules/gsap'));
  const gsapReactSrc = fs.readFileSync(
    path.join(ROOT, 'web/node_modules/@gsap/react/dist/index.js'),
    'utf8',
  );

  const prevWindow = globalThis.window;
  const prevDocument = globalThis.document;
  const prevGetComputedStyle = globalThis.getComputedStyle;

  let reducedMatch = false;
  const mqlListeners = new Set();

  globalThis.getComputedStyle = (el) => ({
    transform: el?.style?.transform || 'none',
    transformOrigin: el?.style?.transformOrigin || '50% 50%',
    color: el?.style?.color || 'rgb(0, 0, 0)',
    getPropertyValue(k) {
      return this[k] || el?.style?.[k] || (k === 'transform' ? 'none' : '0px');
    },
  });
  globalThis.window = {
    getComputedStyle: globalThis.getComputedStyle,
    matchMedia() {
      return {
        get matches() {
          return reducedMatch;
        },
        addEventListener(_ev, fn) {
          mqlListeners.add(fn);
        },
        removeEventListener(_ev, fn) {
          mqlListeners.delete(fn);
        },
      };
    },
  };
  globalThis.document = {
    documentElement: createFakeDomElement('html'),
    body: createFakeDomElement('body'),
    createElement: (tag) => createFakeDomElement(tag),
  };
  globalThis.window.document = globalThis.document;

  for (const k of Object.keys(require.cache)) {
    if (k.includes(`${path.sep}gsap${path.sep}`)) delete require.cache[k];
  }
  const { gsap } = require(gsapPath);

  try {
    const harness = createHooksHarness();

    // Load @gsap/react against our React hook harness
    const gsapReactMod = { exports: {} };
    new Function('exports', 'require', 'module', gsapReactSrc)(
      gsapReactMod.exports,
      (id) => {
        if (id === 'react') return harness.react;
        if (id === 'gsap') return gsap;
        return require(id);
      },
      gsapReactMod,
    );

    const createdTimelines = [];
    const origTimeline = gsap.timeline.bind(gsap);
    const wrappedGsap = Object.assign(Object.create(Object.getPrototypeOf(gsap)), gsap, {
      registerPlugin() {},
      set: gsap.set.bind(gsap),
      timeline(cfg) {
        const tl = origTimeline({ ...cfg, paused: true });
        const origFromTo = tl.fromTo.bind(tl);
        tl._recordedTweens = [];
        tl.fromTo = (target, fromVars, toVars, pos) => {
          tl._recordedTweens.push({ target, fromVars, toVars, pos });
          return origFromTo(target, fromVars, toVars, pos);
        };
        createdTimelines.push(tl);
        return tl;
      },
    });
    wrappedGsap.default = wrappedGsap;

    globalThis.__MOTION_TEST_STUBS__ = {
      react: harness.react,
      'react/jsx-runtime': harness.jsx,
      gsap: wrappedGsap,
      '@gsap/react': gsapReactMod.exports,
    };

    const { Shuffle } = await loadModuleFromFile(SHUFFLE_TSX, globalThis.__MOTION_TEST_STUBS__);

    // Case A: Mixed CJK + ASCII + space preserves exact textContent and never uses sr-only duplicates
    const mixed = '大盘概览 AI4A';
    let domRoot = null;
    const tree = harness.mount(
      () => Shuffle({ text: mixed, shuffleTimes: 2 }),
      (vnode) => {
        domRoot = hydrateFakeDom(vnode, createFakeDomElement('div'));
      },
    );

    assert.equal(domRoot.getAttribute('data-shuffle'), 'true');
    assert.equal(domRoot.getAttribute('aria-label'), mixed);

    // Verify baseline-safe clipPath (never overflow-hidden)
    const charWrappers = domRoot.children.filter((c) => c.getAttribute('aria-hidden') === 'true');
    assert.equal(charWrappers.length, Array.from(mixed).length);

    // Verify CJK glyphs have NO onUpdate scramble and ASCII glyphs DO scramble through ASCII pools only
    const lastTl = createdTimelines[createdTimelines.length - 1];
    assert.ok(lastTl && lastTl._recordedTweens.length > 0);

    const cjkTweens = lastTl._recordedTweens.filter((t) => /[\u4e00-\u9fff]/.test(t.target.dataset.origChar));
    const asciiTweens = lastTl._recordedTweens.filter((t) => /[A-Za-z0-9]/.test(t.target.dataset.origChar));
    assert.equal(cjkTweens.length, 4);
    assert.equal(asciiTweens.length, 4);

    for (const ct of cjkTweens) {
      assert.equal(ct.toVars.onUpdate, undefined, 'CJK glyph must not scramble via ASCII charset');
      assert.equal(ct.target.textContent, ct.target.dataset.origChar);
    }

    for (const at of asciiTweens) {
      assert.equal(typeof at.toVars.onUpdate, 'function');
      const fakeTweenEarly = { progress: () => 0.25 };
      at.toVars.onUpdate.call(fakeTweenEarly);
      assert.match(at.target.textContent, /^[A-Za-z0-9]$/, 'ASCII scramble must stay within ASCII/digit pool');
      const fakeTweenSettled = { progress: () => 0.85 };
      at.toVars.onUpdate.call(fakeTweenSettled);
      assert.equal(at.target.textContent, at.target.dataset.origChar);
    }

    // Complete timeline and verify exact restoration without duplicate text nodes
    lastTl.progress(1);
    assert.equal(domRoot.textContent, mixed, 'settled textContent must equal text verbatim with no duplicate text nodes');

    // Case B: Empty string and astral-plane characters
    const astral = '🚀A股';
    let domAstral = null;
    harness.rerender(
      () => Shuffle({ text: astral, triggerKey: 'astral' }),
      (vnode) => {
        domAstral = hydrateFakeDom(vnode, createFakeDomElement('div'));
      },
    );
    createdTimelines[createdTimelines.length - 1].progress(1);
    assert.equal(domAstral.textContent, astral);

    let domEmpty = null;
    harness.rerender(
      () => Shuffle({ text: '', triggerKey: 'empty' }),
      (vnode) => {
        domEmpty = hydrateFakeDom(vnode, createFakeDomElement('div'));
      },
    );
    assert.equal(domEmpty.textContent, '');

    // Case C: Reduced-motion bypasses GSAP timeline creation & renders plain text
    reducedMatch = true;
    const beforeReducedCount = createdTimelines.length;
    const reducedHarness = createHooksHarness();
    const gsapReactMod2 = { exports: {} };
    new Function('exports', 'require', 'module', gsapReactSrc)(
      gsapReactMod2.exports,
      (id) => (id === 'react' ? reducedHarness.react : id === 'gsap' ? gsap : require(id)),
      gsapReactMod2,
    );
    globalThis.__MOTION_TEST_STUBS__ = {
      react: reducedHarness.react,
      'react/jsx-runtime': reducedHarness.jsx,
      gsap: wrappedGsap,
      '@gsap/react': gsapReactMod2.exports,
    };
    const { Shuffle: ShuffleReduced } = await loadModuleFromFile(SHUFFLE_TSX, globalThis.__MOTION_TEST_STUBS__);
    const reducedTree = reducedHarness.mount(() => ShuffleReduced({ text: '策略实验室' }));
    assert.equal(createdTimelines.length, beforeReducedCount, 'reduced motion must not create GSAP timelines');
    assert.equal(extractText(reducedTree), '策略实验室');
    assert.equal(reducedTree.props.children, '策略实验室');

    // Case D: Unmount kills active timelines and cleans up matchMedia listeners
    const listenersBeforeUnmount = mqlListeners.size;
    harness.unmount();
    reducedHarness.unmount();
    assert.ok(mqlListeners.size < listenersBeforeUnmount, 'unmount must remove matchMedia listener');
    assert.equal(lastTl.isActive(), false);
  } finally {
    globalThis.window = prevWindow;
    globalThis.document = prevDocument;
    globalThis.getComputedStyle = prevGetComputedStyle;
  }
});

test('Shuffle kills prior timelines immediately on rapid dependency updates (revertOnUpdate: true) and fires onShuffleComplete once', async () => {
  const gsapPath = require.resolve(path.join(ROOT, 'web/node_modules/gsap'));
  const gsapReactSrc = fs.readFileSync(
    path.join(ROOT, 'web/node_modules/@gsap/react/dist/index.js'),
    'utf8',
  );

  const prevWindow = globalThis.window;
  const prevDocument = globalThis.document;
  const prevGetComputedStyle = globalThis.getComputedStyle;

  globalThis.getComputedStyle = (el) => ({
    transform: el?.style?.transform || 'none',
    transformOrigin: el?.style?.transformOrigin || '50% 50%',
    color: el?.style?.color || 'rgb(0, 0, 0)',
    getPropertyValue(k) {
      return this[k] || el?.style?.[k] || (k === 'transform' ? 'none' : '0px');
    },
  });
  globalThis.window = {
    getComputedStyle: globalThis.getComputedStyle,
    matchMedia: () => ({
      matches: false,
      addEventListener() {},
      removeEventListener() {},
    }),
  };
  globalThis.document = {
    documentElement: createFakeDomElement('html'),
    body: createFakeDomElement('body'),
    createElement: (tag) => createFakeDomElement(tag),
  };
  globalThis.window.document = globalThis.document;

  for (const k of Object.keys(require.cache)) {
    if (k.includes(`${path.sep}gsap${path.sep}`)) delete require.cache[k];
  }
  const { gsap } = require(gsapPath);

  const createdTimelines = [];
  const harness = createHooksHarness();

  try {
    // Load real @gsap/react against the hook harness (no mocked useGSAP)
    const gsapReactMod = { exports: {} };
    new Function('exports', 'require', 'module', gsapReactSrc)(
      gsapReactMod.exports,
      (id) => {
        if (id === 'react') return harness.react;
        if (id === 'gsap') return gsap;
        return require(id);
      },
      gsapReactMod,
    );

    const origTimeline = gsap.timeline.bind(gsap);
    const wrappedGsap = Object.assign(Object.create(Object.getPrototypeOf(gsap)), gsap, {
      registerPlugin() {},
      set: gsap.set.bind(gsap),
      timeline(cfg) {
        const tl = origTimeline({ ...cfg, paused: true });
        tl._killCalls = 0;
        const origKill = tl.kill.bind(tl);
        tl.kill = (...args) => {
          tl._killCalls += 1;
          return origKill(...args);
        };
        createdTimelines.push(tl);
        return tl;
      },
    });
    wrappedGsap.default = wrappedGsap;

    globalThis.__MOTION_TEST_STUBS__ = {
      react: harness.react,
      'react/jsx-runtime': harness.jsx,
      gsap: wrappedGsap,
      '@gsap/react': gsapReactMod.exports,
    };

    const { Shuffle } = await loadModuleFromFile(SHUFFLE_TSX, globalThis.__MOTION_TEST_STUBS__);

    // Persistent DOM root matching React's <Tag ref={setRef}> across updates
    let domRoot = null;
    const syncPersistentDom = (vnode) => {
      if (!domRoot) {
        domRoot = createFakeDomElement(typeof vnode.type === 'string' ? vnode.type : 'span');
      }
      domRoot.children = [];
      for (const [k, v] of Object.entries(vnode.props || {})) {
        if (k === 'children' || k === 'ref' || k === 'style' || typeof v === 'function') continue;
        if (v !== undefined && v !== null) domRoot.setAttribute(k, v);
      }
      if (typeof vnode.props?.ref === 'function') vnode.props.ref(domRoot);
      hydrateFakeDom(vnode.props?.children, domRoot);
    };

    const completions = [];

    // 1) Initial mount: 'market'
    harness.mount(
      () => Shuffle({ text: 'market', triggerKey: 'market', onShuffleComplete: () => completions.push('market') }),
      syncPersistentDom,
    );
    assert.equal(createdTimelines.length, 1);
    const tlMarket = createdTimelines[0];
    assert.equal(tlMarket._killCalls, 0);
    assert.deepEqual(gsap.globalTimeline.getChildren(false, true, true), [tlMarket]);

    // 2) Rapid dependency update: 'market' -> 'radar'
    harness.rerender(
      () => Shuffle({ text: 'radar', triggerKey: 'radar', onShuffleComplete: () => completions.push('radar') }),
      syncPersistentDom,
    );
    assert.equal(createdTimelines.length, 2);
    const tlRadar = createdTimelines[1];
    assert.ok(tlMarket._killCalls >= 1, 'prior timeline for "market" must have tl.kill() called immediately');
    assert.equal(Boolean(tlMarket.parent), false, 'prior timeline for "market" must be detached from globalTimeline');
    assert.equal(tlRadar._killCalls, 0);
    assert.deepEqual(gsap.globalTimeline.getChildren(false, true, true), [tlRadar]);

    // 3) Rapid dependency update: 'radar' -> 'sector'
    harness.rerender(
      () => Shuffle({ text: 'sector', triggerKey: 'sector', onShuffleComplete: () => completions.push('sector') }),
      syncPersistentDom,
    );
    assert.equal(createdTimelines.length, 3);
    const tlSector = createdTimelines[2];
    assert.ok(tlRadar._killCalls >= 1, 'prior timeline for "radar" must have tl.kill() called immediately');
    assert.equal(Boolean(tlRadar.parent), false, 'prior timeline for "radar" must be detached from globalTimeline');
    assert.equal(tlSector._killCalls, 0);
    assert.deepEqual(gsap.globalTimeline.getChildren(false, true, true), [tlSector]);
    assert.deepEqual(completions, []);

    // Complete all remaining live timelines attached to GSAP globalTimeline
    for (const liveTl of gsap.globalTimeline.getChildren(false, true, true)) {
      liveTl.progress(1);
    }
    assert.deepEqual(completions, ['sector'], 'onShuffleComplete must fire only once for the final target');
    assert.equal(domRoot.textContent, 'sector');

    // 4) Also verify triggerKey-only rapid updates ('k1' -> 'k2') kill prior timeline immediately
    const keyCompletions = [];
    harness.rerender(
      () => Shuffle({ text: 'sector', triggerKey: 'k1', onShuffleComplete: () => keyCompletions.push('k1') }),
      syncPersistentDom,
    );
    assert.ok(tlSector._killCalls >= 1);
    const tlK1 = createdTimelines[3];

    harness.rerender(
      () => Shuffle({ text: 'sector', triggerKey: 'k2', onShuffleComplete: () => keyCompletions.push('k2') }),
      syncPersistentDom,
    );
    const tlK2 = createdTimelines[4];
    assert.ok(tlK1._killCalls >= 1, 'triggerKey change must kill prior timeline immediately');
    assert.deepEqual(gsap.globalTimeline.getChildren(false, true, true), [tlK2]);

    for (const liveTl of gsap.globalTimeline.getChildren(false, true, true)) {
      liveTl.progress(1);
    }
    assert.deepEqual(keyCompletions, ['k2']);
    assert.equal(domRoot.textContent, 'sector');

    harness.unmount();
    assert.ok(tlK2._killCalls >= 1);
    assert.equal(gsap.globalTimeline.getChildren(false, true, true).length, 0);
  } finally {
    harness.unmount();
    for (const tl of createdTimelines) {
      try {
        tl.kill();
      } catch {
        // ignore
      }
    }
    globalThis.window = prevWindow;
    globalThis.document = prevDocument;
    globalThis.getComputedStyle = prevGetComputedStyle;
  }
});

/* ============================================================================
 * 3. HexagonBackground cell-count cap, pointer-events-none & observer cleanup
 * ========================================================================== */

test('HexagonBackground caps cell count on huge dimensions, preserves pointer-events-none, and cleans up observers/listeners', async () => {
  const prevWindow = globalThis.window;
  const prevResizeObserver = globalThis.ResizeObserver;

  let activeRo = null;
  let disconnectCalls = 0;

  class MockResizeObserver {
    constructor(cb) {
      this.cb = cb;
      this.observed = null;
      activeRo = this;
    }
    observe(el) {
      this.observed = el;
    }
    disconnect() {
      disconnectCalls += 1;
    }
    emit(width, height) {
      this.cb([{ contentRect: { width, height } }]);
    }
  }

  globalThis.ResizeObserver = MockResizeObserver;
  globalThis.window = {
    addEventListener() {},
    removeEventListener() {},
  };

  try {
    const harness = createHooksHarness();
    globalThis.__MOTION_TEST_STUBS__ = {
      react: harness.react,
      'react/jsx-runtime': harness.jsx,
      '../../lib/utils': {
        cn: (...xs) => xs.filter(Boolean).join(' '),
      },
    };

    const { HexagonBackground } = await loadModuleFromFile(HEXAGON_TSX, globalThis.__MOTION_TEST_STUBS__);

    const hostEl = createFakeDomElement('section');
    const hexRefBox = { current: null };

    // Mount with interactive={true}
    const tree = harness.mount(() =>
      HexagonBackground({
        hexagonSize: 42,
        hexagonMargin: 2,
        interactive: true,
        tone: 'subtle',
        fade: 'edges',
      }),
    );

    assert.equal(tree.props['data-hexagon-bg'], 'true');
    assert.equal(tree.props['aria-hidden'], 'true');
    assert.match(tree.props.className, /\bpointer-events-none\b/);

    // Hydrate root ref so ResizeObserver & pointer listener bind to real fake DOM nodes
    const hydrated = hydrateFakeDom(tree, hostEl);
    hydrated._rect = { left: 0, top: 0, width: 1440, height: 900 };
    hexRefBox.current = hydrated;

    // Re-mount cleanly with pre-attached ref via wrapper
    harness.unmount();

    const harness2 = createHooksHarness();
    globalThis.__MOTION_TEST_STUBS__.react = harness2.react;
    globalThis.__MOTION_TEST_STUBS__['react/jsx-runtime'] = harness2.jsx;
    const { HexagonBackground: Hex2 } = await loadModuleFromFile(HEXAGON_TSX, globalThis.__MOTION_TEST_STUBS__);

    const host2 = createFakeDomElement('section');
    const hexDom = createFakeDomElement('div');
    hexDom._rect = { left: 0, top: 0, width: 1440, height: 900 };
    host2.appendChild(hexDom);

    // Pre-seed ref slot by calling Hex2 once with ref hooked
    const origUseRef = harness2.react.useRef;
    let firstRef = true;
    harness2.react.useRef = (init) => {
      const r = origUseRef(init);
      if (firstRef) {
        firstRef = false;
        r.current = hexDom;
      }
      return r;
    };

    const countHexCells = (vnode) => collectNodes(vnode, (n) => /\bhexagon-cell\b/.test(n.props?.className || '')).length;

    let currentTree = harness2.mount(() => Hex2({ hexagonSize: 42, hexagonMargin: 2, interactive: true }));
    assert.ok(activeRo);

    // Probe mobile, desktop, 4K, and huge dimensions: total rendered cells must never exceed 420
    for (const [w, h] of [
      [390, 844],
      [1440, 900],
      [3840, 2160],
      [10000, 10000],
      [20000, 20000],
    ]) {
      activeRo.emit(w, h);
      currentTree = harness2.getTree();
      const cells = countHexCells(currentTree);
      assert.ok(cells > 0 && cells <= 420, `dim ${w}x${h} produced ${cells} cells (expected 1..420)`);
    }

    // Pointer hover highlights one cell without blocking pointer events; pointerleave clears it
    assert.equal(host2.listenerCount('pointermove'), 1);
    assert.equal(host2.listenerCount('pointerleave'), 1);

    host2.dispatch('pointermove', { clientX: 200, clientY: 160 });
    currentTree = harness2.getTree();
    const activeCells = collectNodes(currentTree, (n) => n.props?.['data-hex-active'] === 'true');
    assert.equal(activeCells.length, 1);

    host2.dispatch('pointerleave');
    currentTree = harness2.getTree();
    const clearedCells = collectNodes(currentTree, (n) => n.props?.['data-hex-active'] === 'true');
    assert.equal(clearedCells.length, 0);

    // Unmount disconnects ResizeObserver and removes pointer listeners
    const prevDisconnects = disconnectCalls;
    harness2.unmount();
    assert.equal(disconnectCalls, prevDisconnects + 1);
    assert.equal(host2.listenerCount('pointermove'), 0);
    assert.equal(host2.listenerCount('pointerleave'), 0);
  } finally {
    globalThis.window = prevWindow;
    globalThis.ResizeObserver = prevResizeObserver;
  }
});

/* ============================================================================
 * 4. KpiRibbon integer auto-mode & HoldingsPage privacy masking contract
 * ========================================================================== */

test('KpiRibbon routes numeric integers cleanly and HoldingsPage privacy masks sensitive KPI and detail values', async () => {
  const MetricStub = function MetricStub() {
    return null;
  };
  const GroupStub = function GroupStub({ children }) {
    return makeElement('div', { 'data-group': 'true', children });
  };

  globalThis.__MOTION_TEST_STUBS__ = {
    react: {
      createContext: () => ({}),
      use: () => ({}),
      useCallback: (fn) => fn,
      useEffect: () => {},
      useRef: (v) => ({ current: v }),
      useState: (v) => [v, () => {}],
    },
    'react/jsx-runtime': { jsx: makeElement, jsxs: makeElement, Fragment: Symbol('Fragment') },
    'lucide-react': new Proxy({}, { get: () => () => null }),
    '../lib/format': await loadModuleFromFile(FORMAT_TS),
    './animate-ui/HexagonBackground': { HexagonBackground: () => null },
    './reactbits/Shuffle': { ShuffleText: () => null },
    './MetricNumber': {
      MetricNumber: MetricStub,
      MetricNumberGroup: GroupStub,
    },
  };

  const { KpiRibbon } = await loadModuleFromFile(UI_TSX, globalThis.__MOTION_TEST_STUBS__);
  const ribbonTree = KpiRibbon({
    items: [
      { label: '消息总数', value: 42 },
      { label: '差额', value: null, numeric: { value: 1.5, mode: 'signed', suffix: ' 个百分点' } },
      { label: '文本', value: '暂无' },
    ],
  });

  const metricCalls = collectNodes(ribbonTree, (n) => n.type === MetricStub);
  assert.equal(metricCalls.length, 2);
  assert.deepEqual(metricCalls[0].props, { value: 42, mode: 'int', digits: 0 });
  assert.deepEqual(metricCalls[1].props, { value: 1.5, mode: 'signed', suffix: ' 个百分点' });
  assert.equal(extractText(ribbonTree).includes('暂无'), true);

  // HoldingsPage privacy toggle & masking check
  const prevWindow = globalThis.window;
  const prevLocalStorage = globalThis.localStorage;
  const store = new Map([['astock_holdings_privacy_v1', '1']]);
  globalThis.localStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
  };
  globalThis.window = {
    location: { search: '', hash: '' },
  };

  try {
    const harness = createHooksHarness();
    const holdingsData = [
      {
        code: 'sh600519',
        name: '贵州茅台',
        group: '核心消费',
        cost: 1500,
        quantity: 100,
        price: 1600,
        chg: 1.25,
        pnl: 6.67,
      },
    ];
    const pnlData = {
      summary: {
        day_pnl: 1200,
        day_pct: 0.75,
        total_pnl: 10000,
        all_total: 12000,
        realized_pnl: 2000,
        total_pct: 6.67,
        market_value: 160000,
      },
    };

    const ShuffleStub = function ShuffleStub() {
      return null;
    };
    const HexStub = function HexStub() {
      return null;
    };

    globalThis.__MOTION_TEST_STUBS__ = {
      react: harness.react,
      'react/jsx-runtime': harness.jsx,
      '@tanstack/react-query': {
        useQuery({ queryKey }) {
          const key = queryKey[0];
          if (key === 'holdings') return { data: holdingsData, isLoading: false, isError: false };
          if (key === 'holdings-pnl') return { data: pnlData, isLoading: false, isError: false };
          return { data: [], isLoading: false, isError: false };
        },
        useMutation: () => ({ mutate: () => {}, isPending: false }),
        useQueryClient: () => ({ invalidateQueries: () => {}, setQueryData: () => {} }),
      },
      'lucide-react': new Proxy({}, { get: () => () => null }),
      '../lib/api': { apiFetch: async () => ({}) },
      '../lib/format': await loadModuleFromFile(FORMAT_TS),
      '../components/ui': {
        AiActionButton: () => null,
        ConfirmModal: () => null,
        EmptyState: () => null,
        ErrorState: () => null,
        FilterBar: () => null,
        LoadingBlock: () => null,
        ModalShell: () => null,
        Panel: ({ children }) => makeElement('section', { children }),
        PanelHeader: () => null,
        SegmentedControl: () => null,
        StageBadge: () => null,
        useToast: () => ({ toast: () => {} }),
      },
      '../components/animate-ui/HexagonBackground': { HexagonBackground: HexStub },
      '../components/reactbits/Shuffle': { ShuffleText: ShuffleStub },
      '../components/MetricNumber': {
        MetricNumber: MetricStub,
        MetricNumberGroup: GroupStub,
      },
      '../components/KlineChart': { KlineChart: () => null },
    };

    const { HoldingsPage } = await loadModuleFromFile(HOLDINGS_TSX, globalThis.__MOTION_TEST_STUBS__);
    const tree = harness.mount(() =>
      HoldingsPage({ onOpenRisk: () => {}, onOpenAI: () => {} }),
    );

    // Every MetricNumber rendered under privacy=true must receive masked: true
    const metricsWhenMasked = collectNodes(tree, (n) => n.type === MetricStub);
    assert.ok(metricsWhenMasked.length >= 6);
    for (const m of metricsWhenMasked) {
      assert.equal(m.props.masked, true, 'All HoldingsPage MetricNumbers must have masked=true when privacy is ON');
    }

    // ShuffleText must receive aliased name '持仓A', never '贵州茅台'
    const shufflesWhenMasked = collectNodes(tree, (n) => n.type === ShuffleStub);
    assert.ok(shufflesWhenMasked.length >= 1);
    assert.equal(shufflesWhenMasked[0].props.text, '持仓A');
    assert.equal(extractText(tree).includes('贵州茅台'), false);
    assert.equal(extractText(tree).includes('sh600519'), false);
    assert.equal(extractText(tree).includes('1500'), false);

    // Toggle privacy OFF via button click and verify real name & unmasked MetricNumbers appear
    const privacyBtn = collectNodes(
      tree,
      (n) => n.type === 'button' && extractText(n).includes('隐私遮罩'),
    )[0];
    assert.ok(privacyBtn);
    privacyBtn.props.onClick();

    const treeUnmasked = harness.getTree();
    assert.equal(store.get('astock_holdings_privacy_v1'), '0');
    const metricsWhenUnmasked = collectNodes(treeUnmasked, (n) => n.type === MetricStub);
    for (const m of metricsWhenUnmasked) {
      assert.equal(m.props.masked, false);
    }
    const shufflesWhenUnmasked = collectNodes(treeUnmasked, (n) => n.type === ShuffleStub);
    assert.equal(shufflesWhenUnmasked[0].props.text, '贵州茅台');
  } finally {
    globalThis.window = prevWindow;
    globalThis.localStorage = prevLocalStorage;
  }
});
