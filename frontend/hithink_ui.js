/* 同花顺扩展与盘中实时突破雷达前端交互模块（独立文件，沿用 index.html 主题变量与样式） */
(function () {
  'use strict';

  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
  const esc = s => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
  const safeUrl = u => {
    const s = String(u || '').trim();
    return /^https?:\/\//i.test(s) ? s : '#';
  };
  const num = (v, d = 2) => (v == null || v === '' || Number.isNaN(Number(v))) ? '—' : Number(v).toFixed(d);
  const pct = (v, d = 2) => {
    if (v == null || v === '' || Number.isNaN(Number(v))) return '—';
    const n = Number(v);
    return `<span style="color:${n > 0 ? 'var(--up)' : (n < 0 ? 'var(--down)' : 'var(--muted)')}">${n > 0 ? '+' : ''}${n.toFixed(d)}%</span>`;
  };
  const yi = v => {
    if (v == null || Number.isNaN(Number(v))) return '—';
    const n = Number(v) / 1e8;
    return `<span style="color:${n > 0 ? 'var(--up)' : (n < 0 ? 'var(--down)' : 'var(--muted)')}">${n > 0 ? '+' : ''}${n.toFixed(2)}亿</span>`;
  };
  const wanToYi = v => (v == null || Number.isNaN(Number(v))) ? '—' : (Number(v) / 1e4).toFixed(2) + '亿';
  const thsToCode = ths => {
    const s = String(ths || '').trim();
    if (!s) return '';
    const up = s.toUpperCase();
    const p = up.split('.');
    if (p.length === 2) {
      if (p[1] === 'SH' || p[1] === 'SZ' || p[1] === 'BJ') return p[1].toLowerCase() + p[0];
      return up;
    }
    return up.toLowerCase();
  };

  async function req(path, opts) {
    if (!opts && window.AStockBridge && window.AStockBridge.api) {
      return window.AStockBridge.api(path);
    }
    const headers = Object.assign({}, (opts && opts.headers) || {});
    if (window.AStockAuth && window.AStockAuth.authHeaders) {
      Object.assign(headers, window.AStockAuth.authHeaders());
    }
    const base = (window.AStockBridge && window.AStockBridge.base) ? window.AStockBridge.base() : '';
    const r = await fetch(base + path, Object.assign({ cache: 'no-store', headers }, opts || {}));
    if (!r.ok) {
      let detail = path + ' → HTTP ' + r.status;
      try { const j = await r.json(); if (j && j.detail) detail = j.detail; } catch (_) {}
      throw new Error(detail);
    }
    const j = await r.json();
    return j && j.data !== undefined ? j.data : j;
  }

  function openStock(code, nameHint) {
    if (!code) return;
    if (window.AStockBridge && window.AStockBridge.openStock) {
      window.AStockBridge.openStock(thsToCode(code), nameHint || '');
    }
  }

  // ============================================================ 1. 关注页：盘中实时突破雷达
  let focusMode = 'pool';   // pool | live
  let liveFilter = 'all';   // all | triggered | breakout_low_vol | near | A
  let liveData = null;
  let liveTimer = null;
  let liveSequence = 0;

  function applyFocusModeVisibility() {
    const isLive = focusMode === 'live';
    const liveWrap = $('#focusLiveWrap');
    const sigFilter = $('#signalFilter');
    const sigWrap = $('#signalTableWrap');
    const memFilter = $('#memberFilter');
    const memWrap = $('#memberTableWrap');
    if (liveWrap) liveWrap.style.display = isLive ? '' : 'none';
    if (isLive) {
      if (sigFilter) sigFilter.style.display = 'none';
      if (sigWrap) sigWrap.style.display = 'none';
      if (memFilter) memFilter.style.display = 'none';
      if (memWrap) memWrap.style.display = 'none';
    }
  }

  function setFocusMode(mode) {
    focusMode = mode === 'live' ? 'live' : 'pool';
    $$('#focusModeSwitch button').forEach(b => b.classList.toggle('active', b.dataset.fmode === focusMode));
    if (focusMode === 'live') {
      applyFocusModeVisibility();
      loadLiveRadar(false);
    } else {
      const liveWrap = $('#focusLiveWrap');
      if (liveWrap) liveWrap.style.display = 'none';
      if (window.AStockBridge && window.AStockBridge.renderFocus) window.AStockBridge.renderFocus();
    }
  }

  function renderLiveRadar() {
    const tbody = $('#focusLiveTable');
    const meta = $('#focusLiveMeta');
    const stopBox = $('#focusLiveStops');
    if (!tbody || !liveData) return;
    const d = liveData;
    const c = d.counts || {};
    if (meta) {
      const phaseColor = d.phase === 'confirm' ? 'var(--down)' : (d.phase === 'alert' ? 'var(--warn)' : 'var(--muted)');
      meta.innerHTML = `
        <span class="pill" style="border-color:${phaseColor};color:${phaseColor}">${esc(d.phase_label || d.phase)}</span>
        <span class="hint">单次快照，仅供观察 · 临界池 ${d.watch_count || 0} 只（基准 ${esc(d.watch_date || '无')}）· 已报 ${d.quoted_count || 0} · 放量系数 ×${num(d.vol_scale, 2)} · 源 ${(d.sources || []).map(esc).join('+') || '—'} · ${esc((d.generated_at || '').slice(11))}</span>`;
    }
    if (stopBox) {
      const alerts = d.stop_alerts || [];
      stopBox.innerHTML = alerts.length
        ? `<div style="margin:6px 0;padding:8px 10px;border:1px solid var(--line);border-left:2px solid var(--up);border-radius:2px;background:var(--up-bg);font-size:12px">
            <b>盘中止损预警（${alerts.length}）</b>：` + alerts.map(a =>
              `<a href="javascript:void(0)" data-ht-code="${esc(a.code)}" data-ht-name="${esc(a.name)}" style="margin-right:10px;color:${a.status === 'exit' ? 'var(--up)' : 'var(--warn)'}">${esc(a.name)} ${num(a.price)}（止损 ${num(a.stop)} / ${a.dist_pct != null && a.dist_pct >= 0 ? '+' : ''}${num(a.dist_pct)}%）</a>`
            ).join('') + `</div>`
        : '';
    }
    $$('#focusLiveFilters button').forEach(b => {
      const k = b.dataset.lf;
      b.classList.toggle('active', k === liveFilter);
      const pill = b.querySelector('.pill');
      if (pill) {
        if (k === 'all') pill.textContent = (d.items || []).length;
        else if (k === 'A') pill.textContent = (d.items || []).filter(x => x.grade === 'A' && x.kind === 'triggered').length;
        else pill.textContent = c[k] || 0;
      }
    });
    const rows = (d.items || []).filter(x => {
      if (liveFilter === 'all') return true;
      if (liveFilter === 'A') return x.grade === 'A' && x.kind === 'triggered';
      return x.kind === liveFilter;
    });
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="11" style="color:var(--muted);text-align:center;padding:24px">${
        (d.watch_count || 0) === 0
          ? '临界候选池为空：请先跑一次 EOD（或点上方「重建候选池」从已有图表提取）。'
          : '当前筛选下暂无命中标的。'
      }</td></tr>`;
      return;
    }
    tbody.innerHTML = rows.map(r => {
      const kColor = r.kind === 'triggered' ? 'var(--up)' : (r.kind === 'breakout_low_vol' ? 'var(--warn)' : 'var(--accent)');
      const hot = r.hot_rank ? `<span class="pill" style="margin-left:4px;color:var(--warn)">热#${r.hot_rank}</span>` : '';
      const kw = (r.anomaly_keywords || []).slice(0, 2).join(' / ') || (r.anomaly_tag || '');
      const tip = r.anomaly_text ? ` title="${esc(r.anomaly_text)}"` : '';
      return `<tr data-ht-code="${esc(r.code)}" data-ht-name="${esc(r.name)}" style="cursor:pointer"${tip}>
        <td>${esc(r.code)}</td>
        <td><b>${esc(r.name)}</b>${hot}<div style="font-size:11px;color:var(--muted)">${esc(r.industry || '')} ${esc(kw)}</div></td>
        <td><span style="color:${kColor};font-weight:600">${esc(r.kind_label)}</span><div style="font-size:11px;color:var(--muted)">${esc(r.sub)}</div></td>
        <td class="num">${num(r.price)}</td>
        <td class="num">${pct(r.chg)}</td>
        <td class="num">${num(r.pivot)}</td>
        <td class="num">${pct(r.dist_pct)}</td>
        <td class="num">${num(r.proj_vol_ratio, 2)}×<div style="font-size:11px;color:var(--muted)">实际 ${num(r.actual_vol_ratio, 2)}×</div></td>
        <td class="num"><b>${r.quality ?? '—'}</b> (${esc(r.grade || '-')})</td>
        <td class="num">${num(r.stop)}</td>
        <td>${window._watchBtn ? window._watchBtn(r.code, r.name) : ''}</td>
      </tr>`;
    }).join('');
  }

  async function loadLiveRadar(rebuild) {
    const sequence = ++liveSequence;
    const tbody = $('#focusLiveTable');
    if (tbody && !liveData) tbody.innerHTML = `<tr><td colspan="11" style="color:var(--muted);text-align:center;padding:20px">正在拉取盘中实时快照…</td></tr>`;
    try {
      const next = await req('/api/signals/live?near=1&enrich=1' + (rebuild ? '&rebuild=1' : ''));
      if (sequence !== liveSequence) return;
      liveData = next;
      renderLiveRadar();
    } catch (e) {
      if (sequence !== liveSequence) return;
      if (tbody) tbody.innerHTML = `<tr><td colspan="11" style="color:var(--up);padding:16px">扫描失败：${esc(e.message)}</td></tr>`;
    }
  }

  function toggleLivePoll() {
    const btn = $('#focusLivePollBtn');
    if (liveTimer) {
      clearInterval(liveTimer);
      liveTimer = null;
      if (btn) btn.textContent = '自动轮询：关';
      return;
    }
    loadLiveRadar(false);
    liveTimer = setInterval(() => {
      const tab = $('#tab-focus');
      if (tab && tab.classList.contains('active') && focusMode === 'live') loadLiveRadar(false);
    }, 30000);
    if (btn) btn.textContent = '自动轮询：开(30s)';
  }

  // ============================================================ 2. 擒龙页：09:25 竞价 & 连板天梯/监控
  async function loadAuction() {
    const host = $('#dgViewAuction');
    if (!host) return;
    host.innerHTML = '<div class="empty">正在拉取集合竞价数据…</div>';
    try {
      const d = await req('/api/hithink/auction');
      if (!d || d.available === false) {
        host.innerHTML = `<div class="empty">${esc((d && d.reason) || '同花顺接口未配置')}</div>`;
        return;
      }
      const snaps = d.snapshots || [];
      const bms = d.benchmark || [];
      const opps = d.opportunities || [];
      host.innerHTML = `
        <div class="chips" style="margin-bottom:8px">
          <span class="pill">阶段：${esc(d.stage)}</span>
          <span class="pill">潜龙/持仓/自选 ${d.pool_count || 0} 只</span>
          <span class="pill">风向标 ${bms.length}</span>
          <span class="pill">竞价机会 ${opps.length}</span>
          <button class="mini-btn" id="dgAucRefresh" style="margin-left:auto">刷新竞价</button>
        </div>
        <div class="hint" style="margin-bottom:6px">自选 / 持仓 / 潜龙 竞价快照（${esc(d.generated_at || '')}）</div>
        <div class="table-wrap" style="max-height:240px;margin-bottom:10px">
          <table>
            <thead><tr><th>代码</th><th>名称</th><th>来源</th><th class="num">竞价价</th><th class="num">竞价涨幅</th><th class="num">竞价额(万)</th><th class="num">量比</th><th class="num">未匹配</th><th>标签</th></tr></thead>
            <tbody>${snaps.length ? snaps.map(r => `
              <tr data-ht-code="${esc(r.code)}" data-ht-name="${esc(r.name)}" style="cursor:pointer">
                <td>${esc(r.code)}</td><td><b>${esc(r.name)}</b></td><td>${esc(r.origin || '')}${r.lbc ? ` ${r.lbc}板` : ''}</td>
                <td class="num">${num(r.price)}</td><td class="num">${pct(r.pct)}</td>
                <td class="num">${r.amount != null ? num(r.amount / 1e4, 0) : '—'}</td>
                <td class="num">${num(r.volume_ratio, 2)}</td>
                <td class="num">${r.unmatched != null ? Math.round(r.unmatched) : '—'}</td>
                <td>${(r.tags || []).map(t => `<span class="pill">${esc(t)}</span>`).join(' ')}</td>
              </tr>`).join('') : '<tr><td colspan="9" style="color:var(--muted);text-align:center">暂无快照</td></tr>'}</tbody>
          </table>
        </div>
        <div class="hint" style="margin-bottom:6px">短线风向标基准（${esc(d.benchmark_date || '—')}）</div>
        <div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:10px">${
          bms.length ? bms.map(b => `<span class="pill" data-ht-code="${esc(thsToCode(b.thscode))}" data-ht-name="${esc(b.name)}" style="cursor:pointer">${esc(b.name)} ${pct(b.auction_pct)} ${(b.tags || []).map(esc).join('/')}</span>`).join('') : '<span class="hint">暂无</span>'
        }</div>
        <div class="hint" style="margin-bottom:6px">集合竞价机会（${esc(d.opportunities_date || '—')}，已排除 ST）</div>
        <div class="table-wrap" style="max-height:220px">
          <table>
            <thead><tr><th>代码</th><th>名称</th><th>类型</th><th class="num">匹配价</th><th class="num">涨幅</th><th class="num">竞价额(万)</th></tr></thead>
            <tbody>${opps.length ? opps.map(o => `
              <tr data-ht-code="${esc(thsToCode(o.thscode))}" data-ht-name="${esc(o.name)}" style="cursor:pointer">
                <td>${esc(o.ticker || o.thscode)}</td><td><b>${esc(o.name)}</b></td>
                <td>${esc(o.warn_name || o.warn_type)}</td>
                <td class="num">${num(o.bid_price)}</td>
                <td class="num">${pct(o.bid_change_ratio != null ? o.bid_change_ratio * 100 : null)}</td>
                <td class="num">${o.bid_amount != null ? num(o.bid_amount / 1e4, 0) : '—'}</td>
              </tr>`).join('') : '<tr><td colspan="6" style="color:var(--muted);text-align:center">暂无机会记录</td></tr>'}</tbody>
          </table>
        </div>`;
      const rb = $('#dgAucRefresh');
      if (rb) rb.addEventListener('click', loadAuction);
    } catch (e) {
      host.innerHTML = `<div class="empty" style="color:var(--up)">竞价加载失败：${esc(e.message)}</div>`;
    }
  }

  async function loadLadder() {
    const host = $('#dgViewLadder');
    if (!host) return;
    host.innerHTML = '<div class="empty">正在拉取连板天梯与官方监管记录…</div>';
    try {
      const d = await req('/api/hithink/ladder');
      if (!d || d.available === false) {
        host.innerHTML = `<div class="empty">${esc((d && d.reason) || '同花顺接口未配置')}</div>`;
        return;
      }
      const st = d.statistics || {};
      const mons = d.monitor || [];
      const ladderDays = ((d.ladder || {}).item || []).slice(0, 5);
      const boardsMeta = [['seven_over', '7板+'], ['six_board', '6板'], ['five_board', '5板'], ['four_board', '4板'], ['three_board', '3板'], ['two_board', '2板']];
      host.innerHTML = `
        <div class="chips" style="margin-bottom:8px">
          <span class="pill">日期 ${esc(st.trade_date || '—')}</span>
          <span class="pill">涨停 ${st.limit_up_stock_count ?? '—'}</span>
          <span class="pill">炸板 ${st.open_stock_count ?? '—'}</span>
          <span class="pill">跌停 ${(d.limit_down || []).length}</span>
          <span class="pill">封板率 ${st.seal_rate != null ? num(st.seal_rate * 100, 1) + '%' : '—'}</span>
          <button class="mini-btn" id="dgLadRefresh" style="margin-left:auto">刷新</button>
        </div>
        <div class="hint" style="margin-bottom:6px">官方严重异动 / 重点监控（当前 ${mons.length} 只）</div>
        <div class="table-wrap" style="max-height:170px;margin-bottom:10px">
          <table>
            <thead><tr><th>代码</th><th>名称</th><th>类型</th><th>监控区间</th></tr></thead>
            <tbody>${mons.length ? mons.map(m => `
              <tr data-ht-code="${esc(m.code)}" data-ht-name="${esc(m.name)}" style="cursor:pointer">
                <td>${esc(m.code)}</td><td><b>${esc(m.name)}</b></td>
                <td><span style="color:${m.is_severe ? 'var(--up)' : 'var(--warn)'};font-weight:600">${esc(m.monitor_label)}</span></td>
                <td>${esc(m.start_date || '?')} ~ ${esc(m.end_date || '待定')}</td>
              </tr>`).join('') : '<tr><td colspan="4" style="color:var(--muted);text-align:center">当前无监控记录</td></tr>'}</tbody>
          </table>
        </div>
        <div class="hint" style="margin-bottom:6px">近 5 个交易日连板天梯</div>
        <div class="table-wrap" style="max-height:290px">
          <table>
            <thead><tr><th>板位</th>${ladderDays.map(x => `<th>${esc(x.date)}</th>`).join('')}</tr></thead>
            <tbody>${boardsMeta.map(([k, lbl]) => `<tr><td><b>${lbl}</b></td>${
              ladderDays.map(x => {
                const arr = (x.boards || {})[k] || [];
                return `<td style="white-space:normal;font-size:11.5px;line-height:1.5">${
                  arr.map(s => `<a href="javascript:void(0)" data-ht-code="${esc(thsToCode(s.thscode))}" data-ht-name="${esc(s.name)}" style="margin-right:6px;color:var(--text)">${esc(s.name)}${s.board_num > 6 ? '(' + s.board_num + ')' : ''}</a>`).join('') || '<span style="color:var(--muted)">—</span>'
                }</td>`;
              }).join('')
            }</tr>`).join('')}</tbody>
          </table>
        </div>`;
      const rb = $('#dgLadRefresh');
      if (rb) rb.addEventListener('click', loadLadder);
    } catch (e) {
      host.innerHTML = `<div class="empty" style="color:var(--up)">加载失败：${esc(e.message)}</div>`;
    }
  }

  // ============================================================ 3. 独立页签：同花顺（热榜 / 龙虎榜游资 / 概念 / 专题状态）
  let htSub = 'hot';
  let htHotKind = 'hot';
  let htHotPeriod = 'day';
  let htDtType = 'all';
  let htConceptTag = 'cn_concept';
  let htConceptQ = '';

  function setHtSub(sub) {
    htSub = sub;
    $$('#htSubTabs button').forEach(b => b.classList.toggle('active', b.dataset.htsub === sub));
    if (sub === 'hot') renderHtHot();
    else if (sub === 'dt') renderHtDragonTiger();
    else if (sub === 'concept') renderHtConcepts();
    else if (sub === 'topic') renderHtTopicsAndStatus();
  }

  async function renderHtHot() {
    const left = $('#htLeftBody'), right = $('#htRightBody');
    if (!left) return;
    left.innerHTML = '<div class="empty">加载热榜中…</div>';
    if (right) right.innerHTML = '<div class="empty">点击左侧股票，直接跳转到关注页查看关键点 K 线与 AI 解读。</div>';
    try {
      const d = await req(`/api/hithink/hot?kind=${htHotKind}&period=${htHotPeriod}&limit=60`);
      if (!d || d.available === false) { left.innerHTML = `<div class="empty">${esc((d && d.reason) || '未配置')}</div>`; return; }
      if (d.error) { left.innerHTML = `<div class="empty" style="color:var(--up)">热榜请求失败：${esc(d.error)}</div>`; return; }
      const rows = d.items || [];
      left.innerHTML = `
        <div class="chips" style="margin-bottom:8px">
          <button class="mini-btn ${htHotKind === 'hot' ? 'active' : ''}" id="htKHot">热股榜</button>
          <button class="mini-btn ${htHotKind === 'skyrocket' ? 'active' : ''}" id="htKSky">飙升榜</button>
          <button class="mini-btn ${htHotPeriod === 'day' ? 'active' : ''}" id="htPDay" style="margin-left:8px">日榜</button>
          <button class="mini-btn ${htHotPeriod === 'hour' ? 'active' : ''}" id="htPHour">小时榜</button>
          <button class="mini-btn" id="htHotRef" style="margin-left:auto">刷新</button>
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th class="num">排名</th><th>代码</th><th>名称</th><th class="num">排名变化</th><th class="num">热度</th><th>更新时间</th></tr></thead>
            <tbody>${rows.map(r => `
              <tr data-ht-code="${esc(r.code)}" data-ht-name="${esc(r.name)}" style="cursor:pointer">
                <td class="num"><b>#${r.rank}</b></td>
                <td>${esc(r.code)}</td><td><b>${esc(r.name)}</b></td>
                <td class="num">${r.rank_change != null ? `<span style="color:${r.rank_change > 0 ? 'var(--up)' : (r.rank_change < 0 ? 'var(--down)' : 'var(--muted)')}">${r.rank_change > 0 ? '↑' : (r.rank_change < 0 ? '↓' : '')}${Math.abs(r.rank_change)}</span>` : '—'}</td>
                <td class="num">${esc(r.heat)}</td>
                <td style="color:var(--muted);font-size:11px">${esc(r.updated_at || '')}</td>
              </tr>`).join('')}</tbody>
          </table>
        </div>`;
      $('#htKHot').onclick = () => { htHotKind = 'hot'; renderHtHot(); };
      $('#htKSky').onclick = () => { htHotKind = 'skyrocket'; renderHtHot(); };
      $('#htPDay').onclick = () => { htHotPeriod = 'day'; renderHtHot(); };
      $('#htPHour').onclick = () => { htHotPeriod = 'hour'; renderHtHot(); };
      $('#htHotRef').onclick = () => renderHtHot();
    } catch (e) {
      left.innerHTML = `<div class="empty" style="color:var(--up)">${esc(e.message)}</div>`;
    }
  }

  async function showDtStockInst(code, name, date) {
    const right = $('#htRightBody');
    if (!right) return;
    right.innerHTML = `<div class="empty">加载 ${esc(name)} 机构与营业部明细…</div>`;
    try {
      const d = await req(`/api/hithink/dragon-tiger/stock/${encodeURIComponent(code)}${date ? '?date=' + encodeURIComponent(date) : ''}`);
      if (d && d.error) { right.innerHTML = `<div class="empty" style="color:var(--up)">席位请求失败：${esc(d.error)}</div>`; return; }
      const items = (d && d.items) || [];
      if (!items.length) {
        right.innerHTML = `<div class="empty">暂无 ${esc(name)} 的营业部明细 <button class="mini-btn" data-ht-code="${esc(code)}" data-ht-name="${esc(name)}" style="margin-left:8px">看 K 线</button></div>`;
        return;
      }
      right.innerHTML = `<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
        <b>${esc(name)}（${esc(code)}）· 龙虎榜席位</b>
        <button class="mini-btn" data-ht-code="${esc(code)}" data-ht-name="${esc(name)}">看 K 线</button>
      </div><div class="ht-scroll">` + items.map(it => {
        const deps = (arr, title) => `<div class="hint" style="margin:6px 0 4px">${title}</div>` +
          ((arr || []).length ? (arr || []).map(x =>
            `<div style="padding:3px 0;font-size:12px"><a href="javascript:void(0)" data-ht-dept="${esc(x.department_id)}" style="color:var(--text)">${esc(x.name || x.department_id)}</a></div>`
          ).join('') : '<div class="hint">—</div>');
        return `<div style="padding:8px;border:1px solid var(--line);border-radius:2px;margin-bottom:8px">
          <div style="font-size:12px"><b>${it.range_days || 1}日榜</b> · 机构 ${it.org_buy_num || 0} 买 / ${it.org_sell_num || 0} 卖 · 机构净额 ${yi(it.org_net_value)}</div>
          ${deps(it.buy_departments, '买入营业部（点选查战绩）')}
          ${deps(it.sell_departments, '卖出营业部（点选查战绩）')}
        </div>`;
      }).join('') + `</div>`;
    } catch (e) {
      right.innerHTML = `<div class="empty" style="color:var(--up)">${esc(e.message)}</div>`;
    }
  }

  async function showDepartment(deptId) {
    const right = $('#htRightBody');
    if (!right || !deptId) return;
    right.innerHTML = `<div class="empty">加载营业部战绩…</div>`;
    try {
      const d = await req(`/api/hithink/department/${encodeURIComponent(deptId)}?size=20`);
      const cl = (d && d.classic) || {};
      const rec = cl.classic_record;
      const hist = ((d && d.history) || {}).item || [];
      right.innerHTML = `
        <div style="margin-bottom:8px"><b>${esc(cl.department_name || deptId)}</b></div>
        ${rec ? `<div style="padding:8px;border:1px solid var(--line);border-left:2px solid var(--warn);background:var(--warn-bg);border-radius:2px;margin-bottom:8px;font-size:12px">代表战绩：<a href="javascript:void(0)" data-ht-code="${esc(thsToCode(rec.thscode))}" data-ht-name="${esc(rec.name)}">${esc(rec.name)}</a>（${esc(rec.board_pattern)}）</div>` : ''}
        <div class="hint" style="margin-bottom:4px">近期上榜记录</div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>日期</th><th>股票</th><th class="num">涨跌</th><th class="num">净买入</th></tr></thead>
            <tbody>${hist.map(h => `
              <tr data-ht-code="${esc(thsToCode(h.thscode))}" data-ht-name="${esc(h.name || '')}" style="cursor:pointer">
                <td>${esc(h.trade_date)}</td><td>${esc(h.name || h.thscode)}</td>
                <td class="num">${pct(h.change_ratio != null ? h.change_ratio * 100 : null)}</td>
                <td class="num">${yi(h.net_buy_amount)}</td>
              </tr>`).join('')}</tbody>
          </table>
        </div>`;
    } catch (e) {
      right.innerHTML = `<div class="empty" style="color:var(--up)">${esc(e.message)}</div>`;
    }
  }

  async function renderHtDragonTiger() {
    const left = $('#htLeftBody'), right = $('#htRightBody');
    if (!left) return;
    left.innerHTML = '<div class="empty">加载龙虎榜…</div>';
    if (right) right.innerHTML = '<div class="empty">点击左侧股票查看机构/营业部明细，再点营业部可查代表战绩与历史上榜。</div>';
    try {
      const d = await req(`/api/hithink/dragon-tiger?board_type=${htDtType}`);
      if (!d || d.available === false) { left.innerHTML = `<div class="empty">${esc((d && d.reason) || '未配置')}</div>`; return; }
      if (d.error) { left.innerHTML = `<div class="empty" style="color:var(--up)">龙虎榜请求失败：${esc(d.error)}</div>`; return; }
      const td = d.trade_date || '';
      const bar = `<div class="chips" style="margin-bottom:8px">
        <button class="mini-btn ${htDtType === 'all' ? 'active' : ''}" id="htDtAll">全部</button>
        <button class="mini-btn ${htDtType === 'org' ? 'active' : ''}" id="htDtOrg">机构榜</button>
        <button class="mini-btn ${htDtType === 'hot_money' ? 'active' : ''}" id="htDtHm">游资榜</button>
        <span class="pill" style="margin-left:auto">交易日 ${esc(td || '—')}</span>
      </div>`;
      if (htDtType === 'hot_money') {
        const hms = d.hot_money_items || [];
        left.innerHTML = bar + `<div class="ht-scroll">${hms.length ? hms.map(hm => `
          <div style="padding:8px 10px;border:1px solid var(--line);border-radius:2px;margin-bottom:8px">
            <div style="display:flex;justify-content:space-between;margin-bottom:4px"><b>${esc(hm.name)}</b><span>合计净买 ${yi(hm.buying)}</span></div>
            <div style="font-size:12px;line-height:1.8">${(hm.rows || []).map(r =>
              `<a href="javascript:void(0)" data-ht-dtstock="${esc(thsToCode(r.thscode))}" data-ht-name="${esc(r.name)}" data-ht-date="${esc(td)}" style="margin-right:10px;color:var(--text)">${esc(r.name)} ${yi(r.hot_money_item_net_value != null ? r.hot_money_item_net_value : r.net_value)}</a>`
            ).join('')}</div>
          </div>`).join('') : '<div class="empty">暂无游资榜记录</div>'}</div>`;
      } else {
        const rows = d.stock_items || [];
        left.innerHTML = bar + `<div class="table-wrap">
          <table>
            <thead><tr><th>代码</th><th>名称</th><th class="num">涨跌</th><th class="num">净买入</th><th class="num">机构净买</th><th class="num">人气</th><th>上榜/涨停原因</th></tr></thead>
            <tbody>${rows.map(r => {
              const code = thsToCode(r.thscode);
              return `<tr data-ht-dtstock="${esc(code)}" data-ht-name="${esc(r.name)}" data-ht-date="${esc(td)}" style="cursor:pointer">
                <td>${esc(r.ticker || code)}</td>
                <td><b>${esc(r.name)}</b>${r.range_days === 3 ? ' <span class="pill">3日</span>' : ''}</td>
                <td class="num">${pct(r.change != null ? r.change * 100 : null)}</td>
                <td class="num">${yi(r.net_value)}</td>
                <td class="num">${yi(r.org_net_value)}</td>
                <td class="num">${r.hot_rank ? '#' + r.hot_rank : '—'}</td>
                <td style="font-size:11.5px;max-width:220px;white-space:normal">${esc(r.limit_reason || '—')}</td>
              </tr>`;
            }).join('')}</tbody>
          </table>
        </div>`;
      }
      $('#htDtAll').onclick = () => { htDtType = 'all'; renderHtDragonTiger(); };
      $('#htDtOrg').onclick = () => { htDtType = 'org'; renderHtDragonTiger(); };
      $('#htDtHm').onclick = () => { htDtType = 'hot_money'; renderHtDragonTiger(); };
    } catch (e) {
      left.innerHTML = `<div class="empty" style="color:var(--up)">${esc(e.message)}</div>`;
    }
  }

  async function showConceptStocks(thscode, name) {
    const right = $('#htRightBody');
    if (!right) return;
    right.innerHTML = `<div class="empty">加载「${esc(name)}」成分股…</div>`;
    try {
      const d = await req(`/api/hithink/concepts/${encodeURIComponent(thscode)}/stocks?with_quote=1`);
      if (d && d.error) { right.innerHTML = `<div class="empty" style="color:var(--up)">成分股请求失败：${esc(d.error)}</div>`; return; }
      const rows = (d && d.items) || [];
      right.innerHTML = `<div style="margin-bottom:8px"><b>${esc(name)}</b> <span class="hint">${esc(thscode)} · 共 ${d.total || rows.length} 只（展示前 ${rows.length} 只）</span></div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>代码</th><th>名称</th><th class="num">现价</th><th class="num">涨跌</th><th class="num">成交额</th></tr></thead>
            <tbody>${rows.map(r => `
              <tr data-ht-code="${esc(r.code)}" data-ht-name="${esc(r.name)}" style="cursor:pointer">
                <td>${esc(r.code)}</td><td><b>${esc(r.name)}</b></td>
                <td class="num">${num(r.price)}</td><td class="num">${pct(r.chg)}</td>
                <td class="num">${wanToYi(r.amount)}</td>
              </tr>`).join('')}</tbody>
          </table>
        </div>`;
    } catch (e) {
      right.innerHTML = `<div class="empty" style="color:var(--up)">${esc(e.message)}</div>`;
    }
  }

  async function renderHtConcepts() {
    const left = $('#htLeftBody'), right = $('#htRightBody');
    if (!left) return;
    left.innerHTML = '<div class="empty">加载同花顺板块（独立口径，不混入申万二级）…</div>';
    if (right) right.innerHTML = '<div class="empty">点击左侧概念/行业查看成分股与实时涨跌。</div>';
    try {
      const d = await req(`/api/hithink/concepts?tag=${htConceptTag}&q=${encodeURIComponent(htConceptQ)}&limit=80&with_quote=1`);
      if (!d || d.available === false) { left.innerHTML = `<div class="empty">${esc((d && d.reason) || '未配置')}</div>`; return; }
      if (d.error) { left.innerHTML = `<div class="empty" style="color:var(--up)">概念列表请求失败：${esc(d.error)}</div>`; return; }
      const rows = d.items || [];
      left.innerHTML = `
        <div class="chips" style="margin-bottom:8px">
          ${[['cn_concept', '概念'], ['industry', '行业'], ['region', '地域'], ['tszs', '特色']].map(([k, l]) =>
            `<button class="mini-btn ${htConceptTag === k ? 'active' : ''}" data-htctag="${k}">${l}</button>`
          ).join('')}
          <input id="htConceptInput" value="${esc(htConceptQ)}" placeholder="过滤名称/代码" style="margin-left:auto;padding:3px 8px;border:1px solid var(--line);border-radius:2px;background:var(--panel2);color:var(--text);font-size:12px"/>
          <button class="mini-btn" id="htConceptGo">查</button>
        </div>
        <div class="hint" style="margin-bottom:4px">共 ${d.total || 0} 个（对前 ${d.quoted || 0} 个拉取实时涨跌并排序；与申万 124 板块相互独立）</div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>代码</th><th>名称</th><th class="num">最新</th><th class="num">涨跌</th><th class="num">成交额</th></tr></thead>
            <tbody>${rows.map(r => `
              <tr data-ht-concept="${esc(r.thscode)}" data-ht-name="${esc(r.name)}" style="cursor:pointer">
                <td>${esc(r.thscode)}</td><td><b>${esc(r.name)}</b></td>
                <td class="num">${num(r.price)}</td><td class="num">${pct(r.chg)}</td>
                <td class="num">${wanToYi(r.amount)}</td>
              </tr>`).join('')}</tbody>
          </table>
        </div>`;
      $$('[data-htctag]', left).forEach(b => b.onclick = () => { htConceptTag = b.dataset.htctag; renderHtConcepts(); });
      const go = () => { htConceptQ = ($('#htConceptInput') || {}).value || ''; renderHtConcepts(); };
      $('#htConceptGo').onclick = go;
      $('#htConceptInput').onkeydown = e => { if (e.key === 'Enter') go(); };
    } catch (e) {
      left.innerHTML = `<div class="empty" style="color:var(--up)">${esc(e.message)}</div>`;
    }
  }

  async function renderHtTopicsAndStatus(syncNote) {
    const left = $('#htLeftBody'), right = $('#htRightBody');
    if (left) left.innerHTML = '<div class="empty">加载热门深度专题…</div>';
    if (right) right.innerHTML = '<div class="empty">加载接口状态…</div>';
    try {
      const [tp, st] = await Promise.all([
        req('/api/hithink/topics?limit=10'),
        req('/api/hithink/status'),
      ]);
      if (left) {
        const items = (tp && tp.items) || [];
        left.innerHTML = `<div class="hint" style="margin-bottom:6px">同花顺热门深度专题（含产业链传导）</div><div class="ht-scroll">` +
          (items.length ? items.map(x => `
            <div style="padding:10px;border:1px solid var(--line);border-radius:2px;margin-bottom:8px">
              <div style="display:flex;gap:6px;align-items:center">
                ${x.pin_label ? `<span class="pill" style="color:var(--warn)">${esc(x.pin_label)}</span>` : ''}
                <a href="${esc(safeUrl(x.url))}" target="_blank" rel="noopener noreferrer" style="color:var(--text);font-weight:600">${esc(x.title)}</a>
              </div>
              ${x.propagation_chain ? `<div style="margin-top:4px;font-size:12px;color:var(--accent)">传导：${esc(x.propagation_chain)}</div>` : ''}
              <div style="margin-top:4px;font-size:11px;color:var(--muted)">${esc(x.source_created_at || '')}</div>
            </div>`).join('') : '<div class="empty">暂无专题</div>') + `</div>`;
      }
      if (right && st) {
        const md = st.market_dump || {};
        const cal = st.calendar || {};
        right.innerHTML = `<div class="ht-scroll">
          <div style="padding:12px;border:1px solid var(--line);border-radius:2px;font-size:12.5px;line-height:1.9">
            <div><b>同花顺接口状态</b></div>
            <div>API Key：${st.configured ? '<span style="color:var(--down)">已配置</span>' : '<span style="color:var(--up)">未配置</span>'} · 可用：${st.available ? '是' : '否（冷却中）'}</div>
            <div>端点：<code>${esc(st.base_url)}</code></div>
            <div>Market Dumps 引擎：<code>${esc(md.engine || '未安装 duckdb/pyarrow')}</code> · 本地数据：${md.has_data ? '已就绪' : '未下载'}</div>
            <div style="font-size:11px;color:var(--muted)">可选加速：<code>pip install -r requirements-marketdb.txt</code> 后运行 <code>python -m jobs.sync_market_dump</code></div>
            <hr style="border:none;border-top:1px solid var(--line);margin:8px 0"/>
            <div><b>交易日历</b></div>
            <div>今日：${esc(cal.date)} · ${cal.is_trading_day ? '交易日' : '休市'} · 已存节假日 ${cal.holidays_count || 0} 天</div>
            <div style="margin-top:6px"><button class="mini-btn" id="htSyncCalBtn">从同花顺同步交易日历</button> <span id="htSyncCalMsg" class="hint">${esc(syncNote || '')}</span></div>
          </div></div>`;
        const sb = $('#htSyncCalBtn');
        if (sb) sb.onclick = async () => {
          const msg = $('#htSyncCalMsg');
          if (msg) msg.textContent = '同步中…';
          try {
            const r = await req('/api/hithink/calendar/sync', { method: 'POST' });
            const note = `已同步 ${r.coverage ? r.coverage.join('~') : ''}（休市 ${r.holidays} 天）`;
            renderHtTopicsAndStatus(note);
          } catch (e) {
            if (msg) msg.textContent = '失败：' + e.message;
          }
        };
      }
    } catch (e) {
      if (left) left.innerHTML = `<div class="empty" style="color:var(--up)">${esc(e.message)}</div>`;
    }
  }

  // ============================================================ 事件委托 & 初始化
  document.addEventListener('click', e => {
    if (e.target.closest('[data-watch]')) return;
    const dt = e.target.closest('[data-ht-dtstock]');
    if (dt) {
      showDtStockInst(dt.dataset.htDtstock, dt.dataset.htName || dt.dataset.htDtstock, dt.dataset.htDate || '');
      return;
    }
    const dep = e.target.closest('[data-ht-dept]');
    if (dep) {
      showDepartment(dep.dataset.htDept);
      return;
    }
    const con = e.target.closest('[data-ht-concept]');
    if (con) {
      showConceptStocks(con.dataset.htConcept, con.dataset.htName || con.dataset.htConcept);
      return;
    }
    const stk = e.target.closest('[data-ht-code]');
    if (stk) {
      openStock(stk.dataset.htCode, stk.dataset.htName || '');
    }
  });

  function init() {
    $$('#focusModeSwitch button').forEach(b => b.addEventListener('click', () => setFocusMode(b.dataset.fmode)));
    $$('#focusLiveFilters button').forEach(b => b.addEventListener('click', () => {
      liveFilter = b.dataset.lf;
      renderLiveRadar();
    }));
    const ref = $('#focusLiveRefreshBtn');
    if (ref) ref.addEventListener('click', () => loadLiveRadar(false));
    const reb = $('#focusLiveRebuildBtn');
    if (reb) reb.addEventListener('click', () => loadLiveRadar(true));
    const poll = $('#focusLivePollBtn');
    if (poll) poll.addEventListener('click', toggleLivePoll);
    $$('#htSubTabs button').forEach(b => b.addEventListener('click', () => setHtSub(b.dataset.htsub)));
    if ($('#tab-hithink') && $('#tab-hithink').classList.contains('active')) setHtSub(htSub);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();

  window.HithinkUI = {
    applyLiveSnapshot: data => {
      if (!data || (liveData?.generated_at && liveData.generated_at > data.generated_at)) return;
      ++liveSequence;
      liveData = data;
      renderLiveRadar();
    },
    isFocusLive: () => focusMode === 'live',
    applyFocusModeVisibility,
    loadAuction,
    loadLadder,
    openTab: () => setHtSub(htSub),
  };
})();
