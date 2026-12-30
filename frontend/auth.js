/* 认证组件：token 管理 + 全局 /api/* 鉴权拦截 + 401 自动续期 + 登录弹窗（零依赖，无构建）。
 *
 * 两种后端档位：
 *   - AUTH_REQUIRED=0（宽松，默认）：按需登录，仅持仓等操作主动调用 requireLogin()；
 *   - AUTH_REQUIRED=1（强制，远程部署）：访问受保护接口前自动探测 /api/health，未登录时
 *     弹出不可关闭的登录框并挂起并发请求，登录后自动重放；access_token 过期时自动用
 *     refresh_token 静默续期并重试一次；allow_register=false 时隐藏注册标签。
 *
 * 暴露 window.AStockAuth：
 *   token() / refreshToken() / setTokens(d) / clear() / isLogin()
 *   isEnabled() / isRequired() / allowRegister() / checkEnabled()
 *   user() / authHeaders() / api() / refresh() / logout() / syncFromNative(d)
 *   requireLogin(fn) / show(mode) / close()
 */
(function () {
  'use strict';
  var KEY = 'astock_auth_v2';
  var rawFetch = window.fetch ? window.fetch.bind(window) : null;
  var _data = null;
  try { _data = JSON.parse(localStorage.getItem(KEY) || 'null'); } catch (e) { _data = null; }

  function save() {
    try {
      if (_data) localStorage.setItem(KEY, JSON.stringify(_data));
      else localStorage.removeItem(KEY);
    } catch (e) { /* 隐私模式禁用 localStorage：退化为内存态 */ }
  }

  function isNativeWebView() {
    return !!(
      (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.aistock) ||
      (window.chrome && window.chrome.webview && typeof window.chrome.webview.postMessage === 'function')
    );
  }
  function notifyNative(action, extra) {
    if (!isNativeWebView()) return;
    try {
      var payload = Object.assign({ action: action }, extra || {});
      if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.aistock) {
        window.webkit.messageHandlers.aistock.postMessage(payload);
      } else if (window.chrome && window.chrome.webview && typeof window.chrome.webview.postMessage === 'function') {
        window.chrome.webview.postMessage(payload);
      }
    } catch (e) {}
  }

  var _enabled = null;       // null=尚未探测, false=后端关闭登录模块, true=已开启
  var _required = false;     // true=全站强制鉴权（AUTH_REQUIRED=1）
  var _allowRegister = false;
  var _probe = null;

  function apiBase() {
    try {
      var q = new URLSearchParams(location.search).get('api');
      var raw = q || localStorage.getItem('astock_api_base') || '';
      if (!raw) return '';
      var u = new URL(raw, location.href);
      return (u.protocol === 'http:' || u.protocol === 'https:') ? u.origin : '';
    } catch (e) { return ''; }
  }

  function checkEnabled() {
    if (_enabled !== null) return Promise.resolve(_enabled);
    if (!rawFetch) { _enabled = true; return Promise.resolve(true); }
    if (!_probe) {
      _probe = rawFetch(apiBase() + '/api/health', { cache: 'no-store' })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (p) {
          var d = (p && p.data) || {};
          _enabled = (d.auth_enabled === false) ? false : true;
          _required = (_enabled && d.auth_required === true);
          _allowRegister = (_enabled && d.allow_register === true);
          return _enabled;
        })
        .catch(function () {
          _probe = null;
          _enabled = true;
          return true;
        });
    }
    return _probe;
  }
  checkEnabled();

  function token() { return _data && _data.access_token ? _data.access_token : ''; }
  function refreshToken() { return _data && _data.refresh_token ? _data.refresh_token : ''; }
  function isEnabled() { return _enabled !== false; }
  function isRequired() { return _required === true; }
  function allowRegister() { return _allowRegister === true; }
  function isLogin() { return _enabled === false || !!token(); }
  function setTokens(d) {
    if (!d || !d.access_token) { clear(); return; }
    _data = {
      access_token: d.access_token,
      refresh_token: d.refresh_token || (_data && _data.refresh_token) || '',
      user: d.user || (_data && _data.user) || null,
      saved_at: Date.now()
    };
    save();
  }
  function clear() { _data = null; save(); }
  function authHeaders() { return (_enabled === false || !token()) ? {} : { 'Authorization': 'Bearer ' + token() }; }
  function user() { return _data && _data.user ? _data.user : null; }

  // ---------- 令牌静默续期（并发去重）----------
  var _refreshPromise = null;
  function refreshSession(failedToken) {
    if (failedToken && token() && token() !== failedToken) {
      return Promise.resolve(true);
    }
    var rt = refreshToken();
    if (!rt || !rawFetch) return Promise.resolve(false);
    if (_refreshPromise) return _refreshPromise;
    _refreshPromise = rawFetch(apiBase() + '/api/auth/refresh', {
      method: 'POST',
      cache: 'no-store',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ refresh_token: rt })
    }).then(function (r) {
      return r.json().catch(function () { return null; }).then(function (d) {
        if (!r.ok || !d || !d.access_token) return false;
        setTokens(d);
        notifyNative('authUpdated', {
          access_token: d.access_token,
          refresh_token: d.refresh_token || '',
          user: d.user || null
        });
        return true;
      });
    }).catch(function () {
      return false;
    }).finally(function () {
      _refreshPromise = null;
    });
    return _refreshPromise;
  }

  // ---------- 认证接口直连（绕过 401 拦截器，避免错误密码递归弹窗）----------
  function api(path, method, body) {
    var headers = { 'Content-Type': 'application/json' };
    var h = authHeaders();
    for (var k in h) headers[k] = h[k];
    var url = /^https?:\/\//i.test(path) ? path : (apiBase() + path);
    return rawFetch(url, {
      method: method || 'GET', cache: 'no-store', headers: headers,
      body: body ? JSON.stringify(body) : undefined
    }).then(function (r) {
      return r.json().catch(function () { return null; }).then(function (p) {
        if (!r.ok) {
          var e = new Error((p && (p.detail || p.message)) || ('HTTP ' + r.status));
          e.status = r.status; throw e;
        }
        if (!p) return null;
        return Object.prototype.hasOwnProperty.call(p, 'data') ? p.data : p;
      });
    });
  }

  // ---------- 弹窗 ----------
  var _pending = null;
  var _modal = null;
  var _loginPromise = null;
  var _loginResolve = null;

  function resolveLoginWaiters() {
    var fn = _loginResolve;
    _loginResolve = null;
    _loginPromise = null;
    if (fn) fn(true);
  }

  function whenBodyReady(cb) {
    if (document.body) { cb(); return; }
    document.addEventListener('DOMContentLoaded', cb, { once: true });
  }

  function ensureModal() {
    if (_modal && document.body && document.body.contains(_modal)) return _modal;
    var wrap = document.createElement('div');
    wrap.className = 'auth-mask';
    wrap.innerHTML = ''
      + '<style>' + css() + '</style>'
      + '<div class="auth-box" role="dialog" aria-modal="true" aria-label="登录">'
      + '  <button class="auth-x" type="button" aria-label="关闭">×</button>'
      + '  <h4 class="auth-title" id="authTitle">登录 AIStock4A</h4>'
      + '  <div class="auth-desc" id="authDesc">请输入账号和密码继续访问</div>'
      + '  <div class="auth-tabs" id="authTabs" role="tablist">'
      + '    <button type="button" data-m="login" class="active" role="tab" aria-selected="true">登录</button>'
      + '    <button type="button" data-m="register" role="tab" aria-selected="false">注册</button>'
      + '  </div>'
      + '  <form id="authForm" autocomplete="on">'
      + '    <label class="auth-field">用户名<input name="username" id="authUser" autocomplete="username" placeholder="用户名" required/></label>'
      + '    <label class="auth-field">密码<input name="password" id="authPass" type="password" autocomplete="current-password" placeholder="请输入密码" required/></label>'
      + '    <div class="auth-msg" id="authMsg"></div>'
      + '    <button type="submit" class="auth-submit" id="authSubmit">登录</button>'
      + '  </form>'
      + '  <div class="auth-foot" id="authFoot">单用户模式 · 请使用管理员账号登录</div>'
      + '</div>';
    document.body.appendChild(wrap);
    _modal = wrap;

    wrap.querySelector('.auth-x').onclick = close;
    wrap.onclick = function (e) { if (e.target === wrap) close(); };
    wrap.querySelectorAll('.auth-tabs button').forEach(function (b) {
      b.onclick = function () { switchMode(b.dataset.m); };
    });
    wrap.querySelector('#authForm').onsubmit = function (e) {
      e.preventDefault(); submit();
    };
    return wrap;
  }

  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && _modal && _modal.classList.contains('show')) close();
  });

  var _mode = 'login';
  function canDismiss() {
    return !(_required && !token());
  }

  function switchMode(m) {
    if (m === 'register' && !_allowRegister) m = 'login';
    _mode = m;
    var w = ensureModal();
    var tabs = w.querySelector('#authTabs');
    tabs.style.display = _allowRegister ? 'flex' : 'none';
    w.querySelector('.auth-x').style.display = canDismiss() ? '' : 'none';
    w.querySelectorAll('.auth-tabs button').forEach(function (b) {
      var on = b.dataset.m === m;
      b.classList.toggle('active', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    w.querySelector('#authSubmit').textContent = (m === 'login' ? '登录' : '注册并登录');
    w.querySelector('#authTitle').textContent = (m === 'login'
      ? (_required ? '登录 AIStock4A' : '登录后查看持仓')
      : '创建你的账号');
    w.querySelector('#authDesc').textContent = (m === 'login'
      ? (_required ? '当前服务已开启访问鉴权，请登录后继续使用' : '持仓与自动交易属于个人数据，需要登录才能查看')
      : '注册后即可保存自己的持仓、跟踪方案与自动交易设置');
    w.querySelector('#authPass').placeholder = (m === 'login' ? '请输入密码' : '至少 8 位');
    w.querySelector('#authPass').autocomplete = (m === 'login' ? 'current-password' : 'new-password');
    w.querySelector('#authFoot').textContent = (m === 'login'
      ? (_allowRegister ? '无账号可切换上方标签注册' : '单用户模式 · 请使用管理员账号登录')
      : '新注册账号为普通用户，仅能查看自己的数据');
    msg('');
  }

  function msg(text, isErr) {
    if (!_modal && !document.body) return;
    var el = ensureModal().querySelector('#authMsg');
    el.textContent = text || '';
    el.className = 'auth-msg' + (text ? (isErr ? ' err' : ' ok') : '');
  }

  function show(mode) {
    if (_enabled === false) return;
    if (_enabled === null) {
      checkEnabled().then(function (on) { if (on) show(mode); });
      return;
    }
    whenBodyReady(function () {
      var w = ensureModal();
      switchMode(mode || 'login');
      w.classList.add('show');
      setTimeout(function () {
        var inp = w.querySelector('#authUser');
        if (inp) inp.focus();
      }, 30);
    });
  }
  function close(force) {
    if (!force && !canDismiss()) return;
    if (_modal) _modal.classList.remove('show');
  }

  function waitForLogin() {
    if (token()) return Promise.resolve(true);
    if (!_loginPromise) {
      _loginPromise = new Promise(function (resolve) { _loginResolve = resolve; });
      show('login');
    }
    return _loginPromise;
  }

  function submit() {
    var w = ensureModal();
    var u = w.querySelector('#authUser').value.trim();
    var p = w.querySelector('#authPass').value;
    var btn = w.querySelector('#authSubmit');
    if (!u || !p) { msg('请填写用户名和密码', true); return; }
    var label = (_mode === 'login' ? '登录' : '注册并登录');
    btn.disabled = true; btn.textContent = '请稍候…';
    api('/api/auth/' + (_mode === 'login' ? 'login' : 'register'), 'POST',
        { username: u, password: p })
      .then(function (d) {
        setTokens(d);
        notifyNative('authUpdated', {
          access_token: d.access_token,
          refresh_token: d.refresh_token || '',
          user: d.user || null
        });
        btn.disabled = false; btn.textContent = label;
        msg('登录成功', false);
        w.querySelector('#authPass').value = '';
        close(true);
        resolveLoginWaiters();
        try { window.dispatchEvent(new CustomEvent('astock-auth-changed')); } catch (e) {}
        var fn = _pending; _pending = null;
        if (fn) setTimeout(fn, 0);
      })
      .catch(function (e) {
        btn.disabled = false; btn.textContent = label;
        msg(e.message || '操作失败，请重试', true);
      });
  }

  function requireLogin(fn) {
    if (_enabled === false || token()) { fn(); return; }
    if (_enabled === null) {
      checkEnabled().then(function (on) {
        if (!on || token()) { fn(); return; }
        _pending = fn;
        show('login');
      });
      return;
    }
    _pending = fn;
    show('login');
  }

  function syncFromNative(d) {
    if (d && d.access_token) {
      setTokens(d);
      close(true);
      resolveLoginWaiters();
    } else {
      clear();
    }
    try { window.dispatchEvent(new CustomEvent('astock-auth-changed')); } catch (e) {}
  }

  function logout() {
    var p = (token() && rawFetch)
      ? rawFetch(apiBase() + '/api/auth/logout', { method: 'POST', cache: 'no-store', headers: authHeaders() }).catch(function () {})
      : Promise.resolve();
    return p.finally(function () {
      clear();
      try { window.dispatchEvent(new CustomEvent('astock-auth-changed')); } catch (e) {}
      if (isNativeWebView()) notifyNative('authRequired');
      else if (_required) waitForLogin();
    });
  }

  // ---------- 全局 fetch 拦截：统一附加 Bearer 并支持 401 自动续期 ----------
  function isProtectedRequest(input) {
    try {
      var urlStr = (typeof input === 'string')
        ? input
        : (input && typeof input.url === 'string' ? input.url : String(input));
      var u = new URL(urlStr, location.href);
      var ab = apiBase();
      if (u.origin !== location.origin && (!ab || u.origin !== ab)) return false;
      var p = u.pathname;
      if (p === '/api/health' || p === '/api/auth/login' || p === '/api/auth/register' || p === '/api/auth/refresh') {
        return false;
      }
      return p.indexOf('/api/') === 0 || p.indexOf('/static/ops-config') === 0;
    } catch (e) {
      return false;
    }
  }

  function buildFetchArgs(input, init, bearer, forceBearer) {
    var isReq = (typeof Request !== 'undefined' && input instanceof Request);
    var headers = new Headers(init && init.headers ? init.headers : (isReq ? input.headers : undefined));
    if (bearer && (forceBearer || !headers.has('authorization'))) {
      headers.set('authorization', 'Bearer ' + bearer);
    }
    if (isReq) {
      var merged = Object.assign({}, init || {}, { headers: headers });
      return [new Request(input, merged), undefined];
    }
    return [input, Object.assign({}, init || {}, { headers: headers })];
  }

  function makeUnauthorizedResponse() {
    if (typeof Response !== 'undefined') {
      return new Response(JSON.stringify({ detail: '未登录或凭据已失效，请先登录' }), {
        status: 401,
        headers: { 'Content-Type': 'application/json' }
      });
    }
    return { ok: false, status: 401, json: function () { return Promise.resolve({ detail: '未登录' }); } };
  }

  if (rawFetch && !window.fetch.__astockAuthWrapped) {
    var wrappedFetch = async function (input, init) {
      if (!isProtectedRequest(input)) {
        return rawFetch(input, init);
      }
      if (_enabled === null) {
        await checkEnabled();
      }
      if (_enabled === false) {
        return rawFetch(input, init);
      }

      if (_required && !token()) {
        if (refreshToken()) {
          await refreshSession('');
        }
        if (!token()) {
          if (isNativeWebView()) {
            notifyNative('authRequired');
            return makeUnauthorizedResponse();
          }
          await waitForLogin();
        }
      }

      var isReq = (typeof Request !== 'undefined' && input instanceof Request);
      var cloneForRetry = null;
      if (isReq) {
        try { cloneForRetry = input.clone(); } catch (e) { cloneForRetry = null; }
      }

      var usedToken = token();
      var args = buildFetchArgs(input, init, usedToken, false);
      var resp = await rawFetch(args[0], args[1]);
      if (resp.status !== 401) return resp;

      if (refreshToken()) {
        var refreshed = await refreshSession(usedToken);
        if (refreshed && token()) {
          var retrySource = isReq ? (cloneForRetry ? cloneForRetry.clone() : null) : input;
          if (retrySource !== null) {
            var retryArgs = buildFetchArgs(retrySource, init, token(), true);
            resp = await rawFetch(retryArgs[0], retryArgs[1]);
            if (resp.status !== 401) return resp;
          }
        }
      }

      if (usedToken && token() === usedToken) {
        clear();
      }
      if (_required) {
        if (isNativeWebView()) {
          notifyNative('authRequired');
          return resp;
        }
        await waitForLogin();
        var loginRetrySource = isReq ? cloneForRetry : input;
        if (loginRetrySource !== null) {
          var loginArgs = buildFetchArgs(loginRetrySource, init, token(), true);
          return rawFetch(loginArgs[0], loginArgs[1]);
        }
      }
      return resp;
    };
    wrappedFetch.__astockAuthWrapped = true;
    window.fetch = wrappedFetch;
  }

  function css() {
    return ''
      + '.auth-mask{--_bg:#f6f3ec;--_panel:#faf8f2;--_line:#ddd7c9;--_line-strong:#686154;--_text:#161512;'
      +   '--_metric:#2f2c26;--_muted:#5d574c;--_action:#161512;--_action-text:#faf8f2;--_up:#b42318;'
      +   '--_up-bg:rgba(180,35,24,0.075);--_down:#126b48;--_down-bg:rgba(18,107,72,0.075);'
      +   '--_float:0 18px 42px rgba(22,21,18,0.14),0 2px 6px rgba(22,21,18,0.06);'
      +   'position:fixed;inset:0;background:rgba(0,0,0,.45);display:none;align-items:center;'
      +   'justify-content:center;z-index:99999;padding:16px}'
      + 'html[data-theme="dark"] .auth-mask{--_bg:#121210;--_panel:#161613;--_line:#25231e;--_line-strong:#3d3930;'
      +   '--_text:#f3efe6;--_metric:#d4cec0;--_muted:#a8a090;--_action:#f3efe6;--_action-text:#121210;'
      +   '--_up:#ef6c59;--_up-bg:rgba(239,108,89,0.16);--_down:#4ab888;--_down-bg:rgba(74,184,136,0.16);'
      +   '--_float:0 24px 56px rgba(0,0,0,0.72),0 4px 12px rgba(0,0,0,0.45)}'
      + '.auth-mask.show{display:flex}'
      + '.auth-box{background:var(--panel,var(--_panel));border:1px solid var(--line,var(--_line));'
      +   'border-top:2px solid var(--line-strong,var(--_line-strong));border-radius:2px;padding:28px;'
      +   'width:min(390px,92vw);max-width:92vw;box-shadow:var(--float,var(--_float));'
      +   'color:var(--text,var(--_text));position:relative;'
      +   'font-family:var(--font-sans,-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif);'
      +   'font-variant-numeric:tabular-nums}'
      + '.auth-x{position:absolute;top:14px;right:14px;width:28px;height:28px;line-height:26px;padding:0;'
      +   'border-radius:2px;border:1px solid transparent;background:transparent;'
      +   'color:var(--muted,var(--_muted));font-size:18px;cursor:pointer;text-align:center;'
      +   'transition:color 150ms cubic-bezier(.22,1,.36,1)}'
      + '.auth-x:hover{color:var(--text,var(--_text))}'
      + '.auth-title{margin:0 0 6px;font-family:var(--font-display,"SF Pro Display",-apple-system,BlinkMacSystemFont,"Helvetica Neue","PingFang SC","Hiragino Sans GB","Noto Sans SC","Microsoft YaHei",sans-serif);'
      +   'font-size:21px;padding-right:28px;font-weight:700;letter-spacing:-0.02em;line-height:1.3;color:var(--text,var(--_text))}'
      + '.auth-desc{font-size:12.5px;color:var(--muted,var(--_muted));margin-bottom:16px;line-height:1.6}'
      + '.auth-tabs{display:flex;gap:20px;margin-bottom:18px;border-bottom:1px solid var(--line,var(--_line))}'
      + '.auth-tabs button{background:transparent;border:0;border-bottom:2px solid transparent;margin-bottom:-1px;'
      +   'color:var(--muted,var(--_muted));padding:0 0 8px;border-radius:0;cursor:pointer;font-size:13px;font-weight:500;'
      +   'transition:color 150ms cubic-bezier(.22,1,.36,1),border-color 150ms cubic-bezier(.22,1,.36,1)}'
      + '.auth-tabs button:hover{color:var(--text,var(--_text))}'
      + '.auth-tabs button.active{color:var(--text,var(--_text));border-bottom-color:var(--text,var(--_text));font-weight:600}'
      + '.auth-field{display:flex;flex-direction:column;gap:5px;margin-bottom:14px;font-size:12px;font-weight:500;color:var(--metric,var(--_metric))}'
      + '.auth-box input{background:var(--bg,var(--_bg));border:1px solid var(--line,var(--_line));'
      +   'color:var(--text,var(--_text));border-radius:2px;padding:0 12px;height:36px;font-size:13.5px;outline:none;'
      +   'width:100%;box-sizing:border-box;transition:border-color 150ms cubic-bezier(.22,1,.36,1)}'
      + '.auth-box input::placeholder{color:var(--muted,var(--_muted));opacity:.75}'
      + '.auth-box input:focus{border-color:var(--text,var(--_text))}'
      + '.auth-msg{min-height:16px;font-size:12px;margin:2px 0 8px;color:var(--muted,var(--_muted));line-height:1.5}'
      + '.auth-msg.err{color:var(--up,var(--_up));border-left:2px solid var(--up,var(--_up));padding:4px 8px;background:var(--up-bg,var(--_up-bg))}'
      + '.auth-msg.ok{color:var(--down,var(--_down));border-left:2px solid var(--down,var(--_down));padding:4px 8px;background:var(--down-bg,var(--_down-bg))}'
      + '.auth-submit{width:100%;height:38px;padding:0 18px;border-radius:2px;font-size:13.5px;cursor:pointer;'
      +   'background:var(--action,var(--_action));border:1px solid transparent;color:var(--action-text,var(--_action-text));font-weight:600;'
      +   'transition:opacity 150ms cubic-bezier(.22,1,.36,1)}'
      + '.auth-submit:hover:not(:disabled){opacity:.88}'
      + '.auth-submit:disabled{opacity:.55;cursor:wait}'
      + '.auth-foot{margin-top:16px;padding-top:12px;border-top:1px solid var(--tdline,var(--line,var(--_line)));'
      +   'text-align:center;font-size:11.5px;color:var(--muted,var(--_muted))}'
      + '@media (prefers-reduced-motion:reduce){.auth-x,.auth-tabs button,.auth-box input,.auth-submit{transition:none}}';
  }

  var THEME_SUN_SVG = '<svg width="15" height="15" class="ui-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32 1.41 1.41M2 12h2m16 0h2M4.93 19.07l1.41-1.41m11.32-11.32 1.41-1.41"/></svg>';
  var THEME_MOON_SVG = '<svg width="15" height="15" class="ui-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 14A9 9 0 0 1 10 3a9 9 0 1 0 10 11Z"/></svg>';

  function applyTheme(mode, opts) {
    var next = mode === 'dark' ? 'dark' : 'light';
    var root = document.documentElement;
    if (root.dataset.theme !== next) {
      root.classList.add('theme-switching');
      root.dataset.theme = next;
      void root.offsetHeight;
      requestAnimationFrame(function () { root.classList.remove('theme-switching'); });
    }
    try { localStorage.setItem('astock_theme', next); } catch (_) {}
    var btn = opts && opts.buttonId ? document.getElementById(opts.buttonId) : null;
    if (btn) btn.innerHTML = next === 'dark' ? THEME_SUN_SVG : THEME_MOON_SVG;
    var sel = opts && opts.selectId ? document.getElementById(opts.selectId) : null;
    if (sel && sel.value !== next) sel.value = next;
    return next;
  }

  function bindTheme(opts) {
    opts = opts || {};
    var base = opts.apiBase || '';
    var cur = document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light';
    applyTheme(cur, opts);
    var btn = opts.buttonId ? document.getElementById(opts.buttonId) : null;
    if (btn) {
      btn.addEventListener('click', function () {
        var next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
        applyTheme(next, opts);
        fetch(base + '/api/ui/theme', {
          method: 'POST',
          headers: Object.assign({ 'Content-Type': 'application/json' }, authHeaders()),
          body: JSON.stringify({ theme: next })
        }).catch(function () {});
        if (typeof opts.onToggle === 'function') opts.onToggle(next);
      });
    }
    var sel = opts.selectId ? document.getElementById(opts.selectId) : null;
    if (sel) {
      sel.addEventListener('change', function () {
        if (sel.value === 'light' || sel.value === 'dark') applyTheme(sel.value, opts);
      });
    }
    if (opts.sync !== false) {
      fetch(base + '/api/ui/theme', { cache: 'no-store' })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (j) {
          var t = j && j.data && j.data.theme;
          if (t === 'light' || t === 'dark') {
            var changed = document.documentElement.dataset.theme !== t;
            applyTheme(t, opts);
            if (changed && typeof opts.onSync === 'function') opts.onSync(t);
          }
        })
        .catch(function () {});
    }
  }

  window.AStockTheme = { apply: applyTheme, bind: bindTheme };

  window.AStockAuth = {
    token: token, refreshToken: refreshToken, setTokens: setTokens, clear: clear,
    isLogin: isLogin, isEnabled: isEnabled, isRequired: isRequired, allowRegister: allowRegister,
    checkEnabled: checkEnabled, user: user, authHeaders: authHeaders, api: api,
    refresh: refreshSession, logout: logout, syncFromNative: syncFromNative,
    requireLogin: requireLogin, show: show, close: close
  };
})();
