const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const {window, document} = {window:{},document:{getElementById:id=>nodes[id]}};
const nodes = {
  filterStats:{}, caseToggle:{setAttribute(){}}, cases:{},
  tailStats:{}, tailCaseToggle:{setAttribute(){}}, tailCases:{},
};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../strategy-filter.js'),'utf8'),{window,document});
const {merge,note,review,reviewTail}=window.FilterLab;
const start='2026-12-22', prior='2026-12-21';
const day={day:start,books:{early_one:{equity:1000000}}};
const base={closed:start,days:[{day:prior,books:{}},day],current:day.books,capitals:{early_one:1000000}};
const other={start,closed:start,capital:1000000,rule:'early-filter-v1',
  days:[{day:start,reference:1000000,book:{total:0}}],current:{day:start}};
test('新增账户不修改三个原账本，也不生成起点之前的曲线',()=>{
  const frozen=JSON.stringify(base);
  const data=merge(base,other);
  assert.equal(JSON.stringify(base),frozen);
  assert.equal(data.days[0].books.filtered,undefined);
  assert.equal(data.days[1].books.filtered.total,0);
  assert.equal(data.current.early_one,base.current.early_one);
  const init=merge({...base,closed:prior,days:[base.days[0]]},
    {...other,closed:prior,days:[],current:{initial:true,day:start}});
  assert.ok(init.current.filtered.initial);
});
test('跨日、不同本金、规则改变或对照净值有差异时拒绝拼接',()=>{
  for(const change of [{closed:prior},{capital:100000},{rule:'v2'},{days:[]},
    {days:[{...other.days[0],reference:999999}]}]){
    assert.throws(()=>merge(base,{...other,...change}),/alignment/);
  }
});
test('尚未平仓和未满期不报为零盈亏或零误拦',()=>{
  const data={current:{initial:true},analysis:{cases:[],checked:0,original:{ready:0},skipped:{ready:0},
    ref:{},filtered:{}}};
  review(data);
  assert.match(nodes.filterStats.innerHTML,/暂无过滤样本/);
  assert.doesNotMatch(nodes.filterStats.innerHTML,/¥0|0\/0|undefined|NaN/);
  assert.equal(nodes.caseToggle.hidden,true);
});
test('拦截记录保留大涨和盈利证据，转义外部原因',()=>{
  const one={veto:true,status:'matched',signal:start,code:'X',source:'A',date:start,exit:start,
    score:63,coverage:91,reasons:['<b>风险</b>'],pnl:500,peak:22,low:-3,days:20,ready:true,winner:true};
  const stats={total:1,ready:1,winners:1,severe:0};
  review({current:{},analysis:{checked:1,eligible:1,covered:1,cases:[one],original:stats,skipped:stats,
    ref:{trades:1,streak:0},filtered:{trades:0,streak:0},avoided:0,missed:500,realized:1}},
    code=>code,(_,rows)=>rows[0].join(' '));
  assert.equal(nodes.caseToggle.hidden,false);
  nodes.caseToggle.onclick();
  assert.equal(nodes.cases.hidden,false);
  assert.match(nodes.cases.innerHTML,/大涨/);
  assert.match(nodes.cases.innerHTML,/500.00/);
  assert.doesNotMatch(nodes.cases.innerHTML+note(one),/<b>风险/);
  assert.match(note({origin:'missing'}),/资料不足/);
});
test('分歧过滤仓独立合并，未启动日不伪造历史，失配即拒绝',()=>{
  const tailStart='2026-12-25';
  const tgInit={start:tailStart,closed:start,capital:1000000,rule:'early-tail-v1',
    days:[],current:{initial:true,day:tailStart}};
  const mergedInit=merge(base,{...other,tail_guard:tgInit});
  assert.equal(mergedInit.days[0].books.tail_guard,undefined);
  assert.equal(mergedInit.days[1].books.tail_guard,undefined);
  assert.ok(mergedInit.current.tail_guard.initial);
  assert.equal(mergedInit.capitals.tail_guard,1000000);

  const day2={day:tailStart,books:{early_one:{equity:1005000}}};
  const base2={closed:tailStart,days:[...base.days,day2],current:day2.books,capitals:{early_one:1000000}};
  const extra2={...other,closed:tailStart,
    days:[...other.days,{day:tailStart,reference:1005000,book:{total:0.5}}],
    current:{day:tailStart},
    tail_guard:{start:tailStart,closed:tailStart,capital:1000000,rule:'early-tail-v1',
      days:[{day:tailStart,reference:1005000,book:{total:0.2}}],current:{day:tailStart}}};
  const merged2=merge(base2,extra2);
  assert.equal(merged2.days[1].books.tail_guard,undefined);
  assert.equal(merged2.days[2].books.tail_guard.total,0.2);
  assert.equal(merged2.days[2].books.filtered.total,0.5);

  for(const bad of [{rule:'wrong'},{capital:500000},{closed:prior},
    {days:[{day:tailStart,reference:999999,book:{total:0.2}}]}]){
    assert.throws(()=>merge(base2,{...extra2,tail_guard:{...extra2.tail_guard,...bad}}),/alignment/);
  }
});
test('分歧过滤说明与对照面板正确渲染并转义外部文本',()=>{
  const hit={origin:'bars',veto:true,eligible:true,hit:true,zha:false,zt3:1,vr20:2.4,amp:9.1,upper_sh:3.5,
    reasons:['<script>炸板</script>','放量 2.4 倍']};
  const pass={origin:'report',veto:false,eligible:true,hit:false,zha:false,zt3:0,vr20:1.1,amp:3.2,upper_sh:0.4,reasons:[]};
  assert.match(note(hit),/盘后日线 · 触发分歧\/炸板过滤/);
  assert.doesNotMatch(note(hit),/<script>/);
  assert.match(note(pass),/正式评测 · 未触发分歧过滤 · 量比 1.1 倍/);

  const one={...hit,status:'matched',signal:'2026-12-25',code:'sz000001',source:'early',
    date:'2026-12-28',exit:'2027-01-05',pnl:-800,peak:1,low:-18,days:20,ready:true,severe:true,winner:false};
  const stats={total:1,ready:1,winners:0,severe:1};
  reviewTail({current:{},analysis:{checked:1,eligible:1,covered:1,cases:[one],original:stats,skipped:stats,
    ref:{trades:1,streak:1},filtered:{trades:0,streak:0},avoided:800,missed:0,realized:1,difference:0.8,saved_dd:1.2}},
    code=>code,(_,rows)=>rows[0].join(' '));
  assert.equal(nodes.tailCaseToggle.hidden,false);
  nodes.tailCaseToggle.onclick();
  assert.equal(nodes.tailCases.hidden,false);
  assert.match(nodes.tailStats.innerHTML,/日线齐全 1\/1/);
  assert.match(nodes.tailCases.innerHTML,/近3日涨停分歧/);
  assert.match(nodes.tailCases.innerHTML,/重挫/);
  assert.doesNotMatch(nodes.tailCases.innerHTML,/<script>/);
  // 纯炸板不重复显示「当日炸板」，而展示量比/振幅/上影指标；缺日线显示「日线缺失」。
  const zhaOnly={origin:'report',veto:true,eligible:true,hit:true,zha:true,zt3:0,vr20:2.8,amp:10.5,upper_sh:4.2,
    reasons:['当日炸板'],status:'waiting',signal:'2026-12-25',code:'sz000795',source:'A',date:'2026-12-28'};
  reviewTail({current:{},analysis:{checked:1,eligible:1,covered:0,cases:[zhaOnly],original:{total:0,ready:0,winners:0,severe:0},
    skipped:{total:0,ready:0,winners:0,severe:0},ref:{trades:0,streak:0},filtered:{trades:0,streak:0},
    avoided:0,missed:0,realized:0}},code=>code,(_,rows)=>rows[0].join(' '));
  assert.match(nodes.tailCases.innerHTML,/当日炸板<small>量比 2\.8 倍、振幅 10\.5%、上影 4\.2%<\/small>/);
  assert.match(note({origin:'missing',hit:null,eligible:false}),/日线缺失 · 资料不足/);
});
