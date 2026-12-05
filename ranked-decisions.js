// Homepage — Ranked decisions (Step 2 decision stream).
//
// Reads the ranked insights from Supabase (insights table) and renders them
// in score order, plain English: what it is, why it matters, what to do.
// The tables are readable by signed-in users only (RLS: authenticated
// SELECT), so a visitor who isn't logged in sees a log-in prompt instead
// of a list — never an empty list that looks like "no decisions".
// Nothing here invents a number: every score, title and reason comes from
// the row itself. Re-renders on login/logout, same as the other auth-aware
// cards on this page.
(function () {
  'use strict';

  var list = document.getElementById('ranked-decisions-list');
  var stamp = document.getElementById('ranked-decisions-stamp');
  if (!list) return;

  var lastUserId = undefined; // undefined = not rendered yet

  function esc(s) { return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;'); }
  function setStamp(text) { if (stamp) stamp.textContent = text || ''; }

  function showLogin() {
    list.innerHTML =
      '<div class="card"><p>Your ranked decisions live behind your sign-in.</p>' +
      '<p class="live-stamp">Log in and this list fills in — highest score first, with the reason for each one.</p>' +
      '<button class="btn" id="rd-login" type="button">Log in</button></div>';
    setStamp('');
    var btn = document.getElementById('rd-login');
    if (btn && window.OmniAuth && typeof window.OmniAuth.openLogin === 'function') {
      btn.addEventListener('click', function (e) {
        e.stopPropagation();
        window.OmniAuth.openLogin();
      });
    }
  }

  function render(rows) {
    if (!rows || !rows.length) {
      list.innerHTML = '<p class="live-stamp">No ranked decisions yet — the stream updates with each engine run.</p>';
      setStamp('');
      return;
    }
    var html = '<ol style="list-style:none;margin:0;padding:0;display:grid;gap:12px;">';
    rows.forEach(function (r, i) {
      html += '<li class="card" style="text-align:left;">' +
        '<p style="margin:0 0 4px;"><strong>#' + (i + 1) + ' — ' + esc(r.title) + '</strong></p>' +
        '<p class="live-stamp" style="margin:0 0 6px;">Score ' + esc(r.score) + ' · ' + esc(r.priority) + ' · ' + esc(r.source) + ' / ' + esc(r.category) + ' · Impact ' + esc(r.impact) + '</p>' +
        (r.recommendation ? '<p style="margin:0 0 4px;"><strong>Do this:</strong> ' + esc(r.recommendation) + '</p>' : '') +
        (r.reason ? '<p class="live-stamp" style="margin:0;"><strong>Why:</strong> ' + esc(r.reason) + '</p>' : '') +
        '</li>';
    });
    html += '</ol>';
    list.innerHTML = html;
    var maxTs = null;
    rows.forEach(function (r) { if (r.created_at && (!maxTs || r.created_at > maxTs)) maxTs = r.created_at; });
    if (maxTs) {
      var d = new Date(maxTs);
      setStamp('Updated ' + (isNaN(d.getTime()) ? maxTs : d.toLocaleString()) + ' · ' + rows.length + ' decisions.');
    } else {
      setStamp(rows.length + ' decisions.');
    }
  }

  function load() {
    list.innerHTML = '<p class="live-stamp">Loading ranked decisions…</p>';
    setStamp('');
    window.OmniAuth.getAccessToken().then(function (token) {
      if (!token) { showLogin(); return; }
      var base = window.OMNISIGHT_CONFIG.SUPABASE_URL.replace(/\/+$/, '');
      var url = base + '/rest/v1/insights?select=id,title,score,priority,impact,source,category,recommendation,reason,created_at&order=score.desc&limit=50';
      return fetch(url, { headers: {
        'apikey': window.OMNISIGHT_CONFIG.SUPABASE_ANON_KEY,
        'Authorization': 'Bearer ' + token,
        'Accept': 'application/json'
      } }).then(function (resp) {
        if (!resp.ok) throw new Error('Request failed (' + resp.status + ')');
        return resp.json();
      }).then(render).catch(function () {
        list.innerHTML = '<p class="live-stamp">Couldn’t load the ranked decisions — try reloading the page.</p>';
        setStamp('');
      });
    }).catch(function () { showLogin(); });
  }

  function renderFor(user) {
    var id = user ? user.id : null;
    if (id === lastUserId) return;
    lastUserId = id;
    if (!user) { showLogin(); return; }
    load();
  }

  if (!window.OMNISIGHT_CONFIGURED || !window.OmniAuth || !window.OmniAuth.configured) {
    list.innerHTML = '<p class="live-stamp">Ranked decisions aren’t switched on for this site yet.</p>';
    return;
  }
  if (window.OmniAuth.onChange) window.OmniAuth.onChange(function (user) { renderFor(user); });
  if (window.OmniAuth.ready && typeof window.OmniAuth.ready.then === 'function') {
    window.OmniAuth.ready.then(function () { renderFor(window.OmniAuth.getUser()); });
  } else {
    renderFor(window.OmniAuth.getUser());
  }
})();
