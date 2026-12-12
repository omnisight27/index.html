#!/usr/bin/env python3
"""Crowd Cup playbook (Nic, Dec 11 2026) — codified rules.

What won Dec 11, plain: traps at coil edges (never chase the middle),
stops below normal wiggle, trail winners up (7080->7110 banked +$887),
take half at target / let half run, size discipline (1 contract school,
scale only when clean), verify the scoreboard, paper first.

Pure functions, no I/O. Attached to every BUY plan as plan['playbook'];
shadow-graded vs raw plans in the sealed ledger (intraday.py).
Paper only — this module never places an order.
"""

RULES = [
    'Trap, don\'t chase: resting stop order at the coil edge; the '
    'middle of the range is no-trade land.',
    'Stop below the wiggle: invalidation sits outside normal noise, '
    'so a routine dip does not tag it.',
    'Trail winners up: as price runs, the stop follows below the '
    'peak — visible on the rise, never loosened.',
    'Take half at target, let half run behind the trail.',
    'Size discipline: 1 unit is school; scale only when the setup '
    'is clean and the stop is defined.',
    'Verify the scoreboard: check fills/leaderboard/record before '
    'trusting any number.',
    'Paper first: no real money until the Proof Book proves it.',
]


def _fmt(p):
    if p is None:
        return '?'
    if abs(p) >= 100:
        return f'${p:,.0f}'
    if abs(p) >= 1:
        return f'${p:,.2f}'
    return f'${p:.6g}'


def build_playbook(plan, direction='LONG', spot=None):
    """Playbook card for one plan dict (entry/take_profit/stop_loss,
    optional trigger_price/runner_target/trail_gap_pct). Returns None
    on unusable levels — never invented numbers."""
    if not plan:
        return None
    try:
        entry = float(plan.get('entry'))
        tp = float(plan.get('take_profit'))
        sl = float(plan.get('stop_loss'))
    except (TypeError, ValueError):
        return None
    if not (entry > 0 and tp > 0 and sl > 0):
        return None
    direction = (direction or 'LONG').upper()
    is_long = direction != 'SHORT'
    sign = 1 if is_long else -1
    trap = plan.get('trigger_price') or entry
    try:
        trap = float(trap)
    except (TypeError, ValueError):
        trap = entry
    runner = plan.get('runner_target') or plan.get('stretch_target')
    risk = abs(entry - sl)
    reward = abs(tp - entry)
    # Trail schedule in R steps (Dec 11: 7080->7092->7102->7110 as
    # price ran): halfway to target, stop to breakeven; at target,
    # bank half and trail the runner one risk-unit behind the peak.
    half_way = entry + sign * reward / 2
    trail = [
        {'when_price': round(half_way, 10), 'move_stop_to': entry,
         'note': 'Halfway to target: stop to breakeven — trade '
                 'cannot lose now.'},
        {'when_price': tp,
         'move_stop_to': round(entry + sign * reward / 2, 10),
         'note': 'Target hit: bank half, trail the rest.'},
    ]
    if runner:
        trail.append(
            {'when_price': float(runner),
             'move_stop_to': round(float(runner) - sign * risk, 10),
             'note': 'Runner target: stop one risk-unit behind; '
                     'let it ride until tagged.'})
    chase = bool(spot and is_long and spot > trap * 1.02) or \
        bool(spot and not is_long and spot < trap * 0.98)
    card = (
        f"Trap {'buy' if is_long else 'sell'} stop at {_fmt(trap)} — "
        f"wait for price to come to you, never chase the middle. "
        f"Wrong below {_fmt(sl)}" if is_long else
        f"Trap sell stop at {_fmt(trap)} — wait for price to come "
        f"to you, never chase the middle. Wrong above {_fmt(sl)}")
    card += (f" (stop sits outside normal wiggle). Bank half at "
             f"{_fmt(tp)}, let half run"
             + (f" to {_fmt(float(runner))}" if runner else "")
             + f" behind a trailing stop. Size: 1 unit school, "
               f"scale only when clean. Paper first; verify the "
               f"scoreboard.")
    if chase:
        card += (' Price is already past the trap — chasing now '
                 'breaks the playbook; wait for the retest.')
    return {
        'trap_trigger': trap,
        'trap_order': 'BUY_STOP' if is_long else 'SELL_STOP',
        'invalidation': sl,
        'take_half_at': tp,
        'take_half_pct': 50,
        'runner_target': float(runner) if runner else None,
        'trail_schedule': trail,
        'trail_gap_pct': plan.get('trail_gap_pct'),
        'risk_pct': round(risk / entry * 100, 2),
        'reward_risk': round(reward / risk, 2) if risk else None,
        'size_rule': '1 unit school; scale only when clean',
        'chase_warning': chase,
        'card_text': card,
        'rules': RULES,
    }
