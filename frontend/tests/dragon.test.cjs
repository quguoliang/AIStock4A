const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '..', 'index.html'), 'utf8');
function source(name) {
  const start = html.indexOf('  function ' + name + '(');
  assert.ok(start !== -1, 'missing ' + name);
  return html.slice(start, html.indexOf('\n  }', start) + 4);
}
function setup() {
  const plan = {};
  const DG = {data: {date: '2026-12-11', verified_on: '2026-12-14',
                     historical: true, intraday: {}}};
  const ctx = {DG, plan, $: () => plan, fillDgAnchors() {}};
  vm.runInNewContext(['he', 'dgLimitPct', 'dgPlanSignal', 'dgWatchPoints', 'renderDgPlan',
    'dgTrackValue', 'dgTrackDetailHtml', 'dgAnchorOf'].map(source).join('\n'), ctx);
  return ctx;
}

const item = {code: 'sh600001', status: 'confirmed'};
test('反包取建池日，优先采用单股验证，忽略未来矩阵列', () => {
  const c = setup();
  const cells = {'2026-12-11': {status: 'rebound'}, '2026-12-14': {status: 'confirmed'}};
  c.DG.evolution = {stocks: [{code: item.code, cells}]};
  c.renderDgPlan(item.code, item);
  assert.match(c.plan.innerHTML, /反包龙/);
  c.renderDgPlan(item.code, {...item, rebound: false});
  assert.doesNotMatch(c.plan.innerHTML, /反包龙/);
  c.DG.evolution = null;
  c.renderDgPlan(item.code, {...item, rebound: true});
  assert.match(c.plan.innerHTML, /反包龙/);
});

test('未表态不等于低吸，冰点或未确认时买点不亮', () => {
  const c = setup();
  const close = {code: item.code, state: 'pending'};
  c.DG.data.intraday.close = {items: [close]};
  c.renderDgPlan(item.code, item);
  assert.doesNotMatch(c.plan.innerHTML, /✓ 低吸/);
  assert.equal(c.dgPlanSignal(item).label, '待表态');
  close.dip = {hit: true, reason: '量比 < 1'};
  c.renderDgPlan(item.code, item);
  assert.match(c.plan.innerHTML, /✓ 低吸/);
  assert.match(c.plan.innerHTML, /量比 &lt; 1/);
  assert.equal(c.dgPlanSignal(item).label, '回踩');
  for (const status of ['pending', 'observe', 'retired']) {
    c.renderDgPlan(item.code, {...item, status});
    assert.doesNotMatch(c.plan.innerHTML, /✓ 低吸/);
  }
  c.DG.data.sentiment = {ice: true};
  c.renderDgPlan(item.code, item);
  assert.doesNotMatch(c.plan.innerHTML, /✓ 低吸/);
  c.DG.data.intraday.mid = {items: [{code: item.code, state: 'broken'}]};
  close.state = 'sealed';
  c.renderDgPlan(item.code, item);
  assert.doesNotMatch(c.plan.innerHTML, /✓ 回封买/);
});

test('价格锚使用验证日，历史日缺 K 时不填入最新价', () => {
  const c = setup();
  const chart = {dates: ['2026-12-11','2026-12-14','2026-12-15'],
                 bars: [[8,9,8,9],[9,10,9,10],[10,11,10,11]]};
  const live = {price: 11, quote_date: '2026-12-15'};
  const a = c.dgAnchorOf(item.code, chart, live, live);
  assert.equal(a.price, 10);
  assert.equal(a.low, 9);
  assert.equal(a.prev, 9);
  assert.equal(a.barDate, '2026-12-14');
  c.DG.data.verified_on = '2026-12-10';
  assert.ok(Number.isNaN(c.dgAnchorOf(item.code, chart, live, live).price));
});

test('断板详情区分首板和多连板，不展示未来结果或下单入口', () => {
  const c = setup();
  const row = {group: 'first', pool_date: '2026-12-11', break_date: '2026-12-14',
    phase: '<缩量回踩>', trail: [{date: '2026-12-14', close: 10, low: 9.9, volume_ratio: .62}],
    sample: true, net_pct: 32.15};
  const first = c.dgTrackDetailHtml(row, '2026-12-14');
  assert.match(first, /首板前 20 日高点/);
  assert.match(first, /0\.62×/);
  assert.match(first, /&lt;缩量回踩&gt;/);
  assert.doesNotMatch(first, /32\.15|<button/);
  const multi = c.dgTrackDetailHtml({...row, group: 'multi', trail: []}, '2026-12-14');
  assert.doesNotMatch(multi, /首板前 20 日高点/);
  assert.match(multi, /暂不判定形态/);
});
