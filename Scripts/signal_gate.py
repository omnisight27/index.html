#!/usr/bin/env python3
"""Signal confirmation gate (Nic, Dec 12 2026 — "fix signals").

Signals are below par: 40.0% decisive wins / -$190 paper (Proof
Book, Dec 12 2026), and calibration is worse — the 60-69 bucket
stated ~65% and hit 45.5% (11 decisive). A raw signal therefore
never counts and never alerts BUY (coil-first rebuild, f107275).

A signal only COUNTS when all three hold:
  1. Coil context — coiled flag, balance_score >= 0.70, or
     coil_plan (same definition as coil_gate.coil_context).
  2. Psychology OR positioning confirmation, direction-aligned:
       psych LONG:  accumulation stage confirmed, or panic stage
                    with Fear & Greed <= 20 (extreme fear —
                    big players accumulate, Nic's Dec 8 pattern).
       psych SHORT: Fear & Greed >= 75 (euphoria).
       positioning: Hyperliquid funding squeeze/crowded or FINRA
                    short-volume fuel, direction matching the
                    signal (computed by positioning_feed, passed
                    in — this module stays pure).
     Missing data never confirms; nothing is guessed.
  3. Calibration bucket earns it: the signal's stated-confidence
     bucket (60-69/70-79/80-89/90+) has actual win rate >= 60%
     over >= 30 decisive graded calls. Stated >= 60 alone is
     marketing; actual >= 60 is proof.

Grading (sealed shadow, psych ledger, never a BUY input):
  signal_raw       — every top signal, as-is.
  signal_confirmed — coil + psych/positioning confirmed subset,
                     graded even before calibration passes, so
                     the subset can earn (or fail) its record.
                     `counts` flips True only when calibration
                     also passes. Confirmed vs raw is the test:
                     if confirmation doesn't lift the win rate,
                     signals stay dead.
Pure functions, no I/O. Paper only — never places an order.
"""

COILED_THRESHOLD = 0.70
CALIB_MIN_ACTUAL_PCT = 60.0
CALIB_MIN_DECISIVE = 30
FG_EXTREME_FEAR = 20
FG_EUPHORIA = 75
BUCKETS = (('60-69', 60, 70), ('70-79', 70, 80),
           ('80-89', 80, 90), ('90+', 90, 101))


def coil_context(sig):
    sig = sig or {}
    if sig.get('coiled') or sig.get('coil') or sig.get('coil_plan'):
        return True
    bs = sig.get('balance_score')
    return bs is not None and bs >= COILED_THRESHOLD


def psych_confirmation(direction, psych):
    """(bool, reason). Direction-aligned psychology only."""
    psych = psych or {}
    stages = psych.get('stages') or {}
    fg = psych.get('fear_greed_crypto')
    if direction == 'LONG':
        if stages.get('accumulation'):
            return True, 'psych: accumulation stage confirmed'
        if stages.get('panic') and fg is not None and fg <= FG_EXTREME_FEAR:
            return True, f'psych: panic + Fear&Greed {fg:g} extreme fear'
        return False, 'psych: no accumulation/extreme-fear confirmation'
    if direction == 'SHORT':
        if fg is not None and fg >= FG_EUPHORIA:
            return True, f'psych: Fear&Greed {fg:g} euphoria'
        return False, 'psych: no euphoria confirmation for SHORT'
    return False, 'psych: unknown direction'


def positioning_confirmation(direction, pos_direction, pos_band=None):
    """(bool, reason). pos_direction from positioning_feed
    hl_shadow_signal / finra_shadow_signal, or None."""
    if not pos_direction:
        return False, 'positioning: no squeeze/crowded/fuel read'
    if pos_direction == direction:
        return True, f'positioning: {pos_band or pos_direction} aligns'
    return False, (f'positioning: {pos_band or pos_direction} '
                   f'opposes {direction}')


def bucket_for(confidence):
    try:
        conf = float(confidence)
    except (TypeError, ValueError):
        return None
    for label, lo, hi in BUCKETS:
        if lo <= conf < hi:
            return label
    return None


def calibration_ok(confidence, calibration):
    """(bool, detail dict). Bucket actual >= 60% over >= 30
    decisive. `calibration` is proof_calibration() output
    ({'buckets': [...]}) or a plain {label: row} dict."""
    label = bucket_for(confidence)
    detail = {'bucket': label, 'stated': confidence,
              'actual_win_rate': None, 'decisive': 0,
              'min_actual_pct': CALIB_MIN_ACTUAL_PCT,
              'min_decisive': CALIB_MIN_DECISIVE}
    if not label:
        detail['reason'] = 'stated confidence below 60 — no bucket'
        return False, detail
    rows = (calibration or {}).get('buckets') or []
    if isinstance(rows, dict):
        rows = list(rows.values())
    row = next((r for r in rows if r.get('bucket') == label), None)
    if not row:
        detail['reason'] = f'no calibration record for bucket {label}'
        return False, detail
    detail['actual_win_rate'] = row.get('actual_win_rate')
    detail['decisive'] = row.get('decisive') or 0
    detail['stated_mid_pct'] = row.get('stated_mid_pct')
    if detail['decisive'] < CALIB_MIN_DECISIVE:
        detail['reason'] = (f"bucket {label} too few decisive "
                            f"({detail['decisive']}<{CALIB_MIN_DECISIVE})")
        return False, detail
    if (detail['actual_win_rate'] is None
            or detail['actual_win_rate'] < CALIB_MIN_ACTUAL_PCT):
        detail['reason'] = (f"bucket {label} actual "
                            f"{detail['actual_win_rate']}% < 60% stated-vs-actual")
        return False, detail
    detail['reason'] = (f"bucket {label} actual "
                        f"{detail['actual_win_rate']}% over "
                        f"{detail['decisive']} decisive — earns it")
    return True, detail


def evaluate(sig, psych=None, pos_direction=None, pos_band=None,
             calibration=None):
    """Verdict: alert always False, shadow_only always True.
    confirmed = coil + (psych|positioning). counts = confirmed
    + calibration bucket actual>=60 over >=30 decisive."""
    sig = sig or {}
    direction = sig.get('direction') or 'LONG'
    coil = coil_context(sig)
    psych_ok, psych_reason = psych_confirmation(direction, psych)
    pos_ok, pos_reason = positioning_confirmation(
        direction, pos_direction, pos_band)
    confirm_ok = psych_ok or pos_ok
    calib_ok, calib = calibration_ok(sig.get('confidence'), calibration)
    confirmed = bool(coil and confirm_ok)
    counts = bool(confirmed and calib_ok)
    reasons = []
    reasons.append('coil context' if coil else 'no coil context')
    reasons.append(psych_reason if psych_ok else pos_reason
                   if pos_ok else psych_reason + '; ' + pos_reason)
    reasons.append(calib['reason'])
    if counts:
        verdict = 'COUNTS (shadow): coil + confirmation + calibration'
    elif confirmed:
        verdict = 'confirmed subset, does not count yet — calibration'
    else:
        verdict = 'raw only — does not count'
    return {
        'alert': False, 'shadow_only': True,
        'confirmed': confirmed, 'counts': counts,
        'coil': coil, 'psych_ok': psych_ok, 'positioning_ok': pos_ok,
        'calibration_ok': calib_ok, 'calibration': calib,
        'direction': direction, 'verdict': verdict,
        'reason': verdict + ' [' + '; '.join(reasons) + ']',
    }


def lane_report(psych_record, cumulative=None):
    """Confirmed vs raw, plain numbers, from psych-ledger rows
    (kind signal_confirmed / signal_raw) + rolled-off cumulative
    keyed 'kind|band|direction|horizon'."""
    def agg(rows):
        closed = [r for r in rows
                  if r.get('status') in ('won', 'lost', 'expired')]
        wins = sum(1 for r in closed if r['status'] == 'won')
        losses = sum(1 for r in closed if r['status'] == 'lost')
        exp = sum(1 for r in closed if r['status'] == 'expired')
        return {'graded': len(closed), 'wins': wins, 'losses': losses,
                'expired': exp, 'decisive': wins + losses,
                'win_rate': round(wins / (wins + losses) * 100, 1)
                if (wins + losses) else None,
                'paper_pnl_total': round(sum(r.get('paper_pnl') or 0
                                             for r in closed), 2),
                'too_few': (wins + losses) < CALIB_MIN_DECISIVE}
    rec = psych_record or []
    out = {'confirmed': agg([r for r in rec
                             if r.get('kind') == 'signal_confirmed']),
           'raw': agg([r for r in rec
                       if r.get('kind') == 'signal_raw'])}
    for key, row in (cumulative or {}).items():
        kind = str(key).split('|')[0]
        lane = {'signal_confirmed': 'confirmed',
                'signal_raw': 'raw'}.get(kind)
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
        a['too_few'] = a['decisive'] < CALIB_MIN_DECISIVE
    c, r = out['confirmed'], out['raw']
    out['line'] = (
        f"Signals confirmed {c['win_rate']}% decisive "
        f"({c['wins']}W/{c['losses']}L, ${c['paper_pnl_total']:+,.2f} paper) "
        f"vs raw {r['win_rate']}% ({r['wins']}W/{r['losses']}L, "
        f"${r['paper_pnl_total']:+,.2f}). "
        + ('Confirmation lifts it — still shadow until calibration '
           'bucket actual>=60 over 30+ decisive + Nic approval.'
           if (c['win_rate'] is not None and r['win_rate'] is not None
               and c['win_rate'] > r['win_rate'])
           else 'Collecting proof — signals do not count yet.'))
    return out
