/* Shared K-line interactions. Only the current chart owns listeners and asynchronous overlays. */
const KLine = (() => {
  const finite = Number.isFinite;
  const fmt = v => finite(v) ? v.toFixed(2) : '—';
  const pct = v => finite(v) ? (v > 0 ? '+' : '') + fmt(v) + '%' : '—';
  const volume = v => !finite(v) ? '—' : v >= 1e8 ? fmt(v/1e8)+'亿' : v >= 1e4 ? fmt(v/1e4)+'万' : String(v);
  const periods = { day:[30,60,120,250], week:[5,10,20,60], month:[3,6,12,24], year:[3,5] };
  const types = ['VOL','MACD','KDJ','RSI','BOLL','RS'];
  function read(key) {
    try { return JSON.parse(localStorage.getItem('kline.v1.'+key)); } catch { return null; }
  }
  function save(key, value) {
    try { localStorage.setItem('kline.v1.'+key, JSON.stringify(value)); } catch { /* private mode */ }
  }
  const period = id => Object.hasOwn(periods, read(id)) ? read(id) : null;

  // All windows end on the selected bar. A short series has no invented prehistory.
  function indicators(type, d, bench = {}) {
    const close = d.bars.map(b => b[1]);
    if (type === 'MACD') {
      function ema(values, n) {
        let value = values[0];
        return values.map(x => value += (x-value)*2/(n+1));
      }
      const slow = ema(close,26);
      const DIF = ema(close,12).map((v,i) => v-slow[i]);
      const DEA = ema(DIF,9);
      return { DIF, DEA, MACD:DIF.map((v,i) => 2*(v-DEA[i])) };
    }
    if (type === 'KDJ') {
      const K=[], D=[], J=[];
      let k=50, slow=50;
      close.forEach((v,i) => {
        if (i<8) { K.push(null); D.push(null); J.push(null); return; }
        const rows=d.bars.slice(i-8,i+1);
        const high=Math.max(...rows.map(b=>b[3])), low=Math.min(...rows.map(b=>b[2]));
        const rsv=high===low ? 50 : (v-low)*100/(high-low);
        k=(2*k+rsv)/3;
        slow=(2*slow+k)/3;
        K.push(k); D.push(slow); J.push(3*k-2*slow);
      });
      return {K,D,J};
    }
    if (type === 'RSI') {
      function rsi(n) {
        let gain=0, total=0;
        return close.map((v,i) => {
          if (!i) return null;
          const delta=v-close[i-1];
          gain=(i<=n?gain:gain*(n-1)/n)+Math.max(delta,0);
          total=(i<=n?total:total*(n-1)/n)+Math.abs(delta);
          return i<n || !total ? null : gain*100/total;
        });
      }
      return {RSI6:rsi(6), RSI12:rsi(12), RSI24:rsi(24)};
    }
    if (type === 'BOLL') {
      const MID=[], UP=[], LOW=[];
      close.forEach((_,i) => {
        if (i<19) { MID.push(null); UP.push(null); LOW.push(null); return; }
        const sample=close.slice(i-19,i+1);
        const mean=sample.reduce((a,b)=>a+b)/20;
        const width=2*Math.sqrt(sample.reduce((a,b)=>a+(b-mean)**2,0)/20);
        MID.push(mean); UP.push(mean+width); LOW.push(mean-width);
      });
      return {MID,UP,LOW};
    }
    if (type === 'RS') {
      // Same date-aligned excess return (percentage points) as engines/stage.py.
      return {RS60:close.map((v,i) => {
        const a=bench[d.dates[i]], b=bench[d.dates[i-60]];
        return i>=60 && a>0 && b>0 && close[i-60]>0 ? (v/close[i-60]-a/b)*100 : null;
      })};
    }
    return {};
  }

  function node(parent, tag, cls, text) {
    const el=document.createElement(tag);
    el.className=cls;
    if (text!=null) el.textContent=text;
    parent.append(el);
    return el;
  }
  function button(parent, text, click) {
    const el=node(parent,'button','',text);
    el.type='button';
    el.onclick=click;
    return el;
  }
  const active=new Map();
  function reset(id) {
    const dispose=active.get(id);
    if (dispose) dispose();
    active.delete(id);
  }

  function render(id, inst, d, ctx, build, api, bandOf) {
    reset(id);
    const host=inst.getDom(), wrap=host.closest('.chartwrap');
    if (!wrap || d.chart_type==='close' || !d.bars?.length) {
      inst.setOption(build(d,ctx.opt),true);
      return;
    }
    const {dates,bars}=d, last=dates.length-1, p=ctx.period || 'day', daily=p==='day';
    const mobile=host.clientWidth<540, init=build(d,ctx.opt);
    const colors=init.series[0].itemStyle;
    const light=document.documentElement.dataset.theme==='light';
    const inks=light ? ['#946000','#1469b5','#864bc1','#566477'] : ['#efc06a','#75c8ff','#c5a2ff','#abbad1'];
    const pref=read('indicator');
    let type=types.includes(pref) && (daily || pref!=='RS') ? pref : 'VOL';
    const key='range.'+id+'.'+p;
    const stored=read(key);
    const count=finite(stored) && stored>0 ? stored : mobile ? 56 : ctx.opt.zoomTail || 105;
    let start=Math.max(0,100*(1-(count-1)/Math.max(1,last))), end=100;
    let index=last, values={}, benchmark=null, loading=false, radar=[], radarStatus='';
    const off=read('ma.'+p);
    const hidden=new Set(Array.isArray(off) ? off : []);
    const controller=new AbortController();
    const alive=()=>!controller.signal.aborted && !inst.isDisposed();
    const head=node(wrap,'div','kl-head');
    host.before(head);
    const quote=node(head,'div','kl-quote');
    const metrics=node(head,'div','kl-metrics');
    const mas=node(head,'div','kl-mas');
    const foot=node(wrap,'div','kl-foot');
    host.after(foot);
    const tools=node(foot,'div','kl-tools');
    const indicatorInfo=node(foot,'div','kl-ind');
    const holding=ctx.opt.holding;
    const risk=node(foot,'div','kl-risk');
    const history=node(foot,'div','kl-history');
    const details=node(foot,'div','kl-details');
    details.hidden=true;
    wrap.classList.add('kl-ready');

    const maButtons=periods[p].map((n,j)=>{
      const k='ma'+periods.day[j];
      const el=button(mas,'',()=>{
        if (hidden.has(k)) hidden.delete(k); else hidden.add(k);
        save('ma.'+p,[...hidden]);
        paint();
      });
      el.style.setProperty('--ink',inks[j]);
      el.title='显示或隐藏 MA'+n;
      node(el,'span','','MA'+n);
      return {el,k,label:node(el,'b','')};
    });
    const hasTurn=d.turnover?.some(finite) || (id!=='sectorChart' && /^(sh|sz|bj)\d{6}$/.test(ctx.code));
    function show(i) {
      if (!bars[i]) return;
      index=i;
      const [o,c,l,h]=bars[i], prev=bars[i-1]?.[1], change=prev>0?(c/prev-1)*100:null;
      quote.replaceChildren();
      node(quote,'strong','',dates[i]);
      node(quote,'b','',pct(change)).style.color=change>0?colors.color:change<0?colors.color0:'inherit';
      const band=bandOf(d,i);
      if (band.sub && band.sub!=='—') node(quote,'span','kl-stage',band.sub);
      node(quote,'span','kl-vol','量 '+volume(d.volumes[i]));
      metrics.replaceChildren();
      const pairs=[['开',o],['高',h],['低',l],['收',c]];
      if (hasTurn) pairs.push([daily?'换手':'区间换手',d.turnover[i]]);
      pairs.forEach(([name,v],j)=>{
        const cell=node(metrics,'span','',name+' ');
        const b=node(cell,'b','',fmt(v)+(j===4 && finite(v)?'%':''));
        if (j<4 && prev>0 && v!==prev) b.style.color=v>prev?colors.color:colors.color0;
      });
      maButtons.forEach(({el,k,label})=>{
        el.setAttribute('aria-pressed',String(!hidden.has(k)));
        label.textContent=fmt(d[k]?.[i]);
      });
      indicatorInfo.replaceChildren();
      Object.entries(values).forEach(([name,series],j)=>{
        const v=series[i];
        const label=node(indicatorInfo,'span','',name+' '+fmt(v));
        label.style.color=name==='MACD' ? (v>=0?colors.color:colors.color0) : inks[j];
      });
      if (type!=='RS' && type!=='VOL' && !Object.values(values).some(a=>finite(a[i]))) node(indicatorInfo,'span','','历史不足或无有效值');
      if (type==='RS') node(indicatorInfo,'span','',loading?'读取基准…':finite(values.RS60?.[i])?'较沪深300 · 百分点':'缺少同日基准或不足 61 根日线');
    }

    if (holding) {
      const s=holding.stop_dyn, close=bars[last][1], cost=Number(holding.cost);
      function badge(title, text, color) {
        const cell=node(risk,'span','',title+' ');
        node(cell,'b','',text).style.color=color || 'inherit';
      }
      if (cost>0) {
        badge('成本',fmt(cost),inks[0]);
        badge('浮动',pct((close/cost-1)*100),close>=cost?colors.color:colors.color0);
      }
      if (s?.stop>0 && close>0) {
        badge('止损',fmt(s.stop),colors.color);
        badge('距止损',pct((close-s.stop)*100/close));
      }
      if (s?.trail_stop>0) badge('跟踪',fmt(s.trail_stop),inks[1]);
      risk.title='按最新一根收盘价计算，浮动收益未扣费。阴影从加入持仓日起算';
    }

    // Keep the full list available even when neighbouring symbols would overlap.
    const signals=(d.signals||[]).map(s=>({...s,technical:true}));
    const byDate=new Map(dates.map((day,i)=>[day,i]));
    const all=()=>[...radar,...signals];
    function openDay(day) {
      details.hidden=false;
      details.replaceChildren();
      const title=node(details,'div','kl-caption',day+' · 信号明细');
      button(title,'关闭',()=>{details.hidden=true;});
      for (const e of all().filter(e=>e.date===day)) {
        const buy=e.technical?e.type==='buy':e.side==='buy';
        const label=e.technical ? '日线'+(buy?'买点':'卖点') : e.label || (e.kind==='stop_warn'?'止损预警':buy?'雷达突破':'盘中提醒');
        const row=node(details,'div','kl-event');
        node(row,'strong','', [e.time,label,fmt(e.price),e.observe_only?'仅观察':''].filter(Boolean).join('  '));
        const ref=e.ref_price ?? e.pivot;
        if (ref>0) node(row,'span','','  参考 '+fmt(ref));
        if (e.reason || e.sub) node(row,'div','',e.reason || e.sub);
        if (buy && !e.technical) {
          const returns=node(row,'div','kl-returns');
          for (const key of ['T','T+1','T+5','T+20']) {
            const v=e.returns?.[key];
            const cell=node(returns,'span','',key+' ');
            node(cell,'b','',pct(v)).style.color=v>0?colors.color:v<0?colors.color0:'inherit';
          }
        }
      }
      if (byDate.has(day)) {
        const i=byDate.get(day), pos=i*100/Math.max(1,last);
        if (pos<start || pos>end) {
          const span=end-start;
          start=Math.max(0,Math.min(100-span,pos-span/2));
          end=start+span;
          inst.dispatchAction({type:'dataZoom',start,end});
        }
        show(i);
      }
      details.scrollIntoView({block:'nearest'});
    }
    function listEvents() {
      history.replaceChildren();
      const days=[...new Set(all().map(e=>e.date))].sort().reverse();
      if (days.length) {
        const select=node(history,'select','');
        select.setAttribute('aria-label','选择复盘日期');
        node(select,'option','','信号复盘 · '+days.length+' 天').value='';
        for (const day of days) {
          const count=radar.filter(e=>e.date===day).length;
          node(select,'option','',day+(count?'  盘中 '+count+' 条':'  日线')).value=day;
        }
        select.onchange=()=>{
          if (select.value) openDay(select.value);
          select.value='';
        };
      }
      if (radar.length) button(history,'最近雷达 · '+radar.at(-1).date.slice(5),()=>openDay(radar.at(-1).date));
      else if (radarStatus) node(history,'span','',radarStatus);
    }
    function points(base) {
      const pins=base.filter(m=>m.value!=='B' && m.value!=='S');
      const step=Math.max(1,host.clientWidth-60)/Math.max(1,(end-start)*last/100+1);
      const used=[[],[]], placed=[];
      for (const e of [...radar].reverse().concat([...signals].reverse())) {
        const i=byDate.get(e.date);
        if (i==null || i<Math.round(start*last/100) || i>Math.round(end*last/100)) continue;
        const buy=e.technical ? e.type==='buy' : e.side==='buy';
        const lane=used[Number(buy)];
        if (lane.some(j=>Math.abs(j-i)*step<22)) continue;
        lane.push(i);
        const label=e.technical ? (buy?'B':'S') : e.kind==='stop_warn'?'警':'雷';
        placed.push({
          name:e.date, coord:[e.date,bars[i][buy?2:3]], value:label, symbol:'circle',symbolSize:18,
          symbolOffset:[0,buy?13:-13],itemStyle:{color:e.technical?(buy?'#cc4548':'#168361'):(label==='警'?'#b9560a':'#3369cf')},
          label:{formatter:label,color:'#fff',fontWeight:600,fontSize:10,position:'inside'}
        });
      }
      return placed.concat(pins.map(m=>({...m,label:{...m.label,show:!mobile}})));
    }

    function paint() {
      if (!alive()) return;
      const option=build(d,ctx.opt), candle=option.series[0];
      const vol=option.series.pop();
      const slim=host.clientWidth<540;
      const left=Math.max(35,Math.max(...bars.map(b=>fmt(b[3]).length))*6+8);
      option.grid=[{left,right:9,top:18,height:'58%'},{left,right:9,top:'75%',bottom:slim?9:32}];
      option.tooltip={trigger:'axis',showContent:false,axisPointer:{type:'cross',label:{show:false}}};
      option.xAxis[0].axisLabel={...option.xAxis[0].axisLabel,hideOverlap:true,formatter:v=>daily?v.slice(5):v.slice(0,7)};
      option.yAxis[0].axisLabel.margin=4;
      option.yAxis[0].splitNumber=4;
      option.yAxis[1].scale=type!=='VOL' && type!=='BOLL';
      option.dataZoom.forEach(z=>Object.assign(z,{start,end,minValueSpan:Math.min(9,last)}));
      if (slim) option.dataZoom.pop();
      candle.markPoint.data=points(candle.markPoint.data);
      if (holding) {
        const added=String(holding.added_at||'').slice(0,10);
        const first=dates.findIndex(day=>day>=added);
        if (daily && /^\d{4}-\d\d-\d\d$/.test(added) && first>=0) {
          candle.markArea.data.push([{xAxis:dates[first],itemStyle:{color:'#568ff5',opacity:.09}},{xAxis:dates[last]}]);
        }
        for (const line of candle.markLine?.data||[]) line.label.show=false;
      }
      option.series=option.series.filter((s,i)=>{
        if (i<1 || i>4) return true;
        s.lineStyle.color=inks[i-1];
        return i<=maButtons.length && !hidden.has(s.name.toLowerCase());
      });
      values=indicators(type,d,benchmark||{});
      if (type==='VOL' || type==='BOLL') option.series.push(vol);
      Object.entries(values).forEach(([name,data],j)=>{
        const axis=type==='BOLL'?0:1;
        if (name==='MACD') {
          option.series.push({...vol,name,data:data.map(v=>({value:v,itemStyle:{color:v>=0?colors.color:colors.color0}}))});
        } else {
          option.series.push({name,data,xAxisIndex:axis,yAxisIndex:axis,type:'line',symbol:'none',
            lineStyle:{color:inks[j],width:1.35,type:axis?'solid':'dashed'}});
        }
      });
      for (const b of tools.querySelectorAll('button[data-type]')) b.setAttribute('aria-pressed',String(b.dataset.type===type));
      inst.setOption(option,true);
      show(index);
    }

    async function choose(next) {
      type=next;
      save('indicator',next);
      if (type==='RS' && !benchmark && !loading) {
        loading=true;
        paint();
        try { benchmark=await api('/api/alerts/intraday/benchmark'); }
        catch { benchmark=null; }
        finally { loading=false; }
        if (type!=='RS') return;
      }
      paint();
    }
    for (const name of types) {
      if (!daily && name==='RS') continue;
      button(tools,name,()=>choose(name)).dataset.type=name;
    }
    button(tools,'复位',()=>{
      save(key,null);
      start=Math.max(0,100*(1-((host.clientWidth<540?56:ctx.opt.zoomTail||105)-1)/Math.max(1,last)));
      end=100;
      index=last;
      paint();
    }).title='回到最新行情并恢复默认缩放';
    let zoomTimer;
    function zoom(e) {
      const range=e.batch?.[0] || e;
      if (!finite(range.start) || !finite(range.end)) return;
      start=range.start; end=range.end;
      clearTimeout(zoomTimer);
      zoomTimer=setTimeout(()=>{
        if (!alive()) return;
        save(key,Math.round((end-start)*last/100)+1);
        const pins=build(d,ctx.opt).series[0].markPoint.data;
        inst.setOption({series:[{markPoint:{data:points(pins)}}]});
      },150);
    }
    function pointer(e) {
      const v=e.axesInfo?.find(a=>a.axisDim==='x')?.value;
      const i=typeof v==='string'?byDate.get(v):v;
      if (i!=null && index!==i) show(i);
    }
    function click(e) {
      if (e.componentType!=='markPoint') return;
      const day=e.data?.coord?.[0];
      if (all().some(item=>item.date===day)) openDay(day);
      else if (byDate.has(day)) show(byDate.get(day));
    }
    inst.on('updateAxisPointer',pointer);
    inst.on('datazoom',zoom);
    inst.on('click',click);
    const unbind=touch(host,inst,controller.signal);
    let slim=mobile;
    const observer=window.ResizeObserver && new ResizeObserver(()=>{
      if (host.clientWidth && slim!==(host.clientWidth<540)) {
        slim=!slim;
        paint();
      }
    });
    observer?.observe(host);
    active.set(id,()=>{
      observer?.disconnect();
      controller.abort();
      unbind();
      clearTimeout(zoomTimer);
      if (!inst.isDisposed()) {
        inst.off('updateAxisPointer',pointer);
        inst.off('datazoom',zoom);
        inst.off('click',click);
      }
      wrap.classList.remove('kl-ready');
      head.remove();
      foot.remove();
    });
    listEvents();
    if (type==='RS') choose(type); else paint();
    if (daily && /^(sh|sz|bj)\d{6}$/.test(ctx.code) && id!=='sectorChart') {
      api('/api/alerts/intraday/chart/'+ctx.code).then(rows=>{
        if (!alive() || !Array.isArray(rows)) return;
        radar=rows;
        listEvents();
        if (rows.length) {
          inst.setOption({series:[{markPoint:{data:points(init.series[0].markPoint.data)}}]});
        }
      }).catch(err=>{
        if (!alive()) return;
        radarStatus=err.status===403?'雷达需管理员权限':'雷达记录暂不可用';
        listEvents();
      });
    }
  }

  // ECharts handles drag and pinch. Only capture a stationary long press for scrubbing.
  function touch(host, inst, signal) {
    let timer, origin, tracking=false;
    const opts={capture:true,passive:false,signal};
    function clear() { clearTimeout(timer); origin=null; tracking=false; }
    function move(t) {
      const r=host.getBoundingClientRect();
      inst.dispatchAction({type:'updateAxisPointer',currTrigger:'mousemove',x:t.clientX-r.left,y:t.clientY-r.top});
    }
    host.addEventListener('touchstart',e=>{
      clear();
      if (e.touches.length!==1) return;
      origin=e.touches[0];
      timer=setTimeout(()=>{tracking=true;move(origin);},320);
    },opts);
    host.addEventListener('touchmove',e=>{
      const t=e.touches[0];
      if (!origin || e.touches.length!==1) return clear();
      if (!tracking) {
        if (Math.hypot(t.clientX-origin.clientX,t.clientY-origin.clientY)>7) clear();
        return;
      }
      if (e.cancelable) e.preventDefault();
      e.stopPropagation();
      move(t);
    },opts);
    for (const event of ['touchend','touchcancel']) host.addEventListener(event,clear,opts);
    return clear;
  }
  return {render,reset,save,period,indicators};
})();
if (typeof module!=='undefined' && module.exports) module.exports=KLine;
