"""Positioning confirmation legs — Hyperliquid + FINRA (Nic
2026-12-12, design: ~/workspace/your_files/
platform-layer-scrub-2026-12-12.md items #5 and #7).

DISPLAY-ONLY + SHADOW-GRADED. This module never touches a buy
gate: no gate_math, no gate_circuit, no 60% bar, no alert tier,
no confidence influence. It annotates coils with positioning
evidence and feeds sealed shadow candidates that grade in their
own Proof Book cells. Promotion to any gate is Nic's call after
>= 30 graded calls per cell prove calibration — not before.

Leg 1 HYPERLIQUID (crypto coil confirmation): public Info API,
keyless reads (metaAndAssetCtxs — one POST for the whole perp
universe). Per coin: hourly funding (annualized), open interest
in dollars, premium vs oracle, 24h notional volume. Read:
  * funding deeply NEGATIVE = shorts crowded and paying longs —
    squeeze fuel under a coil (LONG shadow cell).
  * funding deeply POSITIVE = longs crowded and paying — fade
    risk over a coil (SHORT shadow cell).
  * OI dollars large vs day volume = positions built, not churn.
Thresholds are frozen v1 defaults; the shadow ledger grades them.

Leg 2 FINRA Reg SHO daily short volume (stock squeeze fuel):
official daily file, keyless, pipe-delimited
(Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market).
Short-volume ratio = ShortVolume / TotalVolume. Honest label,
always: short VOLUME (one day's flow) is not short INTEREST
(positions held) — the ratio is fuel evidence, not a position
count. Attribution: FINRA data; license check before any paid
display (per scrub guardrails).

Fail-open throughout: dead endpoint / bad payload degrades that
leg to "no data", never an exception, never a blocked run.
FINRA is day-cached by the caller (one file per trading day);
Hyperliquid is one POST per run.
"""

import json
import math
import urllib.request
from datetime import datetime, timedelta, timezone

HL_INFO_URL = 'https://api.hyperliquid.xyz/info'
FINRA_URL = ('https://cdn.finra.org/equity/regsho/daily/'
             'CNMSshvol{date}.txt')

# Frozen v1 thresholds (shadow ledger grades them; changing them
# restarts the proof clock).
FUNDING_SQUEEZE_ANN = -20.0    # %/yr: shorts crowded, paying longs
FUNDING_CROWDED_ANN = 50.0     # %/yr: longs crowded, paying shorts
OI_VOLUME_LOADED = 1.0         # OI $ >= day volume $ = built positions
FINRA_RATIO_FUEL = 0.55        # short-volume ratio = squeeze fuel
FINRA_LOOKBACK_DAYS = 6        # walk back over weekends/holidays


def _f(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def _post_json(url, payload, timeout=20):
    """Default POST transport. None on any failure (fail-open)."""
    try:
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode(),
            headers={'Content-Type': 'application/json',
                     'User-Agent': 'NexIntel-Intraday/1.0'})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Hyperliquid perp positioning
# ---------------------------------------------------------------------------

def parse_hyperliquid(payload):
    """{COIN: {funding_ann_pct, oi_usd, premium_pct, day_vol_usd,
    mark_px, loaded, read}} from metaAndAssetCtxs. Delisted coins
    skipped; k-prefixed 1000x contracts normalized to base symbol
    only when the base itself is absent. {} on bad input."""
    out = {}
    try:
        meta, ctxs = payload[0], payload[1]
        universe = meta.get('universe') or []
    except Exception:
        return out
    for info, ctx in zip(universe, ctxs or []):
        try:
            if not isinstance(info, dict) or info.get('isDelisted'):
                continue
            name = (info.get('name') or '').strip()
            if not name:
                continue
            funding_h = _f((ctx or {}).get('funding'))
            oi_coins = _f((ctx or {}).get('openInterest'))
            mark = _f((ctx or {}).get('markPx'))
            premium = _f((ctx or {}).get('premium'))
            day_vol = _f((ctx or {}).get('dayNtlVlm'))
            funding_ann = (funding_h * 24 * 365 * 100
                           if funding_h is not None else None)
            oi_usd = (oi_coins * mark
                      if oi_coins is not None and mark else None)
            oi_vol = (oi_usd / day_vol
                      if oi_usd is not None and day_vol else None)
            read = hl_read(funding_ann, oi_vol)
            row = {
                'funding_ann_pct': (round(funding_ann, 1)
                                    if funding_ann is not None
                                    else None),
                'oi_usd': round(oi_usd) if oi_usd is not None else None,
                'oi_vs_day_volume': (round(oi_vol, 2)
                                     if oi_vol is not None else None),
                'premium_pct': (round(premium * 100, 3)
                                if premium is not None else None),
                'day_vol_usd': (round(day_vol)
                                if day_vol is not None else None),
                'mark_px': mark,
                'read': read,
            }
            if name.startswith('k') and len(name) > 1:
                base = name[1:].upper()
                out.setdefault(base, row)
            else:
                out[name.upper()] = row
        except Exception:
            continue
    return out


def hl_read(funding_ann, oi_vol):
    """Plain-English positioning read. Pure."""
    if funding_ann is None:
        return 'no data'
    loaded = oi_vol is not None and oi_vol >= OI_VOLUME_LOADED
    if funding_ann <= FUNDING_SQUEEZE_ANN:
        return ('shorts crowded and paying — squeeze fuel'
                + (', positions built' if loaded else ''))
    if funding_ann >= FUNDING_CROWDED_ANN:
        return ('longs crowded and paying — fade risk'
                + (', positions built' if loaded else ''))
    return 'positioning neutral' + (', positions built' if loaded
                                    else '')


def fetch_hyperliquid(fetch_post=None):
    fetch_post = fetch_post or _post_json
    try:
        return parse_hyperliquid(
            fetch_post(HL_INFO_URL, {'type': 'metaAndAssetCtxs'}))
    except Exception:
        return {}


def hl_shadow_signal(row):
    """('LONG'|'SHORT'|None, band) for a coil's HL row. Squeeze
    fuel grades LONG, crowded longs grade SHORT — shadow only."""
    if not row:
        return None, None
    f = row.get('funding_ann_pct')
    if f is None:
        return None, None
    if f <= FUNDING_SQUEEZE_ANN:
        return 'LONG', 'hl_squeeze'
    if f >= FUNDING_CROWDED_ANN:
        return 'SHORT', 'hl_crowded'
    return None, None


# ---------------------------------------------------------------------------
# FINRA Reg SHO daily short volume
# ---------------------------------------------------------------------------

def parse_finra(text, symbols=None):
    """{SYM: {short_volume, total_volume, ratio}} from the daily
    pipe file. symbols filters the store (the full file is ~12k
    rows; intraday.json only carries what we annotate). Bad rows
    dropped; {} on bad input. Short VOLUME, not short interest."""
    out = {}
    if not text:
        return out
    want = ({s.upper() for s in symbols} if symbols else None)
    for line in text.splitlines()[1:]:
        parts = line.split('|')
        if len(parts) < 5:
            continue
        sym = parts[1].strip().upper()
        if want is not None and sym not in want:
            continue
        short_v, total_v = _f(parts[2]), _f(parts[4])
        if short_v is None or not total_v:
            continue
        out[sym] = {
            'short_volume': round(short_v),
            'total_volume': round(total_v),
            'ratio': round(short_v / total_v, 3),
        }
    return out


def fetch_finra(fetch_text, symbols, today=None):
    """Latest available daily file (walks back over weekends and
    holidays). Returns {'date': 'YYYYMMDD'|None, 'rows': {...}}.
    Fail-open: no file -> empty rows, never raises."""
    today = today or datetime.now(timezone.utc).date()
    for back in range(FINRA_LOOKBACK_DAYS):
        day = today - timedelta(days=back)
        if day.weekday() >= 5:
            continue
        stamp = day.strftime('%Y%m%d')
        try:
            text = fetch_text(FINRA_URL.format(date=stamp), timeout=20)
        except Exception:
            text = None
        rows = parse_finra(text, symbols)
        if rows:
            return {'date': stamp, 'rows': rows}
    return {'date': None, 'rows': {}}


def finra_shadow_signal(row):
    """('LONG', 'finra_fuel') when short-volume ratio says fuel,
    else (None, None). Shadow only — volume is not interest."""
    if not row:
        return None, None
    ratio = row.get('ratio')
    if ratio is not None and ratio >= FINRA_RATIO_FUEL:
        return 'LONG', 'finra_fuel'
    return None, None


def pulse_line(hl_map, finra):
    hl_n = len(hl_map or {})
    fuel = sum(1 for r in (hl_map or {}).values()
               if (r.get('funding_ann_pct') or 0)
               <= FUNDING_SQUEEZE_ANN)
    rows = (finra or {}).get('rows') or {}
    hot = sum(1 for r in rows.values()
              if (r.get('ratio') or 0) >= FINRA_RATIO_FUEL)
    return (f'Positioning: Hyperliquid {hl_n} perps '
            f'({fuel} squeeze-fuel), FINRA {len(rows)} symbols '
            f'({hot} fuel) — shadow only')
