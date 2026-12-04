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

  function render(alerts) {
    var feed = document.querySelector('.alert-feed');
    if (!feed) return;

    // Apply engine toggles + confidence threshold from the engines page (Loop 4)
    var cfg = window.OmniSightConfig ? window.OmniSightConfig.load()
                                     : { engines: {}, minConfidence: 0 };
    var visible = alerts.filter(function (a) {
      if (cfg.engines && cfg.engines[a.engine] === false) return false;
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
    if (!visible.length) {
      if (!alerts.length) {
        feed.innerHTML = '<div class="alert-card alert-hold"><h4>No alerts</h4><p>Nothing decision-changing right now.</p></div>';
      } else {
        var selEngine = document.querySelector('.filters select');
        var engName = selEngine ? selEngine.value : '';
        var standbyMsg = '';
        if (engName === 'Commerce Radar') {
          standbyMsg = '<p><strong>Commerce Radar is on standby</strong> — no free retail-demand data source exists yet. This engine will activate when a feed is connected.</p>';
        }
        feed.innerHTML = '<div class="alert-card alert-hold"><h4>No alerts pass your filters</h4>' + standbyMsg +
          '<p>Loosen the confidence threshold or re-enable engines on the <a href="engines.html" style="color:var(--accent)">Engines</a> page.</p></div>';
      }
    }
    visible.forEach(function (a) {
      var card = document.createElement('div');
      card.className = 'alert-card alert-' + a.type;
      card.setAttribute('data-engine', a.engine);
      var meaning = a.title.indexOf('Protect capital') > -1
        ? '<p><strong>What this means:</strong> protect capital first. No new buys until conditions improve.</p>'
        : a.type === 'buy'
          ? '<p><strong>What this means:</strong> strength is showing, but this is not a buy call unless a fresh complete plan confirms it.</p>'
          : a.type === 'sell'
            ? '<p><strong>What this means:</strong> downside pressure is showing. Protect first; do not chase.</p>'
            : '<p><strong>What this means:</strong> watch only. No action unless a fresh decision alert replaces it.</p>';
      card.innerHTML =
        '<h4>' + a.title + '</h4>' +
        meaning +
        '<details class="card-details"><summary>Details</summary>' +
        '<p><strong>Engine:</strong> ' + a.engine + '</p>' +
        '<p><strong>Confidence:</strong> ' + a.confidence + '%</p>' +
        '<p>' + a.body + '</p></details>' +
        '<p class="timestamp">' + (a.stale ? 'Stale · ' : '') + a.time + '</p>';
      feed.appendChild(card);
    });

    var note = document.getElementById('alerts-stamp');
    if (note) note.textContent = 'Live · generated ' + new Date().toLocaleTimeString();
  }

  function wireFilter() {
    var sel = document.querySelector('.filters select');
    if (!sel) return;
    sel.addEventListener('change', function () {
      var want = sel.value;
      document.querySelectorAll('.alert-card').forEach(function (card) {
        var eng = card.getAttribute('data-engine');
        card.style.display = (want === 'All Engines' || eng === want) ? '' : 'none';
      });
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
        if (ma.type === 'BUY' || ma.type === 'SELL' || ma.type === 'REGIME_FLIP') return true;
        if (ma.type === 'CONTRACT') return !ma.award_billions && isFutureDeadline(ma);
        return false;
      }

      // Prepend model alerts (highest priority) — map to engine by asset class
      var CLASS_TO_ENGINE = { 'crypto': 'Crypto Pulse', 'equity': 'Macro Scope',
        'contract': 'Contract Intel', 'macro': 'Liquidity Engine' };
      modelAlerts.filter(isDecisionAlert).forEach(function (ma) {
        var type = ma.type === 'BUY' ? 'buy' : ma.type === 'SELL' ? 'sell' : 'hold';
        var eng = ma.type === 'REGIME_FLIP' ? 'Macro Scope'
          : ma.type === 'CONTRACT' ? 'Contract Intel'
          : ma.type === 'MACRO' ? 'Liquidity Engine'
          : (CLASS_TO_ENGINE[ma.asset_class] || 'NexIntel');
        var icon = ma.type === 'CONTRACT' ? '📋 ' : ma.type === 'MACRO' ? '💧 ' : '🤖 ';
        var title = ma.type === 'REGIME_FLIP' ? '🔄 Market conditions changed'
          : icon + ma.type + ': ' + ma.asset;
        var ts = ma.timestamp ? new Date(ma.timestamp).getTime() : generatedMs;
        alerts.unshift({
          type: type, engine: eng, asset: ma.asset,
          title: title,
          confidence: ma.confidence,
          body: ma.reason + ' <a href="picks.html" style="color:var(--accent)">See thesis →</a>',
          time: new Date(ma.timestamp).toLocaleString(),
          stale: feedStale || (!isNaN(ts) && Date.now() - ts > 24 * 60 * 60 * 1000)
        });
      });

      if (latest.protect_call) {
        alerts.unshift({
          type: 'hold', engine: 'Macro Scope', asset: 'MARKET',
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
        var key = String(a.asset || a.title || '').toUpperCase() + '|' + day;
        if (seen[key]) return false;
        seen[key] = true;
        return true;
      });

      render(alerts);
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
