#!/usr/bin/env python3
"""Coil timing fix (Nic, Dec 12 2026 — "Fix it").

Diagnosis from the Proof Book: setup lane 425 graded, 40W/19L,
366 expired (86.1%). Of the expired, 316 never triggered — the
accum trigger window was 3h and the coil window 6h, while
compression resolves over days. Timing was the failure, not
direction (67.8% decisive wins).

Fix, two parts:
  1. Charge-based window: a fully-loaded coil (charge>=75) breaks
     soon -> 24h; loading (50-74) -> 72h; early (<50) or unknown
     -> 7d / 72h. Accum trigger window 3h -> 72h.
  2. Sealed shadow variants: every coil also grades paired
     24h / 72h / 7d rows (kind 'coil_timing', psych ledger, fixed
     +4.2/-2.1 levels, days-to-break stamped) so the best horizon
     is picked BY PROOF: promotable only at >=30 decisive,
     positive paper, best expectancy. Until then the charge map
     above is provisional and labeled as such.

Pure functions, no I/O. Paper only.
"""

VARIANTS_H = (24, 72, 168)
VARIANT_LABELS = {24: '24h', 72: '72h', 168: '7d'}
MIN_DECISIVE = 30


def horizon_for_charge(score):
    """Provisional charge -> window hours. Loaded breaks sooner;
    early coil needs the long window. Unknown charge: 72h middle."""
    try:
        s = float(score)
    except (TypeError, ValueError):
        return 72
    if s >= 75:
        return 24
    if s >= 50:
        return 72
    return 168


def charge_tier(score):
    try:
        s = float(score)
    except (TypeError, ValueError):
        return 'charge?'
    return ('charge75+' if s >= 75 else
            'charge50-74' if s >= 50 else 'charge<50')


def expired_analysis(record, cumulative=None):
    """Why setups expired: never-triggered vs triggered-but-neither
    level inside the window. Visible ledger + rolled cumulative."""
    graded = wins = losses = expired = never = 0
    for e in record or []:
        if e.get('kind') != 'setup':
            continue
        st = e.get('status')
        if st not in ('won', 'lost', 'expired'):
            continue
        graded += 1
        wins += st == 'won'
        losses += st == 'lost'
        expired += st == 'expired'
        never += bool(st == 'expired' and e.get('never_triggered'))
    for key, row in (cumulative or {}).items():
        if str(key).split('|')[0] != 'setup':
            continue
        graded += row.get('graded', 0)
        wins += row.get('wins', 0)
        losses += row.get('losses', 0)
        expired += row.get('expired', 0)
        never += row.get('never_triggered', 0)
    return {
        'graded': graded, 'wins': wins, 'losses': losses,
        'expired': expired, 'never_triggered': never,
        'triggered_expired': expired - never,
        'expired_pct': round(expired / graded * 100, 1) if graded else None,
        'never_triggered_pct_of_expired': (
            round(never / expired * 100, 1) if expired else None),
        'line': (f"{expired} of {graded} setups expired "
                 f"({round(expired / graded * 100, 1) if graded else 0}%); "
                 f"{never} never triggered inside the old 3-6h window, "
                 f"{expired - never} triggered but hit neither level. "
                 f"Timing failure, not direction."),
    }


def _variant_bucket():
    return {'graded': 0, 'wins': 0, 'losses': 0, 'expired': 0,
            'open': 0, 'paper_pnl_total': 0.0, 'breaks': 0,
            'fake_outs': 0, '_dtb': []}


def variant_report(psych_record, psych_cumulative=None):
    """24h vs 72h vs 7d sealed shadow proof. Best-by-proof only
    when a variant clears >=30 decisive + positive paper; the
    provisional leader (>=10 decisive) is labeled, never promoted."""
    rows = {VARIANT_LABELS[h]: _variant_bucket() for h in VARIANTS_H}
    for e in psych_record or []:
        if e.get('kind') != 'coil_timing':
            continue
        b = rows.get(e.get('horizon'))
        if b is None:
            continue
        st = e.get('status')
        if st == 'open':
            b['open'] += 1
            continue
        if st not in ('won', 'lost', 'expired'):
            continue
        b['graded'] += 1
        b[{'won': 'wins', 'lost': 'losses',
           'expired': 'expired'}[st]] += 1
        if e.get('psych_expired'):
            b['expired'] += 1
        b['paper_pnl_total'] += e.get('paper_pnl') or 0
        ct = e.get('coil_timing') or {}
        if ct.get('outcome') == 'break':
            b['breaks'] += 1
            if ct.get('days_to_break') is not None:
                b['_dtb'].append(ct['days_to_break'])
        elif ct.get('outcome') == 'fake_out':
            b['fake_outs'] += 1
    for key, row in (psych_cumulative or {}).items():
        parts = str(key).split('|')
        if len(parts) != 4 or parts[0] != 'coil_timing':
            continue
        b = rows.get(parts[3])
        if b is None:
            continue
        for f in ('graded', 'wins', 'losses', 'expired'):
            b[f] += row.get(f, 0)
        b['paper_pnl_total'] += row.get('paper_pnl_total', 0)
    out = {}
    for label, b in rows.items():
        decisive = b['wins'] + b['losses']
        dtb = b.pop('_dtb')
        b['paper_pnl_total'] = round(b['paper_pnl_total'], 2)
        b['decisive'] = decisive
        b['win_rate'] = (round(b['wins'] / decisive * 100, 1)
                         if decisive else None)
        b['expectancy_per_1000'] = (
            round(b['paper_pnl_total'] / b['graded'], 2)
            if b['graded'] else None)
        b['avg_days_to_break'] = (round(sum(dtb) / len(dtb), 2)
                                  if dtb else None)
        b['promotable'] = bool(decisive >= MIN_DECISIVE
                               and b['paper_pnl_total'] > 0)
        out[label] = b
    eligible = [k for k, b in out.items() if b['promotable']]
    best = (max(eligible, key=lambda k: (
        out[k]['expectancy_per_1000'] or -1e9,
        out[k]['win_rate'] or 0)) if eligible else None)
    prov_pool = [k for k, b in out.items() if b['decisive'] >= 10]
    provisional = (max(prov_pool, key=lambda k: (
        out[k]['expectancy_per_1000'] or -1e9,
        out[k]['win_rate'] or 0)) if prov_pool else None)
    return {
        'variants': out,
        'best_by_proof': best,
        'provisional_leader': provisional,
        'charge_map_provisional': best is None,
        'line': (
            f"Coil horizon shadow: " + "; ".join(
                f"{k} {b['wins']}W/{b['losses']}L/{b['expired']}exp "
                f"(${b['paper_pnl_total']:+,.2f}"
                + (f", avg {b['avg_days_to_break']}d to break"
                   if b['avg_days_to_break'] is not None else "")
                + ")"
                for k, b in out.items())
            + (f". Best by proof: {best}." if best else
               f". No variant promotable yet "
               f"(need >={MIN_DECISIVE} decisive + positive paper); "
               f"charge map stays provisional.")),
    }
