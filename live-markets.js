// OmniSight live market data — Loop 1
// Pulls Coinbase Exchange public ticker stats (no key required).
// If the API is unreachable, the dashboard keeps its static content.

(function () {
  'use strict';

  var MAX_CARDS = 12;

  // Freshness: the cards keep showing the last good prices after a
  // failed refresh, so the stamp must say how old they are — a stale
  // price with no age on it reads as a live one.
  var lastGood = null;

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
    }).filter(function (x) { return x; }).sort(function (a, b) { return b.dollarVolume - a.dollarVolume; }).slice(0, MAX_CARDS);
  }

  function render(prices) {
    var section = document.getElementById('live-markets');
    if (!section) return;
    var grid = section.querySelector('.grid');
    if (!grid) return;
    grid.innerHTML = '';
    lastGood = new Date();
    coinbaseRows(prices).forEach(function (c) {
      var cls = c.chg >= 0 ? 'up' : 'down';
      var arrow = c.chg >= 0 ? '▲' : '▼';
      var card = document.createElement('div');
      card.className = 'card';
      card.innerHTML =
        '<h4>' + c.symbol + ' <span class="sym">Coinbase</span></h4>' +
        '<p class="price">' + fmt(c.price) + '</p>' +
        '<p class="change ' + cls + '">' + arrow + ' ' + Math.abs(c.chg).toFixed(2) + '% (24h)</p>';
      grid.appendChild(card);
    });
    var stamp = document.getElementById('live-stamp');
    if (stamp) {
      stamp.textContent = 'Live via Coinbase · updated ' + new Date().toLocaleTimeString();
    }
  }

  function init() {
    var url = 'https://api.exchange.coinbase.com/products/stats';
    function load() {
      fetch(url)
        .then(function (r) { if (!r.ok) throw new Error('bad status'); return r.json(); })
        .then(render)
        .catch(function () {
          var stamp = document.getElementById('live-stamp');
          if (stamp) {
            stamp.textContent = lastGood
              ? 'Live data unavailable — prices from ' + lastGood.toLocaleTimeString() + ' (stale)'
              : 'Live data unavailable — no live prices yet';
          }
        });
    }
    load();
    setInterval(load, 60000); // refresh every 60s

    // Fed commentary from NexIntel
    var fedEl = document.getElementById('fed-articles');
    if (fedEl) {
      fetch('data/latest.json', { cache: 'no-store' })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          // Unified freshness stamp (engine pull/publish times, ET)
          if (d && window.nxStampInto) window.nxStampInto(document.getElementById('data-stamp'), d);
          var arts = d && d.fed_commentary;
          if (arts && arts.length) {
            var titles = arts.map(function (a) { return String(a.title || '').toLowerCase(); }).join(' ');
            var themes = [];
            if (/tokenized|digital|fednow|payment/.test(titles)) themes.push('tokenized assets and payment rails are moving into the financial system');
            if (/ai|hyperscaler|investment boom/.test(titles)) themes.push('AI build-out financing is a major market force');
            if (/consumer confidence|spending/.test(titles)) themes.push('consumer confidence is being tested as a spending signal');
            if (/money supply|inflation/.test(titles)) themes.push('money-supply growth still matters for inflation, with limits');
            if (/treasury|yield|buyback/.test(titles)) themes.push('Treasury market mechanics can move yields at the margin');
            if (/shipping|satellite|disruption/.test(titles)) themes.push('shipping disruption is being measured with newer data');
            if (!themes.length) themes.push('the latest Fed analysis is focused on market structure, spending, and inflation signals');
            var summary = 'Summary: ' + themes.slice(0, 3).join('; ') + '. For OmniSight, treat this as background pressure on liquidity and risk appetite, not a buy signal by itself.';
            var links = arts.map(function (a) {
              return '<li><a href="' + a.link + '" target="_blank" rel="noopener">' + a.title + '</a> <span class="live-stamp">' + a.date + '</span></li>';
            }).join('');
            fedEl.innerHTML = '<p>' + summary + '</p><details class="card-details"><summary>Read the articles</summary><ul>' + links + '</ul></details>';
          } else {
            fedEl.innerHTML = '<p class="live-stamp">No Fed commentary in this run.</p>';
          }
        })
        .catch(function () { fedEl.innerHTML = '<p class="live-stamp">Feed unavailable.</p>'; });
    }

    // Local weather lives in weather.js (person-location based).
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
