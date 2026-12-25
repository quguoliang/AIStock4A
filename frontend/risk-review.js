(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const esc = value => String(value ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
  const levels = {high:'高风险', mid:'中风险', unknown:'待补资料', normal:'未达中档'};
  const groups = {all:'全部', held:'持仓', focus:'关注买点', move:'异动'};
  const has = (r, g) => g === 'all' || r.sources.includes(g);
  const display = score => score ?? '—';
  const fmt = day => day.slice(5).replace('-', '/');
  const mobile = () => matchMedia('(max-width:930px)').matches;
  const route = () => new URLSearchParams(location.hash.slice(1)).get('code') || '';
  let data, index, selected = route(), group = 'all', serial = 0;
  const privacy = () => {
    try { return localStorage.getItem('astock_holdings_privacy_v1') === '1' || /[?&#]privacy=1/.test(location.href); }
    catch { return true; }
  };
  function sourceText(row) {
    const tags = row.sources.map(key => groups[key]);
    if (row.signal_date) tags.push('买点 ' + row.signal_date + (row.grade ? ' · ' + row.grade + ' 档' : ''));
    return tags.map(esc).join('　');
  }
  function match(row, needle, filter) {
    if (!has(row, group) || !(row.code + row.name).toLowerCase().includes(needle)) return false;
    switch (filter) {
      case 'enough': return row.enough;
      case 'unknown': return !row.enough;
      case 'hit': return ['high','mid'].includes(row.level);
      case 'zt_div': return Boolean(row.tail_risk && row.tail_risk.hit);
      default: return !filter || row.level === filter;
    }
  }
  function renderList(reset = true) {
    const needle = $('search').value.trim().toLowerCase();
    const rows = data.rows.filter(r => match(r,needle,$('filter').value));
    if (reset && !rows.some(r => r.code === selected)) selected = rows[0]?.code || '';
    $('count').textContent = '标的 · ' + rows.length + ' 只';
    $('list').innerHTML = rows.map(r => `<button type="button" data-code="${esc(r.code)}" aria-pressed="${r.code===selected}" class="row columns">
      <span><b>${esc(r.name)}</b><small>${esc(r.code)}${has(r,'held')?' <em>持仓</em>':''}${r.tail_risk?.hit?' <em class="tag-div">分歧/炸板</em>':''}</small></span>
      <span class="risk ${r.level}">${display(r.score)}</span><span>${r.coverage}%</span>
      <span class="state ${r.level}">${levels[r.level]}</span></button>`).join('') ||
      '<div class="empty">没有匹配的股票，试试其他代码或筛选条件。</div>';
    if (reset) $('list').scrollTop = 0;
    detail();
  }
  function category(g) {
    const meter = [0,5,10,15].map(n => `<i class="${g.score===null?'blank':g.score>n?(g.score===20?'full':'fill'):''}"></i>`).join('');
    return `<details><summary class="marks"><b>${esc(g.label)}</b>
      <span class="track" aria-hidden="true">${meter}</span>
      <strong>${display(g.score)} / 20</strong><small>完整 ${g.coverage}%</small></summary>
      <div class="evidence"><div>${g.observations.map(esc).join('　')}</div>
      ${g.missing.length?'<div class="gap">缺少'+g.missing.map(esc).join('、')+'</div>':''}
      <div class="muted">${esc(g.source)}</div></div></details>`;
  }
  function triggers(reasons) {
    if (!reasons.length) return '<div class="note muted">已有资料未触发评分项。请同时查看缺失信息。</div>';
    const groups = new Map();
    for (const t of reasons) {
      if (!groups.has(t.category)) groups.set(t.category, []);
      groups.get(t.category).push(t);
    }
    return [...groups].map(([category, items]) => {
      const rows = items.map(t => {
        const long = t.rule.length > 12 || t.value.length > 14;
        return `<span class="${long ? 'long' : ''}">${esc(t.name)} <b>${esc(t.value)}</b> <small>${esc(t.rule)}</small></span>`;
      });
      return `<div class="reason"><strong>${esc(category)}</strong><div>${rows.join('')}</div></div>`;
    }).join('');
  }
  function history(row) {
    let list = (index.held[row.code] || []).filter(t => t[0] <= data.day);
    if (data.preview) return '<p class="note muted">首期预览不进入正式历史。正式报告从当日盘后开始保存。</p>';
    if (!has(row,'held') || !list.length) {
      list = [[data.day,row.score,row.coverage]];
      if (row.prior) list.push([row.prior.day,row.prior.score,row.prior.coverage]);
    }
    return `<div class="trend">${list.map(([day,score,coverage]) =>
      `<button data-day="${day}" aria-pressed="${day===data.day}"><span>${fmt(day)}</span><strong>${display(score)} 分</strong><small>完整 ${coverage}%</small></button>`).join('')}</div>`;
  }
  function detail() {
    const r = data.rows.find(row => row.code === selected);
    const box = $('detail');
    if (!r) {
      box.innerHTML = '<p class="empty">该期没有对应的评测记录。请选择其他标的或报告日期。</p>';
      return;
    }
    const gaps = r.categories.flatMap(g => g.missing);
    const status = levels[r.level] + (!r.enough && r.level!=='unknown' ? ' · 资料不全' : '');
    const why = !r.enough ? '分数仅含已知信号，缺失资料可能影响判断。' :
      '请结合触发原因与公告原文复核。';
    const tailBox = r.tail_risk?.hit ? `<div class="tail-warn"><strong>极端尾部风险警示 · 近 3 日涨停后放量分歧 / 炸板</strong>
      <div>${(r.tail_risk.tags||[]).map(t => `<span class="tail-pill">${esc(t)}</span>`).join('')}</div>
      <small>全市场跨周期验证：该形态未来 20 日连跌停风险为基准 5.9 倍，建议谨慎追高或跳过；本项为独立观察警示，不改变原五维风险分与过滤仓口径。</small></div>` : '';
    box.innerHTML = `<div class="who"><h2>${esc(r.name)}</h2><span class="mono">${esc(r.code)}</span>
      ${r.close?'<span class="muted">收盘 ¥'+r.close.toFixed(2)+'</span>':''}<button id="backList">回到列表</button></div>
      <div class="line">${sourceText(r)}</div>
      <div class="points"><div><span class="label">已识别风险分</span><strong class="${r.level}">${display(r.score)}</strong> <span class="muted">/ 100</span></div>
      <div><span class="label">数据完整度</span><strong>${r.coverage}%</strong></div>
      <div class="aside"><b class="${r.level}">${status}</b>${why}</div></div>
      ${tailBox}
      <h3>触发原因</h3>
      <div class="alerts">${triggers(r.reasons)}</div>
      ${gaps.length ? '<div class="gap">缺少'+gaps.map(esc).join('、')+'</div>':''}
      <div class="cap"><h3>五维风险</h3><small>展开查看数据及来源</small></div>
      ${r.categories.map(category).join('')}
      ${r.context.length ? '<div class="cap"><h3>定价与资讯背景</h3><small>不计分</small></div><div class="note">'+r.context.map(esc).join('<br>')+'</div>':''}
      <div class="cap"><h3>${has(r,'held')?'持仓风险跟踪':'评测记录'}</h3><small>按评测日查看</small></div>${history(r)}`;
    $('backList').onclick = () => $('library').scrollIntoView({block:'start'});
  }
  function render() {
    const divCnt = data.rows.filter(r => r.tail_risk?.hit).length;
    $('asof').textContent = (data.preview?'首期预览 · ':'收盘评测 · ') + data.day + '　' + data.rows.length +
      ' 只标的 · ' + data.rows.filter(r => r.level==='high').length + ' 只高风险 · ' +
      data.rows.filter(r => r.level==='mid').length + ' 只中风险' +
      (divCnt ? ' · ' + divCnt + ' 只涨停分歧/炸板' : '');
    $('generated').textContent = '生成于 ' + data.generated.slice(0,16).replace('T',' ') + ' 北京时间';
    $('status').textContent = data.preview ?
      '按上一收盘日资料补做，持仓按生成时名单。预览不计入历史，不触发提醒。' :
      (data.day!==index.latest ? '正在查看历史报告，持仓与评分以该报告生成时为准。' : '');
    $('groups').innerHTML = Object.entries(groups).map(([key,label]) =>
      `<button data-g="${key}" aria-pressed="${key===group}">${label} <small>${data.rows.filter(r=>has(r,key)).length}</small></button>`).join('');
    $('delivery').textContent = '飞书风险摘要 · ' + (index.delivery?'已启用':'仅预览');
    $('digest').innerHTML = '<p>只列资料较齐、首次进入高风险区间的持仓。每个收盘日最多一条，未开通时不发送。</p>' +
      (data.digest.map(msg => '<p>'+esc(msg)+'</p>').join('') || '<p>'+(data.preview?'预览不生成推送。':'本期没有符合条件的持仓。')+'</p>');
    $('review').hidden = false;
    renderList(false);
    const row = $('list').querySelector('[aria-pressed=true]');
    if (row) $('list').scrollTop = row.getBoundingClientRect().top - $('list').getBoundingClientRect().top;
    if (mobile() && route() && selected) $('detail').scrollIntoView();
  }
  async function read(path) {
    const res = await fetch('/api/risk-review'+path,{cache:'no-store'});
    if ([401,403].includes(res.status)) throw Error('请使用管理员账号登录后查看个股风险。');
    if (!res.ok) throw Error('本期评测暂未发布，请在收盘数据齐备后刷新。');
    return res.json();
  }
  async function load(key) {
    const id = ++serial;
    $('reload').disabled = $('day').disabled = true;
    $('review').hidden = true;
    $('status').textContent = '正在读取评测记录…';
    try {
      const manifest = key ? index : await read('');
      const name = key || manifest.latest;
      if (!/^(preview|\d{4}-\d\d-\d\d)$/.test(name)) throw Error('报告日期无效');
      const report = await read('/'+name);
      if (id !== serial) return;
      if (name !== (report.preview ? 'preview' : report.day)) throw Error('报告日期与索引不一致，请刷新。');
      index = manifest;
      data = report;
      data.rows.sort((a,b) => Number(has(b,'held'))-Number(has(a,'held')) ||
        (b.score??-1)-(a.score??-1) || b.coverage-a.coverage || a.code.localeCompare(b.code));
      const days = data.preview ? ['preview'] : index.days;
      $('day').replaceChildren(...days.map(d => new Option(d === 'preview' ? data.day + ' · 预览' : d,d)));
      $('day').value = name;
      if (!selected) selected = data.rows[0]?.code || '';
      group='all';
      $('search').value = $('filter').value = '';
      render();
    } catch (e) {
      if (id === serial) $('status').textContent = e.message || '无法读取报告，请刷新。';
    } finally {
      if (id === serial) { $('reload').disabled=false; $('day').disabled=!index; }
    }
  }
  $('groups').onclick = e => {
    const b = e.target.closest('[data-g]');
    if (!b) return;
    group=b.dataset.g;
    for (const btn of $('groups').children) btn.setAttribute('aria-pressed',String(btn===b));
    renderList();
  };
  $('list').onclick = e => {
    const b = e.target.closest('[data-code]');
    if (!b) return;
    selected = b.dataset.code;
    for (const btn of $('list').children) btn.setAttribute('aria-pressed',String(btn===b));
    detail();
    if (mobile()) $('detail').scrollIntoView({block:'start'});
  };
  $('detail').onclick = e => {
    const b = e.target.closest('[data-day]');
    if (b) load(b.dataset.day);
  };
  $('search').oninput = $('filter').onchange = () => renderList();
  $('day').onchange = () => load($('day').value);
  $('reload').onclick = () => load();
  function lock() {
    ++serial;
    index=data=null;
    $('review').hidden = true;
    for (const id of ['detail','list','digest','day','groups']) $(id).replaceChildren();
    $('search').value = '';
    $('unlock').hidden = false;
    $('reload').disabled = $('day').disabled = true;
    $('status').textContent = '已开启持仓隐私保护。查看报告会显示持仓名称与代码。';
    $('unlock').onclick = () => { $('unlock').hidden=true; load(); };
  }
  window.addEventListener('storage', e => { if (e.key==='astock_holdings_privacy_v1' && privacy()) lock(); });
  window.addEventListener('astock-auth-changed', () => {
    if (data) location.reload();
  });
  window.addEventListener('pageshow', e => { if (e.persisted) { if (privacy()) lock(); else load(); } });
  if (privacy()) lock(); else load();
})();
