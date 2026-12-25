const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '..', 'index.html'), 'utf8');
const start = html.indexOf('// ---------------- 手动数据同步');
const end = html.indexOf('\n})();\n</script>', start);
assert.ok(start > 0 && end > start);

async function panel(kind, options = {}) {
  const banner = {innerHTML: '', querySelector: () => null};
  const state = {status: 'idle', has_market: true, market_date: '2026-12-21',
    window: {kind, hint: kind === 'pause' ? '午休，13:00 起可刷新' : ''}, ...options};
  const window = {scrollTo() {}, HithinkUI: {applyLiveSnapshot(data) { window.radar = data; }}};
  const S = {
    market: {date: state.market_date, indices: [{code: 'i', price: 20}]},
    holdings: [{code: 'a', cost: 10, quantity: 100, stop_dyn: {stop: 9, rule: 'trail'}}],
    watch: [{code: 'a'}, {code: 'b', price: 2}],
  };
  const context = {
    window, S, current: 'market', $: () => banner, he: String,
    api: async () => state, renderWatchTable() {}, renderIndexCards() {},
    toast: (msg) => { window.message = msg; },
  };
  vm.runInNewContext(html.slice(start, end), context);
  window._openDataSync();
  await new Promise(resolve => setImmediate(resolve));
  return {banner, window, state, S, context};
}

test('盘中只允许 live，午休可检查时段，盘后三种原有入口保留', async () => {
  const kinds = {live: ['live'], pause: [], eod: ['quick', 'eod', 'full']};
  for (const [kind, expected] of Object.entries(kinds)) {
    const {banner} = await panel(kind);
    const modes = Array.from(banner.innerHTML.matchAll(/_startDataSync\('(\w+)'/g), m => m[1]);
    assert.deepEqual(modes, expected);
    if (kind === 'pause') {
      assert.match(banner.innerHTML, /13:00/);
      assert.match(banner.innerHTML, /重新检查时段/);
    }
  }
});

test('盘中重复点击只提交一次，报价更新不改收盘价、止损线和缺报价的行', async () => {
  const {window, S, banner, state, context} = await panel('live');
  const requests = [];
  const prices = {i: {price: 21}, a: {price: 11, risk: {stop: 9, status: 'hold'}}};
  context.apiSend = async (path, method, body) => {
    requests.push([path, method, body.mode]);
    return {started: true, status: {...state, mode: 'live', run_id: 'a1', status: 'partial',
      live: {prices, radar: {watch_count: 1}}}};
  };
  await Promise.all([window._startDataSync('live'), window._startDataSync('live')]);
  assert.deepEqual(requests, [['/api/sync/run', 'POST', 'live']]);
  assert.equal(S.livePrices.i.price, 21);
  assert.equal(S.market.indices[0].price, 20);
  assert.equal(S.holdings[0].pnl, 10);
  assert.equal(S.holdings[0].market_value, 1100);
  assert.equal(S.holdings[0].stop_dyn.rule, 'trail');
  assert.equal(S.holdings[0].stop_dyn.status, 'hold');
  assert.equal(S.holdings[0].stop_dyn.stop, 9);
  assert.equal(S.watch[0].price, 11);
  assert.equal(S.watch[1].price, 2);
  assert.equal(window.radar.watch_count, 1);
  assert.match(banner.innerHTML, /部分盘中报价未更新/);
  assert.doesNotMatch(banner.innerHTML, /location.reload/);
});

test('旧页面跨过收盘时只展示时段变化，不自动重试盘后同步', async () => {
  const {window, banner, context, state, S} = await panel('live');
  const modes = [];
  context.apiSend = async (_, method, body) => {
    modes.push(body.mode);
    return {started: false, reason: '交易时段已切换', status: {...state, window: {kind: 'eod'}}};
  };
  await window._startDataSync('live');
  assert.deepEqual(modes, ['live']);
  assert.equal(window.message, '交易时段已切换');
  assert.match(banner.innerHTML, /快速同步（收盘快照）/);
  assert.equal(S.livePrices, undefined);
});

test('从其他页面读取状态不会在当前页面误报已刷新', async () => {
  const {banner} = await panel('live', {run_id: 'old', mode: 'live', status: 'ok'});
  assert.doesNotMatch(banner.innerHTML, /盘中行情已刷新/);
  assert.match(banner.innerHTML, /快速同步 · 刷新盘中行情/);
});
