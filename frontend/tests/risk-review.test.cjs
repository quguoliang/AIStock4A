const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const script = fs.readFileSync(path.join(__dirname, '..', 'risk-review.js'), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));
const day = '2026-12-22';
const oldDay = '2026-12-21';

function setup(privacy = false) {
  const nodes = {};
  function node(id) {
    return nodes[id] ||= {hidden:true, innerHTML:'', value:'', querySelector(){return null;},
      replaceChildren(...items){ this.items = items; this.innerHTML=''; }};
  }
  const calls = [];
  const report = key => ({
    day:key, digest:[], generated:key+'T16:40:00+08:00', preview:false,
    rows:[{name:'<b>测试</b>',code:'sz000001',sources:['held'],score:key===day ? 30 : 20,
      level:key===day ? 'mid' : 'normal',coverage:90,enough:true,context:[],
      reasons:[{name:'测试', category:'情绪',value:'<img src=x>',rule:'≥ 30%'}],
      categories:[{label:'情绪',score:10,source:'样本',coverage:100,observations:[],missing:[]}]}]
  });
  const fetch = async (url, options) => {
    calls.push([url,options.cache]);
    const data = url === '/api/risk-review'
      ? {days:[day,oldDay],latest:day,delivery:false,held:{sz000001:[[day,30,90],[oldDay,20,90]]}}
      : report(url.split('/').at(-1));
    return {ok:true, status:200, json:async () => data};
  };
  const context = {document:{getElementById:node}, window:{addEventListener(){}},
    localStorage:{getItem:()=>privacy?'1':'0'}, location:{hash:'',href:'/'}, URLSearchParams,
    matchMedia:()=>({matches:false}), fetch, Option: function(label,value){this.value=value;}};
  vm.runInNewContext(script,context);
  return {node,calls,context};
}

test('历史报告只展示所选日之前的持仓记录，外部标题按纯文本显示', async () => {
  const {node,calls} = setup();
  await flush();
  assert.equal(node('day').items.length,2);
  assert.equal(node('day').value,day);
  assert.match(node('detail').innerHTML,/2026-12-22/);
  assert.doesNotMatch(node('detail').innerHTML,/<img|<b>测试<\/b>/);
  assert.match(node('detail').innerHTML,/&lt;img src=x&gt;/);
  node('day').value=oldDay;
  await node('day').onchange();
  assert.doesNotMatch(node('detail').innerHTML,/2026-12-22/);
  assert.match(node('detail').innerHTML,/20 分/);
  assert.match(node('status').textContent,/历史报告/);
  assert.deepEqual(calls, [['/api/risk-review','no-store'],['/api/risk-review/'+day,'no-store'],
                           ['/api/risk-review/'+oldDay,'no-store']]);
});

test('持仓遮罩开启时默认不请求报告', async () => {
  const {node,calls} = setup(true);
  await flush();
  assert.deepEqual(calls,[]);
  assert.equal(node('unlock').hidden,false);
  node('unlock').onclick();
  await flush();
  assert.equal(calls.length,2);
  assert.equal(node('review').hidden,false);
});

test('未授权时不展示旧数据', async () => {
  const {node,context} = setup();
  await flush();
  context.fetch = async () => ({ok:false,status:403});
  await node('reload').onclick();
  assert.match(node('status').textContent,/管理员/);
  assert.equal(node('review').hidden,true);
});

test('涨停后分歧/炸板标红展示、筛选并转义标签', async () => {
  const nodes = {};
  function node(id) {
    return nodes[id] ||= {hidden:true, innerHTML:'', value:'', children:[], querySelector(){return null;},
      replaceChildren(...items){ this.items = items; this.innerHTML=''; }};
  }
  const rep = {
    day, digest:[], generated:day+'T17:15:00+08:00', preview:false,
    rows:[
      {name:'分歧样本',code:'sz002685',sources:['focus'],score:40,level:'mid',coverage:90,enough:true,context:[],
        reasons:[],categories:[{label:'情绪',score:10,source:'样本',coverage:100,observations:[],missing:[]}],
        tail_risk:{hit:true,tags:['当日炸板','<b>恶意</b>']}},
      {name:'正常样本',code:'sz000001',sources:['focus'],score:5,level:'normal',coverage:90,enough:true,context:[],
        reasons:[],categories:[{label:'情绪',score:0,source:'样本',coverage:100,observations:[],missing:[]}],
        tail_risk:{hit:false,tags:[]}},
    ]
  };
  const fetch = async url => ({ok:true, status:200, json:async () =>
    url === '/api/risk-review' ? {days:[day],latest:day,delivery:false,held:{}} : rep});
  const context = {document:{getElementById:node}, window:{addEventListener(){}},
    localStorage:{getItem:()=>'0'}, location:{hash:'',href:'/'}, URLSearchParams,
    matchMedia:()=>({matches:false}), fetch, Option: function(label,value){this.value=value;}};
  vm.runInNewContext(script,context);
  await flush();
  assert.match(node('asof').textContent,/1 只涨停分歧\/炸板/);
  assert.match(node('list').innerHTML,/分歧\/炸板/);
  assert.match(node('detail').innerHTML,/极端尾部风险警示/);
  assert.doesNotMatch(node('detail').innerHTML,/<b>恶意<\/b>/);
  assert.match(node('detail').innerHTML,/&lt;b&gt;恶意&lt;\/b&gt;/);
  node('filter').value = 'zt_div';
  node('filter').onchange();
  assert.equal(node('count').textContent,'标的 · 1 只');
});
