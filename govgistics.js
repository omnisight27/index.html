// Contract Intel.
// Two data sources, both real:
//  1. "From the engine" strip — contracts_watch inside data/latest.json,
//     produced by the NexIntel engine's USASpending pull.
//  2. Live Awards Explorer — the browser queries the public USASpending
//     API (keyless, CORS-open) directly. Empty and error states are shown
//     plainly; rows are never invented.
(function () {
  'use strict';

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  function money(n) {
    if (n == null || isNaN(n)) return '—';
    return '$' + Number(n).toLocaleString('en-US', { maximumFractionDigits: 0 });
  }
  function isoDaysAgo(days) {
    var d = new Date();
    d.setDate(d.getDate() - days);
    return d.toISOString().slice(0, 10);
  }

  // ---------- 1. Engine strip ----------
  fetch('data/latest.json?_=' + Date.now())
    .then(function (r) { return r.json(); })
    .then(function (d) {
      if (!d.contracts_watch || !d.contracts_watch.length) return;
      var strip = document.getElementById('engine-strip');
      var seenKey = 'omnisight_contracts_seen_v1';
      var prev = [];
      try { prev = JSON.parse(localStorage.getItem(seenKey) || '[]'); } catch (e) { prev = []; }
      var fresh = d.contracts_watch.filter(function (c) { return prev.indexOf(c) < 0; });
      var repeats = d.contracts_watch.filter(function (c) { return prev.indexOf(c) >= 0; });
      var html = '';
      if (!prev.length) {
        html += '<p><strong>First check on this device:</strong> saving the current list so repeats can be hidden next time.</p>';
        html += d.contracts_watch.map(function (c) { return '<p>· ' + esc(c) + '</p>'; }).join('');
      } else if (fresh.length) {
        html += fresh.map(function (c) { return '<p>· ' + esc(c) + '</p>'; }).join('');
      } else {
        html += '<p><strong>No new giant awards since your last visit.</strong> The same top awards are still there, so they are tucked below.</p>';
      }
      if (repeats.length) {
        html += '<details class="card-details"><summary>Same as before (' + repeats.length + ')</summary>' +
          repeats.map(function (c) { return '<p>· ' + esc(c) + '</p>'; }).join('') + '</details>';
      }
      document.getElementById('engine-awards').innerHTML = html;
      try { localStorage.setItem(seenKey, JSON.stringify(d.contracts_watch)); } catch (e) {}
      var stamp = d.published_at || d.generated;
      if (stamp) {
        document.getElementById('engine-stamp').textContent =
          'From the latest engine run — ' + new Date(stamp).toLocaleString();
      }
      strip.style.display = 'block';
    })
    .catch(function () { /* no engine data yet — strip stays hidden */ });

  // ---------- 1b. Contracting pulse (deciding-factor view) ----------
  // Volume + direction from the engine's SAM.gov pull — the raw list of
  // individual solicitations is gone from this page on purpose: a DOE
  // gasket set never changes a buy or sell call.
  fetch('data/latest.json?_=' + Date.now())
    .then(function (r) { return r.json(); })
    .then(function (d) {
      var p = d.sam_pulse;
      if (!p) {
        return fetch('data/sam_pulse.json?_=' + Date.now()).then(function (r) { return r.json(); }).then(function (hist) {
          if (!hist || !hist.length) return;
          var latest = hist[hist.length - 1];
          var target = new Date(latest.t).getTime() - 24 * 60 * 60 * 1000;
          var prior = null;
          hist.forEach(function (h) { if (new Date(h.t).getTime() <= target) prior = h; });
          var pct = prior && prior.total ? Math.round((latest.total - prior.total) / prior.total * 100) : null;
          var dir = pct == null ? '' : ' — volume ' + (pct > 2 ? 'rising' : pct < -2 ? 'cooling' : 'flat') + ' ' + Math.abs(pct) + '% vs yesterday';
          document.getElementById('gv-pulse').innerHTML = '<p><strong>' + latest.total.toLocaleString() + ' solicitations posted in the last 7 days' + dir + '</strong></p><p class="live-stamp">Pulse from saved history — latest pulse point ' + new Date(latest.t).toLocaleString() + '.</p>';
          document.getElementById('pulse-strip').style.display = 'block';
        });
      }
      var dir = '';
      if (p.direction === 'rising' || p.direction === 'cooling' || p.direction === 'flat') {
        dir = ' — volume ' + p.direction + (p.direction_pct != null ? ' ' + Math.abs(p.direction_pct) + '% vs yesterday' : '');
      }
      var top = (p.top_agencies && p.top_agencies.length)
        ? '<p class="live-stamp">Most active: ' + p.top_agencies.map(function (a) { return esc(a.agency) + ' (' + a.count + ')'; }).join(', ') + ' — among the latest ' + (p.sampled || 25) + ' sampled.</p>' : '';
      document.getElementById('gv-pulse').innerHTML =
        '<p><strong>' + (p.total ? p.total.toLocaleString() + ' solicitations posted in the last 7 days' + (p.total_is_sample ? ' (sampled rows)' : '') : 'No solicitation count this run') + dir + '</strong></p>' + top;
      document.getElementById('pulse-strip').style.display = 'block';
    })
    .catch(function () { /* no engine data yet — strip stays hidden */ });

  // ---------- 3. Nonprofit opportunities (NicNacs lane) ----------
  // Same latest.json the engine strip reads — the engine's rotating
  // NAICS watch, merged into one ledger. Empty and error states shown
  // plainly; rows are never invented.
  fetch('data/latest.json?_=' + Date.now())
    .then(function (r) { return r.json(); })
    .then(function (d) {
      var el = document.getElementById('gv-nonprofit');
      if (!el) return;
      var rows = d.opportunities_nonprofit || [];
      if (!rows.length) {
        el.innerHTML = '<p class="live-stamp">No nonprofit-relevant federal solicitations in the watch right now — the engine checks one NAICS code per run, rotating through the list, and the ledger keeps 30 days of postings. Check back after a few runs.</p>';
        return;
      }
      var t = '<table class="sched-table"><tr><th>Title</th><th>Agency</th><th>Due</th><th>NAICS</th><th>State</th><th>Why it matches</th></tr>';
      rows.slice(0, 25).forEach(function (o) {
        t += '<tr><td>' + esc(o.title) + '</td><td>' + esc(o.agency) +
          '</td><td>' + esc(o.deadline) + '</td><td>' + esc(o.naics) +
          '</td><td>' + esc(o.state || '—') + '</td><td>' + esc(o.nonprofit_match || '—') + '</td></tr>';
      });
      el.innerHTML = t + '</table>';
    })
    .catch(function () {
      var el = document.getElementById('gv-nonprofit');
      if (el) el.innerHTML = '<p class="live-stamp">Watch unavailable right now — the engine data did not load. Try again in a minute.</p>';
    });

  // ---------- 2. Live Awards Explorer ----------
  var API = 'https://api.usaspending.gov/api/v2/search/spending_by_award/';
  var statusEl = document.getElementById('gv-status');
  var resultsEl = document.getElementById('gv-results');

  function search() {
    var keyword = document.getElementById('gv-keyword').value.trim();
    var agency = document.getElementById('gv-agency').value;
    var state = document.getElementById('gv-state').value;
    var win = parseInt((document.getElementById('gv-window') || {}).value || '7', 10);

    var filters = {
      time_period: [{ start_date: isoDaysAgo(win), end_date: isoDaysAgo(0) }],
      award_type_codes: ['A', 'B', 'C', 'D']
    };
    if (keyword) filters.keywords = [keyword];
    if (agency) filters.agencies = [{ type: 'awarding', tier: 'toptier', name: agency }];
    if (state) filters.place_of_performance_locations = [{ country: 'USA', state: state }];

    statusEl.textContent = 'Loading awards from USASpending…';
    resultsEl.innerHTML = '';

    fetch(API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        filters: filters,
        fields: ['Award ID', 'Recipient Name', 'Award Amount', 'Start Date', 'Last Modified Date',
                 'Awarding Agency', 'Place of Performance State Code'],
        page: 1, limit: 25, sort: 'Award Amount', order: 'desc'
      })
    })
      .then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then(function (d) {
        var rows = ((d && d.results) || []).filter(function (r) {
          var act = r['Last Modified Date'] || r['Start Date'];
          if (!act) return false;
          return act >= isoDaysAgo(win);
        }).slice(0, 15);
        if (!rows.length) {
          statusEl.textContent = 'No awards match those filters in the last ' + win + ' days — try widening them.';
          return;
        }
        statusEl.textContent = 'Showing today\'s top matching contracts by recent activity (last ' + win + ' days). Tap a column to sort.';
        var sortKey = 'amount', sortDir = -1;
        function val(r, k) {
          if (k === 'date') return r['Last Modified Date'] || r['Start Date'] || '';
          if (k === 'amount') return Number(r['Award Amount'] || 0);
          if (k === 'recipient') return r['Recipient Name'] || '';
          if (k === 'agency') return r['Awarding Agency'] || '';
          return r['Place of Performance State Code'] || '';
        }
        function head(label, k) {
          var arrow = sortKey === k ? (sortDir < 0 ? ' ↓' : ' ↑') : '';
          return '<th data-sort="' + k + '" style="cursor:pointer" title="Tap to sort"><button type="button" class="btn-small" data-sort="' + k + '" style="width:100%;text-align:left">' + label + arrow + '</button></th>';
        }
        function render() {
          var sorted = rows.slice().sort(function (a, b) {
            var av = val(a, sortKey), bv = val(b, sortKey);
            if (typeof av === 'number') return (av - bv) * sortDir;
            return String(av).localeCompare(String(bv)) * sortDir;
          });
          var t = '<table class="sched-table"><tr>' + head('Activity date', 'date') + head('Recipient', 'recipient') + head('Agency', 'agency') + head('Amount', 'amount') + head('Place', 'place') + '</tr>';
          sorted.forEach(function (r) {
            t += '<tr><td>' + esc(r['Last Modified Date'] || r['Start Date'] || '—') + '</td><td>' + esc(r['Recipient Name'] || '—') +
              '</td><td>' + esc(r['Awarding Agency'] || '—') + '</td><td>' + money(r['Award Amount']) +
              '</td><td>' + esc(r['Place of Performance State Code'] || '—') + '</td></tr>';
          });
          resultsEl.innerHTML = t + '</table>';
          resultsEl.querySelectorAll('th[data-sort], button[data-sort]').forEach(function (b) {
            b.addEventListener('click', function () {
              var k = b.getAttribute('data-sort');
              if (sortKey === k) sortDir = -sortDir; else { sortKey = k; sortDir = (k === 'amount' || k === 'date') ? -1 : 1; }
              render();
            });
          });
        }
        render();
      })
      .catch(function () {
        statusEl.textContent = 'Feed unavailable right now — USASpending didn\'t answer. Try again in a minute.';
        resultsEl.innerHTML = '';
      });
  }

  document.getElementById('gv-search').addEventListener('click', search);
  document.getElementById('gv-keyword').addEventListener('keydown', function (e) {
    if (e.key === 'Enter') search();
  });
  document.getElementById('gv-or').addEventListener('click', function () {
    document.getElementById('gv-state').value = 'OR'; search();
  });
  document.getElementById('gv-fl').addEventListener('click', function () {
    document.getElementById('gv-state').value = 'FL'; search();
  });
  document.getElementById('gv-clear').addEventListener('click', function () {
    document.getElementById('gv-keyword').value = '';
    document.getElementById('gv-agency').value = '';
    document.getElementById('gv-state').value = '';
    var w = document.getElementById('gv-window'); if (w) w.value = '7';
    resultsEl.innerHTML = '';
    statusEl.textContent = 'Filters cleared. Loading the default view…';
    document.getElementById('gv-keyword').focus();
    search();
  });

  search(); // initial load: biggest recent awards
})();
