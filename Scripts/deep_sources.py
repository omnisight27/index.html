#!/usr/bin/env python3
"""Deep source expansion (Nic 2026-12-12): more official keyless
sources for more accurate brain readings. Learn ideas, never copy
code/text; official APIs only, no prohibited scraping.

New lanes (all keyless, fail-open, missing never confirms):
- CFTC COT legacy futures (publicreporting.cftc.gov Socrata):
  noncommercial net positioning ES/NQ/GC/CL/BTC — crowded-trade fuel.
  Weekly, lagged to Tuesday — context, never a timing trigger.
- BLS public API v2 (no key, rate-limited): CPI + unemployment
  latest — macro pressure context.
- Treasury FiscalData: average interest rate on bills/notes —
  funding-cost pressure.
- NOAA api.weather.gov: Houston (energy), Chicago (heating),
  forecast temperature extremes — commodity demand context.
- USGS earthquakes M5+ last day: supply-shock watch only.

Output data/deep_sources.json with a sealed snapshot (sha256) each
run; brain.py reads it as the `deep_macro` component (bounded
points, direction-aligned, named in notes). Shadow/display only:
never gates a BUY, never alerts. Promotion of any deep signal
needs 30+ decisive graded brain calls with it + Nic approval.
"""
import hashlib
import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.join(os.path.dirname(__file__), '..')
OUT = os.path.join(ROOT, 'data', 'deep_sources.json')
UA = {'User-Agent': 'OmniSight/1.0 (longsolutionsllc@gmail.com)'}

COT_MARKETS = {
    'ES': 'E-MINI S&P 500', 'NQ': 'NASDAQ MINI', 'GC': 'GOLD',
    'CL': 'CRUDE OIL, LIGHT SWEET-WTI', 'BTC': 'BITCOIN',
    'MES': 'E-MINI S&P 500', 'MNQ': 'NASDAQ MINI',
}
BLS_SERIES = {'cpi': 'CUSR0000SA0', 'unemployment': 'LNS14000000'}
WEATHER_POINTS = {'houston_energy': (29.76, -95.37),
                  'chicago_heating': (41.88, -87.63)}


def _get_json(url, timeout=15):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8', 'replace'))


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- COT
def parse_cot(rows):
    """rows: Socrata legacy COT records -> per-asset net positioning.
    Net = noncommercial long - short, as % of open interest.
    Extreme net long = crowded long (flush risk for longs);
    extreme net short = squeeze fuel. Pure function for tests."""
    by_name = {}
    for r in rows or []:
        name = r.get('contract_market_name')
        if not name or name in by_name:
            continue  # rows ordered newest first; keep newest
        oi = _f(r.get('open_interest_all'))
        lng = _f(r.get('noncomm_positions_long_all'))
        sht = _f(r.get('noncomm_positions_short_all'))
        if not oi or lng is None or sht is None:
            continue
        net = lng - sht
        by_name[name] = {
            'report_date': str(r.get('report_date_as_yyyy_mm_dd'))[:10],
            'open_interest': oi, 'noncomm_long': lng,
            'noncomm_short': sht, 'net': net,
            'net_pct_oi': round(100.0 * net / oi, 2)}
    out = {}
    for asset, name in COT_MARKETS.items():
        if name in by_name:
            out[asset] = dict(by_name[name], market=name)
    return out


def fetch_cot():
    names = sorted(set(COT_MARKETS.values()))
    where = "contract_market_name in(%s)" % ','.join(
        "'%s'" % n.replace("'", "''") for n in names)
    q = urllib.parse.urlencode({
        '$limit': 40, '$order': 'report_date_as_yyyy_mm_dd DESC',
        '$where': where})
    return parse_cot(_get_json(
        'https://publicreporting.cftc.gov/resource/6dca-aqww.json?' + q))


# ---------------------------------------------------------------- macro
def parse_bls(payload):
    out = {}
    for s in ((payload or {}).get('Results') or {}).get('series') or []:
        data = s.get('data') or []
        if not data:
            continue
        label = {v: k for k, v in BLS_SERIES.items()}.get(s.get('seriesID'))
        if label:
            out[label] = {'value': _f(data[0].get('value')),
                          'period': f"{data[0].get('year')}-{data[0].get('periodName')}"}
    return out


def fetch_bls():
    # Per-series GET: multi-series endpoint 503s without a key.
    out = {}
    for sid in BLS_SERIES.values():
        out.update(parse_bls(_get_json(
            'https://api.bls.gov/publicAPI/v2/timeseries/data/'
            f'{sid}?latest=true')))
    return out


def parse_treasury(payload):
    out = {}
    for r in (payload or {}).get('data') or []:
        desc = (r.get('security_desc') or '').lower()
        if 'bills' in desc and 'bills_avg_rate' not in out:
            out['bills_avg_rate'] = _f(r.get('avg_interest_rate_amt'))
            out['record_date'] = r.get('record_date')
        if 'notes' in desc and 'notes_avg_rate' not in out:
            out['notes_avg_rate'] = _f(r.get('avg_interest_rate_amt'))
    return out


def fetch_treasury():
    q = urllib.parse.urlencode({'format': 'json', 'page[size]': 10,
                                'sort': '-record_date'})
    return parse_treasury(_get_json(
        'https://api.fiscaldata.treasury.gov/services/api/fiscal_service'
        '/v2/accounting/od/avg_interest_rates?' + q))


# ---------------------------------------------------------------- weather/geo
def parse_weather(payload):
    periods = ((payload or {}).get('properties') or {}).get('periods') or []
    temps = [_f(p.get('temperature')) for p in periods[:8]]
    temps = [t for t in temps if t is not None]
    if not temps:
        return {}
    return {'temp_min_f': min(temps), 'temp_max_f': max(temps),
            'next': periods[0].get('shortForecast')}


def fetch_weather():
    out = {}
    for label, (lat, lon) in WEATHER_POINTS.items():
        pts = _get_json(f'https://api.weather.gov/points/{lat},{lon}')
        url = ((pts.get('properties') or {}).get('forecast'))
        if url:
            out[label] = parse_weather(_get_json(url))
    return out


def parse_quakes(payload):
    feats = (payload or {}).get('features') or []
    mags = [_f((f.get('properties') or {}).get('mag')) for f in feats]
    mags = [m for m in mags if m is not None]
    return {'count_m5_7d': len(mags),
            'max_mag': max(mags) if mags else None}


def fetch_quakes():
    return parse_quakes(_get_json(
        'https://earthquake.usgs.gov/fdsnws/event/1/query'
        '?format=geojson&limit=50&minmagnitude=5&orderby=time'))


# ---------------------------------------------------------------- scoring
def deep_component(asset, deep, direction):
    """Bounded brain points from deep sources. Direction-aligned,
    missing = 0 and named. COT crowding is the main signal;
    macro/weather are small context tilts. Shadow only."""
    deep = deep or {}
    pts, notes = 0.0, []
    cot = (deep.get('cot') or {}).get(asset)
    if cot and cot.get('net_pct_oi') is not None:
        net = cot['net_pct_oi']
        # Crowded long hurts new longs; crowded short is fuel.
        raw = max(-8.0, min(8.0, -net / 4.0))
        pts += raw if direction >= 0 else -raw
        notes.append(f"COT {cot.get('market')} net {net:+g}% of OI "
                     f"({cot.get('report_date')}, weekly lagged)")
    macro = deep.get('macro') or {}
    bills = _f((macro.get('treasury') or {}).get('bills_avg_rate'))
    if bills is not None and direction >= 0 and asset in ('ES', 'NQ', 'MES', 'MNQ', 'BTC'):
        if bills >= 5.0:
            pts -= 2.0
            notes.append(f'Treasury bills avg {bills:g}% — funding pressure on risk')
        elif bills <= 3.0:
            pts += 2.0
            notes.append(f'Treasury bills avg {bills:g}% — funding tailwind')
    wx = (deep.get('weather') or {}).get('houston_energy') or {}
    if asset == 'CL' and wx.get('temp_min_f') is not None:
        if wx['temp_min_f'] <= 32:
            pts += 3.0 * (1 if direction >= 0 else -1)
            notes.append(f"Houston freeze risk {wx['temp_min_f']:g}F — energy supply context")
    if not notes:
        notes.append('deep sources: no COT/macro read for this asset — scores 0')
    return round(max(-10.0, min(10.0, pts)), 1), '; '.join(notes)


def seal_snapshot(report):
    fields = {k: report.get(k) for k in ('generated', 'cot', 'macro')}
    canon = json.dumps(fields, sort_keys=True, separators=(',', ':'),
                       default=str)
    report['seal'] = {'v': 1, 'algo': 'sha256',
                      'hash': hashlib.sha256(
                          f'deep-v1|{canon}'.encode()).hexdigest()}
    return report


def build(now=None, fetchers=None):
    now = now or datetime.now(timezone.utc)
    fetchers = fetchers or {'cot': fetch_cot, 'bls': fetch_bls,
                            'treasury': fetch_treasury,
                            'weather': fetch_weather,
                            'quakes': fetch_quakes}
    got, errors = {}, {}
    for name, fn in fetchers.items():
        try:
            got[name] = fn() or {}
        except Exception as e:  # fail-open per source
            got[name] = {}
            errors[name] = f'{type(e).__name__}: {e}'[:160]
    report = {
        'generated': now.isoformat(),
        'sources': [
            'CFTC COT legacy (publicreporting.cftc.gov, keyless, weekly lagged)',
            'BLS public API v2 (keyless): CPI, unemployment',
            'Treasury FiscalData (keyless): average interest rates',
            'NOAA api.weather.gov (keyless): Houston/Chicago forecast',
            'USGS earthquakes M5+ (keyless): supply-shock watch',
        ],
        'guardrail': 'shadow/display only — deep_macro brain component '
                     'is bounded, missing scores 0, never gates a BUY '
                     'or alerts; promotion needs 30+ decisive graded '
                     'brain calls + Nic approval',
        'cot': got.get('cot') or {},
        'macro': {'bls': got.get('bls') or {},
                  'treasury': got.get('treasury') or {}},
        'weather': got.get('weather') or {},
        'quakes': got.get('quakes') or {},
        'errors': errors,
    }
    return seal_snapshot(report)


def main():
    report = build()
    with open(OUT, 'w') as f:
        json.dump(report, f, indent=1)
    cot = report['cot']
    print('Deep sources:', ', '.join(
        f"{a} COT net {v['net_pct_oi']:+g}% OI" for a, v in sorted(cot.items()))
        or 'COT missing')
    print('Macro:', report['macro'], 'Weather:', report['weather'],
          'Quakes:', report['quakes'], 'Errors:', report['errors'])


if __name__ == '__main__':
    main()
