// OmniSight live alerts — Loop 3
// Generates real alerts from live market data (CoinGecko + Fear & Greed).
// Replaces the hardcoded placeholder alerts; engine filter actually filters.

(function () {
  'use strict';

  var COINS = {
    bitcoin:  { symbol: 'BTC', engine: 'Crypto Pulse' },
    ethereum: { symbol: 'ETH', engine: 'Crypto Pulse' },
    solana:   { symbol: 'SOL', engine: 'Chain Signal' },
    ripple:   { symbol: 'XRP', engine: 'Chain Signal' }
  };

  var ENGINE_NAMES = ['NexIntel', 'Contract Intel', 'Liquidity Engine', 'Crypto Pulse', 'Commerce Radar', 'Macro Scope', 'Chain Signal'];
  var engineContext = { latest: {}, prices: {}, greed: null };

  function pctChange(prices, id) {
    var d = prices && prices[id];
    return d && typeof d.usd_24h_change === 'number' ? d.usd_24h_change : null;
  }

  function engineStatus(name) {
    var latest = engineContext.latest || {};
    var prices = engineContext.prices || {};
    var greed = engineContext.greed;
    if (name === 'NexIntel') {
      if (latest.protect_call) return 'Firing — PROTECT is active. No new buys until conditions favor buying again.';
      var top = latest.longs && latest.longs[0];
      return top ? 'Online — top long ' + top.asset + ' at ' + top.confidence + '%. No buy call unless the full gate clears.' : 'Online — engine feed read. No decision alert right now.';
    }
    if (name === 'Contract Intel') {
      var tw = latest.contracts_ticker_watch || [];
      var fresh = tw.filter(function (c) { return c.status === 'NEW'; }).length;
      return tw.length ? 'Online — ' + tw.length + ' ticker contract(s) read, ' + fresh + ' new. Contract wins are decision inputs; buy only if the full gate clears.' : 'Online — contract feed read. No new ticker contract win right now.';
    }
    if (name === 'Liquidity Engine') {
      var macro = latest.macro || {};
      return (macro.cpi || macro.gdp || macro.m2) ? 'Online — macro/liquidity feed read. No liquidity decision alert right now.' : 'Standby — no liquidity trigger in the current feed.';
    }
    if (name === 'Crypto Pulse') {
      var btc = pctChange(prices, 'bitcoin'), eth = pctChange(prices, 'ethereum');
      return 'Online — BTC ' + (btc === null ? 'n/a' : btc.toFixed(2) + '%') + ', ETH ' + (eth === null ? 'n/a' : eth.toFixed(2) + '%') + ' in 24h. Alerts fire at ±5%.';
    }
    if (name === 'Commerce Radar') return 'Standby — no free retail-demand data source connected yet.';
    if (name === 'Macro Scope') return 'Online — Fear & Greed ' + (greed === null ? 'n/a' : greed) + '; conditions favor buying ' + (latest.buy_pct == null ? 'n/a' : latest.buy_pct + '%') + '.';
    if (name === 'Chain Signal') {
      var sol = pctChange(prices, 'solana'), xrp = pctChange(prices, 'ripple');
      return 'Online — SOL ' + (sol === null ? 'n/a' : sol.toFixed(2) + '%') + ', XRP ' + (xrp === null ? 'n/a' : xrp.toFixed(2) + '%') + ' in 24h. Alerts fire at ±5%.';
    }
    return 'Online — no decision alert right now.';
  }

  function fmt(n) {
    if (n >= 1000) return '$' + n.toLocaleString('en-US', { maximumFractionDigits: 0 });
    return '$' + n.toLocaleString('en-US', { maximumFractionDigits: 2 });
  }

  function stamp() {
    return new Date().toLocaleString('en-US', {
      year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', hour12: false
    });
  }

  // Build alert objects from live data
  function buildAlerts(prices, greed) {
    var alerts = [];
    var now = stamp();

    Object.keys(COINS).forEach(function (id) {
      var d = prices[id];
      if (!d) return;
      var chg = d.usd_24h_change || 0;
      var meta = COINS[id];
      if (chg >= 5) {
        alerts.push({
          type: 'buy', engine: meta.engine, asset: meta.symbol,
          title: meta.symbol + ' Momentum Surge',
          confidence: Math.min(95, 65 + Math.round(chg * 3)),
          body: meta.symbol + ' up ' + chg.toFixed(2) + '% in 24h to ' + fmt(d.usd) + '. Momentum building.',
          time: now
        });
      } else if (chg <= -5) {
        alerts.push({
          type: 'sell', engine: meta.engine, asset: meta.symbol,
          title: meta.symbol + ' Drawdown Alert',
          confidence: Math.min(95, 65 + Math.round(Math.abs(chg) * 3)),
          body: meta.symbol + ' down ' + Math.abs(chg).toFixed(2) + '% in 24h to ' + fmt(d.usd) + '. Downside pressure.',
          time: now
        });
      }
    });

    if (greed !== null) {
      if (greed <= 25) {
        alerts.push({
          type: 'buy', engine: 'Macro Scope', asset: 'MARKET',
          title: 'Extreme Fear Reading',
          confidence: 82,
          body: 'Fear & Greed at ' + greed + ' — extreme fear. Historically a contrarian entry zone.',
          time: now
        });
      } else if (greed >= 75) {
        alerts.push({
          type: 'hold', engine: 'Macro Scope', asset: 'MARKET',
          title: 'Extreme Greed Warning',
          confidence: 78,
          body: 'Fear & Greed at ' + greed + ' — extreme greed. Consider trimming into strength.',
          time: now
        });
      }
    }

    return alerts;
  }

  function alertGroup(a) {
    if (a.title.indexOf('Protect capital') > -1 || a.type === 'sell') return 'attention';
    if (a.stale && (a.type === 'buy' || a.type === 'sell')) return 'attention';
    return 'watch';
  }

  function feedFreshnessText() {
    var generated = engineContext.latest && engineContext.latest.generated;
    if (!generated) return 'Feed time not shown — treat alerts as watch only.';
    var t = new Date(generated).getTime();
    if (isNaN(t)) return 'Feed time not readable — treat alerts as watch only.';
    var mins = Math.max(0, Math.round((Date.now() - t) / 60000));
    if (mins <= 60) return 'Feed is fresh (' + mins + ' min old).';
    return 'Feed is ' + mins + ' min old — treat prices as watch only until it refreshes.';
  }

  function makeSection(title, count, open) {
    var sec = document.createElement('details');
    sec.className = 'pick-dropdown alert-section';
    if (open) sec.open = true;
    var sum = document.createElement('summary');
    sum.textContent = title + ' (' + count + ')';
    sec.appendChild(sum);
    var body = document.createElement('div');
    body.className = 'alert-section-body';
    sec.appendChild(body);
    return { section: sec, body: body };
  }

  function render(alerts) {
    var feed = document.querySelector('.alert-feed');
    if (!feed) return;

    // Apply engine toggles + confidence threshold from the engines page (Loop 4)
    var cfg = window.OmniSightConfig ? window.OmniSightConfig.load()
                                     : { engines: {}, minConfidence: 0 };
    var visible = alerts.filter(function (a) {
      var engines = a.engines || [a.engine];
      if (cfg.engines && !engines.some(function (e) { return cfg.engines[e] !== false; })) return false;
      return a.confidence >= (cfg.minConfidence || 0);
    });

    // Sort by engine priority from the profile page (Loop 6)
    if (window.OmniSightProfile) {
      var prio = window.OmniSightProfile.load().priority || [];
      visible.sort(function (a, b) {
        var ia = prio.indexOf(a.engine), ib = prio.indexOf(b.engine);
        if (ia < 0) ia = 99; if (ib < 0) ib = 99;
        return ia - ib;
      });
    }

    feed.innerHTML = '';
    var attention = visible.filter(function (a) { return alertGroup(a) === 'attention'; });
    var watch = visible.filter(function (a) { return alertGroup(a) === 'watch'; });
    var summary = document.getElementById('alerts-summary');
    if (summary) {
      summary.innerHTML = '<div class="card"><p><strong>Needs attention:</strong> ' + attention.length +
        ' · <strong>Watch only:</strong> ' + watch.length + '</p><p>' + feedFreshnessText() + '</p></div>';
    }
    if (!visible.length) {
      if (!alerts.length) {
        feed.innerHTML = '<div class="alert-card alert-hold"><h4>No alerts need you</h4><p>Nothing decision-changing right now.</p></div>';
      } else {
        var selEngine = document.querySelector('.filters select');
        var engName = selEngine ? selEngine.value : '';
        var standbyMsg = '';
        if (engName === 'Commerce Radar') {
          standbyMsg = '<p><strong>Commerce Radar is on standby</strong> — no free retail-demand data source exists yet.</p>';
        }
        feed.innerHTML = '<div class="alert-card alert-hold"><h4>No alerts pass your filters</h4>' + standbyMsg +
          '<p>Loosen the confidence threshold or re-enable engines on the <a href="engines.html" style="color:var(--accent)">Engines</a> page.</p></div>';
      }
    }

    var attentionSec = makeSection('Needs attention', attention.length, true);
    var watchSec = makeSection('Watch only — not buy calls', watch.length, false);
    feed.appendChild(attentionSec.section);
    feed.appendChild(watchSec.section);
    if (!attention.length) attentionSec.body.innerHTML = '<div class="alert-card alert-hold"><h4>Nothing needs you</h4><p>No protect or downside alert is active.</p></div>';
    if (!watch.length) watchSec.body.innerHTML = '<div class="alert-card alert-hold"><h4>No watch cards</h4><p>Nothing is forming in this feed.</p></div>';

    visible.forEach(function (a) {
      var card = document.createElement('div');
      card.className = 'alert-card alert-' + a.type;
      card.setAttribute('data-engine', (a.engines || [a.engine]).join('|'));
      var meaning = a.title.indexOf('Protect capital') > -1
        ? '<p><strong>What this means:</strong> protect capital first. No new buys until conditions improve.</p>'
        : a.type === 'buy'
          ? '<p><strong>What this means:</strong> strength is showing, but this is not a buy call unless Picks shows a fresh complete plan.</p>'
          : a.type === 'sell'
            ? '<p><strong>What this means:</strong> downside pressure is showing. Protect first; do not chase.</p>'
            : '<p><strong>What this means:</strong> watch only. No action unless a fresh decision alert replaces it.</p>';
      card.innerHTML =
        '<h4>' + a.title + '</h4>' +
        meaning +
        '<details class="card-details"><summary>Details</summary>' +
        '<p><strong>Engine:</strong> ' + (a.engines || [a.engine]).join(' · ') + '</p>' +
        '<p><strong>Confidence:</strong> ' + a.confidence + '%</p>' +
        '<p>' + a.body + '</p></details>' +
        '<p class="timestamp">' + (a.stale ? 'Stale · ' : '') + a.time + '</p>';
      (alertGroup(a) === 'attention' ? attentionSec.body : watchSec.body).appendChild(card);
    });

    var represented = {};
    visible.forEach(function (a) {
      (a.engines || [a.engine]).forEach(function (e) { represented[e] = true; });
    });
    var missingEngines = ENGINE_NAMES.filter(function (name) { return !represented[name]; });
    var engineSec = makeSection('Engine check', ENGINE_NAMES.length, false);
    feed.appendChild(engineSec.section);
    ENGINE_NAMES.forEach(function (name) {
      var statusCard = document.createElement('div');
      statusCard.className = 'alert-card alert-hold engine-status';
      statusCard.setAttribute('data-engine', name);
      statusCard.innerHTML =
        '<h4>' + name + '</h4>' +
        '<p><strong>What this means:</strong> ' + (represented[name] ? 'this engine has a card above.' : 'this engine is accounted for; it has no separate decision alert.') + '</p>' +
        '<details class="card-details"><summary>Details</summary><p>' + engineStatus(name) + '</p></details>' +
        '<p class="timestamp">' + stamp() + '</p>';
      engineSec.body.appendChild(statusCard);
    });

    var note = document.getElementById('alerts-stamp');
    if (note) note.textContent = 'Checked ' + new Date().toLocaleTimeString() + ' · ' + feedFreshnessText();
  }

  function wireFilter() {
    var sel = document.querySelector('.filters select');
    if (!sel) return;
    sel.addEventListener('change', function () {
      var want = sel.value;
      var shown = 0;
      document.querySelectorAll('.alert-card').forEach(function (card) {
        if (card.classList.contains('filter-empty')) { card.remove(); return; }
        var engines = String(card.getAttribute('data-engine') || '').split('|');
        var show = want === 'All engines' || want === 'All Engines' || engines.indexOf(want) > -1;
        card.style.display = show ? '' : 'none';
        if (show) shown++;
      });
      document.querySelectorAll('.alert-section').forEach(function (sec) {
        var any = false;
        sec.querySelectorAll('.alert-card').forEach(function (card) { if (card.style.display !== 'none') any = true; });
        sec.style.display = any ? '' : 'none';
      });
      if (!shown) {
        var feed = document.querySelector('.alert-feed');
        if (feed) {
          var empty = document.createElement('div');
          empty.className = 'alert-card alert-hold filter-empty';
          empty.innerHTML = '<h4>No ' + want + ' alerts right now</h4><p>This engine has no decision-changing alert in the current feed. Switch to All engines to see the live decision cards.</p>';
          feed.appendChild(empty);
        }
      }
    });
  }

  function init() {
    wireFilter();
    var pricesP = fetch('https://api.coingecko.com/api/v3/simple/price?ids=bitcoin,ethereum,solana,ripple&vs_currencies=usd&include_24hr_change=true')
      .then(function (r) { if (!r.ok) throw new Error(); return r.json(); })
      .catch(function () { return {}; });
    var greedP = fetch('https://api.alternative.me/fng/?limit=1')
      .then(function (r) { if (!r.ok) throw new Error(); return r.json(); })
      .then(function (j) { return parseInt(j.data[0].value, 10); })
      .catch(function () { return null; });
    // NexIntel model alerts (BUY/SELL from the prediction engine)
    var modelP = fetch('data/latest.json', { cache: 'no-store' })
      .then(function (r) { if (!r.ok) throw new Error(); return r.json(); })
      .catch(function () { return {}; });
    Promise.all([pricesP, greedP, modelP]).then(function (res) {
      var alerts = buildAlerts(res[0], res[1]);
      var latest = res[2] || {};
      var modelAlerts = latest.alerts || [];
      var generatedMs = latest.generated ? new Date(latest.generated).getTime() : NaN;
      var feedStale = !isNaN(generatedMs) && (Date.now() - generatedMs > 24 * 60 * 60 * 1000);

      function isFutureDeadline(ma) {
        var raw = ma.deadline || ma.due_date || ma.response_deadline || ma.closes_at;
        if (!raw) return false;
        var t = new Date(raw).getTime();
        return !isNaN(t) && t > Date.now();
      }

      function isDecisionAlert(ma) {
        // Coil-first (Dec 12): BUY alerts render only with a coil/trap gate stamp.
        if (ma.type === 'BUY') return !!(ma.coil_gate && ma.coil_gate.alert);
        if (ma.type === 'SELL' || ma.type === 'REGIME_FLIP' || ma.type === 'REGIME') return true;
        if (ma.type === 'CONTRACT') return (/^NEW contract:/.test(ma.reason || '')) || (!ma.award_billions && isFutureDeadline(ma));
        return false;
      }

      // Prepend model alerts (highest priority) — map to engine by asset class
      var CLASS_TO_ENGINE = { 'crypto': 'Crypto Pulse', 'equity': 'Macro Scope',
        'contract': 'Contract Intel', 'macro': 'Liquidity Engine' };
      modelAlerts.filter(isDecisionAlert).forEach(function (ma) {
        var type = ma.type === 'BUY' ? 'buy' : ma.type === 'SELL' ? 'sell' : 'hold';
        var mappedEngine = ma.type === 'REGIME_FLIP' || ma.type === 'REGIME' ? 'Macro Scope'
          : ma.type === 'CONTRACT' ? 'Contract Intel'
          : ma.type === 'MACRO' ? 'Liquidity Engine'
          : (CLASS_TO_ENGINE[ma.asset_class] || 'NexIntel');
        var engines = ['NexIntel'];
        if (engines.indexOf(mappedEngine) < 0) engines.push(mappedEngine);
        var icon = ma.type === 'CONTRACT' ? '📋 ' : ma.type === 'MACRO' ? '💧 ' : '🤖 ';
        var title = ma.type === 'CONTRACT' && /^NEW contract:/.test(ma.reason || '') ? '📋 NEW contract: ' + ma.asset + ' won' : ma.type === 'REGIME_FLIP' ? '🔄 Market conditions changed'
          : ma.type === 'REGIME' ? '🤖 AI read: market conditions'
          : icon + ma.type + ': ' + ma.asset;
        var ts = ma.timestamp ? new Date(ma.timestamp).getTime() : generatedMs;
        alerts.unshift({
          type: type, engine: 'NexIntel', engines: engines, asset: ma.asset,
          title: title,
          confidence: ma.confidence,
          body: ma.reason + ' <a href="picks.html" style="color:var(--accent)">See thesis →</a>',
          time: new Date(ma.timestamp).toLocaleString(),
          stale: feedStale || (!isNaN(ts) && Date.now() - ts > 24 * 60 * 60 * 1000)
        });
      });

      if (latest.protect_call) {
        alerts.unshift({
          type: 'hold', engine: 'NexIntel', engines: ['NexIntel', 'Macro Scope'], asset: 'MARKET',
          title: '🛡️ Protect capital',
          confidence: 100,
          body: latest.protect_call,
          time: latest.generated ? new Date(latest.generated).toLocaleString() : stamp(),
          stale: feedStale
        });
      }

      var seen = {};
      alerts = alerts.filter(function (a) {
        var day = new Date().toISOString().slice(0, 10);
        var key = String(a.asset || '').toUpperCase() + '|' + String(a.title || '').toUpperCase() + '|' + day;
        if (seen[key]) return false;
        seen[key] = true;
        return true;
      });

      engineContext = { latest: latest, prices: res[0] || {}, greed: res[1] };
      render(alerts);
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
