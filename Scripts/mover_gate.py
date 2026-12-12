#!/usr/bin/env python3
"""Mover BUY gate (Nic, Dec 12 2026 — PONS fake-out).

Issue: PONS alerted as a BUY (entry .1564, stop .153707) when live
price was already .1494 — through the stop, never held entry. The old
gate only checked plan + tradable + chg_1h>0 + chg_24h>=15: no
fresh-price recheck, no coil, no trap. A chased mover, violating the
Dec 11 playbook (trap at coil edge, never chase the middle).

Solution — a mover alerts as BUY only if ALL hold:
  1. plan + tradable + chg_1h > 0 + chg_24h >= 15 (old gate), AND
  2. FRESH-PRICE RECHECK: live price >= stop AND within 2% below
     entry (live >= entry*0.98). No live price = no alert. A failed
     recheck is a fake-out: killed, graded in the sealed shadow
     ledger (kind='mover_fakeout'), never alerted.
  3. COIL/TRAP CONTEXT: coiled flag, balance_score >= 0.70, or a
     coil_plan attached. Without it the mover is shadow-only —
     graded, never a BUY (no chase).

Fix movers (Nic, Dec 12 later — "movers suck, fix movers"): a mover
never alerts BUY directly. It becomes a SHADOW candidate only after a
PULLBACK RETEST: price pulled back >=3% off the 24h high (or back to
within 2% of the breakout/coil edge when no high is stamped), holds
the coil edge/support (live within -1%..+3% of support, above stop),
fresh price present, and playbook trap levels exist (trap trigger just
above support, stop below support/wiggle, target prior high or plan
target, reward:risk >= 1.5). Retest vs chase are graded as paired
sealed shadow rows (mover_retest vs mover_chase) with calibration —
proof decides if retests earn promotion; until 30+ decisive retests
beat chase, movers stay shadow-only.

Pure functions, no I/O. picks.js / ticker-tape.js mirror this gate.
Paper only — never places an order.
"""

COILED_THRESHOLD = 0.70
FRESH_BELOW_ENTRY_PCT = 2.0
PULLBACK_MIN_PCT = 3.0      # off 24h high to count as a pullback
RETEST_BAND_LOW_PCT = 1.0   # live may dip 1% under support, no more
RETEST_BAND_HIGH_PCT = 3.0  # live within 3% above support = at edge
RETEST_MIN_RR = 1.5


def _f(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def coil_trap_context(m):
    """Dec 11 playbook context: was this compressing at a coil edge
    before it moved, or is it just a chase?"""
    m = m or {}
    if m.get('coiled') or m.get('coil') or m.get('coil_plan'):
        return True
    bs = m.get('balance_score')
    return bs is not None and bs >= COILED_THRESHOLD


def fresh_price_ok(plan, live_price):
    """(ok, reason). Live must be >= stop and within 2% below entry.
    Missing live price fails closed — stale tape never alerts."""
    plan = plan or {}
    entry, stop = _f(plan.get('entry')), _f(plan.get('stop_loss'))
    live = _f(live_price)
    if entry is None or stop is None:
        return False, 'no usable plan levels'
    if live is None:
        return False, 'no fresh live price — recheck cannot pass'
    if live < stop:
        return False, f'live {live:g} below stop {stop:g} — fake-out, plan dead'
    if live < entry * (1 - FRESH_BELOW_ENTRY_PCT / 100):
        return False, (f'live {live:g} more than {FRESH_BELOW_ENTRY_PCT:g}% '
                       f'below entry {entry:g} — fake-out')
    return True, 'fresh price holds entry/stop'


def support_edge(m):
    """Coil edge / support a retest must hold: explicit edge fields
    first, then coil_plan trigger/entry, then the mover plan entry
    (the breakout level price ran from). None = no edge, no retest."""
    m = m or {}
    for k in ('coil_edge', 'support', 'retest_support', 'breakout_level'):
        v = _f(m.get(k))
        if v:
            return v
    cp = m.get('coil_plan') or {}
    v = _f(cp.get('trigger_price')) or _f(cp.get('entry'))
    if v:
        return v
    return _f((m.get('plan') or {}).get('entry'))


def retest_plan(m, live):
    """Playbook trap levels for a pullback retest, or None.
    Trap trigger just above support (wait for reclaim/hold, never
    chase), stop below support by the plan's risk width bounded
    1-4% (below wiggle), target prior 24h high if it pays >=3%,
    else plan target. Reward:risk must clear RETEST_MIN_RR."""
    m = m or {}
    plan = m.get('plan') or {}
    support = support_edge(m)
    live = _f(live)
    if not support or not live:
        return None
    entry = support * 1.005
    plan_risk = None
    pe, ps = _f(plan.get('entry')), _f(plan.get('stop_loss'))
    if pe and ps and pe > ps:
        plan_risk = (pe - ps) / pe
    risk_pct = min(0.04, max(0.01, plan_risk or 0.02))
    stop = support * (1 - risk_pct)
    high = _f(m.get('high_24h'))
    target = high if (high and high >= entry * 1.03) else _f(plan.get('take_profit'))
    if not target or not (stop < entry < target):
        return None
    rr = (target - entry) / (entry - stop)
    if rr < RETEST_MIN_RR:
        return None
    return {'entry': entry, 'trigger_price': entry,
            'take_profit': target, 'stop_loss': stop,
            'support': support, 'reward_risk': round(rr, 2),
            'order_type': 'RETEST_TRAP',
            'watch_for': (f"Pullback retest: trap buy stop at {entry:g} "
                          f"only if support {support:g} holds; wrong "
                          f"below {stop:g}; bank half at {target:g}, "
                          f"runner trails. Shadow only — paper proof.")}


def retest_verdict(m, live):
    """(candidate, stage, plan, reason). Candidate only on a real
    pullback that holds the edge with fresh price + trap levels."""
    m = m or {}
    live = _f(live)
    support = support_edge(m)
    if live is None:
        return False, 'no_fresh_price', None, 'no fresh live price — fails closed'
    if not support:
        return False, 'no_edge', None, 'no coil edge/support stamped — no retest'
    high = _f(m.get('high_24h'))
    if high and high > live:
        pullback_pct = (high - live) / high * 100
        pulled = pullback_pct >= PULLBACK_MIN_PCT
    else:
        # No high stamped: back at the edge AND cooling (chg_1h<=0)
        # is the pullback evidence. Still ripping +1h at the edge is
        # a chase, not a retest (PONS stale-tape guard).
        pullback_pct = None
        pulled = (live <= support * (1 + RETEST_BAND_HIGH_PCT / 100)
                  and (m.get('chg_1h') or 0) <= 0)
    if not pulled:
        return False, 'chase', None, (
            'still extended — no pullback retest yet'
            + (f' ({pullback_pct:.1f}% off high, need {PULLBACK_MIN_PCT:g}%)'
               if pullback_pct is not None else ''))
    if live < support * (1 - RETEST_BAND_LOW_PCT / 100):
        return False, 'retest_broken', None, (
            f'live {live:g} broke support {support:g} — retest failed, '
            'fake-out lane')
    if live > support * (1 + RETEST_BAND_HIGH_PCT / 100):
        return False, 'chase', None, (
            f'live {live:g} >{RETEST_BAND_HIGH_PCT:g}% above support '
            f'{support:g} — middle of range, no-trade land')
    plan = retest_plan(m, live)
    if not plan:
        return False, 'no_trap_levels', None, (
            'retest holds edge but trap levels fail '
            f'(need stop<entry<target, RR>={RETEST_MIN_RR:g})')
    return True, 'retest_candidate', plan, (
        f'pullback retest holds support {support:g} — shadow '
        f'candidate, trap {plan["entry"]:g} / stop '
        f'{plan["stop_loss"]:g} / target {plan["take_profit"]:g} '
        f'(RR {plan["reward_risk"]:g})')


def _agg(rows):
    closed = [r for r in rows if r.get('status') in ('won', 'lost', 'expired')]
    wins = sum(1 for r in closed if r['status'] == 'won')
    losses = sum(1 for r in closed if r['status'] == 'lost')
    exp = sum(1 for r in closed if r['status'] == 'expired')
    dec = wins + losses
    return {'graded': len(closed), 'wins': wins, 'losses': losses,
            'expired': exp, 'decisive': dec,
            'win_rate': round(wins / dec * 100, 1) if dec else None,
            'paper_pnl_total': round(sum(r.get('paper_pnl') or 0
                                         for r in closed), 2),
            'too_few': dec < 30}


def calibration_report(psych_record):
    """Retest vs chase vs fake-out, plain numbers. Legacy
    mover_shadow rows count as chase (that is what they graded)."""
    rec = psych_record or []
    lanes = {
        'retest': [r for r in rec if r.get('kind') == 'mover_retest'],
        'chase': [r for r in rec if r.get('kind') in
                  ('mover_chase', 'mover_shadow')],
        'fakeout': [r for r in rec if r.get('kind') == 'mover_fakeout'],
    }
    out = {k: _agg(v) for k, v in lanes.items()}
    r, c, f = out['retest'], out['chase'], out['fakeout']
    out['promotable'] = bool(
        r['decisive'] >= 30 and c['decisive'] >= 30
        and r['win_rate'] is not None and c['win_rate'] is not None
        and r['win_rate'] > c['win_rate']
        and r['paper_pnl_total'] > 0)
    out['line'] = (
        f"Mover retest {r['win_rate']}% decisive "
        f"({r['wins']}W/{r['losses']}L, {r['expired']} expired, "
        f"${r['paper_pnl_total']:+,.2f} paper) vs chase "
        f"{c['win_rate']}% ({c['wins']}W/{c['losses']}L, "
        f"${c['paper_pnl_total']:+,.2f}) vs fake-out "
        f"{f['graded']} killed (${f['paper_pnl_total']:+,.2f}). "
        + ('Retest promotable — Nic approval still required.'
           if out['promotable'] else
           'Shadow-only until 30+ decisive retests beat chase.'))
    return out


def grade_levels(entry, take_profit, stop_loss, prices,
                 window_over=False, cost_pct=1.4):
    """Grade a shadow row on ITS OWN levels (retest trap vs chase
    plan), first touch wins. Returns (status, result_pct) or
    (None, None) to stay open. Expired grades at last price drift
    net of costs; win iff drift covers costs."""
    e, tp, sl = _f(entry), _f(take_profit), _f(stop_loss)
    if not (e and tp and sl and sl < e < tp):
        return None, None
    series = [p for p in (_f(x) for x in (prices or [])) if p]
    for p in series:
        if p >= tp:
            return 'won', round((tp - e) / e * 100 - cost_pct, 2)
        if p <= sl:
            return 'lost', round(-((e - sl) / e * 100 + cost_pct), 2)
    if not window_over:
        return None, None
    last = series[-1] if series else e
    drift = (last - e) / e * 100 - cost_pct
    return ('won' if drift > 0 else 'expired'), round(drift, 2)


def evaluate_mover(m, live_price=None):
    """Full mover verdict. Returns dict:
    alert (bool, may BUY-alert), shadow_only, fake_out, would_be_buy
    (passed the old gate), coil_trap, fresh_ok, reason (plain English).
    live_price defaults to the mover's stamped live_price, then price.
    """
    m = m or {}
    plan = m.get('plan')
    tradable = bool(m.get('tradable'))
    would = bool(plan and tradable and (m.get('chg_1h') or 0) > 0
                 and (m.get('chg_24h') or 0) >= 15)
    # Retest universe is wider: a pullback means chg_1h may be down —
    # that is the point. Plan + tradable + ran >=15% 24h qualifies
    # for shadow retest/chase grading, never for a BUY alert.
    universe = bool(plan and tradable and (m.get('chg_24h') or 0) >= 15)
    live = live_price if live_price is not None else (
        m.get('live_price') if m.get('live_price') is not None
        else m.get('price'))
    fresh_ok, fresh_reason = fresh_price_ok(plan, live)
    coil = coil_trap_context(m)
    cand, stage, rplan, rreason = retest_verdict(m, live)
    out = {'alert': False, 'shadow_only': True, 'fake_out': False,
           'would_be_buy': would, 'in_universe': universe,
           'coil_trap': coil, 'fresh_ok': fresh_ok,
           'live_price': _f(live), 'support': support_edge(m),
           'retest_candidate': bool(cand and universe),
           'retest_plan': rplan if (cand and universe) else None,
           'stage': stage, 'reason': ''}
    if not universe:
        out['stage'] = 'not_mover'
        out['reason'] = 'not a mover candidate (plan/tradable/24h>=15 gate)'
        return out
    if stage == 'retest_broken' or (would and not fresh_ok):
        out.update(fake_out=True, stage='fake_out',
                   reason='KILLED — ' + (rreason if stage == 'retest_broken'
                                         else fresh_reason))
        return out
    # Movers NEVER alert BUY directly (coil-first). Best case is a
    # pullback-retest shadow candidate with trap levels; everything
    # else grades as chase in shadow.
    out['reason'] = 'shadow-only — ' + rreason
    return out
