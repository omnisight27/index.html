#!/usr/bin/env python3
"""Daily learn -> correct -> understand -> decide, ALL lanes (Nic 2026-12-12).

Reads the sealed Proof Book ledgers already produced hourly
(data/intraday.json proof.* + psych/grants/deribit context) and the
futures proof loop (data/futures_learn.json). Writes
data/daily_learn.json: one lane per market — crypto coils, movers,
signals, stocks, commodities, futures, derivatives/positioning,
psychology, grants — each with win%, paper $, calibration, what
failed, the correction applied to SHADOW thresholds only, and the
decision: buy_lane / shadow / kill (kill = killed as a direct BUY
lane; it keeps grading in shadow so it can earn its way back).

Guardrails: corrections tune shadow params recorded here only —
never a buy gate, never an alert. Promotion needs >=30 decisive
graded calls, win>=55%, positive paper, and Nic's approval.
Paper only. Fail-open: a missing lane reports collecting, never crashes.
"""
import json
import os
from datetime import datetime, timezone

ROOT = os.path.join(os.path.dirname(__file__), '..')
OUT = os.path.join(ROOT, 'data', 'daily_learn.json')
MIN_DECISIVE = 30


def _stats(rows):
    """rows: dicts with wins/losses/expired/open/paper_pnl_total (scoreboard
    or by_kind shape). Win% is decisive-only (expired excluded)."""
    w = sum(r.get('wins') or 0 for r in rows)
    l = sum(r.get('losses') or 0 for r in rows)
    e = sum(r.get('expired') or 0 for r in rows)
    o = sum(r.get('open') or 0 for r in rows)
    pnl = round(sum(r.get('paper_pnl_total') or 0 for r in rows), 2)
    dec = w + l
    return {'graded': w + l + e, 'wins': w, 'losses': l, 'expired': e,
            'open': o, 'decisive': dec,
            'win_pct': round(100.0 * w / dec, 1) if dec else None,
            'paper_usd': pnl}


def decide(s, buy_eligible=False):
    """buy_lane only for the coil lane with proof; kill a direct-buy lane
    with >=30 decisive, <40% wins and negative paper; else shadow."""
    if (buy_eligible and s['decisive'] >= MIN_DECISIVE
            and (s['win_pct'] or 0) >= 55 and s['paper_usd'] > 0):
        return 'buy_lane'
    if (s['decisive'] >= MIN_DECISIVE and (s['win_pct'] or 100) < 40
            and s['paper_usd'] < 0):
        return 'kill'
    return 'shadow'


def _calibration_line(s, extra=None):
    if s['decisive'] < MIN_DECISIVE:
        base = (f"too few decisive calls ({s['decisive']}/{MIN_DECISIVE})"
                " — sample, not record")
    else:
        base = f"{s['decisive']} decisive calls — record-grade sample"
    return f"{base}; {extra}" if extra else base


def _lane(name, s, failed, correction, shadow_params, buy_eligible=False,
          calibration_extra=None, context=None):
    d = decide(s, buy_eligible)
    return {'lane': name, **s, 'calibration': _calibration_line(s, calibration_extra),
            'what_failed': failed, 'correction_shadow_only': correction,
            'shadow_params': shadow_params, 'decision': d,
            'decision_plain': {
                'buy_lane': 'BUY lane — coil/trap setups may alert (paper, sized, regime-capped)',
                'shadow': 'SHADOW — grades sealed, never alerts, until proof + Nic approval',
                'kill': 'KILLED as direct BUY lane — shadow grading only, must earn its way back',
            }[d], 'context': context or {}}


def build(intraday, futures_learn, now=None):
    now = now or datetime.now(timezone.utc)
    proof = intraday.get('proof') or {}
    stats = proof.get('stats') or {}
    by_kind = stats.get('by_kind') or {}
    calib = (stats.get('calibration') or {}).get('line')
    lanes = []

    # --- crypto coils (setup) — the only buy-eligible lane
    s = _stats([by_kind.get('setup') or {}])
    exp_pct = round(100.0 * s['expired'] / s['graded'], 1) if s['graded'] else 0
    lanes.append(_lane(
        'crypto_coils', s,
        f"timing: {s['expired']} of {s['graded']} setups expired untriggered "
        f"({exp_pct}%) — coil calls direction right, break late",
        'shadow coil-charge timing grading (days-to-break/fake-out); '
        'buy gate unchanged (coil/trap + fresh price)',
        {'coil_threshold': 0.70, 'charge_min_shadow': 50},
        buy_eligible=True, calibration_extra=calib,
        context={'live_coils': [c.get('asset') for c in intraday.get('coils') or []]}))

    # --- movers: chase is dead; pullback-retest shadow earns it back
    s = _stats([by_kind.get('mover') or {}])
    lanes.append(_lane(
        'crypto_movers', s,
        'chasing already-ran coins (PONS class): alerted after the move, '
        'through the stop, no coil',
        'direct mover BUY killed; shadow pullback-retest vs chase paired '
        'grading, retest threshold bounded, promotion 30+ decisive beating chase',
        {'retest_pullback_min_pct': 3.0, 'retest_rr_min': 1.5},
        calibration_extra=calib))

    # --- signals: stated confidence lies; confirmation required
    s = _stats([by_kind.get('signal') or {}])
    lanes.append(_lane(
        'crypto_signals', s,
        'raw confidence overstates: 60-69 bucket stated ~65%, hit 45.5%',
        'direct signal BUY killed; shadow confirmed-vs-raw (coil + psych/'
        'positioning + calibration bucket actual>=60 over 30 decisive)',
        {'confirm_required': True, 'calibration_min_decisive': MIN_DECISIVE},
        calibration_extra=calib))

    # --- stocks / commodities from their scoreboards
    for name, key, fail, corr, params in (
        ('stocks', 'stock_scoreboard',
         'high-confidence longs invert (80+ LONG bucket weakest); '
         'confidence is not edge here',
         'shadow only; coil evidence required before any stock BUY; '
         'shadow threshold raised for 80+ LONG cell',
         {'coil_evidence_required': True, 'long_80plus_shadow_only': True}),
        ('commodities', 'commodity_scoreboard',
         'every decisive call lost so far; stops too tight for commodity wiggle',
         'shadow only; shadow stop width widened (2x daily vol), '
         'collect 30 decisive before judging',
         {'stop_vol_mult_shadow': 2.0, 'target_vol_mult_shadow': 4.0}),
    ):
        lanes.append(_lane(name, _stats(stats.get(key) or []), fail, corr, params))

    # --- futures from its own proof loop
    fl = futures_learn or {}
    at = fl.get('all_time') or {}
    s = {'graded': at.get('graded') or 0, 'wins': at.get('wins') or 0,
         'losses': at.get('losses') or 0, 'expired': at.get('expired') or 0,
         'open': 0, 'decisive': at.get('decisive') or 0,
         'win_pct': at.get('win_rate_pct'), 'paper_usd': 0.0}
    lanes.append(_lane(
        'futures', s,
        '; '.join(fl.get('what_failed') or []) or
        'no graded shadow calls yet (weekend guard seals nothing on closed market)',
        'shadow thresholds only (coil threshold/stop ATR, bounded, weekly, '
        'evidence-gated); buy gate hard off until 30+ graded + Nic approval',
        fl.get('shadow_params') or {},
        calibration_extra='coil-bucket calibration in futures_learn.json',
        context={'avg_r': at.get('avg_r'),
                 'promotion': fl.get('promotion')}))

    # --- derivatives / positioning: HL squeeze + FINRA + Deribit context
    psych_rows = [r for r in stats.get('psych_scoreboard') or []
                  if r.get('kind') in ('hl_coil', 'finra_squeeze')]
    s = _stats(psych_rows)
    der = intraday.get('deribit') or {}
    lanes.append(_lane(
        'derivatives_positioning', s,
        'positioning alone is fuel, not timing — squeeze candidates '
        'without a coil break go nowhere',
        'shadow only; HL/FINRA squeeze must pair with coil/trap before '
        'it can confirm anything; Deribit IV/skew is context, never a gate',
        {'squeeze_requires_coil': True},
        context={'hyperliquid_assets': sorted((intraday.get('hyperliquid') or {}).keys()),
                 'finra_date': (intraday.get('finra_short_volume') or {}).get('date'),
                 'deribit': {k: {'atm_iv': v.get('atm_iv'),
                                 'skew_25d': v.get('skew_25d')}
                             for k, v in der.items() if isinstance(v, dict)}}))

    # --- psychology: scare score / coil charge / playbook trap vs chase
    psych_rows = [r for r in stats.get('psych_scoreboard') or []
                  if r.get('kind') in ('psych_scare', 'coil_charge',
                                       'playbook_trap', 'raw_chase')]
    s = _stats(psych_rows)
    psych = intraday.get('psych') or {}
    lanes.append(_lane(
        'psychology', s,
        'scare pattern is a stage read, not a trigger; trap-vs-chase '
        'sample still tiny',
        'shadow only; scare score display-only until 30 graded; '
        'playbook trap graded paired against raw chase',
        {'scare_display_only': True, 'min_graded_to_gate': MIN_DECISIVE},
        context={'scare_score': psych.get('scare_score'),
                 'stages': psych.get('stages'),
                 'fear_greed_crypto': psych.get('fear_greed_crypto'),
                 'plain': psych.get('plain')}))

    # --- grants: not a trade lane; radar quality is the metric
    grants = intraday.get('grants') or {}
    rows = grants.get('rows') or []
    top = max(rows, key=lambda r: r.get('fit_score') or 0, default={})
    s = {'graded': 0, 'wins': 0, 'losses': 0, 'expired': 0, 'open': len(rows),
         'decisive': 0, 'win_pct': None, 'paper_usd': 0.0}
    lanes.append(_lane(
        'grants', s,
        'eligibility blockers (SAM.gov registration, fiscal sponsor, '
        'name match) — radar finds grants we cannot yet apply for',
        'shadow/watch only; fit-score threshold shadow-tuned to surface '
        'apply-able lanes first; nothing submitted without Nic approval',
        {'fit_score_min_shadow': 55},
        context={'open_in_lanes': grants.get('hit_counts'),
                 'top_fit': top.get('fit_score'),
                 'top_title': (top.get('title') or '')[:80],
                 'top_close_date': top.get('close_date'),
                 'plain': grants.get('plain')}))

    report = {
        'generated': now.isoformat(),
        'date': now.date().isoformat(),
        'loop': 'learn -> correct -> understand -> decide (daily, all lanes)',
        'guardrail': 'Corrections tune SHADOW thresholds only — never a buy '
                     'gate or alert. Promotion: >=30 decisive, win>=55%, '
                     'positive paper, Nic approval. Paper only.',
        'lanes': lanes,
    }
    report['summary_plain'] = summary_plain(report)
    return report


def summary_plain(report):
    lines = [f"Daily learn-correct-understand-decide — {report['date']}"]
    for ln in report['lanes']:
        win = f"{ln['win_pct']}%" if ln['win_pct'] is not None else 'n/a'
        lines.append(
            f"{ln['lane']}: {win} wins ({ln['wins']}W/{ln['losses']}L/"
            f"{ln['expired']} expired), paper ${ln['paper_usd']:+,.2f} — "
            f"{ln['decision_plain']}. Failed: {ln['what_failed']}. "
            f"Correction (shadow only): {ln['correction_shadow_only']}.")
    lines.append(report['guardrail'])
    return '\n'.join(lines)


def main():
    def load(name):
        try:
            with open(os.path.join(ROOT, 'data', name)) as f:
                return json.load(f)
        except Exception:
            return {}
    report = build(load('intraday.json'), load('futures_learn.json'))
    with open(OUT, 'w') as f:
        json.dump(report, f, indent=1)
    print(report['summary_plain'])


if __name__ == '__main__':
    main()
