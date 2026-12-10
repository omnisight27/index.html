// OmniSight Portfolio Tracker — on-device holdings, live CoinGecko valuation,
// and a regime-based allocation framework ("what you have vs what today's
// conditions suggest"). Holdings live ONLY in localStorage (nx_portfolio);
// nothing is sent anywhere. Prices: CoinGecko for crypto, manual for the rest.
(function () {
  'use strict';

  var STORAGE_KEY = 'nx_portfolio';
  var holdings = [];
  var priceMap = {};        // SYM -> price (largest-market-cap coin wins)
  var regime = 'NEUTRAL';   // fallback until latest.json loads
  var regimeLabelText = '🟡 Mixed conditions';
  var regimeKnown = false;

  var REGIME_LABELS = {
    'RISK_ON': '🟢 Conditions favor buying',
    'RISK_OFF': '🔴 Conditions favor caution',
    'NEUTRAL': '🟡 Mixed conditions'
  };
  // Framework targets by regime: BTC weight range + single non-BTC asset cap.
  var TARGETS = {
    'RISK_ON':  { btcLow: 40, btcHigh: 50, altCap: 25 },
    'NEUTRAL':  { btcLow: 50, btcHigh: 60, altCap: 20 },
    'RISK_OFF': { btcLow: 60, btcHigh: 70, altCap: 15 }
  };

  // Fixed slice colors for Nic's known assets; others get a stable hash color.
  var FIXED_COLORS = {
    'BTC': '#f7931a', 'XRP': '#64748b', 'ETH': '#627eea',
    'SOL': '#9945ff', 'XLM': '#0d9488', 'ARB': '#38bdf8'
  };
  var HASH_PALETTE = ['#f59e0b', '#22c55e', '#ec4899', '#a78bfa', '#f43f5e',
                      '#14b8a6', '#eab308', '#60a5fa', '#fb923c', '#4ade80'];
  function colorFor(sym) {
    if (FIXED_COLORS[sym]) return FIXED_COLORS[sym];
    var h = 0;
    for (var i = 0; i < sym.length; i++) h = (h * 31 + sym.charCodeAt(i)) >>> 0;
    return HASH_PALETTE[h % HASH_PALETTE.length];
  }

  function esc(s) { return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;'); }
  function fmtMoney(n) { return '$' + Math.round(n).toLocaleString('en-US'); }
  function fmtPrice(p) {
    if (p >= 100) return '$' + p.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    if (p >= 1) return '$' + p.toFixed(2);
    if (p >= 0.01) return '$' + p.toFixed(4);
    return '$' + p.toFixed(6);
  }
  function fmtPct(n) { return (Math.round(n * 10) / 10).toFixed(1) + '%'; }

  // ---------- Holdings entry (debt.js patterns: render rows, read rows, autosave) ----------

  function holdingRow(h, i) {
    h = h || {};
    var div = document.createElement('div');
    div.className = 'debt-row debt-card pf-row';
    div.innerHTML =
      '<div class="debt-grid">' +
      '<input type="text" placeholder="Symbol (e.g. BTC)" value="' + esc(h.symbol) + '" data-f="symbol" list="pf-symbols" autocomplete="off">' +
      '<input type="number" placeholder="Units you hold" value="' + esc(h.units) + '" min="0" step="any" data-f="units">' +
      '<input type="number" placeholder="Avg cost $ (optional)" value="' + esc(h.avg_cost) + '" min="0" step="any" data-f="avg_cost">' +
      '<input type="number" placeholder="Manual price $ (optional)" value="' + esc(h.manual_price) + '" min="0" step="any" data-f="manual_price">' +
      '</div>' +
      '<div class="debt-extra">' +
        '<label><input type="checkbox" data-f="staked"' + (h.staked ? ' checked' : '') + '> Staked</label>' +
        (h.source === 'coinbase' ? ' <span class="asset-badge badge-crypto">⟳ Synced from Coinbase</span>' : '') +
        '<input type="hidden" data-f="source" value="' + esc(h.source || '') + '">' +
        '<input type="hidden" data-f="asset_class" value="' + esc(h.asset_class || '') + '">' +
      '</div>' +
      '<button type="button" class="btn-small" data-del="' + i + '">✕ Remove</button>';
    return div;
  }

  function render() {
    var list = document.getElementById('pf-list');
    list.innerHTML = '';
    holdings.forEach(function (h, i) { list.appendChild(holdingRow(h, i)); });
    if (!holdings.length) {
      list.innerHTML = '<p class="hint">No holdings yet — add your first asset below and your book gets valued live, checked against today\'s conditions.</p>';
    } else if (holdings.some(function (h) { return h.source === 'coinbase'; })) {
      var note = document.createElement('p');
      note.className = 'hint';
      note.textContent = 'Avg cost syncs from your Coinbase trade history.';
      list.appendChild(note);
    }
  }

  function readRows(keepAll) {
    var rows = document.querySelectorAll('.pf-row');
    var out = [];
    rows.forEach(function (r) {
      var h = {};
      r.querySelectorAll('input').forEach(function (inp) {
        var f = inp.dataset.f;
        if (!f) return;
        h[f] = inp.type === 'checkbox' ? inp.checked : inp.value;
      });
      h.symbol = String(h.symbol || '').toUpperCase().trim();
      // Keep any row the user has started filling in (never lose an edit);
      // keepAll (used by delete) preserves blank rows so indexes line up.
      if (keepAll || h.symbol || h.units || h.avg_cost || h.manual_price) out.push(h);
    });
    holdings = out;
    return out;
  }

  function save() {
    readRows();
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(holdings));
      var el = document.getElementById('pf-saved');
      if (el) el.textContent = 'Saved ✓ ' + new Date().toLocaleTimeString();
    } catch (e) {}
  }

  function load() {
    try {
      var saved = localStorage.getItem(STORAGE_KEY);
      if (saved) holdings = JSON.parse(saved) || [];
      // Restore staked ETH saved under Coinbase's legacy ETH2 ticker: it has
      // no live price feed, so it looked lost. Normalize to ETH and merge
      // any duplicate ETH rows (units add, staked flag sticks).
      var merged = {}, order = [];
      holdings.forEach(function (h) {
        var sym = String(h.symbol || '').toUpperCase().trim();
        if (sym === 'ETH2') { sym = 'ETH'; h.symbol = 'ETH'; h.staked = true; }
        if (sym && merged[sym]) {
          var m = merged[sym];
          m.units = String((parseFloat(m.units) || 0) + (parseFloat(h.units) || 0));
          if (h.staked) m.staked = true;
          if (!parseFloat(m.avg_cost) && parseFloat(h.avg_cost)) m.avg_cost = h.avg_cost;
          if (!parseFloat(m.manual_price) && parseFloat(h.manual_price)) m.manual_price = h.manual_price;
          if (h.source === 'coinbase') m.source = 'coinbase';
        } else {
          if (sym) merged[sym] = h;
          order.push(h);
        }
      });
      holdings = order;
    } catch (e) { holdings = []; }
  }

  // ---------- Pricing ----------

  // Price resolution: live CoinGecko price first for crypto. A manual price
  // is only the override / only feed for USD, USDC and stocks & ETFs — for
  // crypto it is a sync-time snapshot (Dec 9, 2026 sync stamped the backend
  // spot into manual_price, freezing values vs Coinbase), so it serves only
  // as a fallback when no live price loaded. Then avg cost, stale stand-in.
  function manualWins(h) {
    var sym = String(h.symbol || '').toUpperCase();
    return sym === 'USD' || sym === 'USDC' || h.asset_class === 'stocks_etfs';
  }
  function priceFor(h) {
    var mp = parseFloat(h.manual_price);
    var live = priceMap[String(h.symbol || '').toUpperCase()];
    if (manualWins(h) && mp > 0) return { price: mp, source: 'manual' };
    if (live) return { price: live, source: 'live' };
    if (mp > 0) return { price: mp, source: 'manual' };
    var ac = parseFloat(h.avg_cost);
    if (ac > 0) return { price: ac, source: 'stale' };
    return null;
  }

  // CoinGecko markets, 250/page ordered by market cap — so the FIRST time a
  // symbol appears is its largest-cap coin (wins symbol collisions). Pages
  // load one at a time and stop early once every holding is priced.
  function loadPrices() {
    var needed = {};
    holdings.forEach(function (h) {
      var s = String(h.symbol || '').toUpperCase();
      if (s && !manualWins(h)) needed[s] = true;
    });
    var symbols = Object.keys(needed);
    if (!symbols.length) return Promise.resolve();
    var page = 1;
    function next() {
      if (page > 4 || symbols.every(function (s) { return priceMap[s]; })) return Promise.resolve();
      var url = 'https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd' +
                '&order=market_cap_desc&per_page=250&page=' + page + '&sparkline=false';
      return fetch(url)
        .then(function (r) { if (!r.ok) throw new Error('bad status'); return r.json(); })
        .then(function (coins) {
          (coins || []).forEach(function (c) {
            var s = String(c.symbol || '').toUpperCase();
            if (s && priceMap[s] === undefined && c.current_price) priceMap[s] = c.current_price;
          });
          page++;
          return next();
        })
        .catch(function () { /* keep whatever pages landed; fallbacks cover the rest */ });
    }
    return next();
  }

  // ---------- Regime / framework ----------

  function loadRegime() {
    return fetch('data/latest.json', { cache: 'no-store' })
      .then(function (r) { if (!r.ok) throw new Error('bad status'); return r.json(); })
      .then(function (d) {
        // Unified freshness stamp (engine pull/publish times, ET)
        if (window.nxStampInto) window.nxStampInto(document.getElementById('data-stamp'), d);
        if (d && d.regime && TARGETS[d.regime]) {
          regime = d.regime;
          regimeLabelText = d.regime_label || REGIME_LABELS[d.regime];
          regimeKnown = true;
        }
      })
      .catch(function () { /* keep NEUTRAL fallback + "conditions unknown" wording */ });
  }

  function compute() {
    var t = TARGETS[regime] || TARGETS.NEUTRAL;
    var rows = [];
    holdings.forEach(function (h) {
      var sym = String(h.symbol || '').toUpperCase();
      if (!sym) return;
      var units = parseFloat(h.units) || 0;
      var pf = units > 0 ? priceFor(h) : null;
      var value = pf ? units * pf.price : null;
      rows.push({ sym: sym, units: units, staked: !!h.staked, avgCost: parseFloat(h.avg_cost) || 0,
                  price: pf, value: value, weight: 0 });
    });
    var total = rows.reduce(function (s, r) { return s + (r.value || 0); }, 0);
    rows.forEach(function (r) { r.weight = total > 0 && r.value ? (r.value / total * 100) : 0; });

    var btc = null;
    rows.forEach(function (r) { if (r.sym === 'BTC') btc = r; });
    var btcValue = btc && btc.value ? btc.value : 0;
    var btcWeight = total > 0 ? btcValue / total * 100 : 0;
    var btcGap = Math.max(0, t.btcLow / 100 * total - btcValue);

    // Target scenario: every non-BTC asset trimmed to at most the cap, the
    // freed weight lands in BTC; if BTC still lands under its target floor,
    // alts scale down proportionally until BTC reaches the floor.
    var altRaw = 0;
    var altTarget = {};
    rows.forEach(function (r) {
      if (r.sym === 'BTC' || !r.value) return;
      var w = Math.min(r.weight, t.altCap);
      altTarget[r.sym] = (altTarget[r.sym] || 0) + w;
      altRaw += w;
    });
    var btcTarget;
    var maxAlt = 100 - t.btcLow;
    if (altRaw > maxAlt && altRaw > 0) {
      var scale = maxAlt / altRaw;
      Object.keys(altTarget).forEach(function (k) { altTarget[k] *= scale; });
      btcTarget = t.btcLow;
    } else {
      btcTarget = 100 - altRaw;
    }

    // Unrealized P&L across positions where an avg cost was entered
    var costBasis = 0, pnlValue = 0, hasCost = false;
    rows.forEach(function (r) {
      if (r.avgCost > 0 && r.value != null && r.sym !== 'USD' && r.sym !== 'USDC') {
        hasCost = true;
        costBasis += r.units * r.avgCost;
        pnlValue += r.value;
      }
    });

    return { targets: t, rows: rows, total: total, btc: btc, btcWeight: btcWeight,
             btcGap: btcGap, altTarget: altTarget, btcTarget: btcTarget,
             hasCost: hasCost, costBasis: costBasis,
             pnl: hasCost ? pnlValue - costBasis : 0 };
  }

  function laneFor(r, c) {
    var t = c.targets;
    if (r.value == null) return 'No price yet — type one into Manual price';
    if (r.sym === 'BTC') {
      if (r.weight >= t.btcLow) return '✅ In lane — BTC is at/above the ' + t.btcLow + '% target floor';
      return '⚠️ Below target — model would add ~' + fmtMoney(t.btcLow / 100 * c.total - r.value);
    }
    if (r.staked) return '🔒 Staked — counts in your weights; no trim suggested (unstaking takes days)';
    if (r.weight > t.altCap) {
      return '⚠️ Over its lane — trim ~' + fmtMoney(r.value - t.altCap / 100 * c.total) +
             ' to hit the ' + t.altCap + '% cap';
    }
    return '✅ In lane';
  }

  // ---------- Charts (canvas donuts) ----------

  function drawDonut(canvas, slices, centerTop, centerBottom) {
    if (!canvas) return;
    var ctx = null;
    try { ctx = canvas.getContext('2d'); } catch (e) {}
    if (!ctx) return; // headless / unsupported — legend still carries the numbers
    var dpr = window.devicePixelRatio || 1;
    var size = 220;
    if (canvas.width !== size * dpr) { canvas.width = size * dpr; canvas.height = size * dpr; }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, size, size);
    var cx = size / 2, cy = size / 2, R = 100, r = 62;
    var start = -Math.PI / 2;
    slices.forEach(function (s) {
      var ang = s.weight / 100 * Math.PI * 2;
      if (ang <= 0) return;
      ctx.beginPath();
      ctx.arc(cx, cy, R, start, start + ang);
      ctx.arc(cx, cy, r, start + ang, start, true);
      ctx.closePath();
      ctx.fillStyle = colorFor(s.sym);
      ctx.fill();
      ctx.strokeStyle = '#111827';
      ctx.lineWidth = 2;
      ctx.stroke();
      start += ang;
    });
    ctx.fillStyle = '#ffffff';
    ctx.textAlign = 'center';
    ctx.font = 'bold 19px Arial, sans-serif';
    ctx.fillText(centerTop, cx, cy - 2);
    ctx.fillStyle = '#9ca3af';
    ctx.font = '11px Arial, sans-serif';
    ctx.fillText(centerBottom, cx, cy + 16);
  }

  function legendHtml(slices) {
    return slices.map(function (s) {
      return '<div><span class="pf-dot" style="background:' + colorFor(s.sym) + '"></span>' +
        '<strong>' + esc(s.sym) + '</strong> — ' + fmtPct(s.weight) +
        (s.value != null ? ' (' + fmtMoney(s.value) + ')' : '') + '</div>';
    }).join('');
  }

  function drawBars(canvas, slices) {
    if (!canvas || !slices.length) return;
    var ctx = null;
    try { ctx = canvas.getContext('2d'); } catch (e) {}
    if (!ctx) return;
    var dpr = window.devicePixelRatio || 1;
    var W = 460, rowH = 30, padL = 62, padR = 118, padT = 10, padB = 10;
    var H = slices.length * rowH + padT + padB;
    canvas.width = W * dpr; canvas.height = H * dpr;
    canvas.style.width = W + 'px'; canvas.style.height = H + 'px';
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    var maxW = 1;
    slices.forEach(function (s) { if (s.weight > maxW) maxW = s.weight; });
    ctx.font = '13px system-ui, sans-serif';
    ctx.textBaseline = 'middle';
    slices.forEach(function (s, i) {
      var y = padT + i * rowH, midY = y + rowH / 2;
      ctx.fillStyle = '#9ca3af';
      ctx.textAlign = 'right';
      ctx.fillText(s.sym, padL - 8, midY);
      var bw = Math.max(2, s.weight / maxW * (W - padL - padR));
      ctx.fillStyle = colorFor(s.sym);
      var bh = 16;
      ctx.beginPath();
      if (ctx.roundRect) ctx.roundRect(padL, midY - bh / 2, bw, bh, 4);
      else ctx.rect(padL, midY - bh / 2, bw, bh);
      ctx.fill();
      ctx.fillStyle = '#e5e7eb';
      ctx.textAlign = 'left';
      ctx.fillText(fmtPct(s.weight) + ' · ' + fmtMoney(s.value), padL + bw + 8, midY);
    });
  }

  // ---------- Rendering: summary + pies + table ----------

  function renderAnalysis() {
    var c = compute();
    var summaryEl = document.getElementById('pf-summary');
    var tableEl = document.getElementById('pf-table');
    var chartsEl = document.getElementById('pf-charts');
    var stampEl = document.getElementById('pf-stamp');
    var t = c.targets;

    var priced = c.rows.filter(function (r) { return r.value != null && r.value > 0; });
    if (!c.rows.length || !priced.length) {
      summaryEl.innerHTML = '<p class="hint">' + (c.rows.length
        ? 'Add units (and a manual price for anything CoinGecko doesn\'t carry) to see your book valued and checked.'
        : 'No holdings yet — add your first asset below to see your book valued live and checked against today\'s conditions.') + '</p>';
      tableEl.innerHTML = '<p class="hint">Nothing to value yet.</p>';
      chartsEl.style.display = 'none';
      stampEl.textContent = '';
      return;
    }

    // Summary sentence
    var opener = regimeKnown ? regimeLabelText + '.'
                             : 'Conditions unknown — showing mixed-condition targets.';
    var sentence = opener + ' Your book: BTC ' + fmtPct(c.btcWeight) +
      ' (target ' + t.btcLow + '–' + t.btcHigh + '%).';
    sentence += c.btcGap > 0
      ? ' To match today\'s conditions, the framework would move ~' + fmtMoney(c.btcGap) + ' into BTC.'
      : ' Your BTC weight is inside today\'s target range.';

    var pnlHtml = '';
    if (c.hasCost && c.costBasis > 0) {
      var pct = c.pnl / c.costBasis * 100;
      var cls = c.pnl >= 0 ? 'up' : 'down';
      var sign = c.pnl >= 0 ? '+' : '−';
      pnlHtml = '<div>Unrealized P&amp;L: <span class="change ' + cls + '">' + sign + fmtMoney(Math.abs(c.pnl)) +
        ' (' + sign + fmtPct(Math.abs(pct)) + ')</span>' +
        ' <span class="hint">on positions with a cost entered</span></div>';
    }

    var biggest = priced.slice().sort(function (a, b) { return b.value - a.value; })[0];
    summaryEl.innerHTML =
      '<div class="result-hero">' +
      '<div><span class="big">' + fmtMoney(c.total) + '</span></div>' +
      '<div>total value</div>' +
      '<div style="margin-top:10px"><strong>Biggest holding:</strong> ' + esc(biggest.sym) + ' ' + fmtMoney(biggest.value) + ' (' + fmtPct(biggest.weight) + ')</div>' +
      '<div style="margin-top:8px"><strong>What today suggests:</strong> ' + esc(sentence) + '</div>' +
      pnlHtml +
      '<div class="hint" style="margin-top:10px">Plain check: BTC target ' + t.btcLow + '–' + t.btcHigh +
      '% · no single other asset over ' + t.altCap + '% · staked positions count in weights but are never flagged to trim.</div>' +
      '</div>';

    // Holdings table
    var html = '<table class="report-table"><tr><th>Asset</th><th>Price</th><th>Units</th><th>Value</th><th>Weight</th><th>Lane</th></tr>';
    c.rows.forEach(function (r) {
      var priceTxt = r.price ? fmtPrice(r.price.price) +
        (r.price.source === 'manual' ? ' <span class="hint">(manual)</span>'
          : r.price.source === 'stale' ? ' <span class="hint">(using avg cost)</span>' : '') : '—';
      html += '<tr><td><strong>' + esc(r.sym) + '</strong>' +
        (r.staked ? ' <span class="asset-badge badge-crypto">staked</span>' : '') + '</td>' +
        '<td>' + priceTxt + '</td>' +
        '<td>' + (r.units ? r.units.toLocaleString('en-US', { maximumFractionDigits: 8 }) : '—') + '</td>' +
        '<td>' + (r.value != null ? fmtMoney(r.value) : '—') + '</td>' +
        '<td>' + (r.value != null ? fmtPct(r.weight) : '—') + '</td>' +
        '<td>' + laneFor(r, c) + '</td></tr>';
    });
    tableEl.innerHTML = html + '</table>';

    // Pies: what you have now vs the framework scenario for today
    var nowSlices = priced.slice().sort(function (a, b) { return b.weight - a.weight; })
      .map(function (r) { return { sym: r.sym, weight: r.weight, value: r.value }; });
    var targetSlices = [];
    if (c.btcTarget > 0) targetSlices.push({ sym: 'BTC', weight: c.btcTarget, value: c.btcTarget / 100 * c.total });
    Object.keys(c.altTarget).forEach(function (sym) {
      if (c.altTarget[sym] > 0.05) targetSlices.push({ sym: sym, weight: c.altTarget[sym], value: c.altTarget[sym] / 100 * c.total });
    });
    targetSlices.sort(function (a, b) { return b.weight - a.weight; });

    chartsEl.style.display = '';
    drawDonut(document.getElementById('pf-pie-now'), nowSlices, fmtMoney(c.total), 'what you have');
    drawDonut(document.getElementById('pf-pie-target'), targetSlices, 'BTC ' + fmtPct(c.btcTarget), 'today suggests');
    drawBars(document.getElementById('pf-bars'), nowSlices);
    document.getElementById('pf-legend-now').innerHTML = legendHtml(nowSlices);
    document.getElementById('pf-legend-target').innerHTML = legendHtml(targetSlices);

    var anyLive = c.rows.some(function (r) { return r.price && r.price.source === 'live'; });
    stampEl.textContent = (anyLive ? 'Prices checked live' : 'No live prices loaded — manual/cost prices shown') +
      ' · conditions from NexIntel · ' + new Date().toLocaleTimeString();
  }

  // ---------- Events (debt.js pattern: debounced autosave on every edit) ----------

  var saveTimer = null;
  function onEdit() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(function () { save(); renderAnalysis(); }, 400);
  }
  document.getElementById('pf-list').addEventListener('input', onEdit);
  document.getElementById('pf-list').addEventListener('change', function () { save(); renderAnalysis(); });

  document.getElementById('pf-list').addEventListener('click', function (e) {
    var btn = e.target && e.target.closest ? e.target.closest('[data-del]') : null;
    if (btn) {
      readRows(true);
      holdings.splice(parseInt(btn.getAttribute('data-del'), 10), 1);
      render();   // rebuild the DOM from the spliced holdings FIRST —
      save();     // save() re-reads the DOM, so it must run after render()
      renderAnalysis();
      loadPrices().then(renderAnalysis);
    }
  });

  document.getElementById('pf-add').addEventListener('click', function () {
    readRows();
    holdings.push({ symbol: '', units: '', avg_cost: '', manual_price: '', staked: false });
    render();
    save();
  });

  // Tap-to-sort: order holdings by current value. Tapping again flips direction.
  var sortDesc = true;
  function holdingValue(h) {
    var sym = String(h.symbol || '').toUpperCase().trim();
    if (!sym) return -1; // blank rows sink to the bottom
    var units = parseFloat(h.units) || 0;
    try {
      var pf = priceFor(h);
      return pf ? units * pf.price : 0;
    } catch (err) { return 0; }
  }
  document.getElementById('pf-sort').addEventListener('click', function () {
    readRows(true);
    holdings.sort(function (a, b) {
      var va = holdingValue(a), vb = holdingValue(b);
      return sortDesc ? vb - va : va - vb;
    });
    sortDesc = !sortDesc;
    document.getElementById('pf-sort').textContent = sortDesc ? 'Sort by value ↓' : 'Sort by value ↑';
    render();   // rebuild the DOM from the sorted holdings FIRST —
    save();     // save() re-reads the DOM, so it must run after render()
    renderAnalysis();
  });

  // One-tap cleanup: remove every row currently worth less than $1.
  // Rows with no price yet are kept (never nuke something unpriced).
  document.getElementById('pf-clear-dust').addEventListener('click', function () {
    readRows(true);
    var kept = [];
    holdings.forEach(function (h) {
      var sym = String(h.symbol || '').toUpperCase().trim();
      var units = parseFloat(h.units) || 0;
      if (!sym || units <= 0) { kept.push(h); return; }
      var pf = null;
      try { pf = priceFor(h); } catch (err) { pf = null; }
      var value = pf ? units * pf.price : null;
      if (value == null || value >= 1) kept.push(h);
    });
    holdings = kept;
    render();   // rebuild the DOM from the filtered holdings FIRST —
    save();     // save() re-reads the DOM, so it must run after render()
    renderAnalysis();
    loadPrices().then(renderAnalysis);
  });

  // ---------- Coinbase sync hook (used by coinbase-link.js) ----------
  // Merges backend-normalized positions [{symbol, units, price_usd, staked}]
  // into the on-device holdings: existing rows keep their avg cost, units are
  // replaced with the synced balance, rows are marked source='coinbase'.
  // USD cash gets its manual price set to $1 (it has no CoinGecko feed);
  // everything else keeps valuing off the live feed as before.
  window.OmniPortfolioSync = {
    applyCoinbase: function (positions) {
      readRows();  // fold in-progress edits into `holdings` first
      var bySym = {};
      holdings.forEach(function (h, i) {
        var s = String(h.symbol || '').toUpperCase();
        if (s && bySym[s] === undefined) bySym[s] = i;
      });
      var applied = 0;
      var seen = {};
      var appliedUnits = {};
      (positions || []).forEach(function (p) {
        var sym = String(p.symbol || '').toUpperCase();
        if (sym === 'ETH2') { sym = 'ETH'; p = Object.assign({}, p, { staked: true }); }
        if (!sym) return;
        seen[sym] = true;
        // Same symbol twice in one payload (ETH + ETH2): units add, the
        // second row must not overwrite the first.
        appliedUnits[sym] = (appliedUnits[sym] || 0) + (parseFloat(p.units) || 0);
        p = Object.assign({}, p, { units: appliedUnits[sym] });
        if (bySym[sym] !== undefined) {
          var h = holdings[bySym[sym]];
          h.units = String(p.units);
          if (p.staked) h.staked = true;
          h.source = 'coinbase';
          if (p.asset_class) h.asset_class = p.asset_class;
          // Sync wins: fills-derived cost basis is the user's actual trade
          // history; a stale hand-typed number is never better.
          // No fills-derived basis = no basis. Clear any stale hand-typed
          // avg cost rather than valuing P&L against a pre-sale number.
          h.avg_cost = (p.avg_cost_usd != null && p.avg_cost_usd !== '') ? String(p.avg_cost_usd) : '';
          if (p.price_usd) h.manual_price = String(p.price_usd); else if (sym === 'USDC') h.manual_price = '1';
        } else {
          holdings.push({
            symbol: sym, units: String(p.units),
            avg_cost: (p.avg_cost_usd != null && p.avg_cost_usd !== '') ? String(p.avg_cost_usd) : '',
            manual_price: p.price_usd ? String(p.price_usd) : (sym === 'USDC' ? '1' : ''),
            staked: !!p.staked, source: 'coinbase', asset_class: p.asset_class || 'crypto'
          });
          bySym[sym] = holdings.length - 1;
        }
        applied++;
      });
      // Coinbase drops zero/dust balances from the sync payload. A coin that
      // was synced before but is absent now was sold or emptied — zero it so
      // the page does not keep showing a position that no longer exists.
      holdings.forEach(function (h) {
        var sym = String(h.symbol || '').toUpperCase();
        if (h.source === 'coinbase' && sym && !seen[sym]) h.units = '0';
      });
      render();  // rebuild the DOM from merged holdings FIRST — save() reads the DOM
      save();
      renderAnalysis();
      loadPrices().then(renderAnalysis);
      return applied;
    }
  };

  // ---------- Init ----------

  load();
  render();
  renderAnalysis();              // instant paint from manual/cost prices
  loadRegime().then(renderAnalysis);
  loadPrices().then(renderAnalysis);
})();
