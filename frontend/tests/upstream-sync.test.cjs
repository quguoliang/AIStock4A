const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '..');
const indexHtml = fs.readFileSync(path.join(ROOT, 'index.html'), 'utf8');
const mobileHtml = fs.readFileSync(path.join(ROOT, 'mobile.html'), 'utf8');

function extractInlineScripts(html) {
  const out = [];
  const re = /<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/gi;
  let m;
  while ((m = re.exec(html))) {
    if (m[1].trim()) out.push(m[1]);
  }
  return out;
}

test('index.html and mobile.html inline scripts compile cleanly', () => {
  const idxScripts = extractInlineScripts(indexHtml);
  assert.ok(idxScripts.length >= 2, 'expected inline scripts in index.html');
  idxScripts.forEach((src, i) => {
    assert.doesNotThrow(() => new vm.Script(src, { filename: `index.html#script-${i}` }));
  });

  const mobScripts = extractInlineScripts(mobileHtml);
  assert.ok(mobScripts.length >= 2, 'expected inline scripts in mobile.html');
  mobScripts.forEach((src, i) => {
    assert.doesNotThrow(() => new vm.Script(src, { filename: `mobile.html#script-${i}` }));
  });
});

test('boardOf, applySortClick, and multiSort behave as expected', () => {
  const start = indexHtml.indexOf('const BOARD_ORDER =');
  const end = indexHtml.indexOf('function renderSortBar(');
  assert.ok(start > 0 && end > start, 'expected board/sort helpers in index.html');
  const snippet = indexHtml.slice(start, end);
  const ctx = {};
  vm.runInNewContext(snippet + '\nthis._exports = { boardOf, boardTag, presentBoards, applySortClick, multiSort };', ctx);
  const { boardOf, boardTag, presentBoards, applySortClick, multiSort } = ctx._exports;

  assert.equal(boardOf('sh600519'), '主板');
  assert.equal(boardOf('sz002432'), '主板');
  assert.equal(boardOf('sz300750'), '双创');
  assert.equal(boardOf('sh688981'), '双创');
  assert.equal(boardOf('bj830799'), '北交');
  assert.equal(boardOf('pt001'), '其他');
  assert.match(boardTag('sh688981'), /双创/);
  assert.equal(boardTag('pt001'), '');
  const clone = v => JSON.parse(JSON.stringify(v));
  assert.deepEqual(clone(presentBoards([{ code: 'sz300750' }, { code: 'sh600519' }, { code: 'sz000001' }])), [
    ['主板', 2],
    ['双创', 1],
  ]);

  let sorts = [{ key: 'date', order: 'desc' }];
  sorts = applySortClick(sorts, 'quality');
  assert.deepEqual(clone(sorts), [{ key: 'date', order: 'desc' }, { key: 'quality', order: 'desc' }]);
  sorts = applySortClick(sorts, 'quality');
  assert.deepEqual(clone(sorts), [{ key: 'date', order: 'desc' }, { key: 'quality', order: 'asc' }]);
  sorts = applySortClick(sorts, 'quality');
  assert.deepEqual(clone(sorts), [{ key: 'date', order: 'desc' }]);

  const rows = [
    { name: 'A', date: '2026-12-24', quality: 80 },
    { name: 'B', date: '2026-12-24', quality: null },
    { name: 'C', date: '2026-12-24', quality: 92 },
    { name: 'D', date: '2026-12-23', quality: 99 },
  ];
  const sorted = multiSort(rows, [{ key: 'date', order: 'desc' }, { key: 'quality', order: 'desc' }]);
  assert.deepEqual(clone(sorted.map(r => r.name)), ['C', 'A', 'B', 'D']);
  const sortedAsc = multiSort(rows, [{ key: 'date', order: 'desc' }, { key: 'quality', order: 'asc' }]);
  assert.deepEqual(clone(sortedAsc.map(r => r.name)), ['A', 'C', 'B', 'D']);
});

test('index.html preserves local customizations and adds upstream features', () => {
  for (const token of [
    'workspace.js', 'kline.js', 'hithink_ui.js',
    'privacyAliasOf', 'appendRiskLink', 'riskNav', 'labNav',
    'mountInfoCards', 'infoBusinessCard', 'renderFinanceChart',
    'focusRightTabs', 'mvRightTabs', 'fwVwapChart', 'cfgMobilePreview',
    '#mvStockWrap th:last-child', '开盘 ', '均线 ',
  ]) {
    assert.ok(indexHtml.includes(token), `index.html missing ${token}`);
  }
  assert.ok(!indexHtml.includes('/api/init/'), 'init wizard should be skipped');
  assert.ok(!indexHtml.includes('/api/analytics/'), 'analytics should be skipped');
});

test('mobile.html omits init/analytics and includes local risk-review/strategy-lab links', () => {
  assert.ok(!mobileHtml.includes('/api/init/'), 'mobile.html should not call /api/init/');
  assert.ok(!mobileHtml.includes('/api/analytics/'), 'mobile.html should not call /api/analytics/');
  assert.ok(!mobileHtml.includes('mInitBanner'), 'mobile.html should not render mInitBanner');
  assert.ok(mobileHtml.includes('/static/risk-review.html'), 'mobile.html should link to risk-review');
  assert.ok(mobileHtml.includes('/static/strategy-lab.html'), 'mobile.html should link to strategy-lab');
  assert.ok(mobileHtml.includes("AStockAuth.logout"), 'mobile.html auth button should support logout');
});
