#!/usr/bin/env python3
"""Coil-first BUY gate (Nic, Dec 12 2026 — "fix it").

The point: See It Before It Happens. Coil first, trap at the edge,
stop below wiggle, bank half, runner trails. The old system alerted
what already moved: movers 29.0% wins / -$793 paper, signals 40.0%,
setups (coil/accum) 67.8% / +$1,142 (Proof Book, Dec 12 2026).

Rule, every asset class (crypto/stocks/commodities/futures):
  BUY alert ONLY from a coil/trap setup:
    - coil context: coiled/coil flag, balance_score >= 0.70, or
      coil_plan attached, AND
    - playbook levels: plan with stop < entry < target and a
      playbook/trap trigger (plan.playbook, coil_plan, or the plan
      itself from a coil/accum source), AND
    - fresh price: live >= stop, not chased >2% past entry, and
      (immediate plans) within 2% below entry. Missing live fails
      closed.
  Movers and signals are SHADOW-ONLY, always — graded sealed,
  never a BUY, even if coiled (a mover already ran; the coil list
  is where that asset alerts BEFORE the move). Futures stay shadow
  until 30+ graded + Nic's approval (Dec 12 guardrail).

Also: coil timing grading (days-to-break / fake-out /
direction-hold) and the coil-vs-mover calibration report.
Pure functions, no I/O. picks.js / ticker-tape.js mirror evaluate().
Paper only — never places an order.
"""

COILED_THRESHOLD = 0.70
FRESH_PCT = 2.0
SHADOW_SOURCES = ('mover', 'signal', 'intraday_long', 'shadow',
                  'futures')
BUY_SOURCES = ('coil', 'accum', 'watch', 'swing', 'stock',
               'commodity')


def _f(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def coil_context(c):
    c = c or {}
    if c.get('coiled') or c.get('coil') or c.get('coil_plan'):
        return True
    bs = c.get('balance_score')
    return bs is not None and bs >= COILED_THRESHOLD


def plan_of(c):
    """Playbook plan: coil_plan wins, then plan, then thesis levels."""
    c = c or {}
    for key in ('coil_plan', 'plan'):
        if c.get(key):
            pl = dict(c[key])
            pl.setdefault('entry', pl.get('entry_trigger') or
                          pl.get('trigger_price'))
            pl.setdefault('take_profit', pl.get('target'))
            pl.setdefault('stop_loss', pl.get('stop'))
            return pl
    t = c.get('thesis') or {}
    if t.get('take_profit') is not None and t.get('stop_loss') is not None:
        return {'entry': t.get('entry') or c.get('price'),
                'take_profit': t.get('take_profit'),
                'stop_loss': t.get('stop_loss'),
                'exit_by': t.get('exit_by')}
    return None


def levels_ok(plan):
    if not plan:
        return False
    e, tp, sl = (_f(plan.get('entry')), _f(plan.get('take_profit')),
                 _f(plan.get('stop_loss')))
    return bool(e and tp and sl and sl < e < tp)


def fresh_ok(c, plan, live=None):
    """(ok, reason). Trap plans (trigger above spot) may sit below
    entry waiting — that is the trap, not a fake-out — but never
    below stop, never chased >2% past entry."""
    e, sl = _f((plan or {}).get('entry')), _f((plan or {}).get('stop_loss'))
    if live is None:
        live = (c or {}).get('live_price')
        if live is None:
            live = (c or {}).get('price', (c or {}).get('last'))
    live = _f(live)
    if not e or not sl:
        return False, 'no usable plan levels'
    if live is None:
        return False, 'no fresh live price — fails closed'
    if live < sl:
        return False, f'live {live:g} below stop {sl:g} — coil dead'
    if live > e * (1 + FRESH_PCT / 100):
        return False, f'live {live:g} chased >{FRESH_PCT:g}% past entry {e:g}'
    trigger = _f((plan or {}).get('trigger_price')) or \
        _f(((plan or {}).get('playbook') or {}).get('trap_trigger'))
    immediate = str((plan or {}).get('order_type') or '').upper() == 'IMMEDIATE'
    if immediate and live < e * (1 - FRESH_PCT / 100):
        return False, f'live {live:g} >{FRESH_PCT:g}% below entry {e:g} — fake-out'
    if not trigger and not immediate and live < e * (1 - FRESH_PCT / 100):
        return False, f'live {live:g} >{FRESH_PCT:g}% below entry {e:g} — fake-out'
    return True, 'fresh price holds trap/stop'


def evaluate(c, source, live=None):
    """Verdict dict: alert, shadow_only, coil, fresh_ok, reason."""
    c = c or {}
    plan = plan_of(c)
    coil = coil_context(c)
    fresh, fresh_reason = fresh_ok(c, plan, live)
    out = {'alert': False, 'shadow_only': True, 'coil': coil,
           'fresh_ok': fresh, 'source': source, 'reason': ''}
    if source in SHADOW_SOURCES:
        out['reason'] = (f'shadow-only — {source} never alerts BUY '
                         '(coil-first: alert before the move, '
                         'grade the chase in shadow)')
        return out
    if source not in BUY_SOURCES:
        out['reason'] = f'shadow-only — unknown source {source!r}'
        return out
    if c.get('news_flag'):
        out['reason'] = 'shadow-only — news-flagged, never a BUY'
        return out
    if not coil:
        out['reason'] = ('shadow-only — no coil/trap context '
                         '(need coiled, balance>=0.70, or coil_plan)')
        return out
    if not levels_ok(plan):
        out['reason'] = 'shadow-only — no playbook levels (stop<entry<target)'
        return out
    if not fresh:
        out['reason'] = 'KILLED — ' + fresh_reason
        out['fake_out'] = True
        return out
    out.update(alert=True, shadow_only=False,
               reason='coil/trap BUY: coiled + playbook levels + fresh price')
    return out


def grade_coil_timing(entry_px, target_px, stop_px, points,
                      horizon_days=7):
    """Coils predict timing, not size. points: [(ts_ms, price), ...]
    time-ordered after the call. Returns dict:
      outcome: 'break' (target first) | 'fake_out' (stop first) |
               'still_coiled' (neither inside horizon)
      days_to_break: float|None, direction_hold: bool (closed the
      horizon on the entry side of the break direction / above entry
      for LONG), fake_out: bool."""
    e, tp, sl = _f(entry_px), _f(target_px), _f(stop_px)
    pts = [(ts, _f(p)) for ts, p in (points or []) if _f(p)]
    if not (e and tp and sl) or not pts:
        return {'outcome': 'still_coiled', 'days_to_break': None,
                'fake_out': False, 'direction_hold': None}
    t0 = pts[0][0]
    for ts, p in pts:
        days = (ts - t0) / 86400000.0
        if days > horizon_days:
            break
        if p >= tp:
            return {'outcome': 'break', 'days_to_break': round(days, 3),
                    'fake_out': False, 'direction_hold': True}
        if p <= sl:
            return {'outcome': 'fake_out', 'days_to_break': None,
                    'fake_out': True, 'direction_hold': False}
    last = pts[-1][1]
    return {'outcome': 'still_coiled', 'days_to_break': None,
            'fake_out': False, 'direction_hold': last >= e}


def _agg(rows):
    closed = [r for r in rows if r.get('status') in ('won', 'lost', 'expired')]
    wins = sum(1 for r in closed if r['status'] == 'won')
    losses = sum(1 for r in closed if r['status'] == 'lost')
    exp = sum(1 for r in closed if r['status'] == 'expired')
    return {'graded': len(closed), 'wins': wins, 'losses': losses,
            'expired': exp, 'decisive': wins + losses,
            'win_rate': round(wins / (wins + losses) * 100, 1)
            if (wins + losses) else None,
            'paper_pnl_total': round(sum(r.get('paper_pnl') or 0
                                         for r in closed), 2),
            'too_few': (wins + losses) < 30}


def calibration_report(record, cumulative=None, psych_record=None):
    """Coil vs mover vs signal, plain numbers. Setup = coil/accum
    plans (the coil lane); mover/signal = the chase lanes, now
    shadow-only. Cumulative rolled-off counters fold in by kind."""
    record = record or []
    lanes = {'coil_setup': [r for r in record if r.get('kind') == 'setup'],
             'mover': [r for r in record if r.get('kind') == 'mover'],
             'signal': [r for r in record if r.get('kind') == 'signal']}
    out = {k: _agg(v) for k, v in lanes.items()}
    kind_lane = {'setup': 'coil_setup', 'mover': 'mover',
                 'signal': 'signal'}
    for key, row in (cumulative or {}).items():
        lane = kind_lane.get(str(key).split('|')[0])
        if not lane:
            continue
        a = out[lane]
        for f in ('graded', 'wins', 'losses', 'expired'):
            a[f] += row.get(f, 0)
        a['paper_pnl_total'] = round(a['paper_pnl_total'] +
                                     row.get('paper_pnl_total', 0), 2)
        a['decisive'] = a['wins'] + a['losses']
        a['win_rate'] = (round(a['wins'] / a['decisive'] * 100, 1)
                         if a['decisive'] else None)
        a['too_few'] = a['decisive'] < 30
    # Coil timing from the coil_charge shadow lane.
    timing = [r for r in (psych_record or [])
              if r.get('kind') == 'coil_charge'
              and r.get('status') in ('won', 'lost', 'expired')]
    breaks = [r for r in timing if r['status'] == 'won']
    fakes = [r for r in timing if r['status'] == 'lost']
    still = [r for r in timing if r['status'] == 'expired']
    dtb = [r['coil_timing']['days_to_break'] for r in breaks
           if (r.get('coil_timing') or {}).get('days_to_break') is not None]
    holds = [r['coil_timing']['direction_hold'] for r in timing
             if (r.get('coil_timing') or {}).get('direction_hold') is not None]
    out['coil_timing'] = {
        'graded': len(timing), 'breaks': len(breaks),
        'fake_outs': len(fakes), 'still_coiled': len(still),
        'avg_days_to_break': round(sum(dtb) / len(dtb), 2) if dtb else None,
        'direction_hold_rate': (round(sum(1 for h in holds if h) /
                                      len(holds) * 100, 1) if holds else None),
        'too_few': len(timing) < 30}
    c, m, s = out['coil_setup'], out['mover'], out['signal']
    out['line'] = (
        f"Coil/setup {c['win_rate']}% decisive ({c['wins']}W/{c['losses']}L, "
        f"{c['expired']} expired, ${c['paper_pnl_total']:+,.2f} paper) vs "
        f"mover {m['win_rate']}% ({m['wins']}W/{m['losses']}L, "
        f"${m['paper_pnl_total']:+,.2f}) vs signal {s['win_rate']}% "
        f"({s['wins']}W/{s['losses']}L, ${s['paper_pnl_total']:+,.2f}). "
        f"Coil timing: {len(breaks)} breaks / {len(fakes)} fake-outs / "
        f"{len(still)} still coiled"
        + (f", avg {out['coil_timing']['avg_days_to_break']}d to break."
           if dtb else " (days-to-break collecting)."))
    return out
