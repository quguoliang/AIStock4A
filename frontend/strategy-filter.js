(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const esc = v => String(v ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
  const money = n => '¥'+n.toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2});
  const signed = n => (n>0?'+':'')+n.toFixed(2);
  const point = n => n==null ? '—' : signed(n)+' 个百分点';
  const badge = (label,number,desc) => `<div><small>${label}</small><strong>${number}</strong><span>${desc}</span></div>`;
  const fraction = (n,d) => d ? n+' / '+d : '—';
  const origins = {report:'正式评测', bars:'盘后日线', supplement:'当晚补评', missing:'补评缺失', late:'事后补记', unavailable:'当日无有效报告'};

  function checkAlignment(base, extra, expectedRule) {
    const refDays = base.days.filter(d => d.day >= extra.start);
    if (base.closed !== extra.closed || extra.rule !== expectedRule || extra.capital !== 1000000 ||
        extra.days.length !== refDays.length || extra.days.some((d,i) => d.day !== refDays[i].day ||
          d.reference !== refDays[i].books.early_one.equity) ||
        (refDays.length ? extra.current.day !== base.closed : !extra.current.initial)) {
      throw Error('alignment');
    }
    return new Map(extra.days.map(d => [d.day, d.book]));
  }

  function merge(base, extra) {
    const byDate = checkAlignment(base, extra, 'early-filter-v1');
    const tg = extra.tail_guard || null;
    const tgByDate = tg ? checkAlignment(base, tg, 'early-tail-v1') : null;
    const capitals = {...base.capitals, filtered:extra.capital};
    const current = {...base.current, filtered:extra.current};
    const names = {...(tg?.names || {}), ...extra.names, ...base.names};
    if (tg) {
      capitals.tail_guard = tg.capital;
      current.tail_guard = tg.current;
    }
    const days = base.days.map(d => {
      const hasF = byDate.has(d.day);
      const hasT = tgByDate && tgByDate.has(d.day);
      if (!hasF && !hasT) return d;
      const books = {...d.books};
      if (hasF) books.filtered = byDate.get(d.day);
      if (hasT) books.tail_guard = tgByDate.get(d.day);
      return {...d, books};
    });
    const out = {...base, filter:extra, names, capitals, current, days};
    if (tg) out.tailGuard = tg;
    return out;
  }

  function note(check) {
    const isTail = typeof check.hit === 'boolean' || ('hit' in check);
    const originLabel = (isTail && check.origin === 'missing') ? '日线缺失' : (origins[check.origin] || '无有效评测');
    const text = [originLabel];
    if (typeof check.hit === 'boolean') {
      if (check.veto) {
        text.push('触发分歧/炸板过滤', ...(check.reasons || []));
      } else {
        text.push('未触发分歧过滤');
        if (check.vr20 != null && check.amp != null) {
          text.push(`量比 ${check.vr20} 倍`, `振幅 ${check.amp}%`);
        }
      }
      return text.map(esc).join(' · ');
    }
    if (check.score!=null) text.push(check.score+' 分', '完整度 '+check.coverage+'%');
    if (check.veto) text.push(...(check.reasons || []));
    else if (!check.eligible) text.push('资料不足，沿用原规则');
    else text.push('未触发过滤');
    return text.map(esc).join(' · ');
  }

  function renderReview(extra, opts, label, table) {
    const statsEl = $(opts.stats), button = $(opts.toggle), box = $(opts.box);
    if (!statsEl || !button || !box) return;
    const a=extra.analysis, ref=a.original, skip=a.skipped;
    const ready=skip.ready, waiting=a.cases.filter(c=>c.status==='waiting').length;
    const status=extra.current.initial?'账户已建立，等待首个收盘计划。':
      !a.checked?'还没有符合原组合条件的新买入候选。':
      !a.cases.length?`尚未触发${opts.noun}。`:
      !skip.total?'尚无原组合已买入且被过滤的交易。':
      !ready?'等待首批 20 日观察结束。':'以下比例只统计走满 20 个交易日且资料连续的买点。';
    const lines = [
      badge('累计收益差',point(a.difference),'过滤仓减原组合'),
      badge('最大回撤改善',point(a.saved_dd),'正值表示回撤减小'),
      badge('避开亏损',a.realized?money(a.avoided):'—','按原组合已平仓交易'),
      badge('错过利润',a.realized?money(a.missed):'—','含减仓与交易费用')
    ].join('');
    const coverage = a.checked ? `${opts.readyLabel} ${a.eligible}/${a.checked} · 拦截 ${a.cases.length} 笔 · 原组合买入且被过滤 ${skip.total} 笔 · 已平仓 ${a.realized} 笔` : '暂无过滤样本';
    statsEl.innerHTML = `<div class="contrast">${lines}</div>
      <div class="filter-summary">${status} <small>${coverage}${a.late?' · 补记 '+a.late+' 日':''}</small></div>
      <div class="filter-window"><b>20 日观察</b><span>避开重挫 <strong>${fraction(skip.severe,ref.severe)}</strong></span>
      <span>错过大涨 <strong>${fraction(skip.winners,ref.winners)}</strong></span>
      <small>原组合 ${ref.ready} 笔满期 · 其中过滤 ${ready} 笔${waiting?' · 等待开盘 '+waiting+' 笔':''}</small></div>
      <small class="filter-caption">分母为原组合全部重挫或大涨买点。${ref.total?`原组合 ${ref.total} 笔买入中，${a.covered} 笔有${opts.coveredLabel}。`:''}破折号表示暂无可比较样本。</small>
      ${a.ref.trades || a.filtered.trades ? `<small class="filter-caption">最长连续亏损　原组合 ${a.ref.streak} 笔 · 过滤仓 ${a.filtered.streak} 笔。已平仓 ${a.ref.trades} / ${a.filtered.trades} 笔。</small>` : ''}`;
    const states={waiting:'待下个交易日',no_fill:'原组合未买入',other:'其他约束先阻止买入',matched:'已配对'};
    box.innerHTML = a.cases.length ? table(['信号日','股票 / 来源',opts.evidenceCol,'原组合成交','原组合整笔盈亏','20 日变动'],a.cases.map(c=>{
      const st = c.status==='matched' ? c.date+' 买入' : states[c.status];
      const settled = c.exit ? (c.pnl<0?'−':c.pnl>0?'+':'')+money(Math.abs(c.pnl))+'<small>'+esc(c.exit)+' 退出</small>' :
        c.status==='matched'?'未平仓':'—';
      const movement = c.status!=='matched'?'—':signed(c.low)+'% 至 '+signed(c.peak)+'%<small>'+
        (c.missing?'缺行情 '+c.missing+' 日':c.ready?'满期':'观察 '+c.days+'/20 日')+
        (c.locked>=2?' · 连续受限 '+c.locked+' 日':'')+(c.severe?' · 重挫':'')+(c.winner?' · 大涨':'')+'</small>';
      return [esc(c.signal),label(c.code)+'<small>'+(c.source==='early'?'埋伏':'趋势')+'</small>',
        opts.evidence(c),esc(st),settled,movement];
    })) : '';
    button.hidden=!a.cases.length;
    box.hidden=true;
    const update = () => {
      button.setAttribute('aria-expanded',String(!box.hidden));
      button.textContent=box.hidden?'拦截记录（'+a.cases.length+'）':'收起记录';
    };
    update();
    button.onclick=()=>{box.hidden=!box.hidden;update();};
  }

  function review(extra, label, table) {
    renderReview(extra, {
      stats:'filterStats', toggle:'caseToggle', box:'cases',
      noun:'风险过滤', readyLabel:'资料齐全', coveredLabel:'可用评分', evidenceCol:'风险依据',
      evidence: c => c.score+' 分 · '+c.coverage+'%<small>'+(c.reasons || []).map(esc).join('、')+'</small>'
    }, label, table);
  }

  function reviewTail(extra, label, table) {
    renderReview(extra, {
      stats:'tailStats', toggle:'tailCaseToggle', box:'tailCases',
      noun:'分歧/炸板过滤', readyLabel:'日线齐全', coveredLabel:'有效日线', evidenceCol:'触发特征',
      evidence: c => {
        const head = c.zha ? '当日炸板' : '近3日涨停分歧';
        const extraTags = (c.reasons || []).filter(t => t && t !== head);
        const metrics = [];
        if (c.vr20 != null) metrics.push('量比 ' + c.vr20 + ' 倍');
        if (c.amp != null) metrics.push('振幅 ' + c.amp + '%');
        if (c.upper_sh != null) metrics.push('上影 ' + c.upper_sh + '%');
        const detail = (extraTags.length ? extraTags : metrics).map(esc).join('、');
        return esc(head) + '<small>' + detail + '</small>';
      }
    }, label, table);
  }

  async function read() {
    const ctrl=new AbortController();
    const timer=setTimeout(()=>ctrl.abort(),8000);
    try {
      const r=await fetch('/api/strategy-filter',{cache:'no-store',signal:ctrl.signal});
      if(!r.ok) throw Error('unavailable');
      return await r.json();
    } finally { clearTimeout(timer); }
  }
  window.FilterLab={read,merge,note,review,reviewTail};
})();
