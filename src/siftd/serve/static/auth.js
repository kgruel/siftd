/* siftd browser auth for the htmx UI.
 *
 * The flow itself (OIDC auth-code + PKCE, the callback, refresh, the tokens in
 * sessionStorage) is /static/oidc.js, shared with the Sieve and loaded just
 * before this file; it publishes `window.siftdAuth`. This file is the htmx UI's
 * sign-in on top of it, with two acquisition paths in priority order:
 *
 *   1. SSO — when the server advertises browser SSO at GET /auth/config
 *      (issuer mode + serve.auth.browser_client_id set).
 *   2. Manual bearer paste — always available as a fallback, and the only path
 *      when SSO is disabled (static_token / introspection deployments).
 *
 * The access token rides every htmx request via body hx-headers. No eval / no
 * inline handlers, so this stays valid under a script-src 'self'
 * 'unsafe-inline' CSP without 'unsafe-eval'.
 */
(function () {
  'use strict';

  var auth = window.siftdAuth;
  if (!auth) return;                      // oidc.js did not load: nothing to sign in with
  var REFRESH_TRIED_KEY = 'siftd_refresh_tried';

  var callbackInFlight = false;

  // Apply the bearer to every htmx request. Synchronous so it lands before
  // htmx fires the page's hx-trigger="load" requests.
  function applyToken() {
    var t = auth.token();
    if (!t) return;
    document.body.setAttribute('hx-headers',
      JSON.stringify({ Authorization: 'Bearer ' + t }));
    if (window.htmx) window.htmx.process(document.body);
  }

  // Errors here (IdP unreachable, discovery CORS-blocked, insecure context with
  // no crypto.subtle) must SURFACE — a silent throw leaves the button dead and
  // the misconfig invisible.
  async function startLogin() {
    try {
      await auth.signIn();
    } catch (e) {
      loginError('Could not start SSO login: ' + (e && e.message ? e.message : e) +
        '. Check the IdP is reachable and CORS-permitted; you can paste a token below.');
    }
  }

  // --- UI: sign-out button + login overlay -----------------------------------
  function addSignout() {
    // Swiss shell: the rail foot. Falls back to <nav> for any other shell.
    var mount = document.querySelector('.sw-foot') || document.querySelector('nav');
    if (!mount || mount.querySelector('.nav-auth-btn')) return;
    var btn = document.createElement('button');
    btn.className = 'nav-auth-btn';
    btn.textContent = 'Sign out';
    btn.addEventListener('click', function () { auth.signOut(); });
    mount.appendChild(btn);
  }

  // Surface a flow error inside the login box (building it first if needed).
  function loginError(msg) {
    var box = document.getElementById('siftd-login');
    if (!box) { showLogin({ sso: true }); box = document.getElementById('siftd-login'); }
    if (!box) return;
    var existing = box.querySelector('.login-error');
    if (existing) { existing.textContent = msg; return; }
    var err = document.createElement('p');
    err.className = 'login-error';
    err.textContent = msg;
    box.appendChild(err);
  }

  function showLogin(opts) {
    if (document.getElementById('siftd-login')) return;
    // Swiss shell mounts the overlay in #main; fall back to #list for any
    // other shell. Without this rebind a 401 leaves a dead login box.
    var mount = document.getElementById('main') || document.getElementById('list');
    if (!mount) return;

    var box = document.createElement('div');
    box.id = 'siftd-login';

    var icon = document.createElement('div');
    icon.className = 'login-icon';
    icon.innerHTML = '&#x1f512;';
    box.appendChild(icon);

    var h = document.createElement('h3');
    h.textContent = 'Sign in to siftd';
    box.appendChild(h);

    if (opts && opts.sso) {
      var sso = document.createElement('button');
      sso.className = 'login-btn';
      sso.textContent = 'Sign in with SSO';
      sso.addEventListener('click', function () { startLogin(); });
      box.appendChild(sso);

      var or = document.createElement('p');
      or.className = 'login-or';
      or.textContent = 'or paste a bearer token';
      box.appendChild(or);
    } else {
      var p = document.createElement('p');
      p.textContent = 'Enter a bearer token to authenticate.';
      box.appendChild(p);
    }

    var form = document.createElement('form');
    var input = document.createElement('input');
    input.type = 'password';
    input.name = 'token';
    input.placeholder = 'Bearer token';
    input.className = 'login-input';
    var submit = document.createElement('button');
    submit.type = 'submit';
    submit.className = 'login-btn';
    submit.textContent = 'Sign in';
    form.appendChild(input);
    form.appendChild(submit);
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      if (input.value) { auth.setToken(input.value); location.reload(); }
    });
    box.appendChild(form);

    mount.innerHTML = '';
    mount.appendChild(box);
    input.focus();
    var detail = document.getElementById('detail');
    if (detail) detail.innerHTML = '';
  }

  // --- 401 handling: refresh once, else show the login overlay ---------------
  document.body.addEventListener('htmx:afterRequest', function (e) {
    if (e.detail && e.detail.successful) sessionStorage.removeItem(REFRESH_TRIED_KEY);
  });
  document.body.addEventListener('htmx:responseError', function (e) {
    if (!e.detail || !e.detail.xhr || e.detail.xhr.status !== 401) return;
    if (callbackInFlight) return;                     // mid-login; a reload is coming
    if (document.getElementById('siftd-login')) return;
    (async function () {
      if (!sessionStorage.getItem(REFRESH_TRIED_KEY)) {
        sessionStorage.setItem(REFRESH_TRIED_KEY, '1');
        if (await auth.refresh()) { location.reload(); return; }
      }
      var cfg = await auth.config();
      showLogin({ sso: cfg.enabled });
    })();
  });

  // --- boot ------------------------------------------------------------------
  // oidc.js took any callback as it loaded; `pending` is its code exchange.
  var pending = auth.callback();
  if (auth.token() && !pending) {
    applyToken();   // synchronous: header set before htmx's load triggers fire
    addSignout();
  } else if (pending) {
    callbackInFlight = true;
    pending.then(function (ok) {
      if (ok) { location.reload(); return; }
      callbackInFlight = false;   // exchange failed — let the next 401 show login
    });
  }
})();
