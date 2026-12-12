#!/usr/bin/env python3
"""Competitor-ideas sprint (Nic 2026-12-12) — ideas learned, built our way.

Five display/shadow features, none of which can alert or gate a BUY:
1. Proof Marks: achievements + shareable certificates from graded,
   sealed Proof Book calls (losses shown in the count, always).
2. Coil Charge display board: charge gauge + what moves it next.
3. Route Room: one safe-today number from reserves/floors (sample
   household only in the published file — never Nic's real numbers).
4. Benchmark grading: graded calls vs BTC / SPY over the same window,
   excess return, "too few" below 30 decisive.
5. Progressive-trust onboarding data model: value before bank linking,
   accuracy meter, next-best-question, consent flags, never blocking.

Writes data/ideas.json hourly. Paper/display only. Fail-open.
"""
import hashlib
import json
import os
import statistics
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.join(os.path.dirname(__file__), '..')
OUT = os.path.join(ROOT, 'data', 'ideas.json')
MIN_DECISIVE = 30
LEDGERS = ('record', 'psych_record', 'stock_record', 'commodity_record')


def _ts(s):
    try:
        return datetime.fromisoformat(str(s).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None


def graded_calls(intraday):
    """Closed calls across ledgers, deduped by id, oldest first."""
    proof = (intraday or {}).get('proof') or {}
    seen, rows = set(), []
    for name in LEDGERS:
        for r in proof.get(name) or []:
            if r.get('id') in seen or r.get('status') == 'open':
                continue
            if r.get('result_pct') is None:
                continue
            seen.add(r.get('id'))
            rows.append(r)
    rows.sort(key=lambda r: r.get('ts_closed') or r.get('ts_open') or '')
    return rows


# --- 1. Proof Marks (achievements + certificates) -----------------------
def _certificate(mark_id, title, earned_at, evidence_ids, detail):
    payload = f"{mark_id}|{earned_at}|{','.join(evidence_ids[:5])}"
    return {
        'mark_id': mark_id, 'title': title, 'earned_at': earned_at,
        'detail': detail, 'evidence_call_ids': evidence_ids[:5],
        'fingerprint': hashlib.sha256(payload.encode()).hexdigest()[:16],
        'share_text': (f"{title} — {detail} Sealed and graded in the "
                       f"Proof Book, losses included. Paper record."),
        'paper_only': True,
    }


def proof_marks(rows):
    wins = [r for r in rows if r.get('status') == 'won']
    losses = [r for r in rows if r.get('status') == 'lost']
    marks = []

    def add(mid, title, when_row, evidence, detail):
        marks.append(_certificate(
            mid, title, (when_row or {}).get('ts_closed'),
            [r['id'] for r in evidence], detail))

    if wins:
        add('first_graded_win', 'First Graded Win', wins[0], wins[:1],
            f"{wins[0]['asset']} closed +{wins[0]['result_pct']:.2f}% paper.")
    for n in (10, 25, 50, 100):
        if len(wins) >= n:
            add(f'{n}_graded_wins', f'{n} Graded Wins', wins[n - 1],
                wins[:n], f'{n} sealed calls graded won; '
                          f'{len(losses)} graded lost alongside.')
    # Best single paper trade / best paper day / best paper week.
    by_pnl = sorted(rows, key=lambda r: r.get('paper_pnl') or 0,
                    reverse=True)
    if by_pnl and (by_pnl[0].get('paper_pnl') or 0) >= 25:
        r = by_pnl[0]
        add('best_single_trade', 'Best Single Paper Trade', r, [r],
            f"{r['asset']} +${r['paper_pnl']:.2f} paper on one graded call.")
    for label, keyfn in (('day', lambda d: d.date().isoformat()),
                         ('week', lambda d: f"{d.isocalendar()[0]}-W"
                                            f"{d.isocalendar()[1]:02d}")):
        buckets = {}
        for r in rows:
            d = _ts(r.get('ts_closed'))
            if d:
                buckets.setdefault(keyfn(d), []).append(r)
        if buckets:
            best_key, best = max(
                buckets.items(),
                key=lambda kv: sum(x.get('paper_pnl') or 0 for x in kv[1]))
            total = sum(x.get('paper_pnl') or 0 for x in best)
            if total >= 50:
                add(f'best_paper_{label}', f'Best Paper {label.title()}',
                    best[-1], best,
                    f'+${total:.2f} paper across {len(best)} graded calls '
                    f'in {best_key}.')
    # Longest win streak (decisive calls only, in close order).
    streak = best_streak = 0
    streak_end = None
    for r in rows:
        if r.get('status') == 'won':
            streak += 1
            if streak > best_streak:
                best_streak, streak_end = streak, r
        elif r.get('status') == 'lost':
            streak = 0
    if best_streak >= 3:
        add('win_streak', f'{best_streak}-Win Streak', streak_end, wins,
            f'{best_streak} decisive graded calls won in a row.')
    next_marks = []
    for n in (10, 25, 50, 100, 250):
        if len(wins) < n:
            next_marks.append({'mark_id': f'{n}_graded_wins',
                               'title': f'{n} Graded Wins',
                               'progress': f'{len(wins)}/{n} wins'})
            break
    return {
        'earned': marks, 'next': next_marks,
        'counts': {'graded': len(rows), 'wins': len(wins),
                   'losses': len(losses),
                   'expired': len(rows) - len(wins) - len(losses)},
        'plain': ('Certificates come only from sealed, graded calls. '
                  'Losses stay in the count — that is the point.'),
        'display_only': True,
    }


# --- 2. Coil Charge display ---------------------------------------------
def coil_charge_board(intraday):
    board = []
    for co in (intraday or {}).get('coils') or []:
        ch = co.get('coil_charge') or {}
        score = ch.get('score')
        if score is None:
            continue
        nxt = ('break above the coil edge with volume'
               if score >= 60 else
               'more time tight in range, volume drying up'
               if score >= 35 else 'coil is early — needs time to load')
        board.append({
            'asset': co.get('asset'), 'price': co.get('price'),
            'charge': score, 'label': ch.get('label'),
            'line': ch.get('line'), 'balance_score': co.get('balance_score'),
            'what_moves_it_next': nxt,
            'stage': 'coiling',
        })
    board.sort(key=lambda x: x['charge'], reverse=True)
    return {'coils': board, 'display_only': True,
            'plain': 'Charge says how loaded the coil is. It never '
                     'alerts by itself — the coil/trap gate decides.'}


# --- 3. Route Room (one safe-today number) ------------------------------
def route_room(cash, reserves, floors=None):
    """Safe-today = cash - reserves due before next income - floors.
    reserves: [{label, amount}]; floors: {label: amount}. Never negative
    in display; shortfall shown plainly instead."""
    reserved = sum(float(r.get('amount') or 0) for r in reserves or [])
    floor_total = sum(float(v or 0) for v in (floors or {}).values())
    clear = round(float(cash or 0) - reserved - floor_total, 2)
    return {
        'clear_today': max(clear, 0.0),
        'shortfall': round(-clear, 2) if clear < 0 else 0.0,
        'cash': round(float(cash or 0), 2),
        'reserved': round(reserved, 2),
        'floors_kept': round(floor_total, 2),
        'reserve_lines': reserves or [],
        'plain': (f"${max(clear, 0.0):,.2f} clear today — after "
                  f"${reserved:,.2f} reserved for bills due and "
                  f"${floor_total:,.2f} floors kept untouched."
                  if clear >= 0 else
                  f"Nothing clear today — reserves and floors exceed "
                  f"cash by ${-clear:,.2f}. Replan, don't borrow."),
    }


SAMPLE_HOUSEHOLD = {
    'sample_only': True,
    'note': 'Sample household for display. Not Nic\'s real numbers.',
    **route_room(3200, [
        {'label': 'Mortgage reserve', 'amount': 1707.77},
        {'label': 'Card minimums', 'amount': 145.00},
        {'label': 'Utilities due', 'amount': 210.00},
    ], {'checking_floor': 500.00}),
}


# --- 4. Benchmark grading ------------------------------------------------
def _bench_return(series, start, end):
    """series: sorted [(epoch, close)]. Return % first>=start to last<=end."""
    pts = [(t, c) for t, c in series or [] if c]
    if not pts or not start or not end:
        return None
    s = next((c for t, c in pts if t >= start.timestamp()), None)
    e = next((c for t, c in reversed(pts) if t <= end.timestamp()), None)
    if not s or not e:
        return None
    return round(100.0 * (e / s - 1), 3)


def benchmark_grading(rows, series_by_symbol):
    out = {}
    for sym, series in (series_by_symbol or {}).items():
        excess, beat = [], 0
        for r in rows:
            if r.get('status') not in ('won', 'lost'):
                continue
            b = _bench_return(series, _ts(r.get('ts_open')),
                              _ts(r.get('ts_closed')))
            if b is None:
                continue
            signed = b if r.get('direction') != 'SHORT' else -b
            ex = round(float(r['result_pct']) - signed, 3)
            excess.append(ex)
            beat += ex > 0
        n = len(excess)
        out[sym] = {
            'decisive_graded': n,
            'beat_benchmark': beat,
            'beat_pct': round(100.0 * beat / n, 1) if n else None,
            'median_excess_pct': (round(statistics.median(excess), 3)
                                  if excess else None),
            'worst_excess_pct': min(excess) if excess else None,
            'verdict': ('too few to mean anything — sample, not a record'
                        if n < MIN_DECISIVE else
                        'record-grade sample'),
        }
    return {'benchmarks': out, 'display_only': True,
            'plain': 'A call only counts extra if it beat just holding '
                     'the benchmark over the same window.'}


def fetch_series(symbol):
    """Keyless daily closes (Yahoo chart). Fail-open -> []."""
    try:
        url = (f'https://query1.finance.yahoo.com/v8/finance/chart/'
               f'{symbol}?range=1y&interval=1d')
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.load(resp)
        result = data['chart']['result'][0]
        ts = result['timestamp']
        closes = result['indicators']['quote'][0]['close']
        return [(t, c) for t, c in zip(ts, closes) if c]
    except Exception:
        return []


# --- 5. Progressive-trust onboarding data model --------------------------
ONBOARDING_FIELDS = [
    # field, accuracy weight, stage it unlocks, plain question
    ('income_monthly', 20, 'rough', 'About what comes in each month?'),
    ('bills_due_dates', 20, 'rough', 'When are the big bills due?'),
    ('card_balances', 20, 'manual', 'Rough card balances?'),
    ('card_aprs', 10, 'manual', 'Any 0% promo deadlines?'),
    ('floors', 15, 'manual', 'What balance must never be touched?'),
    ('goals', 15, 'manual', 'What are we aiming at first?'),
]


def onboarding_state(profile=None):
    profile = profile or {}
    known = [f for f, *_ in ONBOARDING_FIELDS
             if profile.get(f) not in (None, '', [], {})]
    accuracy = sum(w for f, w, *_ in ONBOARDING_FIELDS if f in known)
    missing = [(f, q) for f, w, s, q in ONBOARDING_FIELDS if f not in known]
    if profile.get('bank_connected'):
        stage = 'connected'
    elif accuracy >= 60:
        stage = 'manual'
    elif accuracy > 0:
        stage = 'rough'
    else:
        stage = 'sample'
    return {
        'stage': stage,
        'stages': ['sample', 'rough', 'manual', 'connected'],
        'accuracy_pct': accuracy,
        'known_fields': known,
        'next_best_question': (missing[0][1] if missing else None),
        'next_field': (missing[0][0] if missing else None),
        'bank_link_asked': bool(profile.get('bank_link_asked')),
        'bank_connected': bool(profile.get('bank_connected')),
        'consent': profile.get('consent') or {},
        'never_blocks': True,
        'plain': (f"Route confidence {accuracy}% — the plan works now; "
                  f"each answer you choose to share sharpens it. "
                  f"Bank linking is offered only when it clearly helps, "
                  f"never required to start."),
    }


def build(intraday, series_by_symbol=None):
    rows = graded_calls(intraday)
    if series_by_symbol is None:
        btc = fetch_series('BTC-USD') or [
            (t, c) for t, c in (intraday or {}).get('cycle_btc_daily') or []]
        series_by_symbol = {'BTC': btc, 'SPY': fetch_series('SPY')}
    return {
        'generated': datetime.now(timezone.utc).isoformat(),
        'guardrail': 'Display/shadow only. Nothing here alerts, gates a '
                     'BUY, moves money, or promises returns.',
        'proof_marks': proof_marks(rows),
        'coil_charge_board': coil_charge_board(intraday),
        'route_room_sample': SAMPLE_HOUSEHOLD,
        'benchmark_grading': benchmark_grading(rows, series_by_symbol),
        'onboarding_model': onboarding_state({}),
    }


def main():
    try:
        with open(os.path.join(ROOT, 'data', 'intraday.json')) as fh:
            intraday = json.load(fh)
    except (OSError, ValueError):
        intraday = {}
    out = build(intraday)
    with open(OUT, 'w') as fh:
        json.dump(out, fh, indent=1)
    pm = out['proof_marks']
    print(f"ideas: {len(pm['earned'])} proof marks earned, "
          f"{pm['counts']}; coils on board "
          f"{len(out['coil_charge_board']['coils'])}; benchmarks "
          f"{ {k: v['decisive_graded'] for k, v in out['benchmark_grading']['benchmarks'].items()} }")


if __name__ == '__main__':
    main()
