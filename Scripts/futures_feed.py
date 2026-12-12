#!/usr/bin/env python3
"""No-install live futures feed (Nic 2026-12-12).

Yahoo Finance v8 chart API, keyless — same verified pattern as
stock_feed/commodity_feed. ES/NQ/GC/CL continuous front month
(ES=F NQ=F GC=F CL=F); MES/MNQ micros trade the same index level,
so micro levels = these levels. No NinjaTrader desktop, no install
on Nic's PC, no keys, $0.

Writes data/futures.json: last, 1m/5m bar summary, coil/balance
read, plain-English levels (entry trigger / stop below wiggle /
target), and a sealed shadow ledger (sha256 at creation, graded
tp/sl/24h-expiry in its own cells). DISPLAY + SHADOW ONLY: never a
buy gate, never an alert input, sim/paper only. Yahoo futures data
can lag ~10-15 min — levels are for planning/paper, not execution.
Promotion to alerts is Nic's call after >=30 graded shadow calls.

Fail-open per symbol: dead endpoint degrades that symbol to
{error: ...}, never blocks the run or the other symbols.
"""
import hashlib
import json
import math
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

FUTURES = {
    'ES': ('ES=F', 'E-mini S&P 500 (MES micro = same level)'),
    'NQ': ('NQ=F', 'E-mini Nasdaq-100 (MNQ micro = same level)'),
    'GC': ('GC=F', 'Gold'),
    'CL': ('CL=F', 'WTI Crude Oil'),
}
YAHOO_HOSTS = ('query1.finance.yahoo.com', 'query2.finance.yahoo.com')
COILED_THRESHOLD = 0.70
SHADOW_CAP = 2000
OUT = os.path.join(os.path.dirname(__file__), '..', 'data', 'futures.json')
LEARN_OUT = os.path.join(os.path.dirname(__file__), '..', 'data', 'futures_learn.json')
# Shadow-only learning params. Adjustments NEVER touch any buy gate;
# promotion needs >=30 graded calls AND Nic's explicit approval.
DEFAULT_PARAMS = {'coiled_threshold': COILED_THRESHOLD, 'stop_atr_mult': 2.0,
                  'last_adjusted': None}
PARAM_BOUNDS = {'coiled_threshold': (0.65, 0.90), 'stop_atr_mult': (1.5, 3.0)}
PROMOTION_MIN_GRADED = 30


def _f(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def fetch_chart(sym, range_='5d', interval='5m', timeout=20):
    """Yahoo v8 chart -> {meta, bars:[{ts,o,h,l,c,v}]} or None."""
    for host in YAHOO_HOSTS:
        url = (f'https://{host}/v8/finance/chart/'
               f'{urllib.parse.quote(sym)}?range={range_}&interval={interval}')
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read().decode())
            res = d['chart']['result'][0]
            q = res['indicators']['quote'][0]
            bars = []
            for i, ts in enumerate(res.get('timestamp') or []):
                c = _f(q['close'][i])
                if c is None:
                    continue
                bars.append({'ts': ts, 'o': _f(q['open'][i]), 'h': _f(q['high'][i]),
                             'l': _f(q['low'][i]), 'c': c, 'v': _f(q['volume'][i])})
            if bars:
                return {'meta': res.get('meta') or {}, 'bars': bars}
        except Exception:
            continue
    return None


def _pct(a, b):
    return round((a / b - 1) * 100, 3) if a and b else None


def balance_read(closes):
    """Coil/balance 0-1 from 5m closes: compression (last ~4h range
    vs 5d range) + efficiency (net vs path). None if too few bars."""
    closes = [c for c in closes if c]
    if len(closes) < 60:
        return None, {}
    recent, full = closes[-48:], closes
    rng_r = max(recent) - min(recent)
    rng_f = max(full) - min(full)
    if rng_f <= 0:
        return None, {}
    comp = max(0.0, min(1.0, 1.0 - (rng_r / rng_f) / 0.5))
    diffs = [abs(recent[i] - recent[i - 1]) for i in range(1, len(recent))]
    path = sum(diffs)
    eff = max(0.0, min(1.0, 1.0 - (abs(recent[-1] - recent[0]) / path if path else 0)))
    score = round(0.6 * comp + 0.4 * eff, 3)
    return score, {'compression': round(comp, 3), 'efficiency': round(eff, 3)}


def atr(bars, n=14):
    trs = []
    for i in range(1, len(bars)):
        h, l, pc = bars[i]['h'], bars[i]['l'], bars[i - 1]['c']
        if None in (h, l, pc):
            continue
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs[-n:]) / len(trs[-n:]) if trs else None


def levels(last, bars5, bias, stop_atr_mult=2.0):
    """Plain-English plan: trap trigger at range edge, stop below
    normal wiggle (stop_atr_mult x 5m ATR, shadow-tuned), target 2R."""
    recent = bars5[-48:]
    hi = max(b['h'] or b['c'] for b in recent)
    lo = min(b['l'] or b['c'] for b in recent)
    a = atr(bars5) or (hi - lo) * 0.05 or last * 0.001
    if bias == 'SHORT':
        entry, stop = round(lo, 2), round(lo + stop_atr_mult * a, 2)
        target = round(entry - 2 * (stop - entry), 2)
        watch = (f"Wait for price to break below {entry} (range low) and hold — "
                 f"that's the trap. Stop {stop} sits above normal wiggle. "
                 f"Bank half at {target}, trail the rest. Paper only.")
    else:
        entry, stop = round(hi, 2), round(hi - stop_atr_mult * a, 2)
        target = round(entry + 2 * (entry - stop), 2)
        watch = (f"Wait for price to break above {entry} (range high) and hold — "
                 f"that's the trap. Stop {stop} sits below normal wiggle. "
                 f"Bank half at {target}, trail the rest. Paper only.")
    return {'entry_trigger': entry, 'stop': stop, 'target': target,
            'range_high': round(hi, 2), 'range_low': round(lo, 2),
            'atr_5m': round(a, 3), 'watch_for': watch}


def summarize(asset, name, chart5, chart1, now=None, params=None):
    params = {**DEFAULT_PARAMS, **(params or {})}
    bars5 = chart5['bars']
    last = _f(chart5['meta'].get('regularMarketPrice')) or bars5[-1]['c']
    closes = [b['c'] for b in bars5]
    bs, parts = balance_read(closes)
    chg_1h = _pct(last, closes[-13]) if len(closes) > 13 else None
    chg_24h = _pct(last, closes[-289]) if len(closes) > 289 else _pct(last, closes[0])
    bias = 'LONG' if (chg_24h or 0) >= 0 else 'SHORT'
    bars1 = (chart1 or {}).get('bars') or []
    now_ts = (now or datetime.now(timezone.utc)).timestamp()
    stale = now_ts - bars5[-1]['ts'] > 7200  # weekend/holiday: flat != coiled
    return {
        'asset': asset, 'name': name, 'last': round(last, 2),
        'chg_1h_pct': chg_1h, 'chg_24h_pct': chg_24h,
        'bias': bias,
        'balance_score': bs, 'balance_parts': parts,
        'coiled': bool(bs is not None and bs >= params['coiled_threshold'] and not stale),
        'stale_market_closed': stale,
        'bars_5m': {'count': len(bars5),
                    'last_ts': datetime.fromtimestamp(bars5[-1]['ts'], timezone.utc).isoformat(),
                    'high_5d': round(max(b['h'] or b['c'] for b in bars5), 2),
                    'low_5d': round(min(b['l'] or b['c'] for b in bars5), 2)},
        'bars_1m': {'count': len(bars1),
                    'last_close': round(bars1[-1]['c'], 2) if bars1 else None},
        'plan': levels(last, bars5, bias, params['stop_atr_mult']),
        # Coil-first stamp: futures shadow-only until 30+ graded
        # + Nic's approval, even when coiled (Dec 12 guardrail).
        'coil_gate': {'alert': False, 'shadow_only': True,
                      'source': 'futures',
                      'coil': bool(bs is not None and
                                   bs >= params['coiled_threshold']
                                   and not stale),
                      'reason': 'shadow-only — futures unpromoted '
                                '(30+ graded + Nic approval first)'},
    }


def seal(entry):
    canon = '|'.join(str(entry[k]) for k in
                     ('id', 'asset', 'direction', 'entry', 'target', 'stop', 'ts_open'))
    entry['seal'] = hashlib.sha256(f'futures-v1|{canon}'.encode()).hexdigest()
    return entry


def grade_entry(e, last, now):
    """Close an open shadow call: outcome tp/sl/expire (status kept
    won/lost/expired), exit price, result %, R multiple (result vs
    entry-to-stop risk), days held. Returns True if closed."""
    opened = datetime.fromisoformat(e['ts_open'])
    if e['direction'] == 'LONG':
        hit = 'tp' if last >= e['target'] else 'sl' if last <= e['stop'] else None
        move = last - e['entry']
    else:
        hit = 'tp' if last <= e['target'] else 'sl' if last >= e['stop'] else None
        move = e['entry'] - last
    if not hit and now - opened < timedelta(hours=24):
        return False
    e['outcome'] = hit or 'expire'
    e['status'] = {'tp': 'won', 'sl': 'lost', 'expire': 'expired'}[e['outcome']]
    e['exit_price'] = last
    e['result_pct'] = _pct(last, e['entry']) if e['direction'] == 'LONG' \
        else _pct(e['entry'], last)
    risk = abs(e['entry'] - e['stop'])
    e['r_multiple'] = round(move / risk, 3) if risk else None
    e['days_held'] = round((now - opened).total_seconds() / 86400, 3)
    e['ts_close'] = now.isoformat()
    return True


def shadow_update(prev_record, summaries, now):
    """Append one sealed candidate per asset/day when coiled; auto-
    grade open entries tp/sl/24h-expiry vs current last."""
    record = list(prev_record or [])
    by_asset = {s['asset']: s for s in summaries if s.get('last')}
    for e in record:
        if e.get('status') != 'open':
            continue
        s = by_asset.get(e['asset'])
        if s:
            grade_entry(e, s['last'], now)
    today = now.date().isoformat()
    seen = {(e['asset'], e['ts_open'][:10]) for e in record}
    for s in summaries:
        if not s.get('coiled') or (s['asset'], today) in seen:
            continue
        p = s['plan']
        record.append(seal({
            'id': f"fut-{s['asset']}-{today}-{s['bias']}", 'kind': 'futures_coil',
            'asset': s['asset'], 'direction': s['bias'], 'entry': s['last'],
            'target': p['target'], 'stop': p['stop'],
            'balance_score': s['balance_score'], 'ts_open': now.isoformat(),
            'status': 'open'}))
    return record[-SHADOW_CAP:]


BUCKETS = [(0.0, 0.70, '<0.70'), (0.70, 0.80, '0.70-0.79'),
           (0.80, 0.90, '0.80-0.89'), (0.90, 1.01, '0.90+')]


def _stats(entries):
    graded = [e for e in entries if e.get('status') in ('won', 'lost', 'expired')]
    decisive = [e for e in graded if e['status'] in ('won', 'lost')]
    wins = sum(1 for e in decisive if e['status'] == 'won')
    rs = [e['r_multiple'] for e in graded if e.get('r_multiple') is not None]
    return {
        'graded': len(graded), 'decisive': len(decisive), 'wins': wins,
        'losses': len(decisive) - wins,
        'expired': sum(1 for e in graded if e['status'] == 'expired'),
        'win_rate_pct': round(100 * wins / len(decisive), 1) if decisive else None,
        'avg_r': round(sum(rs) / len(rs), 3) if rs else None,
        'total_r': round(sum(rs), 3) if rs else None,
        'avg_days_held': round(sum(e.get('days_held') or 0 for e in graded)
                               / len(graded), 3) if graded else None,
    }


def calibration(record):
    """Win rate / avg R by coil-score bucket. too_few under 10 decisive."""
    out = {}
    for lo, hi, label in BUCKETS:
        sub = [e for e in record if lo <= (e.get('balance_score') or 0) < hi]
        st = _stats(sub)
        st['too_few'] = st['decisive'] < 10
        out[label] = st
    return out


def learn_report(record, now, prev_params=None):
    """Weekly learn report: last-7d + all-time stats, calibration by
    coil bucket, plain-English worked/failed, and bounded adjustments
    applied ONLY to shadow params (at most weekly, needs >=10 decisive
    in the relevant bucket). Buy gate is never touched: promotion
    needs >=30 graded AND Nic's approval, recorded here as a flag."""
    params = {**DEFAULT_PARAMS, **(prev_params or {})}
    week = [e for e in record
            if e.get('ts_close') and
            datetime.fromisoformat(e['ts_close']) >= now - timedelta(days=7)]
    all_stats, week_stats = _stats(record), _stats(week)
    calib = calibration(record)
    worked, failed, adjustments = [], [], []
    for label, st in calib.items():
        if st['too_few'] or st['win_rate_pct'] is None:
            continue
        line = (f"Coil {label}: {st['win_rate_pct']}% wins "
                f"({st['wins']}/{st['decisive']}), avg {st['avg_r']}R")
        (worked if st['win_rate_pct'] >= 50 and (st['avg_r'] or 0) > 0
         else failed).append(line)
    if all_stats['expired'] and all_stats['graded']:
        failed.append(f"{all_stats['expired']} of {all_stats['graded']} calls "
                      f"expired untriggered in 24h (timing, not direction)")
    # bounded shadow-only adjustments, at most once a week
    last_adj = params.get('last_adjusted')
    due = (not last_adj or
           now - datetime.fromisoformat(last_adj) >= timedelta(days=7))
    low = calib['0.70-0.79']
    if due and not low['too_few'] and low['win_rate_pct'] is not None:
        if low['win_rate_pct'] < 40:
            new = min(PARAM_BOUNDS['coiled_threshold'][1],
                      round(params['coiled_threshold'] + 0.05, 3))
            if new != params['coiled_threshold']:
                adjustments.append(
                    f"Shadow coil threshold {params['coiled_threshold']} -> {new}: "
                    f"0.70-0.79 bucket only {low['win_rate_pct']}% wins")
                params['coiled_threshold'] = new
        elif low['win_rate_pct'] >= 60 and (low['avg_r'] or 0) > 0:
            new = max(PARAM_BOUNDS['coiled_threshold'][0],
                      round(params['coiled_threshold'] - 0.02, 3))
            if new != params['coiled_threshold']:
                adjustments.append(
                    f"Shadow coil threshold {params['coiled_threshold']} -> {new}: "
                    f"0.70-0.79 bucket {low['win_rate_pct']}% wins, avg {low['avg_r']}R")
                params['coiled_threshold'] = new
    if due and all_stats['decisive'] >= 10 and (all_stats['avg_r'] or 0) < 0:
        new = min(PARAM_BOUNDS['stop_atr_mult'][1],
                  round(params['stop_atr_mult'] + 0.5, 3))
        if new != params['stop_atr_mult']:
            adjustments.append(
                f"Shadow stop width {params['stop_atr_mult']}x -> {new}x ATR: "
                f"avg {all_stats['avg_r']}R (stops tagged by wiggle)")
            params['stop_atr_mult'] = new
    if adjustments:
        params['last_adjusted'] = now.isoformat()
    if not worked and not failed:
        worked.append('Not enough graded calls yet to judge (need 10+ decisive '
                      'per coil bucket) — collecting proof, changing nothing')
    return {
        'generated': now.isoformat(),
        'week_ending': now.date().isoformat(),
        'note': ('Shadow/paper only. Adjustments tune shadow thresholds only; '
                 'never a buy gate. Promotion needs >=30 graded calls and '
                 "Nic's explicit approval."),
        'all_time': all_stats, 'last_7_days': week_stats,
        'calibration_by_coil': calib,
        'what_worked': worked, 'what_failed': failed,
        'adjustments_applied_shadow_only': adjustments,
        'shadow_params': params,
        'promotion': {'graded': all_stats['graded'],
                      'min_graded': PROMOTION_MIN_GRADED,
                      'ready_for_nic_review':
                          all_stats['graded'] >= PROMOTION_MIN_GRADED,
                      'buy_gate': False},
    }


def _load(path):
    try:
        with open(path) as fh:
            return json.load(fh)
    except Exception:
        return {}


def main(now=None):
    now = now or datetime.now(timezone.utc)
    prev, prev_learn = _load(OUT), _load(LEARN_OUT)
    params = {**DEFAULT_PARAMS, **(prev_learn.get('shadow_params') or {})}
    summaries = []
    for asset, (sym, name) in FUTURES.items():
        c5 = fetch_chart(sym, '5d', '5m')
        if not c5:
            summaries.append({'asset': asset, 'name': name, 'error': 'no data (fail-open)'})
            continue
        summaries.append(summarize(asset, name, c5, fetch_chart(sym, '1d', '1m'),
                                   now, params))
    record = shadow_update(prev.get('shadow_record'), summaries, now)
    learn = learn_report(record, now, params)
    out = {
        'generated': now.isoformat(), 'source': 'Yahoo v8 chart (keyless, may lag ~10-15m)',
        'note': 'Sim/paper planning levels only. Display+shadow; never a buy gate.',
        'futures': summaries,
        'shadow_record': record,
        'shadow_params': learn['shadow_params'],
        'learn_summary': {'all_time': learn['all_time'],
                          'promotion': learn['promotion'],
                          'adjustments_applied_shadow_only':
                              learn['adjustments_applied_shadow_only']},
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, 'w') as fh:
        json.dump(out, fh, indent=1)
    with open(LEARN_OUT, 'w') as fh:
        json.dump(learn, fh, indent=1)
    for s in summaries:
        print(s['asset'], s.get('last', s.get('error')),
              'coiled' if s.get('coiled') else '', s.get('bias', ''))
    return out


if __name__ == '__main__':
    main()
