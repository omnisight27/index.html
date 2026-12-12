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

Pure functions, no I/O. picks.js / ticker-tape.js mirror this gate.
Paper only — never places an order.
"""

COILED_THRESHOLD = 0.70
FRESH_BELOW_ENTRY_PCT = 2.0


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
    live = live_price if live_price is not None else (
        m.get('live_price') if m.get('live_price') is not None
        else m.get('price'))
    fresh_ok, fresh_reason = fresh_price_ok(plan, live)
    coil = coil_trap_context(m)
    out = {'alert': False, 'shadow_only': False, 'fake_out': False,
           'would_be_buy': would, 'coil_trap': coil,
           'fresh_ok': fresh_ok, 'live_price': _f(live), 'reason': ''}
    if not would:
        out['reason'] = 'not a mover buy candidate (plan/tradable/1h/24h gate)'
        return out
    if not fresh_ok:
        out.update(shadow_only=True, fake_out=True,
                   reason='KILLED — ' + fresh_reason)
        return out
    if not coil:
        out.update(shadow_only=True,
                   reason=('shadow-only — no coil/trap context, chasing a '
                           'mover breaks the Dec 11 playbook (trap at coil '
                           'edge, never chase)'))
        return out
    out.update(alert=True,
               reason='mover buy: fresh price holds + coil/trap context')
    return out
