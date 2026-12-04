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


  var CONTRACTOR_TICKERS = {
    'lockheed martin': 'LMT', 'boeing': 'BA', 'raytheon': 'RTX', 'rtx corp': 'RTX',
    'northrop grumman': 'NOC', 'general dynamics': 'GD', 'l3harris': 'LHX',
    'huntington ingalls': 'HII', 'leidos': 'LDOS', 'booz allen': 'BAH',
    'caci': 'CACI', 'saic': 'SAIC', 'parsons': 'PSN', 'kbr': 'KBR',
    'fluor': 'FLR', 'jacobs': 'J', 'aecom': 'ACM', 'tetra tech': 'TTEK',
    'palantir': 'PLTR', 'accenture': 'ACN', 'general electric': 'GE',
    'honeywell': 'HON', 'textron': 'TXT', 'amazon web services': 'AMZN',
    'amazon': 'AMZN', 'microsoft': 'MSFT', 'google': 'GOOGL', 'oracle': 'ORCL',
    'humana': 'HUM', 'unitedhealth': 'UNH', 'optum': 'UNH', 'cvs': 'CVS',
    'centene': 'CNC', 'molina': 'MOH', 'elevance': 'ELV', 'anthem': 'ELV',
    'pfizer': 'PFE', 'merck': 'MRK', 'moderna': 'MRNA', 'johnson & johnson': 'JNJ',
    'abbott': 'ABT', 'medtronic': 'MDT', 'becton': 'BDX', 'cardinal health': 'CAH',
    'mckesson': 'MCK', 'cencora': 'COR', 'ibm': 'IBM', 'dell': 'DELL',
    'hewlett packard': 'HPE', 'hp inc': 'HPQ', 'cisco': 'CSCO', 'intel': 'INTC',
    'nvidia': 'NVDA', 'advanced micro devices': 'AMD', 'broadcom': 'AVGO',
    'qualcomm': 'QCOM', 'applied materials': 'AMAT', 'lam research': 'LRCX',
    'texas instruments': 'TXN', 'micron': 'MU', 'salesforce': 'CRM',
    'servicenow': 'NOW', 'workday': 'WDAY', 'adobe': 'ADBE', 'snowflake': 'SNOW',
    'crowdstrike': 'CRWD', 'palo alto networks': 'PANW', 'fortinet': 'FTNT',
    'zscaler': 'ZS', 'okta': 'OKTA', 'cloudflare': 'NET', 'datadog': 'DDOG',
    'exxon': 'XOM', 'chevron': 'CVX', 'conocophillips': 'COP', 'occidental': 'OXY',
    'schlumberger': 'SLB', 'halliburton': 'HAL', 'baker hughes': 'BKR',
    'caterpillar': 'CAT', 'deere': 'DE', 'cummins': 'CMI', 'paccar': 'PCAR',
    'ford': 'F', 'general motors': 'GM', 'tesla': 'TSLA', 'rivian': 'RIVN',
    'fedex': 'FDX', 'united parcel': 'UPS', 'delta air': 'DAL', 'united airlines': 'UAL',
    'american airlines': 'AAL', 'southwest airlines': 'LUV', 'alaska air': 'ALK',
    'marriott': 'MAR', 'hilton': 'HLT', 'walmart': 'WMT', 'target': 'TGT',
    'home depot': 'HD', 'lowe': 'LOW', 'costco': 'COST', 'kroger': 'KR',
    'verizon': 'VZ', 'at&t': 'T', 't-mobile': 'TMUS', 'comcast': 'CMCSA',
    'charter communications': 'CHTR', 'disney': 'DIS', 'netflix': 'NFLX',
    'bank of america': 'BAC', 'jpmorgan': 'JPM', 'wells fargo': 'WFC',
    'citibank': 'C', 'goldman sachs': 'GS', 'morgan stanley': 'MS',
    'american express': 'AXP', 'capital one': 'COF', 'visa': 'V', 'mastercard': 'MA',
    'paychex': 'PAYX', 'automatic data processing': 'ADP', 'adp': 'ADP',
    'manpower': 'MAN', 'robert half': 'RHI', 'perficient': 'PRFT', 'epam': 'EPAM',
    'cognizant': 'CTSH', 'infosys': 'INFY', 'wipro': 'WIT', 'capgemini': null,
    'deloitte': null, 'spacex': null, 'blue origin': null
  };
  function recipientTicker(name) {
    if (!name) return '';
    var nl = String(name).toLowerCase();
    for (var key in CONTRACTOR_TICKERS) {
      var hit = key.length <= 3 ? new RegExp('\\b' + key.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '\\b').test(nl) : nl.indexOf(key) >= 0;
      if (hit) return CONTRACTOR_TICKERS[key] || '';
    }
    return '';
  }
  function moneyFlowSummary(rows) {
    var byTicker = {}, byAgency = {};
    rows.forEach(function (r) {
      var amt = Number(r['Award Amount'] || 0);
      var t = recipientTicker(r['Recipient Name']);
      if (t) byTicker[t] = (byTicker[t] || 0) + amt;
      var a = r['Awarding Agency'] || 'Unknown agency';
      byAgency[a] = (byAgency[a] || 0) + amt;
    });
    function top(map, n) {
      return Object.keys(map).sort(function (a, b) { return map[b] - map[a]; }).slice(0, n)
        .map(function (k) { return esc(k) + ' ' + money(map[k]); }).join(' · ');
    }
    var t = top(byTicker, 6), a = top(byAgency, 4);
    var html = '<p><strong>Where the money is going in this view</strong></p>';
    html += '<p class="live-stamp">' + (t ? 'Public tickers: ' + t : 'No known public tickers in this view yet.') + '</p>';
    if (a) html += '<p class="live-stamp">Agencies: ' + a + '</p>';
    return html;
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
      var tw = d.contracts_ticker_watch || [];
      if (tw.length) {
        html += '<p><strong>Ticker money flow:</strong> ' + tw.slice(0, 6).map(function (c) {
          var amt = Number(c.amount || 0);
          var amtTxt = amt >= 1e9 ? '$' + (amt / 1e9).toFixed(2) + 'B' : '$' + Math.round(amt / 1e6) + 'M';
          return (c.status === 'NEW' ? 'NEW ' : '') + c.ticker + ' ' + amtTxt;
        }).join(' · ') + '</p>';
      }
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
    var tickersOnly = !!(document.getElementById('gv-tickers-only') || {}).checked;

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
        page: 1, limit: 100, sort: 'Award Amount', order: 'desc'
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
        });
        if (tickersOnly) rows = rows.filter(function (r) { return !!recipientTicker(r['Recipient Name']); });
        rows = rows.slice(0, 25);
        if (!rows.length) {
          statusEl.textContent = 'No awards match those filters in the last ' + win + ' days — try widening them.';
          return;
        }
        statusEl.textContent = 'Showing where federal money is going by recent activity (last ' + win + ' days)' + (tickersOnly ? ' — public tickers only' : '') + '. Tap a column to sort. Auto-refreshes every 15 minutes.';
        var sortKey = 'amount', sortDir = -1;
        function val(r, k) {
          if (k === 'date') return r['Last Modified Date'] || r['Start Date'] || '';
          if (k === 'amount') return Number(r['Award Amount'] || 0);
          if (k === 'recipient') return r['Recipient Name'] || '';
          if (k === 'ticker') return recipientTicker(r['Recipient Name']);
          if (k === 'agency') return r['Awarding Agency'] || '';
          return r['Place of Performance State Code'] || '';
        }
        function head(label, k) {
          var arrow = sortKey === k ? (sortDir < 0 ? ' ↓' : ' ↑') : '';
          var aria = sortKey === k ? (sortDir < 0 ? 'descending' : 'ascending') : 'none';
          return '<th data-sort="' + k + '" aria-sort="' + aria + '" style="cursor:pointer" title="Tap to sort; tap again to flip"><button type="button" class="btn-small" style="width:100%;text-align:left">' + label + arrow + '</button></th>';
        }
        function render() {
          var sorted = rows.slice().sort(function (a, b) {
            var av = val(a, sortKey), bv = val(b, sortKey);
            if (typeof av === 'number') return (av - bv) * sortDir;
            return String(av).localeCompare(String(bv)) * sortDir;
          });
          var t = '<table class="sched-table"><tr>' + head('Activity date', 'date') + head('Recipient', 'recipient') + head('Ticker', 'ticker') + head('Agency', 'agency') + head('Amount', 'amount') + head('Place', 'place') + '</tr>';
          sorted.forEach(function (r) {
            var tk = recipientTicker(r['Recipient Name']);
            t += '<tr><td>' + esc(r['Last Modified Date'] || r['Start Date'] || '—') + '</td><td>' + esc(r['Recipient Name'] || '—') +
              '</td><td>' + (tk ? '<strong>' + esc(tk) + '</strong>' : '—') + '</td><td>' + esc(r['Awarding Agency'] || '—') + '</td><td>' + money(r['Award Amount']) +
              '</td><td>' + esc(r['Place of Performance State Code'] || '—') + '</td></tr>';
          });
          resultsEl.innerHTML = moneyFlowSummary(rows) + t + '</table>';
          resultsEl.querySelectorAll('th[data-sort]').forEach(function (th) {
            th.addEventListener('click', function () {
              var k = th.getAttribute('data-sort');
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
  var tickersOnlyEl = document.getElementById('gv-tickers-only');
  if (tickersOnlyEl) tickersOnlyEl.addEventListener('change', search);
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
    var to = document.getElementById('gv-tickers-only'); if (to) to.checked = false;
    var w = document.getElementById('gv-window'); if (w) w.value = '7';
    resultsEl.innerHTML = '';
    statusEl.textContent = 'Filters cleared. Loading the default view…';
    document.getElementById('gv-keyword').focus();
    search();
  });

  search(); // initial load: biggest recent awards
  setInterval(search, 15 * 60 * 1000); // regular refresh while page is open
})();
