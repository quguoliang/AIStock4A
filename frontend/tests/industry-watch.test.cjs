const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const read = file => fs.readFileSync(path.join(__dirname,'..',file),'utf8');
const script = read('industry-watch.js');
const flush = () => new Promise(resolve => setImmediate(resolve));

function setup() {
  const events={}, nodes={}, requests=[];
  const node = id => nodes[id] ||= {
    innerHTML:'', hidden:false, querySelector:s => s==='.chain' ? {scrollLeft:0} : null,
    showModal(){this.open=true}, close(){this.open=false},
    addEventListener(event,fn){events[id+event]=fn}
  };
  const document={getElementById:node,querySelector:()=>null,
    addEventListener:(event,fn)=>{events[event]=fn}};
  const payload={
    topics:[{key:'solid',name:'固态电池',links:['材料'],active:true,thesis:'<img src=x>',
      pins:[],ignored:[],routes:[],months:24}],
    runs:[],pending:[],changes:[],recheck:[],dates:[],
    evidence:[{key:'k',topic:'solid',code:'sz000001',name:'样本甲',link:'材料',kind:'sample',
      stage:'小试',fact:'<script>外部标题</script>',url:'javascript:alert(1)'}],
    report:{topics:[],as_of:'2026-12-18T19:00',status:'草稿',candidates:[{lower:9,upper:11}],
      preview:'<img src=x onerror=alert(1)>'}
  };
  async function fetch(url,opts) {
    requests.push([url,opts.method||'GET',opts.cache]);
    return {ok:true,json:async()=>payload};
  }
  vm.runInNewContext(script,{document,fetch,matchMedia:()=>({matches:false})});
  return {requests,node,events,payload,click:action=>events.click({target:{closest:()=>({dataset:{action}})}})};
}

test('行业追踪入口和日报预览只读，转义外部内容', async()=>{
  const {node,requests,click}=setup();
  await flush();
  assert.match(node('map').innerHTML,/&lt;img/);
  assert.doesNotMatch(node('detail').innerHTML,/<script>|javascript:/);
  await click('daily');
  assert.equal(node('modal').open,true);
  assert.doesNotMatch(node('inner').innerHTML,/<img|data-action="send"/);
  assert.deepEqual(requests,Array(2).fill(['/api/industry-watch','GET','no-store']));
  assert.match(read('index.html'),/\/static\/industry-watch\.html/);
  assert.match(read('mobile.html'),/\/static\/industry-watch\.html/);
});

test('新主题只需行业名称，显示调度状态、自动分级与原文来源', async()=>{
  const {node,payload,click}=setup();
  payload.schedule={enabled:true,message:'每天 19:10 自动追踪（北京时间）'};
  payload.evidence[0]={...payload.evidence[0],kind:'auto',stage:'研发',grade:'B',source:'巨潮公告原文'};
  await flush();
  await click('new');
  assert.match(node('inner').innerHTML,/行业名称/);
  assert.match(node('inner').innerHTML,/开始追踪/);
  assert.equal((node('inner').innerHTML.match(/<input /g)||[]).length,1);
  assert.doesNotMatch(node('inner').innerHTML,/看好的理由|证券代码|调整理由/);
  assert.match(node('map').innerHTML,/每天 19:10 自动追踪/);
  assert.match(node('detail').innerHTML,/B · 研发/);
  assert.match(node('detail').innerHTML,/自动分级 · 巨潮公告原文/);
});

test('情景计算不发请求，风险和过期提示优先于价格', async()=>{
  const {events,payload,requests}=setup();
  await flush();
  const output={};
  const scenario=(price,risk=false)=>{
    const box={dataset:{scenario:0},querySelector:q=>q==='p'?output:{checked:risk,valueAsNumber:price}};
    events.modalinput({target:{closest:()=>box}});
    return output.textContent;
  };
  assert.match(scenario(8),/跌破/);
  assert.match(scenario(10),/区间内/);
  assert.match(scenario(12),/高于/);
  assert.match(scenario(10,true),/停止观察/);
  payload.recheck=[{state:'已过观察期'}];
  assert.match(scenario(10),/已过观察期/);
  assert.equal(requests.length,1);
});

test('盘前预览明确标注行情基准日、观察目标日与首跑参考回看', async()=>{
  const {node,payload,click}=setup();
  payload.report={
    day:'2026-12-28', next:'2026-12-28', session:'盘前', market_day:'2026-12-25',
    market_date:'2026-12-25', as_of:'2026-12-28T08:45:00+08:00', status:'盘前预览',
    candidates:[], preview:'盘前预览正文',
    topics:[{
      key:'solid', name:'固态电池', risks:[], news:[], analysis:[],
      recent_news:[{published:'2026-12-23T20:49', hit:'混合场景待核', title:'<script>x</script>中熔电气进展', url:'https://example.org/a'}],
      market:{pool_mode:'initial_reference', missing:[], stocks:[{name:'样本甲', chg:2.5}],
        windows:{'5':{index:null,industry:null},'20':{index:null,industry:null}},
        ref_windows:{'5':{mean:3.1,index:-2.2},'20':{mean:2.0,index:-3.9}}}
    }]
  };
  await flush();
  await click('daily');
  const html = node('inner').innerHTML;
  assert.match(html, /盘前预览/);
  assert.match(html, /行情截至 2026-12-25/);
  assert.match(html, /观察目标 2026-12-28/);
  assert.match(html, /当前名单回看（非历史追踪业绩）/);
  assert.match(html, /首跑近 7 日回看线索/);
  assert.doesNotMatch(html, /<script>/);
  assert.doesNotMatch(html, /data-action="freeze"/);
});

test('页面提供联网同步按钮并调用 POST /api/industry-watch/sync', async()=>{
  assert.match(read('industry-watch.html'), /data-action="liveSync"/);
  const {node,payload,requests,click}=setup();
  payload.result={solid:{accepted:3}};
  payload.report.topics=[{key:'solid',name:'固态电池',market:{covered:22,size:22,missing:[],stocks:[],
    windows:{'5':{index:null,industry:null},'20':{index:null,industry:null}}}}];
  await flush();
  await click('liveSync');
  assert.deepEqual(requests[1], ['/api/industry-watch/sync','POST','no-store']);
  assert.match(node('notice').textContent, /联网同步完成/);
  assert.match(node('notice').textContent, /22\/22/);
});
