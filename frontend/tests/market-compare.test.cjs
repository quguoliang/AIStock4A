const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

for (const [file, prefix, groupFn] of [
  ['index.html', 'cmp', 'cmpOpenGroup'],
  ['mobile.html', 'mc', 'mscOpenGroup'],
]) {
  const html = fs.readFileSync(path.join(__dirname, '..', file), 'utf8');
  const source = [prefix + 'Query', prefix + 'Load', prefix + 'ApplyRanges', groupFn].map(name => {
    const match = new RegExp('^( *)(?:async )?function ' + name + '\\([^\\n]*\\) \\{[\\s\\S]*?^\\1\\}', 'm').exec(html);
    assert.ok(match, name);
    return match[0];
  }).join('\n');

  function setup() {
    const state = {
      seq: 0, codes: ['sz000001', 'sh600001'], mode: 'absolute', vol: 'ma20',
      window: 60, fq: 'qfq', period: 'day', ranges: {},
    };
    const pending = [], renders = [], messages = [];
    const context = vm.createContext({
      URLSearchParams, [prefix.toUpperCase()]: state,
      $: () => null, $$: () => [], toast: msg => messages.push(msg),
      [prefix + 'Open']: () => {}, [prefix + 'SyncCtrls']: () => {}, [prefix + 'BarUpdate']: () => {},
      [prefix + 'Render']: () => renders.push(state.data),
      api: () => new Promise((resolve, reject) => pending.push({ resolve, reject })),
    });
    vm.runInContext(source, context);
    return { state, pending, renders, messages, context, load: context[prefix + 'Load'], group: context[groupFn],
      query: () => new URL(context[prefix + 'Query'](), 'https://offline.invalid').searchParams };
  }

  test(file + ' shares a price basis and limits relative dates to selected stocks', () => {
    const { state, query } = setup();
    assert.equal(query().get('window'), '60');
    Object.assign(state, { mode: 'relative', fq: 'hfq', period: 'week', from: '2020-01-01',
      ranges: { sz000001: { from: '2026-02-01' }, sz000003: { to: '2025-01-01' } } });
    const params = query();
    assert.equal(params.get('codes'), state.codes.join(','));
    assert.equal(params.get('fq'), 'hfq');
    assert.equal(params.get('period'), 'week');
    assert.equal(params.has('from'), false);
    assert.deepEqual(JSON.parse(params.get('ranges')), { sz000001: { from: '2026-02-01' } });
  });

  test(file + ' applies a relative date while the default window is selected', () => {
    const { context, state, query, pending } = setup();
    state.mode = 'relative';
    context.$$ = () => [{ dataset: { [prefix + 'From']: state.codes[0] }, value: '2026-01-02' }];
    context[prefix + 'ApplyRanges']();
    assert.equal(state.window, 'custom');
    assert.equal(query().has('window'), false);
    assert.deepEqual(JSON.parse(query().get('ranges')), { sz000001: { from: '2026-01-02', to: null } });
    assert.equal(pending.length, 1);
    pending[0].resolve({});
  });

  test(file + ' opens a group in its historical window and resets stale pair and ranges', () => {
    const { state, group, query } = setup();
    Object.assign(state, { pair: state.codes, mode: 'relative', fq: 'bfq', period: 'month' });
    const members = Array.from({ length: 9 }, (_, i) => ({ code: 'sz00000' + (i + 1) }));
    group(members, { from: '2026-09-16', to: '2026-12-16' });
    const params = query();
    assert.equal(params.get('from'), '2026-09-16');
    assert.equal(params.get('to'), '2026-12-16');
    assert.equal(params.has('window') || params.has('ranges'), false);
    assert.equal(params.get('mode'), 'absolute');
    assert.equal(params.get('period'), 'day');
    assert.equal(params.get('fq'), 'qfq');
    assert.equal(state.pair, null);
    assert.equal(state.codes.length, 8);
  });

  test(file + ' ignores both delayed data and delayed errors after a new selection', async () => {
    const { state, pending, renders, messages, load } = setup();
    const a = load(), b = load();
    state.fq = 'bfq';
    const c = load();
    pending[2].resolve({ fq: 'bfq' });
    await c;
    pending[0].resolve({ fq: 'qfq' });
    pending[1].reject(new Error('obsolete'));
    await Promise.all([a, b]);
    assert.deepEqual(renders, [{ fq: 'bfq' }]);
    assert.deepEqual(messages, []);
    state.codes.pop();
    await load();
    assert.equal(pending.length, 3);
  });
}
