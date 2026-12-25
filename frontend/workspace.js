// Presentation only. The existing tab handler still owns login, routing and data loading.
window.Workspace = (() => {
  const byId = id => document.getElementById(id);
  const tabs = byId('tabs');
  const narrow = matchMedia('(max-width: 768px)');
  const fold = byId('navFold');
  const menu = byId('navAll');
  const shade = byId('navShade');
  const root = document.documentElement;
  const get = key => { try { return localStorage.getItem(key); } catch { return null; } };
  const save = (key,value) => { try { localStorage.setItem(key, value); } catch {} };

  function collapse(value) {
    root.classList.toggle('nav-small', value);
    fold.setAttribute('aria-expanded', String(!value));
    fold.title = value ? '展开导航' : '收起导航';
    fold.setAttribute('aria-label', fold.title);
  }
  collapse(get('astock_fold') === '1');
  fold.onclick = () => {
    const value = !root.classList.contains('nav-small');
    collapse(value);
    save('astock_fold', value ? '1' : '0');
    window.dispatchEvent(new Event('resize'));
  };

  function revealActive() {
    const item = tabs.querySelector('.active');
    if (!item) return;
    if (narrow.matches) {
      // Keep the five primary destinations in place while switching among them.
      tabs.scrollLeft = item.offsetLeft < tabs.clientWidth - 1 ? 0 : tabs.scrollWidth;
    } else {
      const y = item.getBoundingClientRect().top - tabs.getBoundingClientRect().top;
      if (y < 0 || y + item.offsetHeight > tabs.clientHeight) tabs.scrollTop += y;
    }
  }
  function expand(open) {
    root.classList.toggle('nav-open', open);
    menu.setAttribute('aria-expanded', String(open));
    shade.hidden = !open;
    if (open) tabs.querySelector('.active')?.focus({preventScroll:true});
    else revealActive();
  }
  menu.onclick = () => expand(shade.hidden);
  shade.onclick = () => expand(false);
  document.addEventListener('keydown', e => {
    if (e.key === 'Tab' && !shade.hidden) {
      const items = tabs.querySelectorAll('button');
      const atEdge = document.activeElement === (e.shiftKey ? items[0] : items[items.length-1]);
      if (atEdge) {
        e.preventDefault();
        items[e.shiftKey ? items.length-1 : 0].focus();
      }
    }
    if (e.key === 'Escape' && !shade.hidden) {
      expand(false);
      menu.focus({preventScroll:true});
    }
  });
  tabs.addEventListener('click', () => { if (!shade.hidden) expand(false); });
  narrow.addEventListener('change', () => expand(false));
  document.querySelector('.rail .brand').onclick = e => {
    e.preventDefault();
    tabs.querySelector('[data-tab="market"]').click();
    window.scrollTo(0,0);
  };
  byId('quickTheme').onclick = () => {
    const next = root.dataset.theme === 'dark' ? 'light' : 'dark';
    document.querySelector('[data-theme-value="'+next+'"]').click();
  };

  function activate(name) {
    const active = tabs.querySelector('.active');
    if (!active) return;
    tabs.querySelectorAll('[aria-current]').forEach(el => el.removeAttribute('aria-current'));
    active.setAttribute('aria-current','page');
    byId('pageName').textContent = active.title;
    document.title = active.title + ' · AIStock4A';
    if (root.dataset.view !== name) window.scrollTo(0,0);
    root.dataset.view = name;
    expand(false);
  }
  root.dataset.view = 'market';
  document.addEventListener('DOMContentLoaded', () => {
    const button = byId('metricToggle');
    function showMetrics(show) {
      root.classList.toggle('simple-indices', !show);
      button.textContent = show ? '收起指标' : '展开指标';
      button.setAttribute('aria-expanded', String(show));
    }
    const saved = get('astock_indicators');
    showMetrics(saved === null ? !narrow.matches : saved === '1');
    button.onclick = () => {
      const show = button.getAttribute('aria-expanded') !== 'true';
      showMetrics(show);
      save('astock_indicators', show ? '1' : '0');
    };
    revealActive();
  });

  // Only draw actual closes from the matching snapshot. Never synthesize a trend from daily change.
  const trends = new Map();
  function drawTrends(m, api) {
    const cards = byId('indexCards').children;
    m.indices.forEach(async (row,i) => {
      if (row.no_data || !/^(sh|sz)\d{6}$/.test(row.code) || !m.date) return;
      const card = cards[i];
      const graph = document.createElement('div');
      graph.className = 'spark '+(row.chg < 0 ? 'down' : row.chg > 0 ? 'up' : 'flat');
      graph.textContent = '加载走势…';
      card.querySelector('.chg').after(graph);
      const key = m.date + '/' + row.code;
      try {
        if (!trends.has(key)) {
          trends.set(key, api('/api/chart/'+row.code).then(d => {
            const dates = d.dates || [];
            const points = d.bars.slice(-40).map(v => v[1]);
            if (d.code !== row.code || dates.at(-1) !== m.date || dates.length !== d.bars.length ||
                points.length < 2 || points.some(v => !Number.isFinite(v) || v<=0) ||
                !Number.isFinite(row.price) || Math.abs(points.at(-1)-row.price) > .011) throw Error();
            return {points, dates:dates.slice(-40)};
          }));
        }
        const {points,dates} = await trends.get(key);
        if (!card.isConnected) return;
        const low = Math.min(...points), high = Math.max(...points);
        const xy = points.map((p,j) => (j*138/(points.length-1)).toFixed(2)+','+
          (high===low ? 26 : 48-44*(p-low)/(high-low)).toFixed(2));
        const id = 'indexShade'+i;
        graph.setAttribute('role','img');
        graph.title = '近 '+points.length+' 个交易日收盘 · '+dates[0]+' 至 '+m.date+' · 最低 '+low+' · 最高 '+high;
        graph.setAttribute('aria-label',graph.title);
        graph.innerHTML = '<svg viewBox="0 0 140 54" preserveAspectRatio="none" aria-hidden="true">'+
          '<defs><linearGradient id="'+id+'" x2="0" y2="1"><stop stop-color="currentColor" stop-opacity=".21"/>'+
          '<stop offset="1" stop-color="currentColor" stop-opacity="0"/></linearGradient></defs>'+
          '<path d="M'+xy.join(' L')+' V54 H0Z" fill="url(#'+id+')"/>'+
          '<polyline fill="none" stroke="currentColor" stroke-width="1.7" vector-effect="non-scaling-stroke" stroke-linejoin="round" points="'+xy.join(' ')+'"/></svg>';
      } catch {
        trends.delete(key);
        graph.className='spark unavailable';
        graph.textContent='走势暂无数据';
      }
    });
  }

  function renderBreadth(s) {
    const el = byId('sentimentCards');
    el.replaceChildren();
    if (s.status !== 'ok' || ![s.up,s.flat,s.down,s.total].every(n=>Number.isInteger(n)&&n>=0) ||
        !s.total || s.up+s.flat+s.down !== s.total) {
      el.textContent = '情绪数据不可用，暂停判断';
      return;
    }
    const n = v => Number.isFinite(v) ? v.toLocaleString('zh-CN') : '—';
    const ratio = v => Number.isFinite(v) ? v.toFixed(2) : '—';
    const counts = [s.up,s.flat,s.down];
    const labels = ['上涨','平盘','下跌'];
    const classes = ['up','flat','down'];
    const parts = counts.map((count,i) => '<span class="'+classes[i]+'">'+labels[i]+' <b>'+n(count)+'</b></span>');
    const bars = counts.map((count,i) => count ? '<i class="'+classes[i]+'" style="flex:'+count+'"></i>' : '');
    el.innerHTML = '<div class="breadth-numbers">'+parts.join('')+'</div>'+
      '<div class="breadth-track" aria-hidden="true">'+bars.join('')+'</div>'+
      '<div class="breadth-numbers fractions"><span>占比 '+ratio(s.up_ratio)+'%</span><span>共 '+n(s.total)+' 家</span><span>占比 '+ratio(s.down_ratio)+'%</span></div>'+
      '<div class="breadth-stats"><span>涨停 / 跌停<b><em class="up">'+n(s.limit_up)+'</em> / <em class="down">'+n(s.limit_down)+'</em></b></span>'+
      '<span>涨跌家数比<b>'+ratio(s.updown_ratio)+'</b></span><span>涨跌停比<b>'+ (s.limit_down && Number.isFinite(s.limit_up) ? ratio(s.limit_up/s.limit_down) : '—')+'</b></span></div>';
  }
  return {activate,drawTrends,renderBreadth};
})();
