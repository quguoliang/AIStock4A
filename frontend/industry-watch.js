(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({
    '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'
  })[c]);
  const date = v => esc((v || '').slice(0,16).replace('T',' '));
  const pct = n => Number.isFinite(n) ? (n>0?'+':'')+n.toFixed(2)+'%' : '—';
  const btn = (action, label, attr='') => `<button type="button" data-action="${action}" ${attr}>${label}</button>`;
  const external = (url, label='查看原文 ↗') => /^https?:\/\//i.test(url || '')
    ? `<a target="_blank" rel="noopener noreferrer" href="${esc(url)}">${label}</a>` : '';
  const pairs = entries => `<dl class="pairs">${entries.map(([k,v]) =>
    `<dt>${k}</dt><dd>${esc(v || '未披露')}</dd>`).join('')}</dl>`;
  let model, key, choice='', mode='pool', selected='', requestId=0, busy=false;
  const checked = new Set();
  const topic = () => model.topics.find(t=>t.key===key);
  const current = () => model.evidence.filter(e=>e.topic===key && !topic().ignored.includes(e.code));
  const hints = () => model.pending.filter(e=>e.topic===key && (!e.codes.length || e.codes.some(c=>!topic().ignored.includes(c))));
  const toggle = active => `aria-pressed="${active}"`;
  const pending = stage => ['关联待核','风险','撤销'].includes(stage);
  const sample = e => e.kind==='sample';
  const chip = e => `<span class="tag ${pending(e.stage)?'warn':''}">${e.grade && e.grade!=='风险'?esc(e.grade)+' · ':''}${esc(e.stage)}</span>`;
  let poll;
  function group(records) {
    const map = new Map();
    for (const e of records) {
      const k=e.code || e.name;
      if (!map.has(k)) map.set(k,{id:k,name:e.name,code:e.code,items:[]});
      map.get(k).items.push(e);
    }
    return [...map.values()];
  }
  function clear() {
    choice=''; mode='pool'; selected=''; checked.clear();
  }
  function setBusy(flag) {
    busy = flag;
    if (typeof document.querySelectorAll === 'function') {
      for (const el of document.querySelectorAll('.tools button')) el.disabled = flag;
    }
  }
  async function request(action='', data={}) {
    if (busy) return;
    const id = ++requestId;
    setBusy(!!action);
    $('error').hidden=true;
    if (action==='sync') {
      $('notice').textContent='正在检索行业资讯并核对公告原文…';
    }
    const url='/api/industry-watch'+(action?'/'+action:data.day?'?day='+encodeURIComponent(data.day):'');
    try {
      const res = await fetch(url, {cache:'no-store', ...(action ? {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)
      } : {})});
      const payload = await res.json();
      if (id!==requestId) return;
      if (!res.ok) throw Error(payload.message || '暂时无法读取，稍后刷新');
      model=payload;
      if (action==='topic') { key=model.result; clear(); }
      if (!topic()) key=model.topics[0].key;
      if (action==='verify') { clear(); selected=data.code; }
      if (action && action!=='freeze') $('modal').close();
      const cov = (model.report?.topics || []).map(r=>`${r.name} ${r.market.covered}/${r.market.size}`).join('、');
      $('notice').textContent = action==='sync' ? '联网同步完成。新增线索 '+
        model.topics.map(t=>t.name+' '+(model.result[t.key]?.accepted ?? '已暂停')).join('，')+
        (cov ? `；行情覆盖 ${cov}。` : '。')
        : action==='collect' ? '本地整理完成。各主题新增线索 '+
        model.topics.map(t=>t.name+' '+(model.result[t.key]?.accepted ?? '已暂停')).join('，')+'。'
        : action==='verify' ? (model.result?'已保留复核记录。':'相同证据已归档。')
        : action==='topic' ? '订阅已更新。历史原稿保持不变。' : '';
      render();
      if (poll) clearTimeout(poll);
      if (model.topics.some(t=>t.initializing)) {
        poll=setTimeout(()=>request(),5000);
      }
      if (action==='freeze' || data.day !== undefined) daily();
    } catch (e) {
      const error=$('modal').open ? $('error') : $('notice');
      error.textContent=e.message; error.hidden=false;
    } finally { if (id===requestId) setBusy(false); }
  }
  function render() {
    $('workspace').hidden=false;
    const t=topic(), records=current(), news=hints();
    const latest=[...new Map(records.slice().reverse().map(e=>[e.key,e])).values()].reverse();
    const all=latest.filter(e=>t.links.includes(e.link));
    const groups=group(all);
    const count=groups.filter(g=>g.code).length;
    const run=model.runs.find(r=>r.key===key);
    const grades=['A 商业进展','B 业务或研发','C 观察','风险'].map(label=>
      label+' '+all.filter(e=>e.grade===label.split(' ')[0]).length).join(' · ');
    $('themes').innerHTML=model.topics.map(v=>btn('select',esc(v.name)+(v.active?'':' · 暂停'),
      `data-key="${esc(v.key)}" ${toggle(key===v.key)}`)).join('')+btn('new','＋ 新主题');
    const links=['',...t.links];
    const scroll=$('map').querySelector('.chain')?.scrollLeft || 0;
    $('map').innerHTML=`<div class="row"><p class="thesis">${esc(t.thesis)}</p>
      ${btn('edit','管理订阅')}</div>
      <p class="minor">${t.months} 个月 · ${!model.started?'初始样本，整理资讯后开始留存':t.active?'追踪中':'已暂停'} · ${count} 家 A 股 · ${esc(t.routes.join(' / '))}</p>
      ${t.active?`<p class="minor">${esc(model.schedule?.message)} ${t.initializing?'· 正在检索公司和核对首批公告…':''}
        ${run?' · 上次更新 '+date(run.seen):''}</p>
        <p class="minor">自动档案 · ${grades}</p>
        ${run?.checked!=null?`<p class="minor">本轮核对 ${run.checked} 份公告 · 新发现 ${run.discovered} 家 · 更新 ${run.changes} 家</p>`:''}
        ${run?.gaps?.length?`<p class="minor warn">${esc(run.gaps.slice(0,3).join(' · '))}</p>`:''}`:''}
      <div class="chain" aria-label="筛选环节">${links.map((link,i)=>{
        const n=link?group(all.filter(e=>e.link===link)).length:groups.length;
        return btn('filter',`<i aria-hidden="true"></i>${esc(link||'全部')} <b>${n}</b>`,
          `class="${n?'':'empty'}" data-index="${i}" ${toggle(choice===link && mode==='pool')}`);
      }).join('')}</div>`;
    $('map').querySelector('.chain').scrollLeft=scroll;
    $('modes').innerHTML=btn('pool','公司档案',toggle(mode==='pool'))+
      btn('news','待核线索 '+news.length,toggle(mode==='news'))+
      (t.active?btn('add','＋ 录入','class="flat right"'):'');
    const filtered=group(all.filter(e=>!choice || e.link===choice));
    if (!choice) for (const code of t.pins) {
      if (!filtered.some(g=>g.code===code)) filtered.push({name:code,code,id:code,items:[]});
    }
    filtered.sort((a,b)=>Number(t.pins.includes(b.code))-Number(t.pins.includes(a.code))
      || links.indexOf(a.items[0]?.link)-links.indexOf(b.items[0]?.link));
    const newsMode=mode==='news', entries=newsMode?news:filtered;
    const active=entries.find(v=>String(v.id)===selected) || entries[0];
    selected=String(active?.id || '');
    const listY=$('list').scrollTop;
    $('list').innerHTML=entries.map(g=>{
      const row=`<div class="pick ${g===active?'selected':''}">`;
      const attr=`data-id="${esc(g.id)}" ${toggle(g===active)}`;
      if (newsMode) return row+btn('pick',`<span>${esc(g.title)}<small>${esc(g.hit)} · ${date(g.published)}</small></span>`,attr)+'</div>';
      const e=g.items[0];
      const cb=g.code?`<input type="checkbox" data-code="${esc(g.code)}" aria-label="比对 ${esc(g.name)}" ${checked.has(g.code)?'checked':''}>`:'';
      return row+cb+btn('pick',`<span><strong>${esc(g.name)}</strong><small>${esc(g.code||'海外观察')}</small></span>
        <span class="meta">${e?chip(e):'待核实'}<small>${esc([...new Set(g.items.map(x=>x.link))].join(' / ')||'固定关注')}</small></span>`,attr)+'</div>';
    }).join('') || `<p class="blank">${newsMode?'暂无线索。':'此环节暂无档案，采集后自动归档匹配的公司。'}</p>`;
    $('list').scrollTop=listY;
    drawFoot();
    $('detail').innerHTML=active ? (newsMode?newsDetail(active):company(active,records)) :
      `<h2>${esc(choice||t.name)}</h2><p class="bodytext">${esc(t.checkpoints)}</p>
       <p class="next">待核线索不会自动升级为订单或次日候选。</p>`;
    $('history').innerHTML=`<p class="bodytext">${run?date(run.seen)+' · '+esc(run.source)+' · 检查 '+run.scanned+' 条 · 新增 '+run.accepted+' 条 · 无效 '+run.invalid+' 条 · '+(run.healthy?'来源已检查':'主题来源未齐'):'未运行独立采集。可先整理本地资讯。'}</p>
      <p>${esc(run?.gaps.join(' · '))}</p>
      <p>月度复核 · ${esc(t.checkpoints)}</p>`+
      (model.started?model.changes.filter(c=>c.key===key).map(c=>
        `<p><time>${date(c.seen)}</time> · ${esc(c.reason)} · ${c.active?'启用':'暂停'} · ${esc(c.links.join(' / '))}</p>`).join(''):'<p>当前是历史资料模板。首次保存或整理后开始记录观察期。</p>');
  }
  function drawFoot() {
    $('foot').innerHTML=mode==='news'?'线索按来源留存，核实后进入公司档案。':
      `<div class="row"><span>勾选 2–8 家比对 · 已选 ${checked.size}</span>`+
      (checked.size>=2?`<a class="right" target="_blank" rel="noopener" href="/?view=desktop&amp;industryCompare=${encodeURIComponent([...checked].join(','))}">多股比对 ↗</a>`:'')+'</div>';
  }
  function newsDetail(e) {
    return `<div class="row"><span class="tag warn">${esc(e.hit)} · 待核</span>${external(e.url)}</div>
      <div class="block"><h2>${esc(e.title)}</h2><p>${esc(e.summary)}</p></div>`+
      pairs([['来源',e.source],['发布时间',e.published.slice(0,16)],['首次收录',e.first_seen.slice(0,16)],['修订版本','v'+e.version],['关联待核',e.companies?.map(c=>c.name+' '+c.code).join(' / ')||e.codes.join(' / ')]])+
      (e.history?'<details><summary>查看旧版</summary>'+e.history.map(v=>
        `<p>${date(v.seen)} · ${esc(v.title)}</p><p>${esc(v.summary)}</p>`).join('')+'</details>':'')+
      (topic().active?btn('review','核对原文后录入','class="primary"'):'');
  }
  function company(g,records) {
    const t=topic(), side=g.code?`<a href="/static/risk-review.html#code=${esc(g.code)}" target="_blank" rel="noopener">个股风险 ↗</a>`:'';
    const r=model.report.topics.find(v=>v.key===key);
    const price=r?.market.stocks.find(s=>s.code===g.code);
    const details=g.items.map(e=>{
      const versions=records.filter(v=>v.key===e.key);
      return `<article class="record">
        <div class="row">${chip(e)}<b>${esc(e.product)}</b><span class="minor">${esc(e.route)}</span></div>
        <p class="fact">${esc(e.fact)}</p>
        <p class="minor">${e.kind==='auto'?'自动分级 · '+esc(e.source):sample(e)?'历史披露':'人工核实'} · ${date(e.published)} · ${external(e.url)}</p>
        ${pairs([['影响路径',e.effect],['失效风险',e.risk]])}
        <div class="next"><strong>下一步</strong>${esc(e.check)} ${esc(e.due)}</div>
        <details><summary>项目资料与证据沿革 · ${versions.length} 版</summary>
          ${pairs([['场景',e.scene],['项目',e.project],['直接客户',e.customer],['收入占比',e.share],['毛利率',e.margin],['估值',e.valuation],['规划',e.planned],['建成产能',e.capacity],['实际出货',e.shipment]])}
          ${versions.map(v=>`<div class="block"><b>${esc(v.stage)}</b> · ${date(v.published)} · ${external(v.url)}
            <p>${esc(v.fact)}</p><p>${esc(v.quote)}</p>
            <p class="minor">${model.started?'首次收录 '+date(v.first_seen||v.seen)+' · 核实归档 '+date(v.seen):'初始样本，尚未归档'}</p></div>`).join('')}
        </details>
        ${g.code && t.active?btn('revise','更新项目进展',`class="flat" data-id="${e.id}"`):''}
      </article>`;
    }).join('');
    const quoteDay = model.report.market_day || model.report.day;
    return `<div class="title"><h2>${esc(g.name)}</h2><code>${esc(g.code||'海外需求')}</code><span class="right">${side}</span></div>
      <p class="minor">${price?esc(quoteDay)+' · 收盘 '+price.close+' · 涨跌 '+pct(price.chg)+(price.industry!=null?' · 申万行业 '+pct(price.industry):''):'披露按原文时间展示，档案与当日候选分开记录。'}</p>
      ${details||'<p class="warning">已固定关注，尚无核实证据。暂不计入主题等权表现。</p>'}`;
  }

  function open(title, html) {
    $('heading').textContent=title;
    $('inner').innerHTML=html;
    $('error').hidden=true;
    if (!$('modal').open) $('modal').showModal();
    $('modal').scrollTop=0;
  }
  function field(name, label, value='', type='text', required=true) {
    const attr=`name="${name}" ${required?'required':''}`;
    const input=type==='area'?`<textarea ${attr}>${esc(value)}</textarea>`:
      `<input ${attr} type="${type}" ${type==='number'?'step="any"':''} value="${esc(value)}">`;
    return `<label class="${type==='area'?'wide':''}">${label}${input}</label>`;
  }
  function select(name,label,options,v) {
    return `<label>${label}<select name="${name}">${options.map(x=>
      `<option ${v===x?'selected':''}>${esc(x)}</option>`).join('')}</select></label>`;
  }
  const submit=label=>`<div class="wide"><button type="submit" class="primary">${label}</button></div>`;
  const groups=['links','routes','keywords','exclude','pins','ignored'];
  function edit(create) {
    if (create) return open('新增追踪主题',`<form id="topicForm" data-create="true">
      <label class="wide">行业名称<input name="name" placeholder="例如 液冷、人形机器人" maxlength="36" required autofocus></label>
      <p class="wide">保存后立即检索公司和公告。A 级为商业进展，B 级为业务或研发，C 级仅作观察。</p>
      <p class="wide minor">${esc(model.schedule?.message)}</p>${submit('开始追踪')}</form>`);
    const t=topic();
    open('管理订阅',`<form id="topicForm" data-create="false">
      ${field('name','主题名称',t.name)}${field('months','观察月数',t.months,'number')}
      ${field('thesis','看好的理由',t.thesis,'area')}
      ${field('checkpoints','每月要验证什么',t.checkpoints||'复核客户验证、订单与回款','area')}
      <small class="wide">多项用逗号分隔。固定公司仅用于发现线索。移除环节将隐藏该环节档案，恢复同名环节即可查看。</small>
      ${groups.map((f,i)=>field(f,['产业链环节','技术路线','检索词，默认主题名称','容易混淆的词','固定公司，如 sz300450','排除公司，如 sz300450'][i],t[f]?.join('，'),'text',f==='links')).join('')}
      ${field('reason','调整理由','调整订阅')}
      <label><input name="active" type="checkbox" ${t.active?'checked':''}> 启用追踪</label>
      ${submit('保存订阅')}</form>`);
  }
  function review(e={},hint) {
    const t=topic();
    open('录入核实证据',`<form id="evidenceForm" data-source="${hint?.id||''}">
      <small class="wide">按公司、产品、场景、项目与路线区分进展。新证据会留存原版。请先核实原文主体、问答角色和实际供货范围。</small>
      ${field('code','证券代码，如 sz300450',e.code||hint?.codes[0])}
      ${field('name','公司简称',e.name||hint?.companies?.[0]?.name)}${select('link','环节',t.links,e.link||choice)}
      ${select('stage','核实阶段',model.stages,'关联待核')}
      ${field('product','原文产品名',e.product)}${field('route','技术路线或接线',e.route)}
      ${field('scene','应用场景',e.scene)}${field('project','具体项目',e.project)}
      ${field('published','原文发布时间（北京时间）',hint?.published?.slice(0,16),'datetime-local')}
      ${field('url','原文地址',hint?.url,'url')}
      ${field('quote','原文摘录，含证券代码、简称、产品与应用，不含提问','','area')}
      ${field('fact','本次新增事实','','area')}
      ${field('effect','影响路径') }${field('check','下一验证点') }${field('risk','失效风险')}
      ${field('due','验证日期（可选）','','date',false)}
      <details class="wide"><summary>补充客户、财务、产能与观察区间（可选）</summary>
       ${['customer','share','margin','valuation','planned','capacity','shipment','lower','upper'].map((n,i)=>
          field(n,['客户及供货依据','业务占比','毛利率','估值与日期','规划','建成产能','实际出货','人工核定下界（元）','人工核定上界（元）'][i],'',i>6?'number':'text',false)).join('')}
      </details>${submit('保存复核记录')}</form>`);
  }
  function daily() {
    const r=model.report;
    open('飞书日报预览',`<div class="row">
      <select aria-label="预览日期" id="reportDay"><option value="">当前日报</option>
        ${model.dates.map(d=>`<option ${r.day===d?'selected':''}>${esc(d)}</option>`).join('')}</select>
      ${btn('copy','复制文本','class="right"')}
      ${r.status==='草稿'&&r.as_of.slice(0,10)===r.day&&r.as_of.slice(11,16)>='20:00'?btn('freeze','归档预览'):''}
      </div>
      <p class="minor">${esc(r.status)} · 交易日 20:00 截止 · 行情截至 ${esc(r.market_day||r.market_date||'缺失')} · 观察目标 ${esc(r.next||'—')} · 仅本地预览</p>
      ${model.recheck.map(c=>`<p class="warning">${esc(c.code)} · ${esc(c.state)}</p>`).join('')}
      <pre id="preview">${esc(r.preview)}</pre>
      <h2>开盘条件情景与核验</h2>
      <p class="bodytext">区间内且可交易时再核实。高于上界不追，跌破下界撤销。出现停牌、无法成交或新风险时暂停。</p>
      ${r.candidates.map((c,i)=>`<div class="block" data-scenario="${i}">
        <h3>${esc(c.name)} · ${c.lower}–${c.upper} 元</h3>
        <div class="row"><label>假设报价 <input type="number" min="0" step="0.01" placeholder="元"></label>
        <label><input type="checkbox"> 出现风险或无法成交</label></div>
        <p aria-live="polite">仅作情景试算，不保存报价。</p></div>`).join('')}
      ${r.topics.map(v=>{
        const initial=v.market.pool_mode==='initial_reference';
        const recent=v.recent_news||[];
        return `<div class="block"><h3>${esc(v.name)}${initial?' <small>· 当前名单回看（非历史追踪业绩）</small>':''}</h3>
        ${v.market.missing.length?`<p class="warn">缺行情 · ${esc(v.market.missing.join(' / '))}</p>`:''}
        ${v.analysis.map(c=>`<p><b>${esc(c.name)}</b> · ${esc(c.reaction)}</p>
          <p>${esc(c.blocked.join('，')||'通过主题检查，合并后名单见原稿')} · ${esc(c.risk)}</p>`).join('')||'<p>暂无新增公司级证据。</p>'}
        ${[...v.risks,...v.news].map(n=>`<p>${esc(n.title)} · ${external(n.url)}</p>`).join('')}
        ${recent.length?`<details><summary>首跑近 7 日回看线索 · ${recent.length} 条</summary>
          ${recent.map(n=>`<p>${esc(n.published?.slice(0,10))} · ${esc(n.hit||'待核')} · ${esc(n.title)} · ${external(n.url)}</p>`).join('')}
        </details>`:''}
        <details><summary>${initial?'当前名单成分与参考回看':'前一交易日成分与对照'}</summary>
          ${v.market.stocks.map(s=>`<p>${esc(s.name)} ${pct(s.chg)}${s.sector?' · '+esc(s.sector)+' '+pct(s.industry):''}</p>`).join('')}
          ${['5','20'].map(n=>{
            const ref=v.market.ref_windows?.[n];
            return initial && ref && ref.mean!=null
              ? `<p>参考回看 ${n} 日 · 主题 ${pct(ref.mean)} · 沪深 300 ${pct(ref.index)}</p>`
              : `<p>${n} 日 · 沪深 300 ${pct(v.market.windows[n].index)} · 申万加权对照 ${pct(v.market.windows[n].industry)}</p>`;
          }).join('')}
        </details></div>`;
      }).join('')}
      <p class="minor">有前一日归档时按前一交易日已核实成分等权计算；首次运行仅展示当前名单参考回看并阻塞候选。未开通自动推送。</p>`);
  }
  $('modal').addEventListener('input', event=>{
    const parent=event.target.closest('[data-scenario]');
    if (!parent) return;
    const i=Number(parent.dataset.scenario), c=model.report.candidates[i];
    const price=parent.querySelector('[type=number]').valueAsNumber;
    const state=model.recheck[i]?.state || '';
    parent.querySelector('p').textContent=/撤销|暂停|已过/.test(state)?state:
      parent.querySelector('[type=checkbox]').checked?'风险优先，停止观察。':
      !(price>0)?'请输入正数报价。':price<c.lower?'跌破下界，观察失效。':
      price>c.upper?'高于上界，放弃追价。':'区间内，仍需复核消息和可成交性。';
  });
  $('modal').addEventListener('submit', event=>{
    event.preventDefault();
    const form=event.target, data=Object.fromEntries(new FormData(form));
    if (form.id==='topicForm') {
      if (form.dataset.create==='true') return request('topic',{name:data.name.trim()});
      Object.assign(data,{key,id:topic().id});
      for (const k of groups) data[k]=data[k].split(/[,，、\n]/).map(x=>x.trim()).filter(Boolean);
      if (!data.keywords.length) data.keywords=[data.name];
      data.months=Number(data.months); data.active=!!data.active;
      request('topic',data);
    } else {
      data.topic=key;
      if (form.dataset.source) data.source_id=Number(form.dataset.source);
      request('verify',data);
    }
  });
  document.addEventListener('change',event=>{
    const el=event.target;
    if (el.id==='reportDay') request('',{day:el.value});
    if (el.dataset.code) {
      if (el.checked && checked.size>=8) { el.checked=false; $('notice').textContent='最多选择 8 家公司。'; return; }
      if (el.checked) checked.add(el.dataset.code);
      else checked.delete(el.dataset.code);
      drawFoot();
    }
  });
  document.addEventListener('click',async event=>{
    const el=event.target.closest('[data-action]');
    if (!el || !model || busy) return;
    const {action,id}=el.dataset;
    switch(action) {
      case 'close': $('modal').close(); return;
      case 'select': key=el.dataset.key; clear(); break;
      case 'filter': mode='pool'; choice=topic().links[Number(el.dataset.index)-1]||''; selected=''; break;
      case 'pick': selected=id; break;
      case 'news': case 'pool': mode=action; selected=''; break;
      case 'edit': case 'new': edit(action==='new'); return;
      case 'add': review(); return;
      case 'revise': review(current().find(e=>String(e.id)===id)); return;
      case 'review': review({},hints().find(e=>String(e.id)===selected)); return;
      case 'sync': await request('collect'); return;
      case 'liveSync': await request('sync'); return;
      case 'freeze': await request('freeze'); return;
      case 'daily': await request('',{day:''}); return;
      case 'copy':
        try { await navigator.clipboard.writeText(model.report.preview); el.textContent='已复制'; }
        catch { $('error').textContent='无法访问剪贴板，请选中预览文字复制。'; $('error').hidden=false; }
        return;
    }
    render();
    if (action==='pick' && matchMedia('(max-width:760px)').matches) $('detail').focus();
    else {
      const active=action==='filter'?'.chain [aria-pressed=true]':action==='select'?'#themes [aria-pressed=true]':
        action==='pick'?'.selected button':'#modes [aria-pressed=true]';
      document.querySelector(active)?.focus({preventScroll:true});
    }
  });
  request();
})();
