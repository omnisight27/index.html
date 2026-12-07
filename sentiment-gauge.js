// OmniSight sentiment gauge — Loop 2
// Pulls the crypto Fear & Greed Index from alternative.me (free, no key).
// Renders a gauge on the dashboard; degrades gracefully if unreachable.

(function () {
  'use strict';

  function gaugeColor(v) {
    if (v < 25) return '#dc2626';   // extreme fear
    if (v < 45) return '#f59e0b';   // fear
    if (v < 55) return '#9ca3af';   // neutral
    if (v < 75) return '#10b981';   // greed
    return '#00d9ff';               // extreme greed
  }

  // Meter stick: a horizontal bar reading left to right, gauging market
  // conditions on a spectrum (Extreme Fear -> Extreme Greed) — not a
  // stop sign. A marker sits at the current reading.
  function render(value, label) {
    var el = document.getElementById('sentiment-gauge');
    var stamp = new Date().toLocaleTimeString();
    var color = gaugeColor(value);
    var pct = Math.max(0, Math.min(100, value));
    // Compact hero meter (fix 4): same fetch, same render — value + label
    // + updated stamp, visible on first paint. Links down to the full gauge.
    var hero = document.getElementById('hero-sentiment');
    if (hero) {
      hero.innerHTML =
        'Fear &amp; Greed <strong style="color:' + color + '">' + value + ' — ' + label + '</strong>' +
        ' <span class="live-stamp">· updated ' + stamp + '</span>';
    }
    if (!el) return;
    el.innerHTML =
      '<div style="text-align:center">' +
      '<div style="font-size:30px;font-weight:700;line-height:1.1;color:' + color + '">' + value + '</div>' +
      '<div style="font-size:13px;font-weight:600;margin:2px 0 12px">' + label + '</div>' +
      '<div style="position:relative;height:16px;border-radius:8px;background:linear-gradient(to right,#dc2626 0%,#dc2626 25%,#f59e0b 25%,#f59e0b 45%,#9ca3af 45%,#9ca3af 55%,#10b981 55%,#10b981 75%,#00d9ff 75%,#00d9ff 100%)">' +
      '<div style="position:absolute;left:' + pct + '%;top:-8px;transform:translateX(-50%);width:0;height:0;border-left:7px solid transparent;border-right:7px solid transparent;border-top:10px solid #fff"></div>' +
      '<div style="position:absolute;left:' + pct + '%;top:0;transform:translateX(-50%);width:3px;height:16px;background:#fff"></div>' +
      '</div>' +
      '<div style="display:flex;justify-content:space-between;font-size:10px;color:#9ca3af;margin-top:6px"><span>Extreme Fear</span><span>Fear</span><span>Neutral</span><span>Greed</span><span>Extreme Greed</span></div>' +
      '<p class="live-stamp">Fear &amp; Greed Index · updated ' +
      stamp + '</p>' +
      '</div>';
  }

  function labelFor(v) {
    if (v < 25) return 'Extreme Fear';
    if (v < 45) return 'Fear';
    if (v < 55) return 'Neutral';
    if (v < 75) return 'Greed';
    return 'Extreme Greed';
  }

  function init() {
    fetch('https://api.alternative.me/fng/?limit=1')
      .then(function (r) { if (!r.ok) throw new Error('bad status'); return r.json(); })
      .then(function (j) {
        var d = j && j.data && j.data[0];
        if (!d) throw new Error('no data');
        render(parseInt(d.value, 10), d.value_classification);
      })
      .catch(function () {
        // Fallback: our own pipeline data (data/latest.json carries fear_greed),
        // so the meter still renders when alternative.me is unreachable.
        fetch('data/latest.json', { cache: 'no-store' })
          .then(function (r) { if (!r.ok) throw new Error('bad status'); return r.json(); })
          .then(function (j) {
            var v = j && (j.fear_greed != null ? j.fear_greed : (j.psychology && j.psychology.fear_greed));
            if (v == null) throw new Error('no data');
            v = parseInt(v, 10);
            render(v, labelFor(v));
          })
          .catch(function () {
            var el = document.getElementById('sentiment-gauge');
            if (el) el.innerHTML = '<p class="live-stamp">Sentiment data unavailable</p>';
            var hero = document.getElementById('hero-sentiment');
            if (hero) hero.innerHTML = '<span class="live-stamp">Sentiment data unavailable</span>';
          });
      });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
