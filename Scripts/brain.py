#!/usr/bin/env python3
"""Super-intelligence layer (Nic 2026-12-12): one unified brain.

Combines every lane the engine already produces — coil/trap setups,
psychology (scare score, Fear & Greed, VIX, put/call, ETF flows),
positioning (Hyperliquid funding/OI, FINRA short volume), insider/
EDGAR (data/insider_cache.json), futures, calibration (stated vs
actual), daily_learn lane decisions, and memory of graded outcomes
(Proof Book record + this brain's own sealed shadow ledger).

Output: data/brain.json — per asset one plain call: buy / sell /
watch, plain-English reason, calibrated confidence, component
scores (transparent, every input named), playbook levels when a
plan exists.

Guardrails (hard):
- SHADOW ONLY. alert is always False; nothing here can fire a BUY.
  The coil gate stays the only alert lane, unchanged.
- Coil-first: a buy call needs coil context + playbook levels +
  fresh price (coil_gate.evaluate). Movers/signals can never be a
  brain buy — chase is graded, not called. Sell needs a short-side
  setup with levels; otherwise watch.
- Confidence is CALIBRATED: raw score shrunk toward the lane's
  graded win rate and the calibration bucket's actual rate.
  Stated confidence alone never counts (signals: stated 65, hit 45.5).
- Every buy/sell/watch call is sealed (sha256 at creation) into
  brain.json shadow_record and auto-graded tp/sl/24h-expire
  against later prices. Memory feeds back as a small bounded
  adjustment. Promotion to any gate needs 30+ decisive graded
  brain calls, >=55% wins, positive paper, and Nic's approval.
- Missing data never confirms; it scores 0 and is named missing.
Paper only. Fail-open per lane; never crashes the hourly loop.
"""
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone

try:
    import coil_gate
    import playbook
    import deep_sources
except ImportError:  # when run as Scripts/brain.py from repo root
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import coil_gate
    import playbook
    import deep_sources

ROOT = os.path.join(os.path.dirname(__file__), '..')
OUT = os.path.join(ROOT, 'data', 'brain.json')
HORIZON_H = 24
MIN_DECISIVE_PROMOTE = 30
BUY_SCORE_MIN = 18.0
SELL_SCORE_MAX = -18.0
CALIBRATED_MIN = 52.0


def _f(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


# ---------------------------------------------------------------- memory
def memory_from_proof(intraday):
    """Per-asset graded memory from the Proof Book record."""
    mem = {}
    proof = (intraday or {}).get('proof') or {}
    for key in ('record', 'psych_record', 'stock_record',
                'commodity_record', 'shadow_record'):
        for r in proof.get(key) or []:
            if r.get('status') not in ('won', 'lost', 'expired'):
                continue
            a = r.get('asset')
            if not a:
                continue
            m = mem.setdefault(a, {'wins': 0, 'losses': 0, 'expired': 0,
                                   'paper_usd': 0.0})
            m[{'won': 'wins', 'lost': 'losses'}.get(r['status'], 'expired')] += 1
            m['paper_usd'] = round(m['paper_usd'] + (r.get('paper_pnl') or 0), 2)
    for m in mem.values():
        dec = m['wins'] + m['losses']
        m['decisive'] = dec
        m['win_pct'] = round(100.0 * m['wins'] / dec, 1) if dec else None
    return mem


def lane_memory(daily_learn):
    out = {}
    for ln in (daily_learn or {}).get('lanes') or []:
        out[ln.get('lane')] = {'decision': ln.get('decision'),
                               'win_pct': ln.get('win_pct'),
                               'decisive': ln.get('decisive'),
                               'paper_usd': ln.get('paper_usd')}
    return out


def calibration_actual(intraday, latest, raw_conf):
    """Actual win rate for the raw-confidence bucket, or None.
    Prefers intraday proof calibration buckets; falls back to
    latest.json swing calibration bands."""
    buckets = (((intraday or {}).get('proof') or {}).get('stats') or {}
               ).get('calibration', {}).get('buckets') or []
    for b in buckets:
        name = str(b.get('bucket') or '')
        lo = _f(name.split('-')[0].rstrip('+'))
        hi = _f(name.split('-')[1]) if '-' in name else 101.0
        if lo is not None and hi is not None and lo <= raw_conf < hi + (1 if hi < 100 else 0):
            if b.get('actual_win_rate') is not None and (b.get('decisive') or 0) >= 2:
                return b['actual_win_rate'], b.get('decisive')
    for b in (latest or {}).get('calibration') or []:
        band = str(b.get('band') or '')
        lo = _f(band.split('-')[0].rstrip('+'))
        hi = _f(band.split('-')[1]) if '-' in band else 101.0
        if lo is not None and hi is not None and lo <= raw_conf <= hi:
            if b.get('win_rate') is not None and (b.get('n') or 0) >= 5:
                return b['win_rate'], b.get('n')
    return None, 0


def calibrate(raw_conf, lane_win_pct, bucket_actual, bucket_n=0,
              lane_decisive=0):
    """Shrink raw confidence toward graded reality, weighted by
    evidence count (deep optimization 2026-12-12): a bucket with
    100 decisive pulls harder than one with 3; neither alone can
    inflate above reality + 8."""
    conf = raw_conf
    pulls = []
    if lane_win_pct is not None:
        pulls.append((lane_win_pct, 1.0 + min(lane_decisive or 0, 100) / 25.0))
    if bucket_actual is not None:
        pulls.append((bucket_actual, 1.0 + min(bucket_n or 0, 100) / 25.0))
    if pulls:
        reality = sum(v * w for v, w in pulls) / sum(w for _, w in pulls)
        conf = 0.30 * raw_conf + 0.70 * reality
        # Never claim far above the graded record that backs it.
        conf = min(conf, reality + 8.0)
    return round(_clamp(conf, 5.0, 90.0), 1)


# ---------------------------------------------------------------- scoring
def psych_component(psych, latest, direction):
    """Contrarian psychology: extreme fear + accumulation helps a
    long coil; euphoria helps a short. Returns (pts, note)."""
    psych = psych or {}
    fg = _f(psych.get('fear_greed_crypto'))
    if fg is None:
        fg = _f((latest or {}).get('fear_greed'))
    stages = psych.get('stages') or {}
    scare = psych.get('scare_score') or 0
    if fg is None:
        return 0.0, 'psychology missing — scores 0, never confirms'
    if direction >= 0:
        if fg <= 20 and stages.get('accumulation'):
            return 10.0, f'Fear & Greed {fg:g} + accumulation stage — big players buying fear'
        if fg <= 20:
            return 6.0, f'Fear & Greed {fg:g} extreme fear — contrarian tailwind for coils'
        if fg >= 75:
            return -8.0, f'Fear & Greed {fg:g} euphoria — late long, crowd already in'
        return 0.0, f'Fear & Greed {fg:g} neutral, scare {scare}/4'
    if fg >= 75:
        return 8.0, f'Fear & Greed {fg:g} euphoria — short fuel'
    if fg <= 20:
        return -6.0, f'Fear & Greed {fg:g} extreme fear — shorting into panic is late'
    return 0.0, f'Fear & Greed {fg:g} neutral, scare {scare}/4'


def positioning_component(asset, intraday, direction):
    hl = ((intraday or {}).get('hyperliquid') or {}).get(asset)
    finra = (((intraday or {}).get('finra_short_volume') or {})
             .get('rows') or {}).get(asset)
    pts, notes = 0.0, []
    if hl:
        fund = _f(hl.get('funding_ann_pct'))
        if fund is not None and direction >= 0 and fund <= -20:
            pts += 8.0
            notes.append(f'shorts crowded/paying (funding {fund:g}% ann) — squeeze fuel')
        elif fund is not None and direction >= 0 and fund >= 50:
            pts -= 6.0
            notes.append(f'longs crowded/paying (funding {fund:g}% ann) — flush risk')
        elif fund is not None and direction < 0 and fund >= 50:
            pts += 6.0
            notes.append(f'longs crowded (funding {fund:g}% ann) — short fuel')
        if (hl.get('oi_vs_day_volume') or 0) >= 3:
            notes.append('positions built (OI >> day volume)')
    if finra:
        ratio = _f(finra.get('short_ratio') or finra.get('ratio'))
        if ratio is not None and direction >= 0 and ratio >= 0.5:
            pts += 4.0
            notes.append(f'FINRA short volume {ratio:.2f} — squeeze fuel')
    if not notes:
        notes.append('positioning neutral/missing — scores 0')
    return _clamp(pts, -10.0, 12.0), '; '.join(notes)


def insider_component(asset, insider_cache, direction):
    row = (insider_cache or {}).get(asset) or {}
    data = row.get('data') or {}
    score = _f(data.get('score'))
    if score is None:
        return 0.0, 'insider/EDGAR: no open-market signal on file'
    pts = _clamp(score * 16.0, -8.0, 8.0) * (1 if direction >= 0 else -1)
    tags = '; '.join(data.get('tags') or []) or f'insider score {score:g}'
    return round(pts, 1), f'insider/EDGAR: {tags}'


def score_asset(c, source, ctx):
    """Transparent component scoring. direction +1 long / -1 short
    from source lane; components named in the output."""
    direction = -1 if source in ('short', 'swing_short', 'stock_short',
                                 'commodity_short') else 1
    if source == 'futures' and str(c.get('bias')).upper() == 'SHORT':
        direction = -1
    comp, notes = {}, []

    # coil — the core edge (67.8% graded vs movers 29%)
    bs = _f(c.get('balance_score'))
    charge = ((c.get('coil_charge') or {}).get('score')
              if isinstance(c.get('coil_charge'), dict) else None)
    coil_pts = 0.0
    if coil_gate.coil_context(c):
        coil_pts = 14.0 + (10.0 * max(0.0, (bs or 0.70) - 0.70) / 0.30 if bs else 0.0)
        notes.append(f"coiled (balance {bs if bs is not None else 'n/a'}) — trap lane")
    elif bs is not None:
        coil_pts = _clamp((bs - 0.5) * 20.0, -6.0, 6.0)
        notes.append(f'not coiled (balance {bs})')
    else:
        notes.append('no coil read')
    if charge is not None:
        coil_pts += _clamp((charge - 40) / 10.0, -3.0, 5.0)
        notes.append(f'coil charge {charge}/100')
    comp['coil'] = round(coil_pts, 1)

    # momentum — reward early, punish chase (PONS lesson)
    chg24 = _f(c.get('chg_24h') if c.get('chg_24h') is not None
                else c.get('chg_24h_pct'))
    chg1 = _f(c.get('chg_1h') if c.get('chg_1h') is not None
               else c.get('chg_1h_pct'))
    mom = 0.0
    if chg24 is not None:
        signed = chg24 * direction
        if signed >= 15:
            mom -= 14.0
            notes.append(f'already ran {chg24:+g}% 24h — chase, penalized')
        elif signed >= 5:
            mom -= 5.0
            notes.append(f'moved {chg24:+g}% 24h — late, small penalty')
        elif signed <= -5:
            mom += 4.0
            notes.append(f'washed out {chg24:+g}% 24h — coil territory if it holds')
    if chg1 is not None and chg1 * direction >= 5:
        mom -= 4.0
        notes.append(f'hot 1h {chg1:+g}% — wait for retest')
    comp['momentum_chase'] = round(mom, 1)

    # plan quality
    plan = coil_gate.plan_of(c) or {}
    if source == 'futures':
        p = c.get('plan') or {}
        plan = {'entry': p.get('entry_trigger'), 'take_profit': p.get('target'),
                'stop_loss': p.get('stop')}
    e, tp, sl = _f(plan.get('entry')), _f(plan.get('take_profit')), _f(plan.get('stop_loss'))
    plan_pts = 0.0
    rr = None
    if e and tp and sl and abs(e - sl) > 0:
        rr = round(abs(tp - e) / abs(e - sl), 2)
        plan_pts = _clamp((rr - 1.5) * 4.0, -4.0, 8.0)
        notes.append(f'playbook levels, reward/risk {rr}')
    else:
        plan_pts = -6.0
        notes.append('no complete playbook levels')
    comp['plan'] = round(plan_pts, 1)

    comp['psychology'], note = psych_component(ctx['psych'], ctx['latest'], direction)
    notes.append(note)
    comp['positioning'], note = positioning_component(c.get('asset'), ctx['intraday'], direction)
    notes.append(note)
    comp['insider'], note = insider_component(c.get('asset'), ctx['insider'], direction)
    if 'no open-market' not in note:
        notes.append(note)
    comp['deep_macro'], note = deep_sources.deep_component(
        c.get('asset'), ctx.get('deep'), direction)
    if comp['deep_macro'] or 'COT' in note:
        notes.append(note)

    # daily_learn lane decision + graded memory (bounded)
    lane_name = {'coil': 'crypto_coils', 'accum': 'crypto_coils',
                 'watch': 'crypto_coils', 'mover': 'crypto_movers',
                 'signal': 'crypto_signals', 'swing': 'crypto_signals',
                 'swing_short': 'crypto_signals', 'stock': 'stocks',
                 'stock_short': 'stocks', 'commodity': 'commodities',
                 'commodity_short': 'commodities',
                 'futures': 'futures'}.get(source)
    lane = ctx['lanes'].get(lane_name) or {}
    lane_pts = {'buy_lane': 6.0, 'shadow': 0.0, 'kill': -10.0}.get(
        lane.get('decision'), 0.0)
    comp['daily_learn_lane'] = lane_pts
    if lane:
        notes.append(f"daily_learn {lane_name}: {lane.get('decision')} "
                     f"({lane.get('win_pct')}% wins, {lane.get('decisive')} decisive)")
    mem = ctx['memory'].get(c.get('asset')) or {}
    mem_pts = 0.0
    if mem.get('decisive', 0) >= 3 and mem.get('win_pct') is not None:
        mem_pts = _clamp((mem['win_pct'] - 50.0) / 5.0, -6.0, 6.0) * direction
        notes.append(f"memory {c.get('asset')}: {mem['wins']}W/{mem['losses']}L "
                     f"graded, paper ${mem['paper_usd']:+,.2f}")
    comp['memory'] = round(mem_pts, 1)

    # regime: caution caps confidence, does not flip direction
    regime = str((ctx['latest'] or {}).get('regime_label') or '')
    comp['regime'] = -4.0 if ('caution' in regime.lower() and direction > 0) else 0.0
    if comp['regime']:
        notes.append('caution/PROTECT regime — size cap, confidence damped')

    total = round(sum(comp.values()) * direction if direction < 0
                  else sum(comp.values()), 1)
    # For shorts, components were scored in short direction already
    # except coil/plan which are direction-neutral quality.
    if direction < 0:
        total = -round(sum(comp.values()), 1)
    return {'direction': direction, 'score': total, 'components': comp,
            'notes': notes, 'lane': lane_name, 'lane_win_pct': lane.get('win_pct'),
            'plan': {'entry': e, 'target': tp, 'stop': sl, 'rr': rr},
            'raw_plan': plan}


# ---------------------------------------------------------------- cards
def fmt_price(p):
    p = _f(p)
    return '?' if p is None else f'${p:,.10g}'


def exit_by_plain(raw, now):
    """Out-by in UTC + ET. Plan exit_by wins; else brain 24h horizon.
    Never invent a plan time: the fallback is labeled as the horizon."""
    from zoneinfo import ZoneInfo
    et = ZoneInfo('America/New_York')
    dt = None
    label = ''
    if raw:
        text = str(raw).strip()
        try:
            dt = datetime.fromisoformat(text.replace('Z', '+00:00'))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        except ValueError:
            # e.g. '23:48 UTC' — today UTC, roll forward if already past
            try:
                hh, mm = text.replace('UTC', '').strip().split(':')[:2]
                dt = now.replace(hour=int(hh), minute=int(mm),
                                 second=0, microsecond=0)
                if dt <= now:
                    dt += timedelta(days=1)
            except Exception:
                dt = None
        if dt is None:
            return text
    else:
        dt = now + timedelta(hours=HORIZON_H)
        label = ' (24h brain horizon — plan gave no exit time)'
    return (f"{dt.astimezone(timezone.utc):%Y-%m-%d %H:%M UTC} "
            f"({dt.astimezone(et):%I:%M %p ET}){label}").replace('(0','(')


def amount_basis(source, latest):
    """Sizing BASIS only — no real balances in this public file.
    Dec 6 rule: half free USDC, rounded down to $50, cap $250 in
    caution/PROTECT, $500 otherwise, none under $100 free."""
    regime = str((latest or {}).get('regime_label') or '').lower()
    caution = 'caution' in regime or bool((latest or {}).get('protect_call'))
    cap = 250 if caution else 500
    if source == 'futures':
        return ('Amount: 1 micro contract school, paper — scale only '
                'when clean; never size from the emergency fund.')
    return (f'Amount: paper sizing — half free USDC rounded down to '
            f'nearest $50, capped ${cap} '
            f"({'caution/PROTECT' if caution else 'normal regime'}); "
            f'none if free USDC under $100. 1 unit school; scale '
            f'only when clean.')


def build_card(asset, call, direction, raw_plan, levels, source,
               latest, now):
    """Dec 11 playbook card, plain English, exact labels every time:
    Buy/Sell at, Stop, Bank half at, Runner to, Trail stop schedule,
    Out by, Amount basis. Runner/trail from the plan playbook when
    present; runner derived as half-again beyond bank-half only
    when the plan omits it, labeled derived."""
    e, tp, sl = levels.get('entry'), levels.get('target'), levels.get('stop')
    verb = 'Buy' if call == 'buy' else 'Sell'
    head = f"{call.upper()} {asset} — paper/shadow, Dec 11 playbook"
    if not (e and tp and sl):
        return (f"{head}\n{verb} at ? — NO complete levels, do not "
                f"trade.\nStop ?\nBank half at ?\nRunner to ?\n"
                f"Trail stop: none — no levels.\n"
                f"Out by {exit_by_plain((raw_plan or {}).get('exit_at') or (raw_plan or {}).get('exit_by'), now)}\n"
                f"{amount_basis(source, latest)}")
    sign = 1 if direction > 0 else -1
    reward = abs(tp - e)
    runner = _f((raw_plan or {}).get('runner_target')
                or (raw_plan or {}).get('stretch_target')
                or ((raw_plan or {}).get('playbook') or {}).get('runner_target'))
    derived = runner is None
    if derived:
        runner = e + sign * reward * 1.5
    pb = playbook.build_playbook(
        {'entry': e, 'take_profit': tp, 'stop_loss': sl,
         'trigger_price': (raw_plan or {}).get('trigger_price') or e,
         'runner_target': runner,
         'trail_gap_pct': (raw_plan or {}).get('trail_gap_pct')},
        'LONG' if direction > 0 else 'SHORT')
    trail = (pb or {}).get('trail_schedule') or []
    trail_txt = '; '.join(
        f"at {fmt_price(t['when_price'])} move stop to "
        f"{fmt_price(t['move_stop_to'])}"
        + (' (breakeven)' if i == 0 else
           ' (bank half, trail runner)' if i == 1 else
           ' (one risk-unit behind runner)')
        for i, t in enumerate(trail))
    stop_note = ('below normal wiggle; coil dead below stop'
                 if direction > 0 else
                 'above normal wiggle; short dead above stop')
    lines = [
        head,
        f'{verb} at {fmt_price(e)}',
        f'Stop {fmt_price(sl)} ({stop_note})',
        f'Bank half at {fmt_price(tp)}',
        f"Runner to {fmt_price(runner)} — let it run, do not sell "
        f"all at bank-half" + (' (derived: half-again beyond '
                                'bank-half, plan gave no runner)'
                                if derived else ''),
        f'Trail stop: {trail_txt}',
        f"Out by {exit_by_plain((raw_plan or {}).get('exit_at') or (raw_plan or {}).get('exit_by'), now)}"
        f' — if neither bank-half nor stop hits, exit/expire; '
        f'do not hold blind',
        amount_basis(source, latest),
    ]
    return '\n'.join(lines), {
        'bank_half_at': tp, 'runner_target': runner,
        'runner_derived': derived, 'trail_schedule': trail,
        'exit_by': (raw_plan or {}).get('exit_at') or (raw_plan or {}).get('exit_by')}



def decide_call(c, source, scored, calibrated):
    """buy / sell / watch. Coil-first hard rules; shadow always."""
    gate = coil_gate.evaluate(c, source if source in coil_gate.BUY_SOURCES
                              else 'signal')
    if source == 'futures':
        gate = {'alert': False, 'shadow_only': True,
                'reason': 'futures shadow until 30+ graded + Nic approval'}
        if c.get('stale_market_closed'):
            return 'watch', 'market closed/stale — levels ready, no call until tape moves', gate
    if scored['direction'] > 0:
        if (gate.get('alert') and scored['score'] >= BUY_SCORE_MIN
                and calibrated >= CALIBRATED_MIN):
            return 'buy', 'coil/trap setup, fresh price, brain score and calibrated confidence clear', gate
        if not gate.get('alert'):
            return 'watch', gate.get('reason') or 'no coil/trap buy setup', gate
        return 'watch', 'coil present but brain score/calibrated confidence under bar — wait', gate
    # short side: sell only with levels + strong negative score
    plan = scored['plan']
    if (scored['score'] <= SELL_SCORE_MAX and calibrated >= CALIBRATED_MIN
            and plan['entry'] and plan['target'] and plan['stop']):
        return 'sell', 'short setup with levels, brain score and calibrated confidence clear', gate
    return 'watch', 'short read under bar or no levels — watch, do not chase down', gate


# ---------------------------------------------------------------- sealing
def seal_entry(entry):
    fields = {k: entry.get(k) for k in
              ('id', 'asset', 'call', 'direction', 'entry', 'target',
               'stop', 'ts_open', 'confidence_calibrated')}
    canon = json.dumps(fields, sort_keys=True, separators=(',', ':'))
    entry['seal'] = {'v': 1, 'algo': 'sha256',
                     'hash': hashlib.sha256(f'brain-v1|{canon}'.encode()).hexdigest(),
                     'fields': fields}
    return entry


def verify_entry(entry):
    seal = (entry or {}).get('seal') or {}
    if not seal.get('hash') or not seal.get('fields'):
        return 'unsealed'
    canon = json.dumps(seal['fields'], sort_keys=True, separators=(',', ':'))
    digest = hashlib.sha256(f'brain-v1|{canon}'.encode()).hexdigest()
    return 'verified' if digest == seal['hash'] else 'mismatch'


def grade_open(record, prices, now):
    """Grade open brain calls vs current prices. Buy/sell: tp/sl/
    24h-expire. Watch: expires, direction_hold recorded."""
    closed = 0
    for e in record:
        if e.get('status') != 'open':
            continue
        last = _f(prices.get(e.get('asset')))
        if last is None:
            continue
        opened = datetime.fromisoformat(e['ts_open'])
        expired = now - opened >= timedelta(hours=HORIZON_H)
        entry, tp, sl = _f(e.get('entry')), _f(e.get('target')), _f(e.get('stop'))
        outcome = None
        if e['call'] == 'buy' and tp and sl:
            outcome = 'tp' if last >= tp else 'sl' if last <= sl else None
        elif e['call'] == 'sell' and tp and sl:
            outcome = 'tp' if last <= tp else 'sl' if last >= sl else None
        if not outcome and not expired:
            e['last_price'] = last
            continue
        e['outcome'] = outcome or 'expire'
        e['status'] = {'tp': 'won', 'sl': 'lost'}.get(e['outcome'], 'expired')
        e['exit_price'] = last
        if entry:
            move = (last - entry) / entry * 100.0
            if e['call'] == 'sell':
                move = -move
            e['result_pct'] = round(move, 3)
            e['paper_usd'] = round(move * 10.0, 2)  # $1,000 paper notional
            e['direction_hold'] = bool(move > 0) if e['call'] != 'watch' else None
        e['days_held'] = round((now - opened).total_seconds() / 86400, 3)
        e['ts_close'] = now.isoformat()
        closed += 1
    return closed


def brain_stats(record):
    closed = [r for r in record if r.get('status') in ('won', 'lost', 'expired')]
    decisive_rows = [r for r in closed if r.get('call') in ('buy', 'sell')
                     and r['status'] in ('won', 'lost')]
    w = sum(1 for r in decisive_rows if r['status'] == 'won')
    l = sum(1 for r in decisive_rows if r['status'] == 'lost')
    paper = round(sum(r.get('paper_usd') or 0 for r in closed
                      if r.get('call') in ('buy', 'sell')), 2)
    dec = w + l
    return {'graded': len(closed), 'open': len(record) - len(closed),
            'decisive': dec, 'wins': w, 'losses': l,
            'win_pct': round(100.0 * w / dec, 1) if dec else None,
            'paper_usd': paper,
            'seal_verified': sum(1 for r in record if verify_entry(r) == 'verified'),
            'seal_mismatch': sum(1 for r in record if verify_entry(r) == 'mismatch'),
            'promotable': bool(dec >= MIN_DECISIVE_PROMOTE and dec
                               and 100.0 * w / dec >= 55 and paper > 0),
            'promotion_note': 'promotion needs 30+ decisive, >=55% wins, '
                              'positive paper, and Nic approval — brain '
                              'never gates or alerts until then'}


# ---------------------------------------------------------------- build
def collect_assets(intraday, latest, futures):
    """(candidate, source) list, deduped by asset keeping the
    strongest lane (coil > accum > futures > stock/commodity >
    swing > watch > mover/signal)."""
    lanes = [
        ('coil', intraday.get('coils') or []),
        ('accum', intraday.get('accum') or []),
        ('futures', futures.get('futures') or []),
        ('stock', intraday.get('stock_longs') or []),
        ('stock_short', intraday.get('stock_shorts') or []),
        ('commodity', intraday.get('commodity_longs') or []),
        ('commodity_short', intraday.get('commodity_shorts') or []),
        ('swing', latest.get('longs') or []),
        ('swing_short', latest.get('shorts') or []),
        ('watch', intraday.get('watch') or []),
        ('mover', intraday.get('movers') or []),
        ('signal', intraday.get('longs') or []),
        ('short', intraday.get('shorts') or []),
    ]
    seen, out = {}, []
    for source, rows in lanes:
        for c in rows:
            asset = c.get('asset')
            if not asset or asset in seen:
                continue
            seen[asset] = source
            out.append((c, source))
    return out


def build(intraday, latest, futures, daily_learn, insider, prev, now=None, deep=None):
    now = now or datetime.now(timezone.utc)
    intraday, latest, futures = intraday or {}, latest or {}, futures or {}
    ctx = {'intraday': intraday, 'latest': latest,
           'psych': intraday.get('psych') or {},
           'insider': insider or {},
           'lanes': lane_memory(daily_learn),
           'memory': memory_from_proof(intraday), 'deep': deep or {}}
    record = list((prev or {}).get('shadow_record') or [])

    candidates = collect_assets(intraday, latest, futures)
    prices = {}
    for c, _src in candidates:
        p = _f(c.get('price') if c.get('price') is not None else c.get('last'))
        if p:
            prices[c['asset']] = p
    grade_open(record, prices, now)

    calls = []
    for c, source in candidates:
        scored = score_asset(c, source, ctx)
        raw_conf = _clamp(50.0 + abs(scored['score']), 5.0, 95.0)
        stated = _f(c.get('confidence') or c.get('conf_raw'))
        if stated:
            raw_conf = round(0.5 * raw_conf + 0.5 * _clamp(stated, 5, 95), 1)
        bucket_actual, bucket_n = calibration_actual(intraday, latest, raw_conf)
        calibrated = calibrate(raw_conf, scored['lane_win_pct'], bucket_actual,
                           bucket_n=bucket_n,
                           lane_decisive=(ctx['lanes'].get(scored['lane']) or {}).get('decisive') or 0)
        call, why, gate = decide_call(c, source, scored, calibrated)
        price = prices.get(c['asset'])
        reason = (f"{call.upper()} {c['asset']} — {why}. "
                  + '; '.join(scored['notes'][:5]) + '.')
        card_plain, card_levels = (None, {})
        if call in ('buy', 'sell'):
            built = build_card(c['asset'], call, scored['direction'],
                               scored.get('raw_plan'), scored['plan'],
                               source, latest, now)
            card_plain, card_levels = built if isinstance(built, tuple) else (built, {})
        row = {
            'asset': c['asset'], 'name': c.get('name'), 'source': source,
            'lane': scored['lane'], 'call': call,
            'direction': 'LONG' if scored['direction'] > 0 else 'SHORT',
            'price': price, 'score': scored['score'],
            'components': scored['components'],
            'confidence_raw': raw_conf,
            'confidence_calibrated': calibrated,
            'calibration': {'lane_win_pct': scored['lane_win_pct'],
                            'bucket_actual_pct': bucket_actual,
                            'bucket_n': bucket_n,
                            'note': 'raw shrunk toward graded lane/bucket reality'},
            'levels': {**scored['plan'], **card_levels,
                       'amount_basis': amount_basis(source, latest)},
            'card_plain': card_plain,
            'coil_gate': {'alert': bool(gate.get('alert')),
                          'reason': gate.get('reason')},
            'reason_plain': reason,
            'shadow_only': True, 'alert': False,
        }
        calls.append(row)

        # Seal one open call per asset+call; refresh only after close.
        if price and not any(r.get('asset') == c['asset']
                             and r.get('call') == call
                             and r.get('status') == 'open' for r in record):
            entry = scored['plan']['entry'] or price
            record.append(seal_entry({
                'id': f"brain:{c['asset']}:{call}:{int(now.timestamp())}",
                'kind': 'brain', 'asset': c['asset'], 'call': call,
                'direction': row['direction'], 'entry': entry,
                'target': scored['plan']['target'],
                'stop': scored['plan']['stop'],
                'score': scored['score'],
                'confidence_calibrated': calibrated,
                'ts_open': now.isoformat(), 'status': 'open',
                'last_price': price}))

    calls.sort(key=lambda r: (r['call'] != 'buy', r['call'] != 'sell',
                              -abs(r['score'])))
    record = record[-500:]
    stats = brain_stats(record)
    psych = ctx['psych']
    report = {
        'generated': now.isoformat(),
        'brain': 'unified super-intelligence layer: coil + psychology + '
                 'positioning + insider/EDGAR + futures + calibration + '
                 'daily_learn + graded memory',
        'guardrail': 'SHADOW ONLY — alert always False, never a buy gate. '
                     'Coil gate remains the only alert lane. Promotion: '
                     '30+ decisive graded brain calls, >=55% wins, '
                     'positive paper, Nic approval. Paper only.',
        'market_context': {
            'regime_label': latest.get('regime_label'),
            'protect_call': latest.get('protect_call'),
            'fear_greed': psych.get('fear_greed_crypto', latest.get('fear_greed')),
            'scare_score': psych.get('scare_score'),
            'scare_stages': psych.get('stages'),
            'vix': psych.get('vix'), 'put_call_equity': psych.get('put_call_equity'),
            'daily_learn_date': (daily_learn or {}).get('date'),
            'deep_sources': {'cot_assets': sorted(((deep or {}).get('cot') or {}).keys()),
                             'macro': (deep or {}).get('macro'),
                             'generated': (deep or {}).get('generated')},
        },
        'calls': calls,
        'counts': {k: sum(1 for r in calls if r['call'] == k)
                   for k in ('buy', 'sell', 'watch')},
        'memory': {'assets_with_graded_history': len(ctx['memory']),
                   'lanes': ctx['lanes']},
        'shadow_stats': stats,
        'shadow_record': record,
    }
    report['summary_plain'] = summary_plain(report)
    return report


def summary_plain(report):
    lines = [f"Brain (shadow only) — {report['counts']['buy']} buy / "
             f"{report['counts']['sell']} sell / {report['counts']['watch']} watch. "
             f"Fear & Greed {report['market_context'].get('fear_greed')}, "
             f"scare {report['market_context'].get('scare_score')}/4, "
             f"{report['market_context'].get('regime_label')}."]
    for r in report['calls'][:10]:
        lines.append(
            f"{r['call'].upper()} {r['asset']} score {r['score']:+g} "
            f"calibrated {r['confidence_calibrated']}% "
            f"(raw {r['confidence_raw']}%)")
        if r.get('card_plain'):
            lines.append(r['card_plain'])
        else:
            lv = r['levels']
            lines.append(f"  entry {lv['entry']} target {lv['target']} "
                         f"stop {lv['stop']} — {r['reason_plain']}")
    s = report['shadow_stats']
    lines.append(f"Brain shadow record: {s['decisive']} decisive, "
                 f"win {s['win_pct']}%, paper ${s['paper_usd']:+,.2f}, "
                 f"seals verified {s['seal_verified']}, mismatch {s['seal_mismatch']}. "
                 + report['guardrail'])
    return '\n'.join(lines)


def main():
    def load(name):
        try:
            with open(os.path.join(ROOT, 'data', name)) as f:
                return json.load(f)
        except Exception:
            return {}
    report = build(load('intraday.json'), load('latest.json'),
                   load('futures.json'), load('daily_learn.json'),
                   load('insider_cache.json'), load('brain.json'),
                   deep=load('deep_sources.json'))
    with open(OUT, 'w') as f:
        json.dump(report, f, indent=1)
    print(report['summary_plain'])


if __name__ == '__main__':
    main()
