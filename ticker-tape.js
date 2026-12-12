// OmniSight ticker tape — Loop 7
// Scrolling Coinbase live ticker (Coinbase Exchange public stats, no key).

(function () {
  'use strict';

  var MAX_ITEMS = 30;

  function fmt(n) {
    if (n >= 1000) return '$' + n.toLocaleString('en-US', { maximumFractionDigits: 0 });
    if (n >= 1) return '$' + n.toLocaleString('en-US', { maximumFractionDigits: 2 });
    if (n >= 0.01) return '$' + n.toFixed(4);
    return '$' + n.toPrecision(3);
  }

  function coinbaseRows(stats) {
    return Object.keys(stats || {}).filter(function (id) { return /-USD$/.test(id); }).map(function (id) {
      var st = stats[id] && stats[id].stats_24hour;
      if (!st) return null;
      var last = parseFloat(st.last), open = parseFloat(st.open), vol = parseFloat(st.volume);
      if (!(last > 0) || !(open > 0)) return null;
      return { symbol: id.replace('-USD', ''), price: last, chg: ((last - open) / open) * 100, dollarVolume: last * (vol || 0) };
    }).filter(function (x) { return x; }).sort(function (a, b) { return b.dollarVolume - a.dollarVolume; }).slice(0, MAX_ITEMS);
  }

  // Freshness: a failed 60s refresh used to be swallowed silently, so
  // the tape kept scrolling prices that could be hours old with nothing
  // saying so. One missed refresh is a blip — keep showing. Two in a
  // row (>2 min since the last good fetch) hides the tape, same as a
  // failed first load: no price shown beats a stale price shown as live.
  var lastGood = 0;

  function render(prices) {
    var tape = document.getElementById('ticker-tape');
    if (!tape) return;
    lastGood = Date.now();
    tape.style.display = '';
    var items = coinbaseRows(prices).map(function (c) {
      var cls = c.chg >= 0 ? 'up' : 'down';
      return '<span class="ticker-item"><strong>' + c.symbol + '</strong> ' + fmt(c.price) +
        ' <span class="' + cls + '">' + (c.chg >= 0 ? '+' : '') + c.chg.toFixed(2) + '%</span></span>';
    }).join('<span class="ticker-sep">·</span>');
    if (!items) { tape.style.display = 'none'; return; }
    // duplicate for seamless loop
    tape.innerHTML = '<div class="ticker-track">' + items +
      '<span class="ticker-sep">·</span>' + items + '</div>';
  }

  function init() {
    fetch('https://api.exchange.coinbase.com/products/stats')
      .then(function (r) { if (!r.ok) throw new Error(); return r.json(); })
      .then(render)
      .catch(function () {
        var tape = document.getElementById('ticker-tape');
        if (tape) tape.style.display = 'none';
      });
    // refresh every 60s
    setInterval(function () {
      fetch('https://api.exchange.coinbase.com/products/stats')
        .then(function (r) { if (!r.ok) throw new Error(); return r.json(); })
        .then(render)
        .catch(function () {
          var tape = document.getElementById('ticker-tape');
          if (tape && lastGood && Date.now() - lastGood > 120000) tape.style.display = 'none';
        });
    }, 60000);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();

// OmniSight picks tape — rolls on every page under the price tape.
// Leads with 🎯 Today's Verdicts (the same gates as the Picks page:
// intraday LONG >= 60, or swing long >= 60 with >= 4/5 timeframes
// agreeing, or a planned mover still climbing; news-flagged assets can
// never be a BUY), then the top swing longs/shorts. Every item says
// where it trades (Coinbase / Crypto.com / Schwab / not on your
// exchanges) and exit times render in ET. Levels print only when sane
// (target > entry > stop > 0) — a bad level is omitted, never shown.

(function () {
  'use strict';

  function fmtPrice(n) {
    if (n == null || isNaN(n)) return '—';
    if (n >= 1000) return '$' + n.toLocaleString('en-US', { maximumFractionDigits: 0 });
    if (n >= 1) return '$' + n.toFixed(2);
    if (n >= 0.1) return '$' + n.toFixed(3);
    if (n >= 0.01) return '$' + n.toFixed(4);
    return '$' + n.toPrecision(3);
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function fmtClockET(v) {
    if (!v) return v;
    var s = String(v);
    if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return s;
    var d = null;
    var m = s.match(/^(\d{1,2}):(\d{2})\s*UTC$/i);
    if (m) {
      d = new Date();
      d.setUTCHours(parseInt(m[1], 10), parseInt(m[2], 10), 0, 0);
    } else {
      var t = Date.parse(s);
      if (!isNaN(t)) d = new Date(t);
    }
    if (!d) return s;
    try {
      return new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', hour: 'numeric', minute: '2-digit' }).format(d) + ' ET';
    } catch (e) { return s; }
  }

  function venue(p) {
    if (((p && p['class']) || '').toLowerCase() === 'equity') return 'Schwab';
    var tr = (p && p.tradable) || [];
    var cb = tr.indexOf('coinbase') > -1, cdc = tr.indexOf('cryptocom') > -1;
    if (cb && cdc) return 'Coinbase ✓ · Crypto.com ✓';
    if (cb) return 'Coinbase ✓';
    if (cdc) return 'Crypto.com only';
    return 'Not on your exchanges';
  }

  function tfAgree(p) {
    var v = p && p.tf_align;
    if (v === null || v === undefined || v === '') return null;
    if (typeof v === 'number') return v <= 1 ? Math.round(v * 5) : Math.round(v);
    var m = String(v).match(/(\d+)\s*\/\s*5/) || String(v).match(/(\d+)\s+of\s+5/i);
    return m ? parseInt(m[1], 10) : null;
  }

  // Mirror of picks.js isTradable: equities trade via Schwab; crypto
  // needs a Coinbase/Crypto.com listing. A BUY verdict fires only for
  // something Nic can actually buy.
  function isTradable(p) {
    var cls = ((p && p['class']) || '').toLowerCase();
    if (cls === 'equity') return true;
    if (cls === 'crypto' || (p && p.info_url && p.info_url.indexOf('coingecko') > -1)) {
      return ((p && p.tradable) || []).length > 0;
    }
    return true;
  }


  // Mover BUY gate (Nic Dec 12 2026, PONS fake-out) — mirror of
  // Scripts/mover_gate.py. Old gate (plan+tradable+1h>0+24h>=15)
  // alerted PONS at entry .1564/stop .153707 with live .1494.
  // Now also: fresh-price recheck (live >= stop AND live >= entry*0.98,
  // missing live fails closed) AND coil/trap context (coiled /
  // balance_score >= 0.70 / coil_plan) — no coil = shadow-only, no
  // chase (Dec 11 playbook). Engine-stamped mover_gate wins if present.
  function moverGateOk(m) {
    if (!m || !m.plan || !isTradable(m)) return false;
    if (!((m.chg_1h || 0) > 0 && (m.chg_24h || 0) >= 15)) return false;
    if (m.mover_gate) return m.mover_gate.alert === true;
    var live = (m.live_price != null ? m.live_price : m.price);
    if (!(live > 0) || live < m.plan.stop_loss || live < m.plan.entry * 0.98) return false;
    return !!(m.coiled || m.coil || m.coil_plan ||
      (m.balance_score != null && m.balance_score >= 0.70));
  }

  // Coil-first BUY gate (Nic Dec 12 2026 rebuild) — mirror of
  // Scripts/coil_gate.py. BUY only from coil/trap setups: coil
  // context (coiled / balance>=0.70 / coil_plan) + playbook levels
  // (stop<entry<target) + fresh price (live>=stop, not chased >2%
  // past entry, immediate plans within 2% below entry). Movers and
  // signals are shadow-only ALWAYS. Engine-stamped coil_gate wins.
  function coilGateOk(c, source) {
    if (!c) return false;
    if (source === 'mover' || source === 'signal' || source === 'futures') return false;
    if (c.coil_gate) return c.coil_gate.alert === true;
    if (c.news_flag) return false;
    var coil = !!(c.coiled || c.coil || c.coil_plan ||
      (c.balance_score != null && c.balance_score >= 0.70));
    if (!coil) return false;
    var plan = c.coil_plan || c.plan || null;
    if (!plan && c.thesis && c.thesis.take_profit != null) {
      plan = { entry: c.thesis.entry || c.price,
               take_profit: c.thesis.take_profit,
               stop_loss: c.thesis.stop_loss };
    }
    if (!plan) return false;
    var e = plan.entry || plan.entry_trigger || plan.trigger_price;
    var tp = plan.take_profit || plan.target;
    var sl = plan.stop_loss || plan.stop;
    if (!(sl > 0 && e > sl && tp > e)) return false;
    var live = (c.live_price != null ? c.live_price :
                (c.price != null ? c.price : c.last));
    if (!(live > 0) || live < sl || live > e * 1.02) return false;
    var trigger = plan.trigger_price ||
      (plan.playbook && plan.playbook.trap_trigger);
    var immediate = String(plan.order_type || '').toUpperCase() === 'IMMEDIATE';
    if ((immediate || !trigger) && live < e * 0.98) return false;
    return true;
  }

  // Mirror of the Picks page verdict gates (picks.js computeVerdicts).
  function computeVerdicts(swing, intra) {
    swing = swing || {}; intra = intra || {};
    var seen = {}, buys = [], watching = [];
    var newsFlagged = {};
    (swing.longs || []).concat(swing.shorts || []).forEach(function (p) {
      if (p.news_flag) newsFlagged[p.asset] = p;
    });
    function push(list, v) { if (!seen[v.asset]) { seen[v.asset] = 1; list.push(v); } }
    // The 60% buy bar reads RAW confidence (Nic 2026-11-05): the bar is
    // the raw model claim and the calibrated number is display-only.
    // conf_raw is set on every swing pick; intraday picks carry no
    // conf_raw (their confidence IS raw), so fall back to confidence.
    function barConf(p) { return (p.conf_raw !== undefined && p.conf_raw !== null) ? p.conf_raw : (p.confidence || 0); }
    (intra.longs || []).filter(function (s) { return !s.direction || s.direction === 'LONG'; }).forEach(function (s) {
      // Coil-first: signals shadow-only, never BUY (Dec 12).
      if (false && barConf(s) >= 60 && isTradable(s) && !newsFlagged[s.asset]) {
        var t = s.thesis || {};
        push(buys, { asset: s.asset, name: s.name, 'class': s['class'], tradable: s.tradable,
          plan: t.entry !== undefined ? { entry: t.entry, take_profit: t.take_profit, stop_loss: t.stop_loss, exit_by: t.exit_by } : null });
      }
    });
    (swing.longs || []).forEach(function (p) {
      var agree = tfAgree(p);
      if (barConf(p) >= 60 && agree !== null && agree >= 4 && isTradable(p) && !newsFlagged[p.asset] && coilGateOk(p, 'swing')) {
        var t = p.thesis || {};
        push(buys, { asset: p.asset, name: p.name, 'class': p['class'], tradable: p.tradable,
          plan: { entry: p.price, take_profit: t.take_profit, stop_loss: t.stop_loss, exit_by: t.projected_exit } });
      }
    });
    // Movers shadow-only always. Coil/accum/stock/commodity coil
    // setups are the BUY lane (coil-first, Dec 12).
    (intra.coils || []).forEach(function (co) {
      if (isTradable(co) && !newsFlagged[co.asset] && coilGateOk(co, 'coil')) {
        push(buys, { asset: co.asset, name: co.name, 'class': co['class'], tradable: co.tradable, plan: co.coil_plan || co.plan });
      }
    });
    (intra.accum || []).forEach(function (a) {
      if (isTradable(a) && !newsFlagged[a.asset] && coilGateOk(a, 'accum')) {
        push(buys, { asset: a.asset, name: a.name, 'class': a['class'], tradable: a.tradable, plan: a.coil_plan || a.plan });
      }
    });
    [['stock', intra.stock_longs], ['commodity', intra.commodity_longs]].forEach(function (pair) {
      (pair[1] || []).forEach(function (s2) {
        if (!newsFlagged[s2.asset] && coilGateOk(s2, pair[0])) {
          push(buys, { asset: s2.asset, name: s2.name, 'class': s2['class'], tradable: s2.tradable, plan: s2.plan });
        }
      });
    });
    // News-flagged assets are never displayed (Nic's request, 2026-10-22):
    // mark them seen so the WATCHING list and the top-longs/shorts tail
    // below skip them too — no AVOID segment anywhere.
    Object.keys(newsFlagged).forEach(function (a) { seen[a] = 1; });
    var closest = null;
    if (!buys.length) {
      var cands = [];
      (swing.longs || []).forEach(function (p) {
        if (!newsFlagged[p.asset] && !seen[p.asset]) cands.push({ p: p, conf: barConf(p) });
      });
      (intra.longs || []).forEach(function (s) {
        if (!newsFlagged[s.asset] && !seen[s.asset]) cands.push({ p: s, conf: barConf(s) });
      });
      cands.sort(function (a, b) { return b.conf - a.conf; });
      if (cands.length) { closest = cands[0]; seen[closest.p.asset] = 1; }
    }
    (intra.watch || []).concat(intra.accum || []).forEach(function (m) {
      if (watching.length >= 2) return;
      push(watching, { asset: m.asset, name: m.name, 'class': m['class'], tradable: m.tradable, plan: m.plan || null });
    });
    return { buys: buys, closest: closest, watching: watching, seen: seen };
  }

  function planText(plan) {
    if (!plan) return '';
    var e = plan.entry, tp = plan.take_profit, sl = plan.stop_loss;
    if (!(tp > e && e > sl && sl > 0)) return '';
    var s = 'Buy ~' + fmtPrice(e) + ' · Sell ' + fmtPrice(tp) + ' · Stop ' + fmtPrice(sl);
    if (plan.exit_by) s += ' · Out by ' + fmtClockET(plan.exit_by);
    return s;
  }

  function pickItem(p, dir) {
    var t = p.thesis || {};
    var price = p.price, tp = t.take_profit, sl = t.stop_loss;
    var levels = '';
    if (dir === 'LONG' && tp > price && price > sl && sl > 0) {
      levels = ' · Target ' + fmtPrice(tp) + ' · Stop ' + fmtPrice(sl);
    } else if (dir === 'SHORT' && sl > price && price > tp && tp > 0) {
      levels = ' · Target ' + fmtPrice(tp) + ' · Stop ' + fmtPrice(sl);
    }
    var cls = dir === 'LONG' ? 'long' : 'short';
    var arrow = dir === 'LONG' ? '▲' : '▼';
    return '<span class="ticker-item"><span class="' + cls + '">' + arrow + ' ' + dir + '</span> <strong>' +
      esc(p.asset) + '</strong> (' + esc(p.name || '') + ') ' + Math.round(p.confidence || 0) + '% · ' +
      fmtPrice(price) + levels + ' · ' + venue(p) + '</span>';
  }

  // Freshness: the buys are only as fresh as the data files. Show the data
  // age in the header so stale picks are never read as live (never surface
  // old data as current).
  function dataAgeText(intra, swing) {
    var gen = null;
    [intra, swing].forEach(function (d) {
      var t = d && d.generated ? Date.parse(d.generated) : NaN;
      if (!isNaN(t) && (gen === null || t > gen)) gen = t;
    });
    if (gen === null) return '';
    var mins = Math.round((Date.now() - gen) / 60000);
    var timeET = '';
    try {
      timeET = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', hour: 'numeric', minute: '2-digit' }).format(new Date(gen));
    } catch (e) { timeET = ''; }
    if (mins >= 60) {
      var h = Math.floor(mins / 60);
      return ' · ⚠ Data ' + h + 'h ' + (mins % 60) + 'm old (as of ' + timeET + ' ET)';
    }
    return ' · Updated ' + timeET + ' ET';
  }

  function render(swing, intra) {
    var tape = document.getElementById('picks-tape');
    if (!tape) return;
    if (!swing) { tape.style.display = 'none'; return; }
    var v = computeVerdicts(swing, intra);
    var items = [];
    var head = '🎯 <strong>PICKS</strong> ' + esc(swing.regime_label || '');
    if (swing.protect_call) head += ' · ' + esc(swing.protect_call);
    else if (!v.buys.length && !v.closest) head += ' · No buy right now';
    head += dataAgeText(intra, swing);
    items.push('<span class="ticker-item">' + head + '</span>');
    v.buys.slice(0, 6).forEach(function (b) {
      var pt = planText(b.plan);
      items.push('<span class="ticker-item">🎯 <span class="long">BUY</span> <strong>' + esc(b.asset) + '</strong>' +
        (pt ? ' · ' + pt : '') + ' · ' + venue(b) + '</span>');
    });
    if (v.closest) {
      items.push('<span class="ticker-item">🎯 CLOSEST TO A BUY: <strong>' + esc(v.closest.p.asset) + '</strong> ' +
        Math.round(v.closest.conf) + '% · ' + venue(v.closest.p) + '</span>');
    }
    v.watching.forEach(function (w) {
      var pt = planText(w.plan);
      items.push('<span class="ticker-item">👀 WATCHING <strong>' + esc(w.asset) + '</strong>' +
        (pt ? ' · ' + pt : '') + ' · ' + venue(w) + '</span>');
    });
    var longs = (swing.longs || []).slice().sort(function (a, b) { return (b.confidence || 0) - (a.confidence || 0); }).slice(0, 4);
    var shorts = (swing.shorts || []).slice().sort(function (a, b) { return (b.confidence || 0) - (a.confidence || 0); }).slice(0, 4);
    longs.forEach(function (p) { if (!v.seen[p.asset]) items.push(pickItem(p, 'LONG')); });
    shorts.forEach(function (p) { if (!v.seen[p.asset]) items.push(pickItem(p, 'SHORT')); });
    items.push('<span class="ticker-item"><a href="picks.html">See all picks →</a></span>');
    var joined = items.join('<span class="ticker-sep">·</span>');
    tape.innerHTML = '<div class="ticker-track">' + joined + '<span class="ticker-sep">·</span>' + joined + '</div>';
  }

  function load() {
    var gotSwing = null, gotIntra = null, done = 0;
    function finish() { if (++done === 2) render(gotSwing, gotIntra); }
    fetch('data/latest.json', { cache: 'no-store' })
      .then(function (r) { if (!r.ok) throw new Error(); return r.json(); })
      .then(function (d) { gotSwing = d; })
      .catch(function () {})
      .then(finish);
    fetch('data/intraday.json', { cache: 'no-store' })
      .then(function (r) { if (!r.ok) throw new Error(); return r.json(); })
      .then(function (d) { gotIntra = d; })
      .catch(function () {})
      .then(finish);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', load);
  } else {
    load();
  }
  setInterval(load, 60000);
})();
