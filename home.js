// Homepage live hints — reads the published engine run (data/latest.json)
// and fills the hero status line + the three journey-card hints. Every
// fill is guarded: if the data isn't there yet, the static fallback text
// stays. Nothing here invents a number.
(function () {
  'use strict';
  function setText(id, text) {
    var el = document.getElementById(id);
    if (el && text) el.textContent = text;
  }
  // Today's date up top, so the home page always says what day it is.
  var todayEl = document.getElementById('today-date');
  if (todayEl) {
    try {
      todayEl.textContent = new Date().toLocaleDateString('en-US', { weekday: 'long', year: 'numeric', month: 'long', day: 'numeric' });
    } catch (e) { /* leave blank */ }
  }
  fetch('data/latest.json?_=' + Date.now())
    .then(function (r) { return r.json(); })
    .then(function (d) {
      var regime = d.regime_label || d.buy_text || d.regime || '';
      var fg = d.psychology && d.psychology.fear_greed;
      var topLong = (d.longs && d.longs[0]) || null;
      var parts = [];
      if (d.protect_call) parts.push(d.protect_call);
      else if (regime) parts.push(regime);
      if (fg !== undefined && fg !== null) parts.push('Fear & Greed ' + fg);
      if (!d.protect_call && topLong) parts.push('Top long: ' + topLong.asset + ' ' + topLong.confidence + '%');
      if (parts.length) setText('hero-status', parts.join(' · ') + (d.protect_call ? ' · Meaning: protect capital first; no new buys.' : ''));
      var topConf = topLong ? ((topLong.conf_raw !== undefined && topLong.conf_raw !== null) ? topLong.conf_raw : (topLong.confidence || 0)) : 0;
      setText('now-decision', d.protect_call ? 'Protect capital — no new buys.' : (topLong && topConf >= 60 ? 'Watch for Queen B’s call.' : 'No buy yet.'));
      setText('now-why', [regime, (fg !== undefined && fg !== null ? 'Fear & Greed ' + fg : ''), (topLong ? 'Top long ' + topLong.asset + ' ' + topLong.confidence + '%' : '')].filter(Boolean).join(' · ') || 'Waiting on fresh engine data.');
      setText('now-next', d.protect_call ? 'Wait for conditions to favor buying again.' : (topLong && topConf >= 60 ? 'Use the plan levels on Picks; Queen B calls real buys.' : 'Wait for 60% confidence, 4 of 5 timeframes agreeing, and a complete plan.'));
      if (topLong) {
        var topConf = (topLong.conf_raw !== undefined && topLong.conf_raw !== null) ? topLong.conf_raw : (topLong.confidence || 0);
        setText('hint-picks', 'Top long right now: ' + topLong.asset + ' at ' + topLong.confidence + '% confidence. ' + (topConf >= 60 ? 'It cleared the model bar; still needs Queen B’s call.' : 'Not a buy yet — it has not cleared the 60% bar.'));
      }
      var nF = (d.foresight && d.foresight.length) || 0;
      setText('hint-foresight', nF ? nF + ' long-horizon signals being tracked — newest first.' : 'Foresight is watching the Federal Register and CBO feeds.');
      if (d.protect_call) setText('hint-money', d.protect_call + (d.buy_text_v2 ? ' Regime v2 (shadow): ' + d.buy_text_v2 + '.' : ''));
      else if (d.buy_text) setText('hint-money', d.buy_text + '.' + (d.buy_text_v2 ? ' Regime v2 (shadow): ' + d.buy_text_v2 + '.' : ''));
      if (window.nxStampInto) {
        var stamp = document.getElementById('data-stamp');
        if (stamp) window.nxStampInto(stamp, d);
      }
    })
    .catch(function () { /* fallbacks stay */ });
})();
