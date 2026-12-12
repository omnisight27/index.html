"""Psychology / big-data signal layer — Phase 1 (Nic 2026-12-12,
design: ~/workspace/your_files/psychology-bigdata-signals-2026-12-12.md).

DISPLAY-ONLY + SHADOW-GRADED. This module never touches a buy gate:
it does not import, call, or consult gate_math.py, gate_circuit.py,
or the 60% live bar. The Scare Score is an annotation, never an
input. No alert-tier output, no confidence influence, no trades.
Promotion to any gate is Nic's call after >= 30 graded scare calls
prove calibration — not before.

The pattern (Nic, Dec 8): fear headline -> panic selling -> big
players accumulate cheap -> fix/relief announced -> price recovers.
This feed measures each stage with public data only:

  Stage 1 HEADLINE   GDELT DOC 2.0 tone + volume (free, no key,
                     commercial use with citation — cite GDELT where
                     displayed). Tone collapsing while coverage
                     volume spikes = the scare headline itself.
                     1 request / 5s limit: queries are staggered.
  Stage 2 PANIC      Crypto Fear & Greed (alternative.me, attribution
                     required next to display) + Cboe equity put/call
                     ratio + VIX close (free public statistics,
                     day-cached). Crowd paying for protection.
  Stage 3 ACCUMULATE BTC spot-ETF daily net flows in dollars
                     (Bitbo table mirror of issuer/Farside data;
                     Farside itself is bot-walled — fail-open).
                     ETH flows: no keyless source found yet, reads
                     None until one exists — never guessed.
  Stage 4 RELIEF     GDELT tone recovering off the scare low while
                     the earlier stages are still on the board.

Scare Score = how many stages are confirmed right now (0-4).
Plain English: "Scare in progress — big money buying it" vs
"Scare, no accumulation yet — wait."

Every fetch is fail-open: a dead endpoint, a 429, or bad payload
degrades that leg to "no data" (stage unconfirmed), never an
exception, never a blocked run. Daily sources are day-cached by
the caller in intraday.json['psych_cache']; the score history
rides in intraday.json['psych_history'] (same persistence trick as
defillama_history / oi_history).
"""

import math
import re
import time
import urllib.parse
from datetime import datetime, timezone

GDELT_URL = 'https://api.gdeltproject.org/api/v2/doc/doc'
FNG_URL = 'https://api.alternative.me/fng/?limit=2'
CBOE_PC_URL = 'https://www.cboe.com/us/options/market_statistics/daily/'
VIX_CSV_URL = ('https://cdn.cboe.com/api/global/us_indices/'
               'daily_prices/VIX_History.csv')
BTC_ETF_URL = 'https://bitbo.io/treasuries/etf-flows/'

# Market-level themes first (design: per-name later; name collisions
# make per-ticker GDELT queries unreliable in v1).
THEMES = {'crypto': 'bitcoin', 'stocks': '"stock market"'}
GDELT_STAGGER_SECS = 5.0     # documented 1 request / 5 seconds
MAX_HISTORY_POINTS = 400     # ~8 days at the 30-min run cadence

# Stage thresholds (frozen v1 defaults, flagged for Nic — the shadow
# ledger grades them; changing them restarts the proof clock).
TONE_SCARE = -1.0            # mean 24h tone at/below = fear headline
TONE_DROP_24H = -0.8         # tone fell this much vs prior 24h
VOL_Z_SCARE = 0.5            # coverage volume this far above baseline
FNG_PANIC = 25               # extreme fear
PUT_CALL_PANIC = 0.75        # equity put/call: crowd buying protection
VIX_PANIC = 28.0             # near-term fear priced in
TONE_RELIEF_DELTA = 0.8      # tone recovered this much vs prior 24h


def _f(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


# ---------------------------------------------------------------------------
# GDELT headline tone + volume (Stage 1 / Stage 4)
# ---------------------------------------------------------------------------

def gdelt_url(query, mode, timespan='7d'):
    q = urllib.parse.urlencode({'query': query, 'mode': mode,
                                'timespan': timespan, 'format': 'json'})
    return f'{GDELT_URL}?{q}'


def parse_gdelt_timeline(payload):
    """[(epoch_secs, value)] from a GDELT timeline payload, sorted.
    Bad rows dropped; [] on any bad input — never raises."""
    out = []
    try:
        series = (payload or {}).get('timeline') or []
        for s in series[:1]:
            for pt in (s or {}).get('data') or []:
                try:
                    ts = datetime.strptime(
                        pt['date'], '%Y%m%dT%H%M%SZ').replace(
                        tzinfo=timezone.utc).timestamp()
                    val = _f(pt.get('value'))
                except (KeyError, TypeError, ValueError):
                    continue
                if val is not None:
                    out.append((ts, val))
    except Exception:
        return []
    out.sort()
    return out


def timeline_stats(points, now_ts):
    """24h-now vs prior-24h means + delta + volume z (vs the prior
    window's spread, floored so a flat baseline can't explode).
    Pure; None fields when a window is empty."""
    now_pts = [v for ts, v in points if now_ts - 86400 < ts <= now_ts + 3600]
    prev_pts = [v for ts, v in points
                if now_ts - 2 * 86400 < ts <= now_ts - 86400]
    cur, prev = _mean(now_pts), _mean(prev_pts)
    delta = (cur - prev) if (cur is not None and prev is not None) else None
    z = None
    if cur is not None and len(prev_pts) >= 2 and prev is not None:
        var = _mean([(v - prev) ** 2 for v in prev_pts]) or 0.0
        sd = max(math.sqrt(var), abs(prev) * 0.25, 1e-9)
        z = (cur - prev) / sd
    return {'now': cur, 'prev': prev, 'delta_24h': delta, 'z': z,
            'points': len(points)}


def fetch_headlines(fetch_json, now_ts, sleep=None):
    """{theme: {tone, tone_delta_24h, volume, volume_z, scare}}
    for each theme. Fail-open per theme; queries staggered to
    respect GDELT's 1-req/5s limit."""
    sleep = sleep or time.sleep
    out = {}
    first = True
    for theme, query in THEMES.items():
        try:
            if not first:
                sleep(GDELT_STAGGER_SECS)
            first = False
            tone_pts = parse_gdelt_timeline(
                fetch_json(gdelt_url(query, 'timelinetone')))
            sleep(GDELT_STAGGER_SECS)
            vol_pts = parse_gdelt_timeline(
                fetch_json(gdelt_url(query, 'timelinevol')))
            tone = timeline_stats(tone_pts, now_ts)
            vol = timeline_stats(vol_pts, now_ts)
            scare = bool(
                tone['now'] is not None and tone['now'] <= TONE_SCARE
                and ((vol['z'] is not None and vol['z'] >= VOL_Z_SCARE)
                     or (tone['delta_24h'] is not None
                         and tone['delta_24h'] <= TONE_DROP_24H)))
            out[theme] = {
                'tone': _round(tone['now']),
                'tone_delta_24h': _round(tone['delta_24h']),
                'volume': _round(vol['now'], 4),
                'volume_z': _round(vol['z']),
                'scare': scare,
                'points': tone['points'],
            }
        except Exception:
            out[theme] = {'tone': None, 'tone_delta_24h': None,
                          'volume': None, 'volume_z': None,
                          'scare': False, 'points': 0}
    return out


def _round(v, nd=3):
    return round(v, nd) if v is not None else None


# ---------------------------------------------------------------------------
# Daily legs (day-cached by the caller): F&G, put/call, VIX, ETF flows
# ---------------------------------------------------------------------------

def parse_fng(payload):
    """Latest crypto Fear & Greed value (0-100) or None."""
    try:
        return int(float(payload['data'][0]['value']))
    except Exception:
        return None


def parse_put_call(html):
    """{'equity': x, 'total': y} from the Cboe daily statistics page
    (ratios embedded in the page JSON). None fields when absent."""
    out = {'equity': None, 'total': None}
    if not html:
        return out
    for key, label in (('equity', 'EQUITY PUT/CALL RATIO'),
                       ('total', 'TOTAL PUT/CALL RATIO')):
        m = re.search(re.escape(label) + r'\\?",\\?"value\\?":\\?"'
                      r'([0-9.]+)', html)
        if m:
            out[key] = _f(m.group(1))
    return out


def parse_vix_csv(text):
    """(date_str, close) of the last VIX daily row, or (None, None)."""
    if not text:
        return None, None
    for line in reversed(text.strip().splitlines()):
        parts = line.split(',')
        if len(parts) >= 5:
            close = _f(parts[4])
            if close is not None:
                return parts[0].strip(), close
    return None, None


def parse_btc_etf_flows(html):
    """Daily BTC spot-ETF net flows ($M) from the Bitbo table:
    [{'date': 'Dec 08, 2026', 'net_usd_m': 139.6}, ...] newest
    first. Summary rows (Total/Average/...) skipped. [] on bad
    input — never raises."""
    out = []
    if not html:
        return out
    try:
        for row in re.findall(r'<tr[^>]*>(.*?)</tr>', html, re.S):
            cells = [re.sub(r'<[^>]+>', '', c).strip()
                     for c in re.findall(r'<t[dh][^>]*>(.*?)</t[dh]>',
                                         row, re.S)]
            if len(cells) < 3:
                continue
            if not re.match(r'^[A-Z][a-z]{2} \d{2}, \d{4}$', cells[0]):
                continue
            vals = [_f(c.replace(',', '')) for c in cells[1:]]
            vals = [v for v in vals if v is not None]
            if not vals:
                continue
            out.append({'date': cells[0],
                        'net_usd_m': round(sum(vals), 1)})
    except Exception:
        return []
    return out


def fetch_daily(fetch_json, fetch_text):
    """One day's slow legs. Each leg fail-open independently."""
    daily = {'fear_greed_crypto': None, 'put_call_equity': None,
             'put_call_total': None, 'vix': None, 'vix_date': None,
             'etf_btc': None, 'etf_eth': None}
    try:
        daily['fear_greed_crypto'] = parse_fng(fetch_json(FNG_URL))
    except Exception:
        pass
    try:
        pc = parse_put_call(fetch_text(CBOE_PC_URL))
        daily['put_call_equity'] = pc['equity']
        daily['put_call_total'] = pc['total']
    except Exception:
        pass
    try:
        daily['vix_date'], daily['vix'] = parse_vix_csv(
            fetch_text(VIX_CSV_URL))
    except Exception:
        pass
    try:
        flows = parse_btc_etf_flows(fetch_text(BTC_ETF_URL))
        if flows:
            daily['etf_btc'] = {
                'latest_date': flows[0]['date'],
                'latest_net_usd_m': flows[0]['net_usd_m'],
                'sum_5d_usd_m': round(
                    sum(f['net_usd_m'] for f in flows[:5]), 1),
                'days': flows[:10],
            }
    except Exception:
        pass
    return daily


# ---------------------------------------------------------------------------
# Scare Score — stages confirmed, plain English
# ---------------------------------------------------------------------------

def scare_score(headline, daily):
    """(score 0-4, stages dict, plain-English line). Pure; missing
    data leaves a stage unconfirmed, never guessed. Relief only
    counts when an earlier stage is on the board (tone recovering
    from nothing is not a scare ending)."""
    headline = headline or {}
    daily = daily or {}
    crypto = headline.get('crypto') or {}
    stocks = headline.get('stocks') or {}

    stage1 = bool(crypto.get('scare') or stocks.get('scare'))

    fng = daily.get('fear_greed_crypto')
    pc = daily.get('put_call_equity')
    vix = daily.get('vix')
    stage2 = bool((fng is not None and fng <= FNG_PANIC)
                  or (pc is not None and pc >= PUT_CALL_PANIC)
                  or (vix is not None and vix >= VIX_PANIC))

    etf = daily.get('etf_btc') or {}
    latest = etf.get('latest_net_usd_m')
    sum5 = etf.get('sum_5d_usd_m')
    stage3 = bool((latest is not None and latest >= 0)
                  or (sum5 is not None and sum5 > 0))

    delta = crypto.get('tone_delta_24h')
    tone = crypto.get('tone')
    stage4 = bool((stage1 or stage2)
                  and delta is not None and delta >= TONE_RELIEF_DELTA
                  and tone is not None and tone > TONE_SCARE)

    stages = {'headline': stage1, 'panic': stage2,
              'accumulation': stage3, 'relief': stage4}
    score = sum(1 for v in stages.values() if v)
    if score >= 3 and stage3:
        line = 'Scare in progress — big money buying it'
    elif stage1 and stage2 and not stage3:
        line = 'Scare, no accumulation yet — wait'
    elif stage1 or stage2:
        line = 'Fear building — not the full pattern yet'
    else:
        line = 'No scare pattern'
    return score, stages, line


def build_snapshot(headline, daily, now_iso):
    score, stages, line = scare_score(headline, daily)
    return {
        'as_of': now_iso,
        'scare_score': score,
        'stages': stages,
        'plain': line,
        'headline': headline or {},
        'fear_greed_crypto': (daily or {}).get('fear_greed_crypto'),
        'put_call_equity': (daily or {}).get('put_call_equity'),
        'put_call_total': (daily or {}).get('put_call_total'),
        'vix': (daily or {}).get('vix'),
        'vix_date': (daily or {}).get('vix_date'),
        'etf_flows': {'btc': (daily or {}).get('etf_btc'),
                      'eth': (daily or {}).get('etf_eth')},
        'sources': ('GDELT Project (cite gdeltproject.org); '
                    'alternative.me Fear & Greed; Cboe daily '
                    'statistics; Bitbo ETF flow table'),
    }


def update_history(history, snapshot, now_ts):
    """Append one compact point per run; cap the store. Pure."""
    hist = list(history or [])
    hist.append({
        'ts': int(now_ts),
        'score': snapshot.get('scare_score'),
        'stages': snapshot.get('stages'),
        'tone_crypto': ((snapshot.get('headline') or {})
                        .get('crypto') or {}).get('tone'),
        'fear_greed_crypto': snapshot.get('fear_greed_crypto'),
        'put_call_equity': snapshot.get('put_call_equity'),
        'vix': snapshot.get('vix'),
        'etf_btc_latest_usd_m': ((snapshot.get('etf_flows') or {})
                                 .get('btc') or {}).get(
                                     'latest_net_usd_m'),
    })
    return hist[-MAX_HISTORY_POINTS:]


def pulse_line(snapshot):
    s = snapshot or {}
    stages = s.get('stages') or {}
    on = [k for k, v in stages.items() if v]
    return (f"Psych: scare {s.get('scare_score')}/4 "
            f"[{', '.join(on) or 'none'}] — {s.get('plain')}")
