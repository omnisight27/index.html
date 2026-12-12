// OmniSight Proof Book — the public paper-trading record of every
// intraday call (signals + movers with plans), graded by the engine
// itself into data/intraday.json under `proof`. Plus a one-line summary
// of the swing engine's scored picks from data/history.json.
// Paper convention: every call is graded as if $1,000 rode it.
//
// Pattern-flood fix (Nic 2026-12-08): pattern calls (chart-shape
// reads — BOS, OTE, FVG, ...) no longer ride in the main 100-entry
// record. They grade in their own ledger (`proof.pattern_record`,
// 2,000 cap) with their own scoreboard below; the main board holds
// only the kinds that produce alerts and decisions, and the headline
// stats exclude patterns.

(function () {
  'use strict';

  function esc(s) {
    return String(s === null || s === undefined ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  function fmtPrice(v) {
    if (v === null || v === undefined || isNaN(v)) return '—';
    if (v >= 1000) return '$' + v.toLocaleString('en-US', { maximumFractionDigits: 2 });
    if (v >= 1) return '$' + v.toFixed(2);
    if (v >= 0.01) return '$' + v.toFixed(4);
    return '$' + parseFloat(v.toPrecision(3)).toString();
  }

  function fmtMoney(v) {
    var sign = v < 0 ? '-$' : '+$';
    return sign + Math.abs(v).toLocaleString('en-US', { maximumFractionDigits: 0 });
  }

  function fmtPct(v) {
    if (v === null || v === undefined || isNaN(v)) return '—';
    return (v > 0 ? '+' : '') + v.toFixed(1) + '%';
  }

  function fmtWhen(ts) {
    var d = new Date(ts);
    if (isNaN(d.getTime())) return '—';
    return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' }) + ', ' +
      d.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
  }

  function callLabel(e) {
    var kind = e.kind === 'mover' ? '🚀 MOVER'
      : e.kind === 'setup' ? '🔭 SETUP'
      : e.kind === 'pattern_confluence' ? '📊 CLUSTER'
      : e.kind === 'cycle' ? '🔄 CYCLE'
      : e.kind === 'cmi_regime' ? '🧲 CMI'
      : e.kind === 'cmi_confluence' ? '🧲 CMI CONF'
      : e.kind === 'cmi_trap' ? '🧲 CMI TRAP'
      : e.kind === 'signal_shadow' ? '🌑 SHADOW'
      : e.kind === 'pattern' ? '📊 PATTERN' : '⚡ SIGNAL';
    var what = (e.kind === 'pattern' || e.kind === 'pattern_confluence') && e.pattern
      ? ' ' + esc(e.pattern) : '';
    if (e.kind === 'cycle' && e.variable) {
      what = ' ' + esc(e.variable) + '/' + esc(e.band || '');
    }
    if ((e.kind === 'cmi_regime' || e.kind === 'cmi_confluence' ||
         e.kind === 'cmi_trap') && e.band) {
      what = ' ' + esc(e.band);
    }
    return kind + what + ' ' + esc(e.asset) + (e.direction === 'SHORT' ? ' (short)' : '');
  }

  function resultCell(e) {
    if (e.status === 'open') {
      if (e.kind === 'setup' && !e.triggered) return '⏳ Waiting for the trigger';
      return '⏳ Still open';
    }
    var detail = fmtPct(e.result_pct) + ' (' + fmtMoney(e.paper_pnl || 0) + ')';
    if (e.cmi_exit) return '⌛ CMI exit trigger ' + detail;
    if (e.pattern_expired || e.cycle_expired || e.cmi_expired) return '⌛ Horizon close ' + detail;
    if (e.status === 'won') return '🎯 Target hit ' + detail;
    if (e.status === 'lost') return '🛑 Stopped out ' + detail;
    if (e.never_triggered) return '⌛ Trigger never hit — no trade taken ' + detail;
    return '⌛ Ran out of time ' + detail;
  }

  // The regime dimension is always shown with the site's plain
  // labels — internal cell tags (risk_on / neutral / risk_off) are
  // mapped here and never rendered raw.
  var REGIME_LABEL = {
    risk_on: '🟢 Conditions favor buying',
    risk_off: '🔴 Conditions favor caution',
    neutral: '🟡 Mixed conditions',
    unknown: 'Regime not recorded'
  };

  function cellLabel(c) {
    var type = c.type === 'mover' ? 'Mover' : c.type === 'setup' ? 'Setup'
      : c.type === 'pattern_confluence' ? 'Pattern cluster'
      : c.type === 'signal_shadow' ? 'Shadow signal'
      : c.type === 'pattern' ? 'Pattern' : 'Signal';
    var band = c.band && c.band !== 'na' ? ' · ' + esc(c.band) + ' confidence' : '';
    return type + ' · ' + esc(c.direction) + band + ' · ' +
      (REGIME_LABEL[c.regime] || REGIME_LABEL.unknown);
  }

  function renderCells(st) {
    var cells = (st && st.cells) || [];
    var rows = cells.filter(function (c) { return c.graded > 0 || c.open > 0; });
    if (!rows.length) return '';
    var body = rows.map(function (c) {
      return '<tr><td>' + cellLabel(c) + '</td><td>' + c.wins + '</td><td>' +
        c.losses + '</td><td>' + c.expired + '</td><td>' + c.open + '</td><td>' +
        c.graded + '</td><td>' +
        (c.win_rate === null || c.win_rate === undefined ? '—' : c.win_rate + '%') +
        '</td></tr>';
    }).join('');
    var html = '<details style="margin-top:16px;"><summary><strong>Win/loss by scenario' +
      '</strong> — every kind of call, graded separately (all-time; counts include calls' +
      ' that have rolled off the list above)</summary>' +
      '<table class="report-table"><thead><tr><th>Scenario</th><th>Won</th><th>Lost</th>' +
      '<th>Expired</th><th>Open</th><th>Graded</th><th>Win rate</th></tr></thead>' +
      '<tbody>' + body + '</tbody></table>';
    var flags = (st && st.flagged_cells) || [];
    if (flags.length) {
      html += '<p>' + flags.map(function (f) {
        return '⭐ Review candidate (' + (f.candidate === 'include' ? 'inclusion' : 'exclusion') +
          '): ' + cellLabel(f) + ' — ' + f.win_rate + '% over ' + f.graded +
          ' graded calls. Recommendation only — no alert rule changes on its own.';
      }).join('<br>') + '</p>';
    }
    return html + '</details>';
  }

  function renderFindings(findings) {
    var list = (findings && findings.findings) || findings || [];
    if (!list.length || !list.filter) return '';
    var body = list.map(function (f) {
      var ev = (f.evidence || []).map(function (e) {
        return '<li>' + esc(e) + '</li>';
      }).join('');
      return '<div style="margin-bottom:14px;"><strong>' + esc(f.date || '') + ' — ' +
        esc(f.title || '') + '</strong> (' + esc(f.status || '') + ')<br>' +
        esc(f.finding || '') + (ev ? '<ul style="margin:6px 0 6px 18px;">' + ev + '</ul>' : '') +
        (f.verdict ? '<em>Verdict: ' + esc(f.verdict) + '</em><br>' : '') +
        (f.fix ? 'Fix: ' + esc(f.fix) : '') + '</div>';
    }).join('');
    return '<details open style="margin-top:16px;"><summary><strong>Findings</strong> — ' +
      'what the record shows the system getting wrong, in plain words, with the evidence</summary>' +
      '<div style="margin-top:10px;">' + body + '</div></details>';
  }

  // --- Tamper-evident seal verification (Nic 2026-12-12) -----------
  // Every new call is sealed by the engine at creation, before its
  // outcome is known: a SHA-256 hash of the call as made (id, kind,
  // symbol, direction, entry, target, stop, timestamp). This code
  // recomputes that hash in the visitor's own browser — no trust in
  // the site required. If one digit of the sealed call were edited
  // after the fact, the recomputed hash would not match.
  // Entries from before the seal carry a legacy seal (added after
  // the fact, labeled as such): it proves no change since the
  // backfill, not that the call was sealed before its outcome.
  // Canonical form must match Scripts/intraday.py exactly; prices
  // scale to integers so both languages build the same string.
  function sealScaled(v) {
    return String(Math.floor(Number(v) * 1e12 + 0.5));
  }

  function sealCanonical(f) {
    var parts = ['proof-v1', f.id || '', f.kind || '', f.asset || '',
      f.direction || '', sealScaled(f.entry), sealScaled(f.take_profit),
      sealScaled(f.stop_loss), f.ts_open || ''];
    if (f.confidence !== null && f.confidence !== undefined)
      parts.push('conf=' + sealScaled(f.confidence));
    if (f.coil_charge !== null && f.coil_charge !== undefined)
      parts.push('charge=' + sealScaled(f.coil_charge));
    return parts.join('|');
  }

  function sha256Hex(text) {
    if (!window.crypto || !crypto.subtle) return Promise.resolve(null);
    return crypto.subtle.digest('SHA-256', new TextEncoder().encode(text))
      .then(function (buf) {
        return Array.prototype.map.call(new Uint8Array(buf), function (b) {
          return ('0' + b.toString(16)).slice(-2);
        }).join('');
      });
  }

  // Resolves 'verified' | 'legacy_verified' | 'mismatch' | 'unsealed'
  // | 'unavailable' (no WebCrypto — insecure context).
  function verifyEntry(e) {
    var seal = e && e.seal;
    if (!seal || !seal.hash || !seal.fields) return Promise.resolve('unsealed');
    return sha256Hex(sealCanonical(seal.fields)).then(function (digest) {
      if (digest === null) return 'unavailable';
      if (digest !== seal.hash) return 'mismatch';
      return seal.legacy ? 'legacy_verified' : 'verified';
    });
  }

  var SEAL_BADGE = {
    verified: '🔒 Sealed before outcome — verified',
    legacy_verified: '🔒 Legacy seal — verified (sealed after the fact)',
    mismatch: '⚠️ SEAL MISMATCH — altered after sealing',
    unsealed: 'No seal',
    unavailable: 'Verify unavailable in this browser'
  };

  function renderSealPanel(proof) {
    var s = proof && proof.seal_summary;
    var counts = s
      ? ' Engine-side count: ' + s.verified + ' sealed before outcome, ' +
        s.legacy_verified + ' legacy-sealed, ' + s.mismatch +
        ' mismatches, ' + s.unsealed + ' unsealed, of ' + s.total +
        ' calls across all ledgers.'
      : '';
    return '<div id="proof-seal-panel" style="margin-top:16px;">' +
      '<strong>🔒 Tamper-evident record.</strong> Every new call is ' +
      'fingerprinted (SHA-256) the moment it is made — before anyone ' +
      'knows if it wins or loses. Change one digit later and the ' +
      'fingerprint breaks.' + counts +
      ' <button type="button" id="proof-seal-verify">Verify the ' +
      'calls above in my browser</button> ' +
      '<span id="proof-seal-result"></span></div>';
  }

  function wireSealVerify(rec) {
    var btn = document.getElementById('proof-seal-verify');
    if (!btn) return;
    btn.addEventListener('click', function () {
      var out = document.getElementById('proof-seal-result');
      out.textContent = 'Checking…';
      var shown = rec.slice(0, 20);
      Promise.all(shown.map(verifyEntry)).then(function (statuses) {
        var tally = {};
        statuses.forEach(function (st, i) {
          tally[st] = (tally[st] || 0) + 1;
          var cell = document.getElementById('proof-seal-badge-' + i);
          if (cell) cell.textContent = SEAL_BADGE[st] || st;
        });
        if (tally.unavailable) {
          out.textContent = 'This browser context cannot run the ' +
            'check (needs a secure page). The fingerprints are in ' +
            'the data either way.';
          return;
        }
        out.textContent = 'Checked ' + shown.length + ' calls: ' +
          (tally.verified || 0) + ' verified, ' +
          (tally.legacy_verified || 0) + ' legacy-verified, ' +
          (tally.mismatch || 0) + ' mismatches, ' +
          (tally.unsealed || 0) + ' unsealed.';
      });
    });
  }


  // Ideas sprint display (2026-12-12): Proof Marks certificates,
  // benchmark grading, Coil Charge board. Display only — no alerts.
  function renderIdeas(ideas) {
    if (!ideas) return '';
    var html = '';
    var pm = ideas.proof_marks || {};
    if ((pm.earned || []).length) {
      html += '<h3>🏅 Proof Marks</h3><p>' + esc(pm.plain || '') + '</p><ul>' +
        pm.earned.map(function (m) {
          return '<li><strong>' + esc(m.title) + '</strong> — ' +
            esc(m.detail) + ' <span class="live-stamp">cert ' +
            esc(m.fingerprint) + '</span></li>';
        }).join('') + '</ul>';
    }
    var bg = (ideas.benchmark_grading || {}).benchmarks || {};
    var bkeys = Object.keys(bg);
    if (bkeys.length) {
      html += '<h3>Vs just holding the benchmark</h3><ul>' + bkeys.map(
        function (k) {
          var b = bg[k];
          return '<li><strong>' + esc(k) + ':</strong> beat it ' +
            b.beat_benchmark + '/' + b.decisive_graded + ' decisive calls' +
            (b.median_excess_pct !== null
              ? ', median excess ' + b.median_excess_pct + '%' : '') +
            ' — ' + esc(b.verdict) + '.</li>';
        }).join('') + '</ul>';
    }
    var coils = (ideas.coil_charge_board || {}).coils || [];
    if (coils.length) {
      html += '<h3>🌀 Coil Charge</h3><ul>' + coils.map(function (c) {
        return '<li><strong>' + esc(c.asset) + '</strong> charge ' +
          c.charge + '/100 (' + esc(c.label || '') + ') — next: ' +
          esc(c.what_moves_it_next) + '.</li>';
      }).join('') + '</ul>';
    }
    return html;
  }

  function render(proof, swing, findings, ideas) {
    var el = document.getElementById('proof-book');
    if (!el) return;
    var html = '';

    if (swing && swing.total) {
      html += '<p><strong>Model picks (swing engine):</strong> ' + swing.total +
        ' picks scored — ' + swing.wins + ' won, ' + swing.losses + ' lost (' +
        swing.win_rate + '% win rate).</p>';
    }

    var rec = (proof && proof.record) || [];
    var st = (proof && proof.stats) || null;

    if (!st || (!rec.length && !st.graded && !st.open)) {
      html += '<p>The book is open — calls will appear here as the system makes them ' +
        'and grade themselves over the following hours.</p>';
      el.innerHTML = html;
      return;
    }

    if (st.graded > 0) {
      html += '<p>Paper record — every call graded as if <strong>$1,000</strong> rode it. ' +
        '<strong>' + st.graded + ' calls graded:</strong> ' + st.wins + ' hit target, ' +
        st.losses + ' hit stop, ' + st.expired + ' ran out of time.' +
        (st.open ? ' ' + st.open + ' still open.' : '') +
        ' <strong>Paper P&amp;L: ' + fmtMoney(st.paper_pnl_total) + '.</strong></p>';
    } else {
      html += '<p>Paper record — every call graded as if <strong>$1,000</strong> rode it. ' +
        st.open + (st.open === 1 ? ' call' : ' calls') + ' on the books, still open — ' +
        'they grade themselves over the following hours.</p>';
    }

    html += renderFindings(findings);

    if (rec.length) {
      var rows = rec.slice(0, 20).map(function (e, i) {
        var sealNote = e.seal
          ? '<br><span class="live-stamp" id="proof-seal-badge-' + i + '">' +
            (e.seal.legacy ? '🔒 Legacy seal' : '🔒 Sealed before outcome') +
            ' · ' + esc(String(e.seal.hash || '').slice(0, 12)) + '…</span>'
          : '<br><span class="live-stamp" id="proof-seal-badge-' + i +
            '">No seal</span>';
        return '<tr><td>' + fmtWhen(e.ts_open) + '</td><td>' + callLabel(e) + '</td><td>' +
          fmtPrice(e.entry) + '</td><td>' + fmtPrice(e.take_profit) + '</td><td>' +
          fmtPrice(e.stop_loss) + '</td><td>' + resultCell(e) + sealNote + '</td></tr>';
      }).join('');
      html += '<table class="report-table"><thead><tr><th>When</th><th>Call</th>' +
        '<th>Bought (paper) at</th><th>Target</th><th>Stop</th><th>Result</th></tr></thead>' +
        '<tbody>' + rows + '</tbody></table>';
      html += renderSealPanel(proof);
    }

    html += renderIdeas(ideas);
    html += renderCells(st);
    html += renderPatternScoreboard(st, proof);
    html += renderCycleScoreboard(st);
    html += renderCmiScoreboard(st);
    html += renderShadowScoreboard(st);
    html += renderStockScoreboard(st);
    html += renderCommodityScoreboard(st);

    el.innerHTML = html;
    wireSealVerify(rec);
  }

  // Shadow universe scoreboard (expansion Phase 1/2): per-cell shadow
  // results for ranks 201-10,000 by market cap — same +2h horizon and
  // levels as live signals, graded in a separate ledger. A flagged
  // cell (n >= 20, extreme win rate) is a promotion candidate for
  // Nic's review — recommendation only, never automatic. No 95%
  // cutoff anywhere in this path: cells are weighted by how
  // predictive they grade out (win rate + n), the Wilson 95% lower
  // bound is display-only where shown.
  function renderShadowScoreboard(st) {
    var rows = ((st && st.shadow_scoreboard) || [])
      .filter(function (c) { return c.graded > 0 || c.open > 0; });
    if (!rows.length) return '';
    var body = rows.map(function (c) {
      return '<tr><td>' + cellLabel(c) + '</td><td>' + c.wins + '</td><td>' +
        c.losses + '</td><td>' + c.expired + '</td><td>' + c.open + '</td><td>' +
        c.graded + '</td><td>' +
        (c.win_rate === null || c.win_rate === undefined ? '—' : c.win_rate + '%') +
        '</td></tr>';
    }).join('');
    var html = '<details style="margin-top:16px;"><summary><strong>Shadow universe scoreboard (expansion)</strong> — shadow-graded signals from ranks 201–10,000 by market cap, $1,000 paper each</summary>' +
      '<p>Top shadow longs/shorts each run, graded like live signals but never alerted. A cell with n &gt;= 20 at an extreme win rate is flagged below as a promotion candidate for Nic\'s review.</p>' +
      '<table class="report-table"><thead><tr><th>Scenario</th><th>Won</th><th>Lost</th>' +
      '<th>Expired</th><th>Open</th><th>Graded</th><th>Win rate</th></tr></thead>' +
      '<tbody>' + body + '</tbody></table>';
    var flags = (st && st.shadow_flagged_cells) || [];
    if (flags.length) {
      html += '<p>' + flags.map(function (f) {
        return '⭐ Review candidate (' + (f.candidate === 'include' ? 'inclusion' : 'exclusion') +
          '): ' + cellLabel(f) + ' — ' + f.win_rate + '% over ' + f.graded +
          ' graded calls. Recommendation only — no alert rule changes on its own.';
      }).join('<br>') + '</p>';
    }
    return html + '</details>';
  }

  // Stocks scoreboard (research track, Phase 1): per-cell stock
  // results — same +2h horizon and levels as live signals, graded in
  // a separate ledger, never alerted. A flagged cell (n >= 20,
  // extreme win rate) is a promotion candidate for Nic's review —
  // recommendation only, never automatic.
  function renderStockScoreboard(st) {
    var rows = ((st && st.stock_scoreboard) || [])
      .filter(function (c) { return c.graded > 0 || c.open > 0; });
    if (!rows.length) return '';
    var body = rows.map(function (c) {
      return '<tr><td>' + cellLabel(c) + '</td><td>' + c.wins + '</td><td>' +
        c.losses + '</td><td>' + c.expired + '</td><td>' + c.open + '</td><td>' +
        c.graded + '</td><td>' +
        (c.win_rate === null || c.win_rate === undefined ? '—' : c.win_rate + '%') +
        '</td></tr>';
    }).join('');
    var html = '<details style="margin-top:16px;"><summary><strong>Stocks scoreboard (research)</strong> — shadow-graded stock signals (top 1,000 US-listed by market cap: core 30 + rotating tail, Yahoo 1h), $1,000 paper each</summary>' +
      '<p>Top stock longs/shorts each market-hours run, graded like live signals but never alerted. Stock theses use the stock shadow fee tier (commission-free, 0.5% net floor) — see the stocks spec. A cell with n &gt;= 20 at an extreme win rate is flagged below as a promotion candidate for Nic\'s review.</p>' +
      '<table class="report-table"><thead><tr><th>Scenario</th><th>Won</th><th>Lost</th>' +
      '<th>Expired</th><th>Open</th><th>Graded</th><th>Win rate</th></tr></thead>' +
      '<tbody>' + body + '</tbody></table>';
    var flags = (st && st.stock_flagged_cells) || [];
    if (flags.length) {
      html += '<p>' + flags.map(function (f) {
        return '⭐ Review candidate (' + (f.candidate === 'include' ? 'inclusion' : 'exclusion') +
          '): ' + cellLabel(f) + ' — ' + f.win_rate + '% over ' + f.graded +
          ' graded calls. Recommendation only — no alert rule changes on its own.';
      }).join('<br>') + '</p>';
    }
    return html + '</details>';
  }

  // Commodities scoreboard (research track, Phase 1, Nic 2026-12-07
  // — NinjaTrader build): per-cell commodity results — the published
  // 7-day swing plans (gold, silver, WTI, Brent, natural gas, copper,
  // platinum, wheat, corn; Yahoo 1h), graded in a separate ledger,
  // never alerted. A flagged cell (n >= 20, extreme win rate) is a
  // promotion candidate for Nic's review — recommendation only, never
  // automatic. This is the baseline ledger the later NinjaTrader-fed
  // ledger will be compared against, head to head.
  function renderCommodityScoreboard(st) {
    var rows = ((st && st.commodity_scoreboard) || [])
      .filter(function (c) { return c.graded > 0 || c.open > 0; });
    if (!rows.length) return '';
    var body = rows.map(function (c) {
      return '<tr><td>' + cellLabel(c) + '</td><td>' + c.wins + '</td><td>' +
        c.losses + '</td><td>' + c.expired + '</td><td>' + c.open + '</td><td>' +
        c.graded + '</td><td>' +
        (c.win_rate === null || c.win_rate === undefined ? '—' : c.win_rate + '%') +
        '</td></tr>';
    }).join('');
    var html = '<details style="margin-top:16px;"><summary><strong>Commodities scoreboard (research)</strong> — shadow-graded commodity swing plans (9 Yahoo futures: gold, silver, WTI, Brent, natural gas, copper, platinum, wheat, corn; 7-day horizon), $1,000 paper each</summary>' +
      '<p>Top commodity longs/shorts each run, graded like live signals but never alerted. Plans use the stock shadow fee tier (commission-free, 0.5% net floor) with a 10% minimum target. A cell with n &gt;= 20 at an extreme win rate is flagged below as a promotion candidate for Nic\'s review.</p>' +
      '<table class="report-table"><thead><tr><th>Scenario</th><th>Won</th><th>Lost</th>' +
      '<th>Expired</th><th>Open</th><th>Graded</th><th>Win rate</th></tr></thead>' +
      '<tbody>' + body + '</tbody></table>';
    var flags = (st && st.commodity_flagged_cells) || [];
    if (flags.length) {
      html += '<p>' + flags.map(function (f) {
        return '⭐ Review candidate (' + (f.candidate === 'include' ? 'inclusion' : 'exclusion') +
          '): ' + cellLabel(f) + ' — ' + f.win_rate + '% over ' + f.graded +
          ' graded calls. Recommendation only — no alert rule changes on its own.';
      }).join('<br>') + '</p>';
    }
    return html + '</details>';
  }

  // Pattern scoreboard (research track, Phase 2): per-pattern shadow
  // results — win rate, Wilson 95% lower bound, expectancy per $1,000
  // paper. The CI is shown, never gated; promotion is Nic's call.
  // Pattern-flood fix (Nic 2026-12-08): patterns grade in their own
  // ledger (`proof.pattern_record`), so this section also shows the
  // most recent pattern calls from that ledger — the main board above
  // no longer carries them.
  function renderPatternScoreboard(st, proof) {
    var rows = ((st && st.pattern_scoreboard) || [])
      .filter(function (r) { return r.graded > 0; });
    var prec = ((proof && proof.pattern_record) || [])
      .filter(function (e) { return e && e.ts_open; })
      .slice(0, 10);
    if (!rows.length && !prec.length) return '';
    function cell(v, suffix) {
      if (v === null || v === undefined) return '—';
      return v + (suffix || '');
    }
    function money(v) {
      if (v === null || v === undefined) return '—';
      return (v > 0 ? '+$' : '-$') + Math.abs(v).toFixed(2);
    }
    var html = '';
    if (rows.length) {
      var body = rows.map(function (r) {
        return '<tr><td>' + esc(r.pattern) + '</td><td>' + esc(r.direction) +
          '</td><td>' + esc(r.horizon) + '</td><td>' + r.graded + '</td><td>' +
          cell(r.win_rate, '%') + '</td><td>' + cell(r.wilson_lower_95, '%') +
          '</td><td>' + money(r.expectancy_per_1000) + '</td></tr>';
      }).join('');
      html += '<details style="margin-top:16px;"><summary><strong>Pattern scoreboard (research)</strong> — shadow-graded pattern calls, 6h/24h horizons, $1,000 paper each</summary>' +
        '<p>Wilson 95% lower bound is shown, not gated — promotion is Nic\'s call. Expectancy is $ per $1,000 paper; the +$20 bar is a Phase 3 question.</p>' +
        '<table class="report-table"><thead><tr><th>Pattern</th><th>Dir</th><th>Horizon</th><th>Graded</th><th>Win rate</th><th>Wilson 95% lower</th><th>Expectancy / $1k</th></tr></thead>' +
        '<tbody>' + body + '</tbody></table></details>';
    }
    if (prec.length) {
      var prow = prec.map(function (e) {
        return '<tr><td>' + fmtWhen(e.ts_open) + '</td><td>' + callLabel(e) + '</td><td>' +
          fmtPrice(e.entry) + '</td><td>' + fmtPrice(e.take_profit) + '</td><td>' +
          fmtPrice(e.stop_loss) + '</td><td>' + resultCell(e) + '</td></tr>';
      }).join('');
      html += '<details style="margin-top:16px;"><summary><strong>Recent pattern calls (separate ledger)</strong> — the latest pattern entries, graded in their own ledger, not the main board above</summary>' +
        '<table class="report-table"><thead><tr><th>When</th><th>Call</th>' +
        '<th>Bought (paper) at</th><th>Target</th><th>Stop</th><th>Result</th></tr></thead>' +
        '<tbody>' + prow + '</tbody></table></details>';
    }
    return html;
  }

  // Cycle scoreboard (research track, Phase 2): per-cycle-cell shadow
  // results — win rate vs the all-days base rate and the variable's
  // control band, Wilson 95% lower bound, expectancy per $1,000
  // paper. The CI is shown, never gated; promotion is Nic's call.
  // Halving rows are cross-asset evidence only (BTC itself is n≤4
  // per band) — the note says so on the row.
  function renderCycleScoreboard(st) {
    var rows = ((st && st.cycle_scoreboard) || [])
      .filter(function (r) { return r.graded > 0; });
    if (!rows.length) return '';
    function cell(v, suffix) {
      if (v === null || v === undefined) return '—';
      return v + (suffix || '');
    }
    function money(v) {
      if (v === null || v === undefined) return '—';
      return (v > 0 ? '+$' : '-$') + Math.abs(v).toFixed(2);
    }
    var body = rows.map(function (r) {
      return '<tr><td>' + esc(r.variable) + '</td><td>' + esc(r.band) +
        '</td><td>' + esc(r.direction) + '</td><td>' + esc(r.horizon) +
        '</td><td>' + r.graded + '</td><td>' + cell(r.win_rate, '%') +
        '</td><td>' + cell(r.base_rate, '%') + '</td><td>' +
        cell(r.control_rate, '%') + '</td><td>' +
        cell(r.wilson_lower_95, '%') + '</td><td>' +
        money(r.expectancy_per_1000) + '</td></tr>' +
        (r.note ? '<tr><td colspan="10" class="live-stamp">' +
          esc(r.note) + '</td></tr>' : '');
    }).join('');
    return '<details style="margin-top:16px;"><summary><strong>Cycle scoreboard (research)</strong> — shadow-graded cycle calls, 24h/7d horizons, $1,000 paper each</summary>' +
      '<p>Each cell is graded against the all-days base rate for its horizon and its variable\'s control band (neutral Fear &amp; Greed, flat dominance). Wilson 95% lower bound is shown, not gated — promotion is Nic\'s call. Expectancy is $ per $1,000 paper; the +$20 bar is a Phase 3 question.</p>' +
      '<table class="report-table"><thead><tr><th>Variable</th><th>Band</th><th>Dir</th><th>Horizon</th><th>Graded</th><th>Win rate</th><th>Base rate</th><th>Control</th><th>Wilson 95% lower</th><th>Expectancy / $1k</th></tr></thead>' +
      '<tbody>' + body + '</tbody></table></details>';
  }

  // CMI scoreboard (research track, Phase 2): per-CMI-cell shadow
  // results — regime bands (24h/7d, MANIP as both LONG and SHORT
  // cells), confluence flips (6h/24h, with CMI > 0.50 exit-trigger
  // closes counted), trap flips (6h/24h). Win rate, Wilson 95%
  // lower bound, expectancy per $1,000 paper, occurrences per week.
  // The CI is shown, never gated; promotion is Nic's call. CMI
  // measures deviation from predictable price behavior — a proxy,
  // not a detector of institutional intent.
  function renderCmiScoreboard(st) {
    var rows = ((st && st.cmi_scoreboard) || [])
      .filter(function (r) { return r.graded > 0; });
    if (!rows.length) return '';
    function cell(v, suffix) {
      if (v === null || v === undefined) return '—';
      return v + (suffix || '');
    }
    function money(v) {
      if (v === null || v === undefined) return '—';
      return (v > 0 ? '+$' : '-$') + Math.abs(v).toFixed(2);
    }
    var kindWords = { cmi_regime: 'Regime', cmi_confluence: 'Confluence',
      cmi_trap: 'Trap' };
    var body = rows.map(function (r) {
      return '<tr><td>' + esc(kindWords[r.kind] || r.kind) + '</td><td>' +
        esc(r.band) + '</td><td>' + esc(r.direction) + '</td><td>' +
        esc(r.horizon) + '</td><td>' + r.graded + '</td><td>' +
        cell(r.win_rate, '%') + '</td><td>' + cell(r.wilson_lower_95, '%') +
        '</td><td>' + money(r.expectancy_per_1000) + '</td><td>' +
        r.cmi_exits + '</td><td>' +
        cell(r.occurrences_per_week, '/wk') +
        (r.insufficient_frequency ? ' ⚠️ low frequency' : '') +
        '</td></tr>';
    }).join('');
    return '<details style="margin-top:16px;"><summary><strong>Manipulation scoreboard (research)</strong> — shadow-graded CMI calls, $1,000 paper each</summary>' +
      '<p>Regime rows grade 24h/7d; confluence and trap rows grade 6h/24h. “CMI exits” counts confluence rows closed by the CMI &gt; 0.50 exit trigger. Wilson 95% lower bound is shown, not gated — promotion is Nic\'s call. Expectancy is $ per $1,000 paper; the +$20 bar is a Phase 3 question.</p>' +
      '<table class="report-table"><thead><tr><th>Kind</th><th>Band</th><th>Dir</th><th>Horizon</th><th>Graded</th><th>Win rate</th><th>Wilson 95% lower</th><th>Expectancy / $1k</th><th>CMI exits</th><th>Frequency</th></tr></thead>' +
      '<tbody>' + body + '</tbody></table></details>';
  }

  function init() {
    if (!document.getElementById('proof-book')) return;
    var proofP = fetch('data/intraday.json', { cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { return (d && d.proof) || null; })
      .catch(function () { return null; });
    var swingP = fetch('data/history.json', { cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (h) { return (h && h.stats) || null; })
      .catch(function () { return null; });
    var findingsP = fetch('data/proof_findings.json', { cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .catch(function () { return null; });
    var ideasP = fetch('data/ideas.json', { cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .catch(function () { return null; });
    Promise.all([proofP, swingP, findingsP, ideasP]).then(function (res) { render(res[0], res[1], res[2], res[3]); });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
