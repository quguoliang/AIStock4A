(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const titles = { follow:'10 万跟随仓', early_one:'一席埋伏组合', tail_guard:'分歧过滤仓', profit_guard:'分歧过滤＋动态止盈仓', filtered:'风险过滤仓', core:'趋势基准' };
  const originalKeys = ['follow','early_one','core'];
  const extraKeys = new Set(['filtered','tail_guard','profit_guard']);
  const tailRules = k=>k==='tail_guard'||k==='profit_guard';
  let keys = originalKeys;
  const states = { sent:'飞书已送达', quiet:'无操作，未推送', backfill:'历史补记，未推送', missing:'缺少投递回执', unconfirmed:'投递未确认' };
  const reasons = { held:'已持有', cooldown:'处于冷却期', full:'仓位已满', blocked:'缺报价或开盘受限', lot:'不足最低股数',
    capital:'现金或总仓位不足', bought:'已买入', paused:'暂停开仓', sat_full:'埋伏席位已满', headroom:'回撤余量不足', risk:'高风险跳过' };
  const esc = s => String(s??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
  const num = (v,n=2) => Number(v).toLocaleString('zh-CN',{minimumFractionDigits:n,maximumFractionDigits:n});
  const pct = v => num(v)+'%';
  const signed = v => (v>0?'+':'')+num(v);
  const color = (v,suffix='') => `<span class="${v>0?'up':v<0?'down':''}">${signed(v)}${suffix}</span>`;
  const name = k => `<span class="name" style="--ink:var(--${k})">${titles[k]}</span>`;
  const source = s => s==='early'?'埋伏':'趋势';
  const label = k => esc([data.names[k],k].filter(Boolean).join(' '));
  const reason = v => esc(reasons[v]||v);
  const reasonFor = (k, v) => tailRules(k) && v==='risk' ? '分歧/炸板跳过' : reason(v);
  const money = v => '¥'+num(v);
  const date = s => s.slice(5).replace('-','/');
  const timestamp = s => s.slice(5,16).replace('T',' ');
  const exits = b => Object.entries(b.holdings).filter(([,p])=>p.action);
  const active = () => keys.filter(k=>$('account').value==='all'||$('account').value===k);
  let data, chart, dayIndex=0, view='decisions', busy=false;
  const riskByDay = new Map();
  function tailNote(day, code) {
    const tr = riskByDay.get(day)?.get(code);
    if (!tr || !tr.hit) return '';
    const tags = (tr.tags || []).slice(0, 3).map(esc).join(' / ');
    return ` <a class="tail-badge" href="/static/risk-review.html#code=${esc(code)}">涨停分歧/炸板${tags ? ' · ' + tags : ''}</a>`;
  }
  function sizingText(x) {
    const e = x.estimate;
    if (!e) return '上限 ' + money(x.ceiling);
    if (e.short_lot) {
      const why = e.short_reason === 'cash' ? '可用现金不足' : '高于单笔上限 ' + money(x.ceiling);
      return `<span class="warn">按昨收 ¥${num(e.ref_price)} 不足最低 ${e.min_lot} 股（起买约 ${money(e.min_cost)}，${why}）</span>`;
    }
    return `建议约 <b>${num(e.shares,0)} 股</b>（约 ${money(e.amount)}，按昨收 ¥${num(e.ref_price)}；上限 ${money(x.ceiling)}）`;
  }
  async function loadRiskDay(day) {
    if (!day || riskByDay.has(day)) return;
    riskByDay.set(day, new Map());
    try {
      const res = await fetch('/api/risk-review/' + encodeURIComponent(day), {cache:'no-store'});
      if (!res.ok) return;
      const report = await res.json();
      if (report.preview || report.day !== day || !Array.isArray(report.rows)) return;
      const map = new Map();
      for (const r of report.rows) {
        if (r && r.code && r.tail_risk && r.tail_risk.hit) map.set(r.code, r.tail_risk);
      }
      riskByDay.set(day, map);
    } catch {}
  }
  function ticket() {
    const b = data.current.follow;
    const open = data.phase==='open';
    const waiting = data.phase==='waiting';
    const last = data.days.at(-1);
    const buys = b.candidates.filter(x=>!x.block && x.ceiling>0);
    const sales = exits(b);
    const tag = { initial:'账户已建立', close:'收盘已核对', open:'开盘暂记', waiting:'等待报价' }[data.phase];
    $('balance').innerHTML = `<div class="line">10 万跟随仓 · 总资产<small>${date(b.day)} · ${tag}</small></div>
      <strong>${money(b.equity)}</strong><p>可用现金 ${money(b.cash)}　·　持仓 ${b.count} 只</p>`;
    let title = '等待一席埋伏组合推送';
    let desc = '只跟随飞书已送达的组合买点，下一交易日按开盘价模拟买入。';
    let step = 0;
    if (waiting) {
      title='开盘报价不完整，等待核对';
      desc='暂时保留上次收盘状态，报价齐全或盘后核对后更新。';
      step=1;
    } else if (open) {
      title=`开盘暂记 · 成交 ${b.fills.length} 笔`;
      desc=`${timestamp(data.opened)} 更新，按开盘价估值。盘后以日线确认结果为准。`;
      const skipped = b.orders.filter(x=>x.decision!=='bought');
      if (skipped.length) desc+=' '+skipped.map(x=>label(x.code)+' · '+reason(x.decision)).join('，');
      step=2;
    } else if (sales.length || buys.length) {
      title=`${date(data.next)} 开盘 · 待买 ${buys.length} 只，待卖 ${sales.length} 只`;
      const buyDesc = buys.map(x => {
        const e = x.estimate;
        const amt = !e ? '' : e.short_lot ? `（不足${e.min_lot}股）` : `（约${num(e.shares,0)}股/${money(e.amount)}）`;
        return '买入 ' + label(x.code) + amt + tailNote(b.day, x.code);
      });
      desc=[...sales.map(([k,h])=>h.action+' '+label(k)), ...buyDesc].join('、')+'。先处理退出，再核对资金和整手。';
      step=1;
    } else if (b.drawdown_stop || b.pause) {
      title='风控暂停新开仓';
      desc=b.drawdown_stop?'已触发账户保护，停止新开仓。':`暂停还剩 ${b.pause} 个交易日。`;
    } else if (['missing','unconfirmed'].includes(last.delivery)) {
      title='推送未确认，本次不开新仓';
      desc='组合候选可在每日决策中查看。';
    } else if (!b.initial) {
      title=b.count?'持仓观察 · 暂无新操作':'暂无待执行计划';
      desc=`${date(b.day)} 已核对，当日模拟成交 ${b.fills.length} 笔。等待下一次组合推送。`;
    }
    $('progress').innerHTML = `<h2>${title}</h2><p>${desc}</p><div class="steps">`+
      ['盘后推送','次日开盘','盘后核对'].map((s,i)=>i===step?`<b>${s}</b>`:`<span>${s}</span>`).join('<i></i>')+'</div>';
  }

  function comparison() {
    const labels=['模拟账户','总资产 / 元','现金 / 元','累计收益','当前回撤','最大回撤','仓位'];
    $('cutoff').textContent=`${date(data.closed)} 收盘 · ${data.days.length} 个交易日`;
    $('compare').innerHTML=`<div class="account labels">${labels.map(x=>`<span>${x}</span>`).join('')}</div>`+keys.map(k=>{
      const b=data.current[k];
      const status=k==='follow' && data.phase==='open'?'开盘暂记':extraKeys.has(k)&&b.initial?'本金 100 万 · 待结算':b.initial?'初始资金':`本金 ${data.capitals[k]/10000} 万`;
      const values=[num(b.equity),num(b.cash),color(b.total,'%'),pct(Math.abs(b.dd)),pct(Math.abs(b.max_dd)),pct(b.exposure)];
      return `<div class="account"><span><button class="name" data-book="${k}" type="button" style="--ink:var(--${k})">${titles[k]}</button><small>${status} · ${b.count} 只</small></span>`+
        values.map((v,i)=>`<span><em>${labels[i+1]}</em>${v}</span>`).join('')+'</div>';
    }).join('');
    const diff=data.current.early_one.total-data.current.core.total;
    const days=data.days.length;
    const notes=[days<2?'仅有首日记录，第二个收盘后显示曲线':'曲线按各自起始本金计算，开盘暂记不计入'];
    if (data.days.some(d=>d.delivery==='backfill')) notes.push('包含事后补记');
    $('insight').innerHTML=`<b>组合相对基准　${signed(diff)} 个百分点</b><span>${notes.join(' · ')}</span>`;
    $('curve').hidden=days<2 || !window.echarts;
    if (!$('chart').hidden) drawChart();
  }

  function drawChart() {
    if (!window.echarts) return;
    chart ||= echarts.init($('chart'));
    const css = key=>getComputedStyle(document.documentElement).getPropertyValue('--'+key).trim();
    chart.setOption({animation:false,grid:{top:48,left:62,right:28,bottom:36},
      tooltip:{trigger:'axis',renderMode:'richText',backgroundColor:css('panel'),borderColor:css('line'),borderWidth:1,textStyle:{color:css('text'),fontSize:12},valueFormatter:v=>v==null?'—':pct(v)},
      legend:{type:'scroll',pageIconColor:css('metric'),pageTextStyle:{color:css('metric')},textStyle:{color:css('metric'),fontSize:11},top:8,itemWidth:15,itemHeight:9},
      xAxis:{type:'category',boundaryGap:false,data:data.days.map(d=>d.day),axisLabel:{color:css('muted'),formatter:date}},
      yAxis:{type:'value',axisLabel:{color:css('muted'),formatter:'{value}%'},splitLine:{lineStyle:{color:css('line')}}},
      series:[...keys].reverse().map((k,i)=>({type:'line',name:titles[k],symbol:['circle','rect','diamond','triangle','roundRect','pin'][i%6],
        itemStyle:{color:css(k)},lineStyle:{type:['solid','dashed','dotted','solid',[6,3,2,3],'dashed'][i%6]},showSymbol:data.days.length<16,
        data:data.days.map(d=>d.books[k]?.total??null)}))},true);
    chart.resize();
  }

  function decision(k,d) {
    const b=d.books[k];
    let title='当日尚未开户', notes=[`${data.start} 起跟随一席埋伏组合，未追溯买入。`];
    if (k==='filtered') notes=[`${esc(data.filter.start)} 起独立模拟，未回填此前交易。`];
    if (k==='tail_guard') notes=[`${esc(data.tailGuard.start)} 起独立模拟，未回填此前交易。`];
    if (k==='profit_guard') {
      title='尚未开始结算';
      notes=[`${esc(data.profitGuard.start)} 起独立结算，初始现金 100 万元，不回填此前交易。`];
    }
    if (b) {
      const buy=b.candidates.filter(x=>!x.block && x.ceiling>0);
      const sells=b.exits;
      const lines=b.events.map(esc);
      if (b.drawdown_stop || b.pause) lines.push('风控暂停新开仓');
      for (const x of b.orders) lines.push(`${label(x.code)} · ${reasonFor(k,x.decision)}`);
      for (const x of sells) lines.push(`${esc(x.action)} ${label(x.code)} ${x.qty} 股 · ${esc(x.reason)}`);
      for (const x of b.candidates) {
        const check=b.checks?.find(c=>c.code===x.code && c.source===x.source);
        const detail=check?' · '+window.FilterLab.note(check):'';
        const amountText = x.block ? reasonFor(k,x.block) : (k === 'follow' ? sizingText(x) : '上限 ' + money(x.ceiling));
        const warn = tailRules(k) && check ? '' : tailNote(d.day, x.code);
        lines.push(`${source(x.source)} ${label(x.code)} · ${amountText}${detail}${warn}`);
      }
      if (b.late) lines.push(k==='profit_guard'?'补记日只使用当时已保存的过滤判断。':k==='tail_guard'?'事后补记，未使用事后过滤，信号不计入 20 日观察。':'事后补记，未使用事后评分，信号不计入 20 日观察。');
      if (b.stale.length) lines.push('沿用上次估值 · '+b.stale.map(label).join('、'));
      if (k==='follow'&&d.revised) lines.push('开盘暂记和日线核对存在差异，已按收盘账本更正。');
      title=[sells.length?`待卖 ${sells.length} 只`:'',buy.length?`${k==='follow'?'待买':'候选'} ${buy.length} 只`:''].filter(Boolean).join(' · ')
        || (b.count?'持仓观察':'保持空仓');
      if (buy.length || sells.length) title=`${date(d.next)} 计划 · ${title}`;
      const rejected=b.checks?.filter(c=>c.veto).length;
      if (rejected) title+=' · 跳过 '+rejected+' 只';
      notes=lines.length?lines:[k==='follow'?'没有已确认的组合买点。':'没有新候选或待卖出持仓。'];
    }
    return `<div class="entry">${name(k)}<div><strong>${title}</strong>${notes.map(x=>`<p>${x}</p>`).join('')}</div></div>`;
  }

  function decisions() {
    const d=data.days[dayIndex], m=d.market;
    const options=data.days.map((r,i)=>`<option value="${i}" ${i===dayIndex?'selected':''}>${r.day}</option>`).reverse().join('');
    const message=extraKeys.has($('account').value)?'独立模拟，不推送':states[d.delivery];
    return `<div class="line"><select id="day" aria-label="决策日期">${options}</select><span class="tag">${message}</span></div>
      <div class="market"><span>沪深 300 <b>${num(m.close)}</b></span><span>60 日均线 <b>${num(m.ma60)}</b></span>
      <span>成交额比（5 / 20 日） <b>${num(m.turnover,3)}</b></span><span>覆盖 <b>${num(m.coverage,0)} 只</b></span></div>`+
      active().map(k=>decision(k,d)).join('');
  }

  function table(labels,rows) {
    return '<table><thead><tr>'+labels.map(t=>`<th>${t}</th>`).join('')+'</tr></thead><tbody>'+
      rows.map(row=>'<tr>'+row.map((v,i)=>`<td data-label="${labels[i]}">${v}</td>`).join('')+'</tr>').join('')+'</tbody></table>';
  }
  function holdings() {
    const rows=active().flatMap(k=>Object.entries(data.current[k].holdings).map(([code,h])=>[
      name(k),`${label(code)}<small>${source(h.source)} · ${data.current[k].stale.includes(code)?'沿用上次估值':data.current[k].day}</small>`,
      esc(h.entry),num(h.shares,0),num(h.amount),color(h.pnl),color(h.change,'%'),
      h.action?`待${esc(h.action)} ${h.qty} 股<small>${esc(h.reason)}</small>`:k==='profit_guard'?
        `持有<small>收盘峰值 ${pct(h.peak)} · ${h.peak>=5?'保护已启动':'待涨至 5%'}</small>`:'持有']));
    return rows.length?table(['账户','股票','建仓日','股数','估值 / 元','含减仓盈亏','价格涨幅','状态'],rows):
      '<div class="empty"><b>当前空仓</b>模拟买入成交后，持仓会自动出现在这里。</div>';
  }
  function fills() {
    const days=[...data.days].reverse();
    if(data.phase==='open') days.unshift({day:data.current.follow.day,books:{follow:data.current.follow},open:true});
    const rows=days.flatMap(d=>active().flatMap(k=>(d.books[k]?.fills||[]).map(x=>[
      name(k),`${label(x.code)}<small>${source(x.source)}</small>`,
      d.day+(d.open?'<small>开盘暂记</small>':d.delivery==='backfill'?'<small>补记</small>':''),
      esc(x.action),num(x.qty,0),num(x.raw_open),x.pnl==null?'—':color(x.pnl),
      esc(x.reason || (x.action==='减仓'?'浮盈达 10%':k==='follow'?'组合推送':'次日开盘'))])));
    return rows.length?table(['账户','股票','成交日','方向','股数','开盘价','整笔结算盈亏','原因'],rows):
      '<div class="empty"><b>暂无模拟成交</b>待执行和未成交的原因可在「每日决策」中查看。</div>';
  }
  function ledger() {
    $('detail').innerHTML=({decisions,holdings,fills})[view]();
    if ($('day')) $('day').onchange=async e=>{dayIndex=Number(e.target.value);await loadRiskDay(data.days[dayIndex]?.day);ledger()};
    for (const b of $('views').children) b.setAttribute('aria-pressed',String(view===b.dataset.view));
  }
  async function refreshFilter(base, requested) {
    const optF=$('account').querySelector('[value="filtered"]');
    const optT=$('account').querySelector('[value="tail_guard"]');
    if (optF) optF.disabled=true;
    if (optT) optT.disabled=true;
    $('caseToggle').hidden=$('cases').hidden=true;
    $('filterStats').textContent='正在核对独立账本…';
    if ($('tailCaseToggle')) $('tailCaseToggle').hidden=$('tailCases').hidden=true;
    if ($('tailStats')) $('tailStats').textContent='正在核对独立账本…';
    try {
      const extra=await window.FilterLab.read();
      data=window.FilterLab.merge(base,extra);
      keys=Object.keys(titles).filter(k=>data.current[k]);
      window.FilterLab.review(extra,label,table);
      if (optF) optF.disabled=!data.current.filtered;
      if (extra.tail_guard && window.FilterLab.reviewTail) {
        if ($('tailPanel')) $('tailPanel').hidden=false;
        window.FilterLab.reviewTail(extra.tail_guard,label,table);
        if (optT) optT.disabled=false;
      } else if ($('tailPanel')) {
        $('tailPanel').hidden=true;
      }
      if (extraKeys.has(requested) && data.current[requested] && $('account').value==='all') {
        $('account').value=requested;
      }
      comparison(); ledger();
    } catch(err) {
      data=base;
      keys=originalKeys;
      if (extraKeys.has($('account').value)) $('account').value='all';
      if (optF) optF.disabled=true;
      if (optT) optT.disabled=true;
      $('caseToggle').hidden=$('cases').hidden=true;
      if ($('tailCaseToggle')) $('tailCaseToggle').hidden=$('tailCases').hidden=true;
      const msg=err.message==='alignment'?
        '两个账本尚未对齐，暂不比较。晚间核对完成后请刷新。':'过滤仓暂时无法读取，其他账户可正常查看。';
      $('filterStats').textContent=msg;
      if ($('tailStats')) $('tailStats').textContent=msg;
      comparison(); ledger();
    }
  }
  async function refreshProfit(requested) {
    const prev=data, opt=$('account').querySelector('[value="profit_guard"]');
    const stats=$('profitStats'), detail=$('profitDetail');
    const ctrl=new AbortController(), timer=setTimeout(()=>ctrl.abort(),8000);
    try {
      if (!prev.tailGuard) throw Error('alignment');
      const res=await fetch('/api/strategy-profit',{cache:'no-store',signal:ctrl.signal});
      if (!res.ok) throw Error('unavailable');
      const p=await res.json(), b=p.current, a=p.analysis;
      const dates=prev.days.filter(d=>d.day>=p.start);
      if (p.rule!=='early-tail-profit-v1'||p.capital!==1000000||prev.closed!==p.closed||
          (dates.length ? b.initial||b.day!==p.closed : !b.initial||b.day!==p.start)||
          dates.length!==p.days.length||p.days.some((x,i)=>x.day!==dates[i].day||
            x.reference!==dates[i].books.tail_guard?.equity)||
          (dates.length&&p.days.at(-1).book.equity!==b.equity)) throw Error('alignment');
      const books=new Map(p.days.map(x=>[x.day,x.book]));
      const box=(label,value,desc)=>`<div><small>${label}</small><strong>${value}</strong><span>${desc}</span></div>`;
      const point=n=>n==null?'—':signed(n)+' 个百分点';
      const intro=b.initial?
        `<b>账户已建立 · ${money(b.cash)}</b><span>${esc(p.start)} 收盘后首次选股，未回填历史交易。</span>`:
        `<b>${esc(p.start)} 起 · 已结算 ${p.days.length} 日</b><span>待动态止盈 ${num(a.pending,0)} 只</span><small>${esc(p.closed)} 收盘</small>`;
      stats.innerHTML=(b.initial?'':`<div class="contrast">`+
        box('累计收益差',point(a.difference),'新仓减分歧过滤仓')+
        box('最大回撤改善',point(a.saved_dd),'正值表示回撤减小')+
        box('保护已启动',num(a.armed,0)+' 只','不含等待清仓的持仓')+
        box('动态止盈成交',num(a.exits,0)+' 笔','仅计新增退出规则')+'</div>')+
        `<div class="filter-window">${intro}</div><small class="filter-caption">收盘涨幅曾达到 5%，随后浮盈回吐一半时退出余仓。独立结算，不推送。</small>`;
      data={...prev,profitGuard:p,names:{...p.names,...prev.names},
        capitals:{...prev.capitals,profit_guard:p.capital},current:{...prev.current,profit_guard:b},
        days:prev.days.map(d=>books.has(d.day)?{...d,books:{...d.books,profit_guard:books.get(d.day)}}:d)};
      keys=Object.keys(titles).filter(k=>data.current[k]);
      opt.disabled=detail.disabled=false;
      if (requested==='profit_guard' && $('account').value==='all') $('account').value=requested;
      comparison(); ledger();
    } catch(err) {
      data=prev;
      keys=Object.keys(titles).filter(k=>data.current[k]);
      opt.disabled=detail.disabled=true;
      if ($('account').value==='profit_guard') $('account').value='all';
      stats.textContent=err.message==='alignment'?'等待分歧过滤仓与动态止盈仓对齐后再比较。':'动态止盈账本暂时无法读取，其他账户仍可查看。';
      comparison(); ledger();
    } finally { clearTimeout(timer); }
  }
  async function refresh() {
    if (busy) return;
    busy=true;
    $('refresh').disabled=true;
    try {
      const res=await fetch('/api/strategy-lab',{cache:'no-store'});
      if (!res.ok) throw new Error(String(res.status));
      const next=await res.json();
      const selected=dayIndex===data?.days.length-1?null:data?.days[dayIndex]?.day;
      data=next;
      const requested=$('account').value;
      const profitOption=$('account').querySelector('[value="profit_guard"]');
      if (profitOption && $('profitPanel')) {
        profitOption.disabled=$('profitDetail').disabled=true;
        $('profitStats').textContent='正在核对动态止盈账本…';
      }
      if(extraKeys.has(requested)) $('account').value='all';
      keys=originalKeys;
      dayIndex=selected?Math.max(0,data.days.findIndex(d=>d.day===selected)):data.days.length-1;
      $('stamp').textContent='更新于 '+timestamp(data.updated)+' 北京时间';
      const today=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
      const late=data.failed || today>data.next;
      $('notice').hidden=!late;
      if(late) $('notice').textContent=`收盘更新尚未完成，最近核对日为 ${data.closed}。`;
      $('content').hidden=false;
      await loadRiskDay(data.days[dayIndex]?.day || data.closed);
      ticket(); comparison(); ledger();
      if ($('filterPanel')) await refreshFilter(next,requested);
      if (profitOption && $('profitPanel')) await refreshProfit(requested);
    } catch(err) {
      $('content').hidden=true;
      $('notice').hidden=false;
      $('notice').textContent=err.message==='403'?'策略实验室仅限管理员查看，请返回首页切换账号。':
        err.message==='401'?'请先登录官网，再刷新此页。':'暂时无法读取模拟账本，请稍后刷新。';
    } finally { busy=false; $('refresh').disabled=false; }
  }
  $('views').onclick=e=>{if(e.target.dataset.view){view=e.target.dataset.view;ledger()}};
  $('account').onchange=ledger;
  if ($('profitDetail')) $('profitDetail').onclick=()=>{
    $('account').value='profit_guard';
    view='decisions'; dayIndex=data.days.length-1;
    ledger(); $('ledger').scrollIntoView({block:'start'});
  };
  $('compare').onclick=e=>{
    if(!e.target.dataset.book) return;
    $('account').value=e.target.dataset.book;
    ledger(); $('ledger').scrollIntoView({block:'start'});
  };
  $('curve').onclick=()=>{
    const show=$('chart').hidden;
    $('chart').hidden=!show;
    $('curve').textContent=show?'收起曲线':'查看曲线';
    $('curve').setAttribute('aria-expanded',String(show));
    if(show) drawChart();
  };
  window.addEventListener('resize',()=>chart?.resize());
  window.addEventListener('pageshow',e=>{if(e.persisted)refresh()});
  $('refresh').onclick=refresh;
  refresh();
})();
