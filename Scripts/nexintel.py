#!/usr/bin/env python3
"""
NexIntel Signal Engine — the autonomous loop.
Runs on GitHub Actions (no server). Every run:
  1. INGEST  — pulls all keyless live feeds
  2. THINK   — scores assets, applies the psychology layer, generates picks
  3. REMEMBER — scores yesterday's picks against today's prices, updates track record
  4. PUBLISH — writes data/latest.json + data/history.json (site reads these)

API keys (FRED, Finnhub, EIA) are read from environment variables = GitHub Secrets.
If a key is absent, that feed is skipped gracefully — the engine degrades, never dies.
"""

import argparse, json, os, math, re, time, sys, tempfile, urllib.request, urllib.parse, urllib.error
from datetime import datetime, timezone, timedelta, date

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'data')
SNAP_DIR = os.path.join(DATA_DIR, 'snapshots')
os.makedirs(SNAP_DIR, exist_ok=True)
# --check (dry run): all file I/O is redirected to a throwaway temp dir, so a
# local smoke test can never overwrite data/latest.json, data/history.json,
# the proof ledger, or the snapshots the scheduled loop publishes.
CHECK_MODE = '--check' in sys.argv[1:]

# Stock + ETF universe scored every run (Finnhub quotes). NRR + SCHD added
# 2026-10-25 at Nic's request: NRR is the Bitwise NEAR ETF (trading since
# 2026-09-29), SCHD the dividend ETF from the Oct 23 dividend lane.
STOCK_SYMBOLS = ['SPY', 'QQQ', 'DIA', 'IWM', 'VOO', 'VTI', 'RSP', 'MDY', 'IJR', 'EFA', 'EEM', 'VEA', 'VWO', 'FXI', 'EWJ', 'EWZ', 'INDA',
                 'XLK', 'XLF', 'XLE', 'XLV', 'XLI', 'XLU', 'XLP', 'XLY', 'XLRE', 'XLB', 'XLC', 'XBI', 'SMH', 'SOXX', 'IGV', 'KRE', 'XOP', 'GDX', 'SLV', 'GLD',
                 'TLT', 'IEF', 'SHY', 'BIL', 'LQD', 'HYG', 'AGG', 'BND', 'TIP', 'DBC', 'USO', 'UNG', 'UUP', 'FXE',
                 'SCHD', 'VYM', 'DVY', 'QUAL', 'MTUM', 'USMV', 'VUG', 'VTV', 'IWF', 'IWD', 'ARKK', 'IBIT', 'FBTC', 'ETHA', 'BITO', 'NRR',
                 'AAPL', 'MSFT', 'NVDA', 'AMZN', 'META', 'GOOGL', 'TSLA', 'AVGO', 'JPM', 'BRK-B', 'WMT', 'LLY', 'V', 'MA', 'XOM', 'CVX', 'UNH', 'COST', 'HD', 'PG', 'JNJ', 'BAC', 'ABBV', 'KO', 'PEP', 'MRK', 'ADBE', 'CRM', 'ORCL', 'AMD', 'NFLX', 'DIS', 'INTC', 'CSCO', 'ACN', 'MCD', 'ABT', 'TMO', 'WFC', 'GE', 'CAT', 'IBM', 'GS', 'MS', 'BLK', 'SCHW', 'AXP', 'LOW', 'TXN', 'QCOM', 'AMGN', 'HON', 'UNP', 'RTX', 'SPGI', 'BKNG', 'ISRG', 'ADI', 'VRTX', 'REGN', 'PANW', 'MU', 'LRCX', 'KLAC', 'AMAT', 'NOW', 'UBER', 'ABNB', 'SHOP', 'SQ', 'PYPL', 'COIN', 'MSTR', 'PLTR', 'HOOD', 'MARA', 'RIOT', 'CLSK',
                 'LMT', 'NOC', 'GD', 'LHX', 'HII', 'LDOS', 'BAH', 'CACI', 'SAIC', 'PSN', 'KBR', 'FLR', 'J', 'ACM', 'TTEK', 'BA', 'TXT',
                 'HUM', 'CNC', 'MOH', 'ELV', 'CVS', 'CAH', 'MCK', 'COR', 'PFE', 'MDT', 'BDX', 'DELL', 'HPE', 'HPQ',
                 'WDAY', 'SNOW', 'CRWD', 'FTNT', 'ZS', 'OKTA', 'NET', 'DDOG', 'COP', 'OXY', 'SLB', 'HAL', 'BKR', 'DE', 'CMI', 'PCAR',
                 'F', 'GM', 'RIVN', 'FDX', 'UPS', 'DAL', 'UAL', 'AAL', 'LUV', 'ALK', 'MAR', 'HLT', 'TGT', 'KR', 'VZ', 'T', 'TMUS', 'CMCSA', 'CHTR', 'C', 'PAYX', 'ADP', 'MAN', 'RHI', 'EPAM', 'CTSH', 'INFY', 'WIT',
                 'VTSAX', 'VFIAX', 'FXAIX', 'SWPPX', 'VIGAX', 'VTIAX', 'VBTLX', 'FXNAX', 'SWAGX', 'VWELX', 'VGSTX']

# Symbols that are cash, not trades — never picked (think()) and never
# graded into the track record (remember()). Module-level so both paths
# share one list: the 2026-11-24 A7A5 block stopped new picks, but a
# Nov 22 A7A5 pick matured on Nov 25 and remember() still graded it at
# the $0.00177 feed-glitch exit (+85.14% fake win) because the block
# lived only inside think().
BLOCKED_SYMBOLS = {'XMR',  # not tradable on Coinbase (delisted)
                   # Stablecoins are cash, not trades — never pick or alert them (USDT incident 2026-10-23)
                   'USDT', 'USDC', 'DAI', 'TUSD', 'FDUSD', 'PYUSD', 'USDP', 'GUSD', 'FRAX', 'USDD', 'LUSD', 'SUSD', 'USDE', 'CRVUSD', 'EURC',
                   # Pegged / money-market tokens that leaked into the 2026-10-25 longs (all ~$1, no upside)
                   'RLUSD', 'U', 'EURSAFO', 'EUTBL', 'THBILL',
                   # Second wave, same morning: SG-FORGE euro/dollar stables
                   # (EURCV/USDCV), Origin Dollar (OUSD) and Web 3 Dollar (USD3)
                   'EURCV', 'USDCV', 'OUSD', 'USD3',
                   # Ruble stablecoin (2026-11-24 review): sanctioned/delisted,
                   # CoinGecko headline price unreliable — stepped $0.012 -> $0.0041
                   # -> $0.012 -> $0.0018 on Nov 20-23 while the live Uniswap pool
                   # held the peg; 6 fake grades excluded 2026-11-23/24.
                   'A7A5',
                   # 2026-11-27 review: USDG (Global Dollar, $1.00) reached
                   # the intraday accumulation list and APXUSD (apxUSD,
                   # $0.972) reached the daily longs — neither was named.
                   # USD1/USDS/USAT are the same fiat-peg class.
                   'USDG', 'USD1', 'USDS', 'USAT', 'APXUSD'}

def _retryable_fetch_error(e):
    """Retry timeouts, DNS/connection blips, 429s and 5xx — not other 4xx."""
    if isinstance(e, urllib.error.HTTPError):
        return e.code == 429 or 500 <= e.code < 600
    return True

def fetch_json(url, timeout=20, method='GET', body=None, headers=None, retries=2):
    req = urllib.request.Request(url, method=method,
        data=json.dumps(body).encode() if body else None,
        headers=headers or {'User-Agent': 'NexIntel/1.0', 'Content-Type': 'application/json'})
    last_err = None
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except Exception as e:
            last_err = e
            if attempt < retries and _retryable_fetch_error(e):
                wait = 2 ** attempt
                print(f'  [retry {attempt + 1}/{retries}] {url[:60]}... ({e}) — waiting {wait}s')
                time.sleep(wait)
            elif attempt < retries:
                break  # non-retryable client error — fail fast
    print(f'  [warn] {url[:60]}... failed: {last_err}')
    return None

def fetch_text(url, timeout=20):
    req = urllib.request.Request(url, headers={'User-Agent': 'NexIntel/1.0'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode('utf-8', errors='ignore')
    except Exception as e:
        print(f'  [warn] {url[:60]}... failed: {e}')
        return None

def fetch_google_news_rss(query='markets stocks crypto', size=10):
    """Keyless wire-headline fallback: Google News RSS.

    freenewsapi.ai went key-gated (401 api_key_required, 2026-11-12) and
    the headlines panel was running on the newsletter digest alone.
    Returns [{'title', 'source'}] — the same shape the news-risk
    cross-reference and the frontend expect.
    """
    import urllib.parse as _up
    import xml.etree.ElementTree as _et
    url = ('https://news.google.com/rss/search?q=' + _up.quote(query) +
           '&hl=en-US&gl=US&ceid=US:en')
    raw = fetch_text(url)
    if not raw:
        return []
    try:
        root = _et.fromstring(raw)
    except Exception as e:
        print(f'  [warn] Google News RSS parse failed: {e}')
        return []
    out = []
    for item in root.iter('item'):
        title = (item.findtext('title') or '').strip()
        source = (item.findtext('source') or '').strip() or 'Google News'
        if title:
            out.append({'title': title, 'source': source})
        if len(out) >= size:
            break
    return out

def sam_agency(o):
    """Agency name for a SAM.gov opportunity record.

    The v2 API carries no officeAddress.agency — the hierarchy lives in
    fullParentPathName ("DEPT OF DEFENSE.DEPT OF THE NAVY..."), whose
    first segment is the department. Fall back to department, then
    office, then '?' (never crash the ingest on a missing field)."""
    path = (o.get('fullParentPathName') or '').split('.')
    if path and path[0].strip():
        return path[0].strip().title()
    return o.get('department') or o.get('office') or '?'

# ------------------------------------------------------- NONPROFIT WATCH
# Contract watch, focused on what a 501(c)(3) thrift + community
# nonprofit can actually pursue. Federal procurement has no general
# nonprofit set-aside, so relevance is matched two ways: NAICS codes
# for the work NicNacs does (used-merchandise retail, materials
# recovery, community and family services, vocational rehab) and
# keywords in the solicitation title.
NONPROFIT_NAICS = {
    '453310': 'Used merchandise stores',
    '562920': 'Materials recovery',
    '562111': 'Solid waste collection',
    '562119': 'Other waste collection',
    '562998': 'Other waste management',
    '624190': 'Individual & family services',
    '624210': 'Community food services',
    '624220': 'Community housing services',
    '624230': 'Emergency & relief services',
    '624310': 'Vocational rehabilitation',
    '624120': 'Services for elderly & disabled',
    '624110': 'Child & youth services',
    '813410': 'Civic & social organizations',
    '453998': 'Misc store retailers',
    '812990': 'Other personal services',
}
NONPROFIT_KEYWORDS = [
    'nonprofit', 'non-profit', '501(c)(3)', '501c3', 'community',
    'thrift', 'used merchandise', 'donation', 'donated',
    'surplus property', 'recycling', 'materials recovery',
    'vocational rehabilitation', 'food bank', 'shelter', 'homeless',
    'family services', 'social services', 'workforce development',
    'job training', 'charitable', 'community development',
]

def nonprofit_match(title, naics):
    """Why a SAM.gov opportunity is relevant to a nonprofit like NicNacs:
    returns a short reason string, or None. NAICS match first, then a
    title keyword — both are reported when both hit."""
    reasons = []
    label = NONPROFIT_NAICS.get(str(naics or '').strip())
    if label:
        reasons.append(f'NAICS {naics} — {label}')
    t = (title or '').lower()
    hit = next((k for k in NONPROFIT_KEYWORDS if k in t), None)
    if hit:
        reasons.append(f'keyword: {hit}')
    return '; '.join(reasons) if reasons else None

def _sam_record(o):
    """One SAM.gov opportunity, normalized for the dashboard. Place of
    performance state is kept when the API carries it (OR vs national
    matters for a Grants Pass nonprofit)."""
    pop = o.get('placeOfPerformance') or {}
    state = pop.get('state') or {}
    title = o.get('title', '?')
    naics = o.get('naicsCode', '?')
    return {
        'title': title,
        'agency': sam_agency(o),
        'type': o.get('type', {}).get('value', '?') if isinstance(o.get('type'), dict) else o.get('type', '?'),
        'posted': o.get('postedDate', '?'),
        'deadline': o.get('responseDeadLine', '?'),
        'naics': naics,
        'state': state.get('code') or '?',
        'notice_id': o.get('noticeId', '?'),
        'nonprofit': bool(nonprofit_match(title, naics)),
        'nonprofit_match': nonprofit_match(title, naics),
    }

def _past_deadline(deadline):
    """True when a response deadline has already passed. Unparseable
    values keep the row — never drop an opportunity on bad data."""
    try:
        d = str(deadline).replace('Z', '+00:00')
        dt = datetime.fromisoformat(d)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt < datetime.now(timezone.utc)
    except Exception:
        return False

def build_sam_pulse(sam_response, records, history_path=None):
    """Market-direction read from the SAM.gov pull — the deciding-factor
    view of government contracting (Nic, 2026-10-25).

    Individual solicitations (a DOE gasket set, a DoD cooler) never change
    a buy or sell call, so the pages show the pulse, not the raw list:
    how many solicitations posted in the 7-day window, which agencies are
    most active among the sampled rows, and whether volume is rising or
    cooling vs ~24h ago. The API's totalRecords is the true window count
    when it carries it; otherwise the count is the sampled rows, labeled
    so. Direction needs a stored history (data/sam_pulse.json, kept by
    the loop like history.json); the first reading has no direction.
    Never raises — a failed pulse is an honest empty one."""
    pulse = {'total': 0, 'total_is_sample': True, 'window_days': 7,
             'top_agencies': [], 'direction': 'unknown',
             'direction_pct': None, 'sampled': len(records or [])}
    try:
        from datetime import timedelta as _td
        total = None
        if isinstance(sam_response, dict):
            tr = sam_response.get('totalRecords')
            if isinstance(tr, int):
                total = tr
                pulse['total_is_sample'] = False
        if total is None:
            total = len(records or [])
        pulse['total'] = total
        counts = {}
        for r in (records or []):
            a = (r or {}).get('agency') or '?'
            counts[a] = counts.get(a, 0) + 1
        pulse['top_agencies'] = [
            {'agency': a, 'count': c}
            for a, c in sorted(counts.items(), key=lambda kv: -kv[1])[:5]]
        path = history_path or os.path.join(DATA_DIR, 'sam_pulse.json')
        hist = []
        try:
            with open(path) as f:
                saved = json.load(f)
            if isinstance(saved, list):
                hist = saved
        except Exception:
            pass
        now = datetime.now(timezone.utc)
        entry = {'t': now.isoformat(), 'total': total}
        if hist:
            target = now - _td(hours=24)
            best, best_gap = None, None
            for h in hist:
                try:
                    ht = datetime.fromisoformat(
                        str(h.get('t', '')).replace('Z', '+00:00'))
                except Exception:
                    continue
                if ht.tzinfo is None:
                    ht = ht.replace(tzinfo=timezone.utc)
                gap = abs((ht - target).total_seconds())
                if best_gap is None or gap < best_gap:
                    best, best_gap = h, gap
            age_h = 0
            if best is not None:
                try:
                    bt = datetime.fromisoformat(
                        str(best.get('t', '')).replace('Z', '+00:00'))
                    if bt.tzinfo is None:
                        bt = bt.replace(tzinfo=timezone.utc)
                    age_h = (now - bt).total_seconds() / 3600
                except Exception:
                    age_h = 0
            if (best is not None and isinstance(best.get('total'), (int, float))
                    and best['total'] and age_h >= 12):
                pct = round((total - best['total']) / best['total'] * 100, 1)
                pulse['direction_pct'] = pct
                pulse['direction'] = ('rising' if pct > 5 else
                                      'cooling' if pct < -5 else 'flat')
            else:
                pulse['direction'] = 'first'
        else:
            pulse['direction'] = 'first'
        hist.append(entry)
        hist = hist[-28:]
        try:
            with open(path, 'w') as f:
                json.dump(hist, f, indent=2)
        except Exception:
            pass
    except Exception:
        pass
    return pulse

def collect_nonprofit_opportunities(ledger_path=None):
    """Nonprofit-focused SAM.gov watch (the NicNacs lane).

    The API takes ONE NAICS code per request (ncode) and a non-associated
    key gets ~10 requests/day, while the loop runs 4x/day and the general
    feed already uses 4. So each run queries ONE code, rotating through
    NONPROFIT_NAICS, and merges the results into a persistent ledger
    (data/sam_nonprofit.json, committed by the loop like history.json).
    A 30-day window per code means a ~4-day rotation never misses a
    posting. Past-deadline rows are pruned on every merge; a failed fetch
    keeps the old ledger and just logs it. Never raises."""
    path = ledger_path or os.path.join(DATA_DIR, 'sam_nonprofit.json')
    ledger = {'rows': [], 'next_index': 0}
    try:
        with open(path) as f:
            saved = json.load(f)
        if isinstance(saved, dict):
            ledger = saved
    except Exception:
        pass
    sam_key = os.environ.get('SAM_GOV_API_KEY')
    if sam_key:
        try:
            codes = list(NONPROFIT_NAICS)
            idx = ledger.get('next_index', 0) % len(codes)
            code = codes[idx]
            from datetime import timedelta as _td
            today = datetime.now(timezone.utc).date()
            posted_from = (today - _td(days=30)).strftime('%m/%d/%Y')
            posted_to = today.strftime('%m/%d/%Y')
            sam = fetch_json(
                f'https://api.sam.gov/opportunities/v2/search?api_key={sam_key}'
                f'&postedFrom={posted_from}&postedTo={posted_to}&limit=25&ptype=o'
                f'&ncode={code}')
            opps = (sam or {}).get('opportunitiesData', [])
            fresh = [_sam_record(o) for o in opps[:25]]
            rows = [r for r in ledger.get('rows', [])
                    if r.get('naics') != code]
            rows.extend(fresh)
            rows = [r for r in rows if not _past_deadline(r.get('deadline'))]
            rows.sort(key=lambda r: str(r.get('posted', '')), reverse=True)
            ledger = {'rows': rows[:100], 'next_index': (idx + 1) % len(codes)}
            with open(path, 'w') as f:
                json.dump(ledger, f, indent=2)
            print(f"  SAM.gov nonprofit: {len(fresh)} fresh for NAICS {code} "
                  f"({NONPROFIT_NAICS[code]}), {len(ledger['rows'])} tracked")
        except Exception as e:
            print(f'  SAM.gov nonprofit query failed: {e}')
    else:
        print('  [info] SAM_GOV_API_KEY absent — nonprofit watch skipped')
    return ledger.get('rows', [])

# ---------------------------------------------------------------- FORESIGHT
# Where 50-year government plans leak in public, before they happen:
# rulemaking (Federal Register), budget analysis (CBO), procurement
# (SAM.gov — already live), Fed commentary (already live), spending
# (USASpending — already live). Lenses are the parts of Nic's life the
# plans touch; a document only becomes a signal when it matches a lens.
FORESIGHT_LENSES = {
    'Health': ['medicare', 'medicaid', 'drug pric', 'clinical', 'transplant',
               'health insurance', '340b', 'prior authori', 'lab test',
               'diagnostic'],
    'Money & Tax': ['tax', 'retirement', 'social security', '401(k)',
                    'capital gains', 'estate tax'],
    'Small Business & Nonprofits': ['small business', 'nonprofit', '501(c)',
                                    'charitable', 'grant', 'sba'],
    'Energy & Infrastructure': ['energy', 'electric grid', 'infrastructure',
                                'broadband', 'water system', 'highway'],
    'Tech & AI': ['artificial intelligence', 'algorithm', 'data privacy',
                  'cybersecurity', 'cryptocurrenc', 'digital asset',
                  'stablecoin', 'quantum'],
    'Markets & Budgets': ['federal reserve', 'interest rate', 'treasury',
                          'federal debt', 'deficit', 'budget outlook',
                          'long-term', 'deflation'],
}
FORESIGHT_WHY = {
    'Health': 'Health rules change what care costs and what labs can charge — this touches transplant care directly.',
    'Money & Tax': 'Tax and retirement rules change what you keep and what a business pays.',
    'Small Business & Nonprofits': 'The lane NicNacs lives in — grants, nonprofit rules, small-business programs.',
    'Energy & Infrastructure': 'Energy and infrastructure spending moves markets and construction years ahead.',
    'Tech & AI': 'Rules for AI, crypto, and data decide what the platforms — and this engine — are allowed to do.',
    'Markets & Budgets': 'Budgets and debt are the 50-year plan in numbers — this is where the future gets funded or cut.',
}

def foresight_lenses(text):
    """Lens names whose keywords appear in the text (title/abstract)."""
    t = (text or '').lower()
    return [name for name, kws in FORESIGHT_LENSES.items()
            if any(k in t for k in kws)]

def collect_foresight(ledger_path=None):
    """Pull this week's long-horizon signals from public sources.

    Federal Register (no key): newest rulemaking documents, lens-matched.
    CBO publications RSS (no key): budget analysis, lens-matched, with
    Long-Term/Outlook items always kept. Returns the fresh signals and
    appends first-seen entries to the graded ledger
    (data/foresight.json — committed by the loop like history.json).
    A signal is a hint, not a prediction: the ledger is the record the
    system earns trust against, graded as rules finalize or budgets pass.
    Never raises — a failed feed degrades to an empty list."""
    from datetime import timedelta as _td
    import re as _re, subprocess as _sp
    signals = []
    today = datetime.now(timezone.utc).date()
    week_ago = (today - _td(days=7)).isoformat()
    # --- Federal Register: rulemaking is where policy first appears ---
    # Routine paperwork notices (information collections, Privacy Act
    # system-of-records notices, Sunshine Act meetings) match keywords
    # in their boilerplate but carry no policy signal — skip them.
    _ROUTINE = ('information collection', 'privacy act of 1974',
                'sunshine act', 'agency information collection',
                'data collection available')
    try:
        fed = fetch_json('https://www.federalregister.gov/api/v1/documents.json'
                         '?per_page=100&order=newest')
        for r in (fed or {}).get('results', []) or []:
            pub = (r.get('publication_date') or '')[:10]
            if pub and pub < week_ago:
                continue
            title = (r.get('title') or '')
            if title.lower().startswith(_ROUTINE):
                continue
            text = title + ' ' + (r.get('abstract') or '')
            lenses = foresight_lenses(text)
            if not lenses:
                continue
            signals.append({
                'source': 'Federal Register',
                'title': (r.get('title') or '?')[:160],
                'agency': (r.get('agency_names') or [{}])[0].get('name', '?')
                          if isinstance(r.get('agency_names'), list) and r.get('agency_names')
                          else '?',
                'date': pub,
                'url': r.get('html_url', ''),
                'lens': lenses[0],
                'why': FORESIGHT_WHY[lenses[0]],
            })
    except Exception as e:
        print(f'  Foresight Federal Register failed: {e}')
    # --- CBO: the nonpartisan budget scorekeeper ---
    try:
        rss = _sp.run(['curl', '-sL', '--max-time', '25',
                       'https://www.cbo.gov/publications/all/rss.xml'],
                      capture_output=True, text=True, timeout=30).stdout
        if rss:
            for it in _re.findall(r'<item>(.*?)</item>', rss, _re.DOTALL)[:20]:
                tm = _re.search(r'<title>(.*?)</title>', it, _re.DOTALL)
                lm = _re.search(r'<link>(.*?)</link>', it, _re.DOTALL)
                dm = _re.search(r'<pubDate>(.*?)</pubDate>', it)
                if not tm:
                    continue
                title = _re.sub(r'<!\[CDATA\[(.*?)\]\]>', r'\1', tm.group(1)).strip()
                lenses = foresight_lenses(title)
                if not lenses and 'long-term' not in title.lower() \
                        and 'outlook' not in title.lower():
                    continue
                signals.append({
                    'source': 'CBO',
                    'title': title[:160],
                    'agency': 'Congressional Budget Office',
                    'date': (dm.group(1)[:16] if dm else ''),
                    'url': lm.group(1).strip() if lm else '',
                    'lens': lenses[0] if lenses else 'Markets & Budgets',
                    'why': FORESIGHT_WHY[lenses[0]] if lenses
                           else FORESIGHT_WHY['Markets & Budgets'],
                })
    except Exception as e:
        print(f'  Foresight CBO failed: {e}')
    signals = signals[:12]
    print(f'  Foresight: {len(signals)} signals this week')
    # --- Graded ledger: first-seen record, deduped by URL ---
    try:
        path = ledger_path or os.path.join(DATA_DIR, 'foresight.json')
        ledger = []
        if os.path.exists(path):
            with open(path) as f:
                ledger = json.load(f)
        seen = {e.get('url') for e in ledger}
        new = 0
        for s in signals:
            if s.get('url') and s['url'] not in seen:
                ledger.append({**s, 'first_seen': today.isoformat(),
                               'status': 'watching'})
                seen.add(s['url'])
                new += 1
        ledger = ledger[-200:]
        with open(path, 'w') as f:
            json.dump(ledger, f, indent=2)
        if new:
            print(f'  Foresight ledger: +{new} new (total {len(ledger)})')
    except Exception as e:
        print(f'  Foresight ledger failed: {e}')
    return signals

def load_newsletter_digest():
    """Load data/newsletters.json — the daily digest distilled from Nic's
    nine morning newsletters (built by scripts/build-newsletter-digest.py
    in the goal workspace, committed by the newsletter cron). Returns the
    parsed digest, or None when absent/unreadable — the engine degrades,
    never dies."""
    try:
        with open(os.path.join(DATA_DIR, 'newsletters.json')) as f:
            return json.load(f)
    except Exception:
        return None

# ---------------------------------------------------------------- INGEST
def ingest():
    print('INGEST: pulling live feeds...')
    d = {}

    # Crypto — top 1000 by market cap (CoinGecko, 4 paginated calls, no key)
    d['crypto'] = {}
    try:
        for page in range(1, 5):
            mkts = fetch_json('https://api.coingecko.com/api/v3/coins/markets'
                f'?vs_currency=usd&order=market_cap_desc&per_page=250&page={page}'
                '&price_change_percentage=1h,24h,7d,14d,30d')
            if not mkts:
                break
            for c in mkts:
                d['crypto'][c['id']] = {
                    'usd': c['current_price'],
                    'usd_1h_change': c.get('price_change_percentage_1h_in_currency') or 0,
                    'usd_24h_change': c.get('price_change_percentage_24h') or 0,
                    'usd_7d_change': c.get('price_change_percentage_7d_in_currency') or 0,
                    'usd_14d_change': c.get('price_change_percentage_14d_in_currency') or 0,
                    'usd_30d_change': c.get('price_change_percentage_30d_in_currency') or 0,
                    'symbol': (c['symbol'] or '').upper(),
                    'name': c.get('name') or '',
                    'market_cap': c.get('market_cap') or 0,
                    'volume_24h': c.get('total_volume') or 0,
                }
        print(f"  crypto: {len(d['crypto'])} coins ingested")
    except Exception as e:
        print(f'  crypto markets failed: {e}')

    # NOTE (2026-10-28 cleanup): the Coinbase real-time tickers for
    # BTC/ETH/SOL used to be fetched here, but nothing ever read them —
    # think()/remember() price everything from the CoinGecko feed above,
    # so the three calls were dead weight. Removed, not replaced.

    # Exchange listings — which coins Nic can actually trade (Coinbase + Crypto.com)
    # plus the widened sim-reporting venues (Kraken, OKX). `tradable` stays
    # Coinbase/Crypto.com only (live gate); `venues` carries all four.
    import venues as _venues
    d['listings'] = _venues.fetch_venue_listings(fetch_json)

    # Sentiment (Fear & Greed)
    fg = fetch_json('https://api.alternative.me/fng/?limit=7')
    d['fear_greed'] = fg['data'] if fg and 'data' in fg else []

    # Forex (open.er-api.com)
    fx = fetch_json('https://open.er-api.com/v6/latest/USD')
    d['forex'] = fx.get('rates', {}) if fx else {}

    # Metals (gold-api.com)
    d['metals'] = {}
    for sym in ['XAU', 'XAG', 'XPT', 'XPD']:
        m = fetch_json(f'https://api.gold-api.com/price/{sym}')
        if m: d['metals'][sym] = m

    # Federal contracts — USASpending (awards) + SAM.gov (opportunities)
    _today = datetime.now(timezone.utc).date()
    awards = fetch_json('https://api.usaspending.gov/api/v2/search/spending_by_award/',
        method='POST',
        body={'filters': {'award_type_codes': ['A', 'B', 'C', 'D'],
                          'time_period': [{'start_date': (_today - timedelta(days=7)).isoformat(),
                                           'end_date': _today.isoformat(),
                                           'date_type': 'action_date'}]},
              'fields': ['Award ID', 'Recipient Name', 'Award Amount', 'Awarding Agency', 'Start Date', 'Last Modified Date', 'Place of Performance State Code'],
              'limit': 25, 'sort': 'Award Amount', 'order': 'desc'})
    d['contracts'] = (awards or {}).get('results', [])

    # SAM.gov contract opportunities (solicitations — what's coming, not just awarded)
    sam_key = os.environ.get('SAM_GOV_API_KEY')
    d['opportunities'] = []
    sam = None
    if sam_key:
        try:
            from datetime import timedelta as _td
            today = datetime.now(timezone.utc).date()
            posted_from = (today - _td(days=7)).strftime('%m/%d/%Y')
            posted_to = today.strftime('%m/%d/%Y')
            sam = fetch_json(
                f'https://api.sam.gov/opportunities/v2/search?api_key={sam_key}'
                f'&postedFrom={posted_from}&postedTo={posted_to}&limit=25&ptype=o')
            opps = (sam or {}).get('opportunitiesData', [])
            d['opportunities'] = [_sam_record(o) for o in opps[:25]]
            print(f"  SAM.gov: {len(d['opportunities'])} opportunities ingested")
        except Exception as e:
            print(f'  SAM.gov failed: {e}')
    else:
        print('  [info] SAM_GOV_API_KEY absent — opportunities feed skipped')

    # Contracting pulse — the deciding-factor view: volume + direction,
    # not the raw list of individual solicitations (see build_sam_pulse).
    d['sam_pulse'] = build_sam_pulse(sam, d['opportunities'])

    # Nonprofit watch — the NicNacs lane (rotating NAICS, persistent
    # ledger; self-contained key check, never breaks the run).
    d['opportunities_nonprofit'] = collect_nonprofit_opportunities()
    # Contracting officers don't always code NAICS consistently, so a
    # nonprofit-relevant solicitation can surface in the general feed
    # under another code. Merge any general-feed row the matcher tags
    # into the nonprofit list (dedup by notice id) — the ledger stays
    # the rotation store; this union is what publishes.
    seen = {r.get('notice_id') for r in d['opportunities_nonprofit']}
    for r in d.get('opportunities', []):
        if r.get('nonprofit') and r.get('notice_id') not in seen:
            d['opportunities_nonprofit'].append(r)
            seen.add(r.get('notice_id'))
    d['opportunities_nonprofit'].sort(
        key=lambda r: str(r.get('posted', '')), reverse=True)

    # Headlines
    news = fetch_json('https://freenewsapi.ai/v1/search?q=markets%20stocks%20crypto&date=2d&lang=en&size=10&sort=date')
    d['headlines'] = (news or {}).get('results', [])[:10]
    if not d['headlines']:
        # freenewsapi.ai went key-gated (401 api_key_required, 2026-11-12)
        # — fall back to keyless Google News RSS so the wire panel and
        # the news-risk cross-reference keep running on real market news.
        d['headlines'] = fetch_google_news_rss()
        print(f"  Headlines: Google News RSS fallback ({len(d['headlines'])} items)")

    # Morning newsletters — merge the daily digest's headlines into the
    # news feed, tagged with the newsletter name as source, so the
    # news-risk cross-reference in think() covers them too. The digest
    # itself rides along for its pre-scanned market flags.
    d['newsletter_digest'] = load_newsletter_digest()
    if d['newsletter_digest']:
        merged = 0
        for src in d['newsletter_digest'].get('sources', []):
            for h in src.get('headlines', []):
                d['headlines'].append({'title': h, 'source': src.get('name'),
                                        'via': 'newsletter'})
                merged += 1
        print(f"  Newsletters: {merged} headlines merged "
              f"({d['newsletter_digest'].get('date')})")
    else:
        print('  [info] no newsletter digest — newsletter feed skipped')

    # St. Louis Fed "On the Economy" blog — economist commentary feed
    # (via curl: stlouisfed.org blocks Python urllib)
    d['fed_commentary'] = []
    try:
        import re as _re, subprocess as _sp
        rss = _sp.run(['curl', '-sL', '--max-time', '25',
                       'https://www.stlouisfed.org/on-the-economy/rss'],
                      capture_output=True, text=True, timeout=30).stdout
        if rss:
            items = _re.findall(r'<item>(.*?)</item>', rss, _re.DOTALL)[:8]
            for it in items:
                tm = _re.search(r'<title>(.*?)</title>', it, _re.DOTALL)
                lm = _re.search(r'<link>(.*?)</link>', it, _re.DOTALL)
                dm = _re.search(r'<pubDate>(.*?)</pubDate>', it)
                if tm:
                    title = _re.sub(r'<!\[CDATA\[(.*?)\]\]>', r'\1', tm.group(1)).strip()
                    d['fed_commentary'].append({
                        'title': title[:120],
                        'link': lm.group(1).strip() if lm else '',
                        'date': dm.group(1)[:16] if dm else '',
                    })
            print(f"  Fed commentary: {len(d['fed_commentary'])} articles")
    except Exception as e:
        print(f'  Fed RSS failed: {e}')

    # Foresight — where 50-year plans leak in public: Federal Register
    # rulemaking + CBO budget analysis. Lens-matched to Nic's life, with
    # a graded first-seen ledger (data/foresight.json). Keyless feeds;
    # a failure degrades to an empty list, never a dead run.
    d['foresight'] = collect_foresight()

    # --- Keyed feeds (graceful if absent) ---
    fred_key = os.environ.get('FRED_API_KEY')
    d['rates'] = {}
    d['macro'] = {}
    if fred_key:
        # Rates & curve
        for sid, name in [('DGS10', 'us10y'), ('DGS2', 'us2y'), ('DFEDTARU', 'fedfunds'),
                          ('T10Y2Y', 'curve'), ('DCOILWTICO', 'wti')]:
            r = fetch_json(f'https://api.stlouisfed.org/fred/series/observations'
                           f'?series_id={sid}&api_key={fred_key}&file_type=json&limit=1&sort_order=desc')
            try: d['rates'][name] = r['observations'][0]['value']
            except: pass
        # Macro dashboard: CPI, GDP, unemployment, consumer sentiment, money supply
        # + GNP, payrolls (PAYEMS), jobless claims (ICSA), consumer spending (PCE)
        for sid, name in [('CPIAUCSL', 'cpi'), ('GDP', 'gdp'), ('UNRATE', 'unemployment'),
                          ('UMCSENT', 'consumer_sentiment'), ('M2SL', 'm2'),
                          ('DEXUSEU', 'eur_usd'), ('DGS30', 'us30y'),
                          ('GNP', 'gnp'), ('PAYEMS', 'payrolls'),
                          ('ICSA', 'jobless_claims'), ('PCE', 'consumer_spending')]:
            r = fetch_json(f'https://api.stlouisfed.org/fred/series/observations'
                           f'?series_id={sid}&api_key={fred_key}&file_type=json&limit=3&sort_order=desc')
            try:
                obs = [o for o in r['observations'] if o['value'] != '.']
                if len(obs) >= 2:
                    cur, prev = float(obs[0]['value']), float(obs[1]['value'])
                    d['macro'][name] = {
                        'value': cur, 'prev': prev,
                        'change': round(cur - prev, 2),
                        'change_pct': round((cur - prev) / abs(prev) * 100, 2) if prev else 0,
                        'date': obs[0]['date'],
                    }
                elif obs:
                    d['macro'][name] = {'value': float(obs[0]['value']), 'date': obs[0]['date']}
            except: pass
        # YoY inflation from CPI (12 obs back)
        try:
            r = fetch_json(f'https://api.stlouisfed.org/fred/series/observations'
                           f'?series_id=CPIAUCSL&api_key={fred_key}&file_type=json&limit=13&sort_order=desc')
            obs = [o for o in r['observations'] if o['value'] != '.']
            if len(obs) >= 13:
                yoy = (float(obs[0]['value']) / float(obs[12]['value']) - 1) * 100
                d['macro']['cpi_yoy'] = {'value': round(yoy, 2), 'date': obs[0]['date']}
        except: pass
    else:
        print('  [info] FRED_API_KEY absent — rates/macro feed skipped (add key in GitHub Secrets)')

    # --- Milestone 2 econ pack: funding map (Kraken, keyless — same feed the
    # intraday engine already uses) + cross-run memory from intraday.json.
    # Display + grading only; never touches scoring below.
    d['fund_map'] = {}
    try:
        _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from funding import funding_by_asset as _fba
        _syms = {(info.get('symbol') or cid).upper()
                 for cid, info in (d.get('crypto') or {}).items()}
        d['fund_map'] = _fba(_syms, fetch_json) or {}
    except Exception as e:
        print(f'  [info] econ funding feed failed (fail-open): {e}')
    d['econ_aux'] = {'funding_history': {}, 'macro_snapshot': None}
    try:
        with open(os.path.join(DATA_DIR, 'intraday.json')) as _f:
            _ij = json.load(_f) or {}
            d['econ_aux'] = {'funding_history': _ij.get('funding_history') or {},
                             'macro_snapshot': _ij.get('macro_snapshot')}
            # Coil evidence map (Dec 12 coil-first): swing picks have
            # no balance read of their own; the intraday coil scan is
            # the coil evidence. No entry = no coil = shadow-only.
            d['coil_map'] = {}
            for _lst in ('coils', 'accum', 'watch'):
                for _it in (_ij.get(_lst) or []):
                    _sym = (_it.get('asset') or '').upper()
                    if _sym and _sym not in d['coil_map']:
                        d['coil_map'][_sym] = {
                            'balance_score': _it.get('balance_score'),
                            'coiled': bool(_it.get('coiled') or _it.get('coil')),
                            'coil_plan': _it.get('coil_plan') or
                            (_it.get('plan') if _lst == 'coils' else None)}
    except Exception:
        pass

    finnhub_key = os.environ.get('FINNHUB_API_KEY')
    d['stocks'] = {}
    if finnhub_key:
        # Indices, sector ETFs, mega-caps — the stocks that move markets
        symbols = STOCK_SYMBOLS
        # Freshness check (2026-10-28): a Finnhub quote carries 't', the
        # unix time of the last price. A delisted/halted ticker can keep
        # returning a fossil close forever — never score that as today's
        # price. Quotes older than 7 days are dropped (a long weekend or
        # holiday close is ~3 days, so real closes always pass).
        _quote_max_age = 7 * 24 * 3600
        _quote_now = int(datetime.now(timezone.utc).timestamp())
        for sym in symbols:
            q = fetch_json(f'https://finnhub.io/api/v1/quote?symbol={sym}&token={finnhub_key}')
            if q and q.get('c'):
                qt = q.get('t')
                if qt and _quote_now - int(qt) > _quote_max_age:
                    print(f"  stocks: {sym} quote is stale "
                          f"({(_quote_now - int(qt)) // 86400}d old) — dropped, not scored")
                    continue
                d['stocks'][sym] = q
        print(f"  stocks: {len(d['stocks'])} symbols ingested")
    else:
        print('  [info] FINNHUB_API_KEY absent — stocks feed skipped (add key in GitHub Secrets)')

    # --- Kalshi probability feed (keyless public API, read-only) ---
    # Watched Fed/CPI/crypto-threshold markets + paper tracking ledger.
    # Self-contained in Scripts/kalshi.py; a failure here never blocks
    # the rest of the run.
    try:
        import kalshi as _kalshi
        d['kalshi'] = _kalshi.collect(DATA_DIR)
        print(f"  kalshi: watching {d['kalshi'].get('watch_total', 0)} markets, "
              f"{len(d['kalshi'].get('paper_open', []))} paper positions open")
    except Exception as e:
        print(f'  Kalshi feed failed: {e}')
        d['kalshi'] = {}

    return d

# ---------------------------------------------------------------- THINK
def clamp(x, lo=0, hi=100):
    return max(lo, min(hi, x))

def round_price(p):
    """Adaptive price precision: sub-cent coins keep enough decimals to be
    non-zero and scoreable (a $0.0012 coin rounded to 2dp is $0.00 and can
    never be scored, since remember() treats 0 as missing)."""
    if not p: return 0
    if p >= 100: return round(p, 2)
    if p >= 1: return round(p, 4)
    if p >= 0.01: return round(p, 6)
    return round(p, 8)

def fmt_price(p):
    """Display-string twin of round_price(): same adaptive precision bands,
    rendered for humans. Sub-$1 coins keep real decimals (a $0.1194 coin
    must never read '@ $0'); $1+ gets commas + 2dp. Mirrors the convention
    in scripts/intraday-sms.py."""
    if not p:
        return '$0'
    if p >= 1:
        return f'${p:,.2f}'
    s = f'{round_price(p):.8f}'.rstrip('0').rstrip('.')
    return '$' + s

# Nic's actual crypto holdings (Coinbase, 2026-10-21). SELL alerts fire
# ONLY for assets in this set — a sell signal on something he doesn't
# hold is noise to a long-only trader. Keep in sync with the same
# constant in scripts/intraday-sms.py (the WhatsApp selector).
NIC_HOLDINGS = {'BTC', 'XRP', 'ETH', 'SOL', 'AVAX'}  # ARB sold + XLM fully converted to BTC, XRP trimmed ~40% — all 2026-10-23

# Confidence bands shared by the calibration table (remember) and the
# empirical calibration layer (think). A band's stated label (e.g. "80+")
# is only as honest as its realized win rate — calibration pulls stated
# confidence toward the band's empirical rate once enough samples exist.
CONF_BANDS = [('50-59', 50, 59), ('60-69', 60, 69), ('70-79', 70, 79), ('80+', 80, 999)]
CALIB_MIN_N = 10    # bands with fewer scored picks keep the raw confidence
CALIB_MAX_PULL = 0.5  # cap the blend so a noisy band can't snap the value

# VE calibration shadow (Nic 2026-11-05, approved; shadow forever).
# CALIB_V2 gates the V2 computation: True = compute conf_v2 alongside the
# current number on every run. The bar reads RAW confidence and no gate
# reads conf_v2, so the shadow is display-only. Flip to False to disable.
CALIB_V2 = True
CALIB_V2_MAX_PULL = 0.8  # VE: stronger pull than the v1 0.5 cap
CALIB_V2_SHRINK_K = 20   # VE ramp: w = min(0.8, n / (n + 20))

def calibrate_confidence(raw, calibration_rows):
    """Shrink a raw confidence toward its band's empirical win rate.

    Evidence-gated: returns the raw value unchanged when the band has
    fewer than CALIB_MIN_N scored picks or no realized rate yet. The pull
    weight grows with sample size (n/60) up to CALIB_MAX_PULL, so the
    mapping can't whipsaw on small-sample noise.
    Returns (calibrated, band_label, n, empirical_rate)."""
    label = next((b[0] for b in CONF_BANDS if b[1] <= raw <= b[2]), None)
    rows = {c.get('band'): c for c in (calibration_rows or [])}
    row = rows.get(label) or {}
    n = row.get('n') or 0
    emp = row.get('win_rate')
    if label is None or n < CALIB_MIN_N or emp is None:
        return int(round(raw)), label, n, emp
    w = min(CALIB_MAX_PULL, n / 60.0)
    cal = raw * (1 - w) + emp * w
    return int(round(clamp(cal, 35, 97))), label, n, emp


def calibrate_confidence_v2(raw, direction, calibration_rows):
    """VE calibration (design 2026-11-05; shadow only, never gates).

    Per-direction, raw-banded table with a stronger pull: cap 0.8 and a
    shrinkage ramp w = min(0.8, n / (n + 20)). Hierarchical fallback: if
    the (direction, band) cell has fewer than CALIB_MIN_N scored picks,
    fall back to the pooled band rate at half weight; if the pooled band
    is also thin, keep raw. Returns (calibrated, band_label, n,
    empirical_rate) — same shape as calibrate_confidence.
    """
    label = next((b[0] for b in CONF_BANDS if b[1] <= raw <= b[2]), None)
    if label is None:
        return int(round(raw)), label, 0, None
    rows = {(c.get('direction'), c.get('band')): c for c in (calibration_rows or [])}
    w = 1.0
    row = rows.get((direction, label)) or {}
    n = row.get('n') or 0
    emp = row.get('win_rate')
    if n < CALIB_MIN_N or emp is None:
        row = rows.get((None, label)) or {}
        n = row.get('n') or 0
        emp = row.get('win_rate')
        w = 0.5
    if n < CALIB_MIN_N or emp is None:
        return int(round(raw)), label, n, emp
    w *= min(CALIB_V2_MAX_PULL, n / (n + CALIB_V2_SHRINK_K))
    cal = raw * (1 - w) + emp * w
    return int(round(clamp(cal, 35, 97))), label, n, emp

# Plain-English regime labels for user-facing display (internal values stay
# RISK_ON / RISK_OFF / NEUTRAL for all logic)
REGIME_LABELS = {
    'RISK_ON': '🟢 Conditions favor buying',
    'RISK_OFF': '🔴 Conditions favor caution',
    'NEUTRAL': '🟡 Mixed conditions',
}

# ---------------------------------------------------------------- OPTIMIZATION
# Row echelon form via Gaussian elimination with partial pivoting.
# Solves Ax = b for the least-squares optimal weight vector.
def to_row_echelon(A, b):
    """Forward elimination: reduce [A|b] to row echelon form. Returns (U, y)."""
    n = len(A)
    U = [row[:] + [b[i]] for i, row in enumerate(A)]  # augmented matrix
    for col in range(n):
        # partial pivot: largest absolute value in this column at/below diagonal
        piv = max(range(col, n), key=lambda r: abs(U[r][col]))
        U[col], U[piv] = U[piv], U[col]
        if abs(U[col][col]) < 1e-12:
            continue  # singular column — leave as is (ridge handles it)
        for r in range(col + 1, n):
            factor = U[r][col] / U[col][col]
            for c in range(col, n + 1):
                U[r][c] -= factor * U[col][c]
    return [row[:n] for row in U], [row[n] for row in U]

def back_substitute(U, y):
    """Solve Ux = y where U is upper-triangular (row echelon form)."""
    n = len(U)
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        s = y[i] - sum(U[i][j] * x[j] for j in range(i + 1, n))
        x[i] = s / U[i][i] if abs(U[i][i]) > 1e-12 else 0.0
    return x

def solve_least_squares(X, y, ridge=1e-3):
    """
    Solve min_w ||Xw - y||^2 via normal equations: (X^T X + λI) w = X^T y.
    The system is reduced to row echelon form, then back-substituted.
    Returns the optimal weight vector w.
    """
    n_feat = len(X[0])
    # X^T X + λI
    XtX = [[sum(X[r][i] * X[r][j] for r in range(len(X))) + (ridge if i == j else 0)
            for j in range(n_feat)] for i in range(n_feat)]
    Xty = [sum(X[r][i] * y[r] for r in range(len(X))) for i in range(n_feat)]
    U, yy = to_row_echelon(XtX, Xty)
    return back_substitute(U, yy)

# Feature order (must stay consistent between training and scoring):
# [momentum, reversion, psych_bias, fg_level, fg_delta, vol,
#  acceleration, zscore, rsi, trend_align,
#  macd, ma_align, donchian, rsi2, roc, stoch,
#  boll_pctb, atr, vol_regime, zscore2, extreme_fade, var_proxy]
# 1-10: base signals | 11-22: model library (trend/momentum/volatility/risk)
import sys as _sys
_sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from models import build_model_features, MODEL_NAMES, kelly_fraction, drawdown_guard
N_FEATURES = 22
HEURISTIC_W = ([1.0, 1.0, 0.6, 8.0, 4.0, -0.5, 0.8, -1.2, 0.3, 2.0] +
               [0.5] * 12)  # model features start at half weight
FEATURE_NAMES = (['momentum', 'reversion', 'psych_bias', 'fg_level', 'fg_delta', 'vol',
                  'acceleration', 'zscore', 'rsi', 'trend_align'] + MODEL_NAMES)

# ------------------------------------------------------- CORRECTED WEIGHTS (F(t))
# The correction loop (Scripts/shadow_actuator.py, F(t+1) = correct(F(t),
# grades) writes the live weight state to data/corrected_weights.json each
# grading run. The live scoring path reads it here and uses it INSTEAD of
# the least-squares fit — the 50%-rule signed weights ARE the live weights
# (settled scope, Nic Nov 11: autonomous correction includes live).
# Fail-open: a missing, malformed, or wrong-length file changes nothing —
# scoring falls back to learn_weights() and says so in the payload.
# NEVER places an order: this only changes the SCORING weights the engine
# uses to CALL a buy; Nic executes every trade himself.
CORRECTED_WEIGHTS_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    'data', 'corrected_weights.json')


def load_corrected_weights(path=None):
    """Load the live corrected weight state. Returns (weights, info) or
    (None, reason) when the file is absent or invalid — the caller falls
    back to learn_weights(). `path` is injectable for tests."""
    import math as _math
    p = path or CORRECTED_WEIGHTS_FILE
    try:
        with open(p) as f:
            payload = json.load(f)
    except (OSError, ValueError) as e:
        return None, f'no corrected weights ({type(e).__name__})'
    w = payload.get('weights') if isinstance(payload, dict) else None
    if (not isinstance(w, list) or len(w) != N_FEATURES
            or not all(isinstance(x, (int, float))
                       and _math.isfinite(x) for x in w)):
        return None, (f'invalid corrected weights '
                      f'(need {N_FEATURES} finite numbers)')
    return [float(x) for x in w], {
        't': payload.get('t'),
        'timestamp': payload.get('timestamp'),
        'source': payload.get('source'),
        'proof': payload.get('proof') or {},
    }


# F-term indices in the 22-feature vector (see the order comment above).
F_TERM_PSYCH_IDX = (2, 3, 4)   # c: psych_bias, fg_level, fg_delta
F_TERM_ORDERFLOW_IDX = 6       # d: acceleration (order-flow footprint)


def f_terms_for(feats, weights, g_edge, raw_pre_tilt, tilted):
    """Decompose one pick's tilted score into F's PROPOSED terms
    (a=economics, b=mathematics, c=psychology, d=order flow;
    (f-e) and unknown are null — no net-flow term is scored and the
    residual is never invented). The parts sum to the tilted score:
    a = regime-tilt delta, c = psych features' contribution,
    d = acceleration's contribution, b = the rest of the math
    (remaining weighted features + geometric edge x 10).
    `why` is the term that carried the verdict: the largest
    contribution in the verdict's direction."""
    c = sum(weights[j] * feats[j] for j in F_TERM_PSYCH_IDX)
    d = weights[F_TERM_ORDERFLOW_IDX] * feats[F_TERM_ORDERFLOW_IDX]
    dot = sum(w * x for w, x in zip(weights, feats))
    b = (dot - c - d) + g_edge * 10.0
    a = tilted - raw_pre_tilt
    parts = {'a': a, 'b': b, 'c': c, 'd': d}
    if tilted > 0:
        why = max(parts, key=lambda k: parts[k])
    elif tilted < 0:
        why = min(parts, key=lambda k: parts[k])
    else:
        why = 'b'
    return {'a': round(a, 3), 'b': round(b, 3), 'c': round(c, 3),
            'd': round(d, 3), 'fe': None, 'unknown': None, 'why': why}


def is_feed_artifact(chg24, chg7d):
    """True when a CoinGecko move is too extreme to be a tradeable move.

    A $100M+ coin does not really move >500% in a day or >1000% in a
    week — a print that large is a redenomination / contract migration /
    bad feed row. 2026-11-12: Quantix Finance (QFI) showed +76,833% (24h)
    and +86,837% (7d) after the QAI -> QFI contract migration, while 24h
    volume was ~$19K on a $411M market cap and the old contract still
    traded ~$69. Without this guard it became the #1 long (score 285.9,
    confidence 78) because extract_features() uses the raw move.
    Genuine parabolic runs stay eligible: the bounds sit far above any
    real 24h/7d move a liquid coin makes.
    """
    return abs(chg24 or 0) > 500 or abs(chg7d or 0) > 1000


def extract_features(chg24, chg7d, psych_bias, fg_now, fg_delta):
    # --- Calculus: velocity (1st derivative) and acceleration (2nd derivative) ---
    velocity = chg24
    daily_trend = chg7d / 7.0
    acceleration = chg24 - daily_trend  # + = move speeding up, - = dying
    momentum = chg24 * (1 + (0.5 if (chg24 > 0) == (chg7d > 0) else -0.3))
    reversion = -chg24 * 0.4 if abs(chg24) > 8 else 0.0
    # --- Statistics: volatility, z-score, RSI proxy, trend alignment ---
    vol = abs(chg24) / 10.0
    zscore = max(-3.0, min(3.0, chg24 / 5.0))  # ~5% = 1 std for crypto daily
    rs = max(chg24, 0.01) / max(-chg24, 0.01)
    rsi = 100 - (100 / (1 + rs))  # 0-100 bounded oscillator
    rsi_centered = (rsi - 50) / 50.0
    trend_align = 1.0 if (chg24 > 0) == (chg7d > 0) else -1.0
    base = [momentum, reversion, float(psych_bias),
            (fg_now - 50) / 50.0, fg_delta / 20.0, vol,
            acceleration / 5.0, zscore / 3.0, rsi_centered, trend_align]
    # Append the full model library — optimizer decides what earns its weight
    return base + build_model_features(chg24, chg7d)

# ---------------------------------------------------------------- GEOMETRY
def dot(a, b):
    return sum(x * y for x, y in zip(a, b))

def norm(a):
    return math.sqrt(sum(x * x for x in a)) or 1e-12

def cosine_sim(a, b):
    """Cosine similarity: 1 = identical direction, -1 = opposite, 0 = orthogonal."""
    return dot(a, b) / (norm(a) * norm(b))

DIVERSITY_FRACTION = 0.16  # max haircut on a pick's strength for being a near-twin of a chosen pick (0.10 stopped biting after corrected weights shrank scores to ~0.7: docked twin 0.63 still beat the diverse 0.60)

def select_diverse_top(picks, k=3, fraction=DIVERSITY_FRACTION):
    """Greedy top-k with a co-movement haircut — the Quantum Lab lesson
    (2026-10-25), now in the live engine.

    The lab's portfolio QUBO measured greedy-by-score over-buying assets
    that move together (0.325 cost on a toy universe: the top scorers were
    one correlated cluster). Here each candidate's strength (|score|) is
    docked by fraction * its highest cosine similarity to an already-chosen
    pick, so the top 3 don't hand Nic three versions of the same trade.
    Similarity is measured on the DE-MEANED 5-window return vector
    (1h/24h/7d/14d/30d): de-meaning removes the shared market move, so
    only idiosyncratic co-movement counts — on a green day everything
    points the same way, and that must not trigger the dock. Picks without
    a vector (stocks: Finnhub gives day change only) are never docked.
    Returns the full list reordered: diversified top k first, the rest in
    original (score) order. Deterministic. The raw score is untouched —
    the dock lives on the pick as div_dock/div_twin for audit."""
    vecs = [p.get('tf_vector') for p in picks if p.get('tf_vector')]
    mean = None
    if vecs:
        mean = [sum(v[i] for v in vecs) / len(vecs)
                for i in range(len(vecs[0]))]

    def resid(p):
        v = p.get('tf_vector')
        if not v or mean is None:
            return None
        return [v[i] - mean[i] for i in range(len(v))]

    chosen, rest = [], list(picks)
    while rest and len(chosen) < k:
        best, best_strength, best_sim, best_twin = None, None, 0.0, None
        for p in rest:
            strength = abs(p['score'])
            r = resid(p)
            sim, twin = 0.0, None
            if r is not None:
                for c in chosen:
                    rc = resid(c)
                    if rc is None:
                        continue
                    s = cosine_sim(r, rc)
                    if s > sim:
                        sim, twin = s, c['asset']
            docked = strength * (1 - fraction * max(sim, 0.0))
            if best is None or docked > best_strength:
                best, best_strength, best_sim, best_twin = p, docked, sim, twin
        dock = abs(best['score']) - best_strength
        if dock > max(0.05, 0.02 * abs(best['score'])) and best_twin:
            best['div_dock'] = round(dock, 1)
            best['div_twin'] = best_twin
            best['reason'] += (f' [Diversity: -{dock:.1f} strength — '
                               f'moves with {best_twin}]')
        chosen.append(best)
        rest.remove(best)
    return chosen + rest

def geometric_edge(features, history):
    """
    Fast geometric pattern match: compare today's feature vector against the
    centroid of historical WINNING setups vs LOSING setups.
    Returns (edge, info) where edge > 0 favors the trade.
    """
    wins, losses = [], []
    for run in history.get('picks', []):
        if not run.get('scored'): continue
        for p in run.get('longs', []) + run.get('shorts', []):
            if _excluded_pick(p):
                continue
            f, r = p.get('features'), p.get('return_pct')
            if f and r is not None and len(f) <= N_FEATURES:
                pf = _pad(f)
                if r > 0: wins.append(pf)
                else: losses.append(pf)
    if len(wins) < 3 or len(losses) < 3:
        return 0.0, 'warming up'
    win_c = [sum(f[i] for f in wins) / len(wins) for i in range(N_FEATURES)]
    loss_c = [sum(f[i] for f in losses) / len(losses) for i in range(N_FEATURES)]
    edge = cosine_sim(features, win_c) - cosine_sim(features, loss_c)
    return edge, f'{len(wins)}W/{len(losses)}L centroids'

def _pad(f):
    """Pad older shorter feature vectors with zeros to current N_FEATURES."""
    f = list(f)
    while len(f) < N_FEATURES: f.append(0.0)
    return f[:N_FEATURES]

def learn_weights(history):
    """
    Train on scored historical picks: X = feature rows, y = realized returns.
    Solves for optimal weights via row echelon form. Needs >= N_FEATURES samples;
    falls back to heuristics before that.
    """
    X, y = [], []
    for run in history.get('picks', []):
        if not run.get('scored'): continue
        for p in run.get('longs', []) + run.get('shorts', []):
            if _excluded_pick(p):
                continue
            f = p.get('features')
            r = p.get('return_pct')
            if f and r is not None and len(f) <= N_FEATURES:
                X.append(_pad(f)); y.append(r)
    if len(X) < N_FEATURES:
        return HEURISTIC_W, {'trained': False, 'samples': len(X),
                             'note': f'warming up ({len(X)}/{N_FEATURES} samples) — heuristic weights'}
    # Ridge must scale with the data: the solver adds λ to the diagonal of
    # XᵀX (unnormalized sums over all rows), so the old fixed λ=1e-3 was
    # ~7 orders of magnitude below the diagonal (~3e4) and no regularization
    # at all. Worse, two feature columns are perfectly collinear in training
    # data (trend_align f9 == ma_align f11, corr 1.0), so XᵀX is singular
    # and the unregularized solve produced wild weights (max |w| ≈ 7192),
    # collapsing the score distribution to one side: on 2026-10-24 only 1
    # of 270 liquid coins scored negative, so the site published 1 short
    # for two straight runs despite a broadly down market. A data-scaled
    # ridge (1% of the mean XᵀX diagonal) restores a two-sided distribution
    # (71/270 negative on the same snapshot) at a ~2% in-sample RMSE cost.
    ridge = 0.01 * (sum(v * v for row in X for v in row) / len(X[0]))
    w = solve_least_squares(X, y, ridge=ridge)
    return w, {'trained': True, 'samples': len(X),
               'note': f'optimized on {len(X)} scored picks via row echelon form (ridge {ridge:.1f})'}

# ---------------------------------------------------------------- REGIME
def detect_regime(fg_now, xau_price, usd_jpy, macro=None):
    """Classify market regime + buy-conditions percentage (0-100)."""
    macro = macro or {}
    score = 0
    reasons = []
    if fg_now >= 55: score += 1; reasons.append('greed')
    elif fg_now <= 35: score -= 1; reasons.append('fear')
    if xau_price and xau_price > 4100: score -= 1; reasons.append('gold bid (safe-haven demand)')
    if usd_jpy and usd_jpy > 155: score -= 1; reasons.append('strong USD (dollar strength)')
    if usd_jpy and usd_jpy < 145: score += 1; reasons.append('weak USD (dollar weakness)')
    # Macro overlays (FRED)
    cpi_yoy = (macro.get('cpi_yoy') or {}).get('value')
    if cpi_yoy and cpi_yoy > 4: score -= 1; reasons.append(f'inflation hot ({cpi_yoy:.1f}% YoY)')
    elif cpi_yoy and cpi_yoy < 2: score += 1; reasons.append(f'inflation cool ({cpi_yoy:.1f}% YoY)')
    # Labor + spending overlays (FRED ICSA / PCE)
    icsa = macro.get('jobless_claims') or {}
    if icsa.get('value') and icsa.get('prev') and icsa['value'] > icsa['prev']:
        score -= 1; reasons.append('jobless claims rising')
    pce = macro.get('consumer_spending') or {}
    if pce.get('change_pct') is not None and pce['change_pct'] >= 0.5:
        score += 1; reasons.append('consumer spending strong')
    if score >= 1: regime = 'RISK_ON'
    elif score <= -1: regime = 'RISK_OFF'
    else: regime = 'NEUTRAL'
    # Buy-conditions percentage: 50 = neutral, higher = favors buying
    buy_pct = max(5, min(95, 50 + score * 12))
    if buy_pct >= 65:
        buy_text = f'Conditions favor buying ({buy_pct}%)'
    elif buy_pct <= 35:
        buy_text = f'Conditions favor caution ({100 - buy_pct}%)'
    else:
        buy_text = f'Mixed conditions ({buy_pct}% buy / {100 - buy_pct}% caution)'
    return regime, reasons, buy_pct, buy_text


# ------------------------------------------------------- REGIME v2 (shadow)
# Finer-grained regime gauge (Nic 2026-11-11): v1 only moves in 12-point
# steps (buy_pct = 50 + 12*score with an integer score), so it read exactly
# 38% from Oct 24 to Nov 11 while the market moved underneath it. v2 keeps
# the same inputs but scores each one CONTINUOUSLY in [-1, +1] and blends
# them with fixed weights, so the number moves with the market.
# SHADOW / DISPLAY ONLY: nothing in decide.py, the gates, or the alert
# script reads v2. The v1 fields above stay the live ones.
REGIME_V2_WEIGHTS = {
    'fear_greed': 0.25,
    'gold': 0.10,
    'usd_jpy': 0.10,
    'btc_trend': 0.25,
    'breadth': 0.15,
    'macro': 0.15,
}


def detect_regime_v2(fg_now, xau_price, usd_jpy, macro=None, market=None):
    """Continuous regime gauge (shadow).

    Returns (regime, buy_pct, buy_text, components). Each component is
    scored in [-1, +1] (positive favors buying) and blended with
    REGIME_V2_WEIGHTS. A component whose input is missing is OMITTED and
    the remaining weights renormalize — the gauge never invents data and
    never crashes on a missing feed.

    Components:
      fear_greed  (fg-50)/50 — 0 -> -1, 50 -> 0, 100 -> +1
      gold        (4100-xau)/200 clamped — gold above the $4,100
                  safe-haven line scores negative
      usd_jpy     (150-jpy)/10 clamped — a strong dollar scores negative
      btc_trend   tanh(chg_7d_pct/10); falls back to the 24h change when
                  no 7d change is available
      breadth     2*(share of the universe up 24h) - 1
      macro       mean of the available v1 macro flags (CPI band, jobless-
                  claims direction, consumer spending), each +/-1 when it
                  has a directional reading, 0 when neutral
    buy_pct = clamp(round(50*(1+score)), 5, 95). Regime: score >= 0.2
    RISK_ON, <= -0.2 RISK_OFF, else NEUTRAL. buy_text uses the same
    bands as v1 (>=65 buying, <=35 caution, else mixed).
    """
    macro = macro or {}
    market = market or {}
    comps = {}

    def _num(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    fg = _num(fg_now)
    if fg is not None:
        comps['fear_greed'] = max(-1.0, min(1.0, (fg - 50.0) / 50.0))
    xau = _num(xau_price)
    if xau is not None:
        comps['gold'] = max(-1.0, min(1.0, (4100.0 - xau) / 200.0))
    jpy = _num(usd_jpy)
    if jpy is not None:
        comps['usd_jpy'] = max(-1.0, min(1.0, (150.0 - jpy) / 10.0))
    btc_chg = market.get('btc_chg_7d')
    if btc_chg is None:
        btc_chg = market.get('btc_chg_24h')
    btc_chg = _num(btc_chg)
    if btc_chg is not None:
        comps['btc_trend'] = math.tanh(btc_chg / 10.0)
    share = _num(market.get('breadth_up_share'))
    if share is not None:
        comps['breadth'] = max(-1.0, min(1.0, 2.0 * share - 1.0))
    macro_vals = []
    cpi_yoy = (macro.get('cpi_yoy') or {}).get('value')
    if cpi_yoy is not None:
        if cpi_yoy > 4:
            macro_vals.append(-1.0)
        elif cpi_yoy < 2:
            macro_vals.append(1.0)
        else:
            macro_vals.append(0.0)
    icsa = macro.get('jobless_claims') or {}
    if icsa.get('value') is not None and icsa.get('prev') is not None:
        if icsa['value'] > icsa['prev']:
            macro_vals.append(-1.0)
        elif icsa['value'] < icsa['prev']:
            macro_vals.append(1.0)
        else:
            macro_vals.append(0.0)
    pce = macro.get('consumer_spending') or {}
    if pce.get('change_pct') is not None:
        if pce['change_pct'] >= 0.5:
            macro_vals.append(1.0)
        elif pce['change_pct'] < 0:
            macro_vals.append(-1.0)
        else:
            macro_vals.append(0.0)
    if macro_vals:
        comps['macro'] = sum(macro_vals) / len(macro_vals)

    total_w = sum(REGIME_V2_WEIGHTS[k] for k in comps)
    if total_w > 0:
        score = sum(comps[k] * REGIME_V2_WEIGHTS[k] for k in comps) / total_w
    else:
        score = 0.0
    buy_pct = max(5, min(95, round(50 * (1 + score))))
    if score >= 0.2:
        regime = 'RISK_ON'
    elif score <= -0.2:
        regime = 'RISK_OFF'
    else:
        regime = 'NEUTRAL'
    if buy_pct >= 65:
        buy_text = f'Conditions favor buying ({buy_pct}%)'
    elif buy_pct <= 35:
        buy_text = f'Conditions favor caution ({100 - buy_pct}%)'
    else:
        buy_text = f'Mixed conditions ({buy_pct}% buy / {100 - buy_pct}% caution)'
    components = {
        'score': round(score, 4),
        'values': {k: round(v, 4) for k, v in comps.items()},
        'weights': ({k: round(REGIME_V2_WEIGHTS[k] / total_w, 4) for k in comps}
                    if total_w > 0 else {}),
        'omitted': [k for k in REGIME_V2_WEIGHTS if k not in comps],
    }
    return regime, buy_pct, buy_text, components


def regime_adjustment(regime):
    return {
        'RISK_ON':  {'long_boost': 1.2, 'short_damp': 0.7,
                     'note': 'Conditions favor buying: lean into longs, demand stronger short signals'},
        'RISK_OFF': {'long_boost': 0.7, 'short_damp': 1.2,
                     'note': 'Conditions favor caution: lean into shorts/hedges, demand stronger long signals'},
        'NEUTRAL':  {'long_boost': 1.0, 'short_damp': 1.0,
                     'note': 'Neutral: no directional tilt'},
    }[regime]

# ---------------------------------------------------------------- THESIS
def build_thesis(asset, chg24, chg7d, price, score, conf, regime, fg_now, geo_edge, cls):
    """Readable investment thesis: bull/bear case, stop/target, risk-reward."""
    direction = 'LONG' if score > 0 else 'SHORT'
    # Cap the daily-move input: a meme-coin +273% day would otherwise
    # project a +546% swing target in 1-5 days — not a credible thesis,
    # and it blows up the model-error MAE when the coin reverts (Q,
    # 2026-10-27: expected +545.86%, realized -66.83%, abs error 612.69
    # — the single biggest contributor to MAE rising 12.39 -> 18.68).
    # 12.5% caps the expected return at 50% / max loss at 12.5% — the
    # same credible bound as the old 25% cap under 2:1. A 25% cap under
    # 4:1 would project a +100% LONG target and a $0 SHORT cover.
    # (Nic 2026-11-10: 2:1 was too low — 4:1.)
    vol = min(max(abs(chg24), 2.0), 12.5)
    # Adaptive plan math (Nic 2026-12-04): do not force every plan to 4:1.
    # The reward multiple is calculated from the live information: model
    # confidence, score strength, pattern edge, trend alignment, regime,
    # and sentiment extremes. 4:1 remains possible when the information
    # earns it; weak information gets a smaller, honest target.
    _trend_align = 1.0 if (chg24 > 0) == (chg7d > 0) and abs(chg24) > 1 else 0.0
    _regime_help = 1.0 if (regime == 'RISK_ON' and direction == 'LONG') or (regime == 'RISK_OFF' and direction == 'SHORT') else 0.0
    _sent_help = 1.0 if (direction == 'LONG' and fg_now <= 25) or (direction == 'SHORT' and fg_now >= 75) else 0.0
    _info_strength = (
        max(0.0, min(1.0, (conf - 50) / 40)) * 0.35 +
        max(0.0, min(1.0, abs(score) / 15)) * 0.25 +
        max(0.0, min(1.0, (geo_edge + 0.3) / 0.6)) * 0.20 +
        _trend_align * 0.10 + _regime_help * 0.05 + _sent_help * 0.05
    )
    adaptive_rr = round(max(1.2, min(5.0, 1.2 + _info_strength * 3.8)), 2)
    if direction == 'LONG':
        stop = price * (1 - vol / 100 * 1.0)
        # Credible bound stays: expected return never above 50%
        # (adaptive_rr up to 5 x vol cap 12.5 would project 62.5%).
        target = min(price * (1 + vol / 100 * adaptive_rr), price * 1.5)
    else:
        stop = price * (1 + vol / 100 * 1.0)
        target = max(price * (1 - vol / 100 * adaptive_rr), price * 0.5)
    rr_denom = abs(price - stop)
    # No absolute floor: max(..., 0.01) crushed the ratio for sub-cent
    # coins (2026-11-02: BEAM printed R:R 0.06 on a true 4:1 plan).
    rr = abs(target - price) / rr_denom if rr_denom > 0 else 0
    # Expected return % if target hits
    exp_return_pct = abs(target - price) / price * 100 if price else 0
    # Max loss % if stopped out
    max_loss_pct = abs(price - stop) / price * 100 if price else 0
    # Expected value from the information, not the fixed multiple:
    # EV% = P(win) x target% - P(loss) x stop%. Confidence is the model's
    # stated probability; the Proof Book grades whether it was honest.
    _p_win = max(0.0, min(1.0, conf / 100))
    expected_value_pct = _p_win * exp_return_pct - (1 - _p_win) * max_loss_pct
    # Dates: entry today, projected exit in 3 days (midpoint of 1-5d swing)
    today = datetime.now(timezone.utc).date()
    exit_date = today + timedelta(days=3)
    bull, bear = [], []
    if chg24 > 3: bull.append(f'strong 24h momentum (+{chg24:.1f}%)')
    if chg24 < -3: bear.append(f'sharp 24h selloff ({chg24:.1f}%)')
    if (chg24 > 0) == (chg7d > 0) and abs(chg24) > 1:
        (bull if chg24 > 0 else bear).append('trend alignment across timeframes')
    if fg_now <= 25: bull.append('extreme fear — contrarian tailwind')
    if fg_now >= 75: bear.append('extreme greed — contrarian headwind')
    if geo_edge > 0.15: bull.append('pattern matches historical winners')
    if geo_edge < -0.15: bear.append('pattern resembles historical losers')
    if regime == 'RISK_ON' and direction == 'LONG': bull.append('conditions favor buying, which helps longs')
    if regime == 'RISK_OFF' and direction == 'SHORT': bear.append('conditions favor caution, which helps shorts')
    # A pick only reaches the list because its score points its way, so
    # the supporting case must never read as empty: when no single factor
    # fires, name the weak score itself instead of printing "no strong
    # bullish/bearish factors" on a pick that leans that way (2026-11-06
    # review: 7 of 9 longs printed an empty bull case). The opposing
    # case keeps the plain "no strong …" line — that one is good news.
    if not bull and direction == 'LONG':
        bull = [f'weak positive score (+{score:.1f}) — no single factor stands out']
    if not bear and direction == 'SHORT':
        bear = [f'weak negative score ({score:.1f}) — no single factor stands out']
    return {
        'direction': direction,
        'bull_case': bull or ['no strong bullish factors'],
        'bear_case': bear or ['no strong bearish factors'],
        'stop_loss': round_price(stop),
        'take_profit': round_price(target),
        'risk_reward': round(rr, 2),
        'info_rr': adaptive_rr,
        'expected_value_pct': round(expected_value_pct, 2),
        'plan_basis': f'adaptive: confidence {conf:.0f}%, score {score:+.1f}, pattern edge {geo_edge:+.2f}, trend {"aligned" if _trend_align else "not aligned"}',
        'time_horizon': '1-5 days (swing)',
        'entry_date': today.isoformat(),
        'projected_exit': exit_date.isoformat(),
        'expected_return_pct': round(exp_return_pct, 2),
        'max_loss_pct': round(max_loss_pct, 2),
    }

def swing_watch_for(asset, entry, target, stop):
    """Plain-English watch_for for a swing plan (Nic 2026-12-06: the
    system must explain a trade the way Kelly would — what to watch
    for, what confirms the move, what kills it, no jargon). Standalone
    here (not imported from intraday) so the swing engine never
    imports the intraday engine — no circular import."""
    name = asset or 'This trade'
    return (f"{name} is a 7-day swing at {fmt_price(entry)} — it has a "
            f"week to reach the target, not hours. "
            f"Buy at {fmt_price(entry)}, sell at {fmt_price(target)}, "
            f"stop at {fmt_price(stop)}. "
            f"If it holds above {fmt_price(target)} it is still strong; "
            f"if it drops below {fmt_price(stop)} the swing is dead.")


# --- Swing plan (Nic 2026-12-06: "correct the math") ---
# A swing long that clears the BUY bar carries a plan in the same shape
# as the intraday plans, so the notifier can alert on it the same way.
# Entry is the current price; the target is the thesis target floored
# at 10% minimum ($25 on $250) — the same floor as the intraday
# builders; the stop is the thesis stop (a full daily-vol step — a
# 7-day-appropriate stop). Exit is 7 days out. Only longs that are
# tradable AND meet the BUY bar (confidence >= 60, tf_align >= 4/5)
# get a plan — a weak signal ships plan: null, never invented numbers.
# Daily vol is proxied by the 24h change (capped 2–12.5%, the same cap
# build_thesis uses) — the swing engine has no hourly-vol feed.
SWING_MIN_TARGET_PCT = 10.0
SWING_BUY_CONF_MIN = 60
SWING_BUY_TF_MIN = 4


def build_swing_plan(asset, price, chg24, conf, tf_align, tradable, thesis):
    """Plan for a swing long, or None when it fails the BUY bar
    (confidence < 60, fewer than 4 of 5 timeframes agreeing, or not
    tradable on a venue Nic can use). `conf` is the RAW confidence —
    the 60% buy bar reads raw confidence (Nic's decision), not the
    calibrated number. `tradable` is the pick's venue list; an empty
    list means Nic cannot trade it. `thesis` is the pick's thesis dict
    (its take_profit / stop_loss / expected_return_pct are reused)."""
    if not price or price <= 0 or not thesis:
        return None
    if (conf or 0) < SWING_BUY_CONF_MIN:
        return None
    try:
        tf_agree = int(str(tf_align or '').split('/')[0])
    except (TypeError, ValueError):
        tf_agree = 0
    if tf_agree < SWING_BUY_TF_MIN:
        return None
    if not tradable:
        return None
    thesis_pct = thesis.get('expected_return_pct') or 0
    target_pct = max(thesis_pct, SWING_MIN_TARGET_PCT)
    floored = target_pct > thesis_pct
    target = price * (1 + target_pct / 100)
    stop = thesis.get('stop_loss') or price * (1 - 0.10)
    today = datetime.now(timezone.utc).date()
    exit_date = today + timedelta(days=7)
    vol_proxy = min(max(abs(chg24 or 0), 2.0), 12.5)
    return {
        'entry': round_price(price),
        'take_profit': round_price(target),
        'stop_loss': round_price(stop),
        'exit_by': exit_date.isoformat(),
        'horizon': '7-day swing',
        'expected_return_pct': round(target_pct, 2),
        'max_loss_pct': thesis.get('max_loss_pct'),
        'order_type': 'IMMEDIATE',
        'order_note': 'Swing plan — paper only; entry is the current price',
        # Net = gross minus the 1.4% round-trip Coinbase fee tier
        # (documented approximation — the swing engine has no
        # gate_math import; the intraday net gate is the binding one).
        'net_return_pct': round(target_pct - 1.4, 2),
        'price_source': 'coingecko',
        'asset_type': 'swing',
        'plan_basis': (f'swing: daily-move proxy {vol_proxy:.1f}% (24h'
                       f' change, capped 2–12.5% like the thesis);'
                       f' confidence {conf:.0f}%, {tf_agree}/5 timeframes')
                      + (' — target floored at 10% minimum ($25 on $250)'
                         if floored else ''),
        'watch_for': swing_watch_for(asset, price, target, stop),
    }

def contract_award_id(contract):
    """Stable award ID shared by the mega-notes and ticker-watch paths.

    The fallback used to differ between paths ('recent' vs None activity),
    so one award could carry two IDs and slip past contract memory.
    """
    activity = contract.get('Last Modified Date') or contract.get('Start Date') or 'recent'
    return str(contract.get('Award ID') or
               f"{contract.get('Recipient Name')}|{activity}|{contract.get('Award Amount')}")

def build_contract_alerts(ticker_watch, mega_awards, timestamp):
    """Build CONTRACT alerts once per award.

    NEW ticker wins (>= $10M) alert first and suppress the duplicate
    mega-award alert for the same award; SEEN mega awards never re-alert.
    A contract alone is never a buy call — these are decision inputs.
    """
    alerts = []
    alerted = set()
    for cw in ticker_watch:
        aid = cw.get('award_id')
        if cw.get('status') != 'NEW' or (cw.get('amount') or 0) < 10_000_000 or aid in alerted:
            continue
        alerted.add(aid)
        amt = cw.get('amount') or 0
        amt_txt = f"${amt/1e9:.2f}B" if amt >= 1e9 else f"${amt/1e6:.0f}M"
        alerts.append({
            'type': 'CONTRACT',
            'asset': cw.get('ticker'),
            'price': 0,
            'award_billions': round(amt / 1e9, 2),
            'confidence': 70,
            'asset_class': 'contract',
            'reason': f"NEW contract: {cw.get('ticker')} won {amt_txt} — {cw.get('recipient')} ({cw.get('agency')}). Decision input only; buy only if the full gate clears.",
            'timestamp': timestamp,
        })
    mega_count = 0
    for m in mega_awards:
        if mega_count >= 3:
            break
        if not m.get('is_new') or m.get('award_id') in alerted:
            continue
        alerted.add(m.get('award_id'))
        mega_count += 1
        amt = m.get('amount') or 0
        ticker = m.get('ticker')
        alerts.append({
            'type': 'CONTRACT',
            'asset': ticker or m.get('name'),
            'price': 0,  # no tradable price here — award size lives in award_billions, not price
            'award_billions': round(amt / 1e9, 2),
            'confidence': 85,
            'asset_class': 'contract',
            'reason': f"${amt/1e9:.2f}B award → {m.get('name')}" + (f" [{ticker}]" if ticker else "") + f" ({m.get('agency')}).",
            'timestamp': timestamp,
        })
    return alerts

def think(data, history):
    """Generate long/short picks using learned optimal weights + psychology layer."""
    print('THINK: scoring assets (optimization)...')
    longs, shorts = [], []
    explanations = []

    crypto = data.get('crypto', {})
    fg_now = int(data['fear_greed'][0]['value']) if data.get('fear_greed') else 50
    fg_prev = int(data['fear_greed'][1]['value']) if len(data.get('fear_greed', [])) > 1 else fg_now
    fg_delta = fg_now - fg_prev

    # --- Psychology layer ("god particle"): crowd sentiment drives contrarian edge ---
    psych_bias = 0
    if fg_now <= 20:   psych_bias = +25; explanations.append(f'Extreme fear ({fg_now}) — capitulation zone, long bias')
    elif fg_now <= 35: psych_bias = +10; explanations.append(f'Fear ({fg_now}) — cautious long bias')
    elif fg_now >= 80: psych_bias = -25; explanations.append(f'Extreme greed ({fg_now}) — euphoria, short bias')
    elif fg_now >= 65: psych_bias = -10; explanations.append(f'Greed ({fg_now}) — trim-into-strength bias')
    if fg_delta <= -8: explanations.append(f'Sentiment collapsing ({fg_delta:+d}) — fear accelerating')
    if fg_delta >= +8: explanations.append(f'Sentiment surging ({fg_delta:+d}) — greed accelerating')

    # --- Learn optimal weights from history (row echelon form) ---
    weights, winfo = learn_weights(history)
    # --- Corrected weights (F(t)): the loop's live weight state, when
    # present, REPLACES the least-squares fit — the 50%-rule signed
    # weights ARE the live weights (settled scope, Nic Nov 11).
    # Fail-open: no/invalid file -> the fit above stands. NEVER places
    # an order — scoring weights only; Nic executes every trade himself.
    corrected, cinfo = load_corrected_weights()
    corrected_active = corrected is not None
    if corrected_active:
        weights = corrected
        winfo = {'trained': True, 'samples': winfo.get('samples'),
                 'note': (f"corrected 50%-rule weights (F t={cinfo.get('t')}, "
                          f"graded {cinfo.get('proof', {}).get('fifty_rule_exp_usd')} "
                          f"$/1k OOS vs current "
                          f"{cinfo.get('proof', {}).get('current_exp_usd')} $/1k)")}
    explanations.append('Weights: ' + winfo['note'])
    print(f"  weights = {[round(w, 3) for w in weights]} ({winfo['note']})")

    # --- Regime detection: different markets need different behavior ---
    metals = data.get('metals', {})
    fx = data.get('forex', {})
    xau = (metals.get('XAU') or {}).get('price')
    usd_jpy = fx.get('JPY')
    regime, regime_reasons, buy_pct, buy_text = detect_regime(fg_now, xau, usd_jpy, data.get('macro'))
    adj = regime_adjustment(regime)
    explanations.append(f'{buy_text} ({", ".join(regime_reasons) or "mixed signals"}) — {adj["note"]}')
    print(f"  regime = {regime} | {buy_text}")

    # --- Regime v2 (shadow): finer-grained gauge, display only ---
    # Same inputs as v1 plus BTC trend + market breadth from the universe
    # already ingested. Never touches the gates: the v1 fields above are
    # the live ones. Fail-open: any problem -> v2 fields stay None and
    # the run continues.
    regime_v2 = buy_pct_v2 = buy_text_v2 = None
    regime_v2_components = {}
    try:
        _btc_7d = _btc_24h = None
        for _cid, _info in crypto.items():
            if (_info.get('symbol') or _cid).upper() in ('BTC', 'XBT'):
                _btc_7d = _info.get('usd_7d_change')
                _btc_24h = _info.get('usd_24h_change')
                break
        _up = sum(1 for _i in crypto.values() if (_i.get('usd_24h_change') or 0) > 0)
        _n = len(crypto)
        _market = {
            'btc_chg_7d': _btc_7d,
            'btc_chg_24h': _btc_24h,
            'breadth_up_share': (_up / _n) if _n else None,
        }
        regime_v2, buy_pct_v2, buy_text_v2, regime_v2_components = detect_regime_v2(
            fg_now, xau, usd_jpy, data.get('macro'), _market)
        print(f"  regime v2 (shadow) = {regime_v2} | {buy_text_v2}")
    except Exception as e:  # never break the run over the shadow gauge
        print(f"  regime v2 unavailable ({type(e).__name__}: {e})")

    # --- Kelly position sizing from track record ---
    stats = history.get('stats', {})
    wr = (stats.get('win_rate') or 50) / 100.0
    # Estimate avg win/loss from scored history
    avg_w, avg_l = _avg_win_loss(history)
    kelly = kelly_fraction(wr, avg_w, avg_l)
    print(f"  kelly = {kelly:.3f} (win_rate={wr:.2f})")

    # --- Score crypto with w·x (ensemble: regression + geometry + regime) ---
    # BLOCKED_SYMBOLS is module-level (shared with remember()).
    listings = data.get('listings', {})
    import venues as _venues
    def tradable_on(sym):
        """Where Nic can trade this coin: subset of ['coinbase', 'cryptocom'].
        UNCHANGED — the live gate reads exactly this."""
        return _venues.tradable_on(sym, listings)
    def venues_on(sym):
        """Widened verified venues (sim reporting): subset of VENUE_ORDER."""
        return _venues.venues_on(sym, listings)
    # --- Milestone 2 econ pack: per-pick candidate variables for the
    # significance ranking. DISPLAY + GRADING ONLY — extract_features() and
    # the score line below are untouched; nothing here feeds live scoring.
    try:
        import econ_features as econ_feed
        _ECON_N = econ_feed.N_ECON
    except (ImportError, AttributeError):
        econ_feed = None
        _ECON_N = 13  # len(ECON_FEATURE_NAMES); ranking pads to this
    _econ_aux = data.get('econ_aux') or {}
    _econ_fund_hist = _econ_aux.get('funding_history') or {}
    _econ_macro_snap = _econ_aux.get('macro_snapshot')
    _econ_fund_map = data.get('fund_map') or {}
    _econ_now = datetime.now(timezone.utc).timestamp()
    btc_chg24 = None
    for _cid, _info in crypto.items():
        if (_info.get('symbol') or _cid).upper() in ('BTC', 'XBT'):
            btc_chg24 = _info.get('usd_24h_change') or 0
            break

    def _stock_econ_vals(price, dp):
        """Stocks: round-number stop distance/squeeze only (Finnhub gives day
        change only — no windows, no funding). Vol proxy from the day move,
        same coarse convention as the daily crypto path. Rest null."""
        out = [None] * _ECON_N
        if econ_feed is not None:
            try:
                vol = max(abs(float(dp or 0)) / 10.0, 0.3)
                d, sq = econ_feed.stop_distance(price, None, vol)
                out[0] = round(d, 3) if d is not None else None
                out[1] = sq
            except Exception:
                pass
        return out

    def _econ_vals_for(sym, price, chg24, chg7d, info):
        """Ordered econ candidate values (ECON_FEATURE_NAMES order) for one
        pick, coarse mode. Returns [None]*N on any failure — the ranking
        treats missing as 0.0 and labels never-observed vars 'awaiting data'."""
        if econ_feed is None:
            return [None] * _ECON_N
        try:
            _frow = _econ_fund_map.get((sym or '').upper()) or {}
            vals, _ = econ_feed.compute_econ({
                'mode': 'coarse', 'asset': (sym or '').upper(), 'price': price,
                'windows': {'r1h': info.get('usd_1h_change') or 0,
                            'r24h': chg24, 'r7d': chg7d,
                            'r14d': info.get('usd_14d_change') or 0,
                            'r30d': info.get('usd_30d_change') or 0},
                'funding_score': _frow.get('score'),
                'fund_hist': _econ_fund_hist, 'now_ts': _econ_now,
                'macro_snap': _econ_macro_snap,
                'btc_chg24': btc_chg24, 'fg_now': fg_now, 'volume_24h_usd': info.get('volume_24h'), 'market_cap': info.get('market_cap'),
            })
            return [round(v, 3) if v is not None else None for v in vals]
        except Exception:
            return [None] * _ECON_N

    for cid, info in crypto.items():
        chg24 = info.get('usd_24h_change') or 0
        chg7d = (info.get('usd_7d_change') or 0)
        price = info.get('usd') or 0
        sym = info.get('symbol') or cid.upper()
        if sym in BLOCKED_SYMBOLS:
            continue
        # Behavioral peg filter: a coin that has not moved more than 1% on
        # ANY window (1h/24h/7d/14d/30d) is cash, not a trade. The name
        # blocklist keeps missing new stablecoins — EURCV, OUSD and USD3
        # leaked into the 2026-10-25 longs hours after the 03:10 blocklist
        # fix. A real swing candidate moves >1% in a month; a flat coin
        # only fills the top-10 when the market is weak.
        windows = [info.get('usd_1h_change') or 0, chg24, chg7d,
                   info.get('usd_14d_change') or 0, info.get('usd_30d_change') or 0]
        if max(abs(w) for w in windows) < 1.0:
            continue
        # Peg-marker filter: a USD-marked token trading near $1 is a
        # stablecoin even when a depeg wobble moves it past the flat-coin
        # filter above (APXUSD leaked into the 2026-11-27 longs at
        # $0.972 with a +2.2% 7d window). The 5% band keeps a genuinely
        # repriced token eligible; a pegged one never leaves it for long.
        if 'USD' in sym.upper() and price and abs(price - 1.0) < 0.05:
            continue
        # Feed-artifact guard: a redenomination / migration print (QFI,
        # 2026-11-12) is not a trade — skip before it can dominate scoring.
        if is_feed_artifact(chg24, chg7d):
            print(f'  skip feed artifact: {sym} chg24={chg24:+.0f}% chg7d={chg7d:+.0f}%')
            continue
        # Skip dust / illiquid: no price, or market cap under $100M (only liquid, tradable assets)
        if not price or price <= 0:
            continue
        if (info.get('market_cap') or 0) < 100_000_000:
            continue
        feats = extract_features(chg24, chg7d, psych_bias, fg_now, fg_delta)
        score = sum(w * f for w, f in zip(weights, feats))
        # Geometric layer: fastest pattern match via cosine similarity
        g_edge, g_info = geometric_edge(feats, history)
        score += g_edge * 10.0
        raw_score = score  # pre-tilt, for the F-term decomposition
        # Regime tilt
        if score > 0: score *= adj['long_boost']
        else: score *= adj['short_damp']
        conf = clamp(50 + abs(score) * 1.5)
        # Multi-timeframe alignment: count windows (1h/24h/7d/14d/30d) that
        # agree with the pick direction. Full agreement +3 conf, near-none -3.
        tf_windows = [info.get('usd_1h_change') or 0, chg24, chg7d,
                      info.get('usd_14d_change') or 0, info.get('usd_30d_change') or 0]
        tf_agree = sum(1 for w in tf_windows if w != 0 and (w > 0) == (score > 0))
        tf_align = f'{tf_agree}/5 timeframes agree'
        if tf_agree == 5: conf = min(97, conf + 3)
        elif tf_agree <= 1: conf = max(35, conf - 3)
        thesis = build_thesis(sym, chg24, chg7d, price, score, conf, regime, fg_now, g_edge, 'crypto')
        reason = (f'{sym} {chg24:+.1f}% (24h), {chg7d:+.1f}% (7d) @ {fmt_price(price)}. '
                  f'Ensemble score {score:+.1f} (w·x + geo {g_edge:+.2f} + {regime}).')
        pick = {'asset': sym, 'price': round_price(price), 'score': round(score, 1),
                'confidence': round(conf), 'reason': reason, 'class': 'crypto',
                'market': 'crypto', 'coin_id': cid,
                'name': info.get('name') or sym,
                'info_url': f'https://www.coingecko.com/en/coins/{cid}',
                'tradable': tradable_on(sym),
                'venues': venues_on(sym),
                'tf_align': tf_align,
                'tf_vector': [round(w, 3) for w in tf_windows],
                'features': [round(f, 3) for f in feats], 'geo_edge': round(g_edge, 3),
                'econ_features': _econ_vals_for(sym, price, chg24, chg7d, info),
                'thesis': thesis, 'position_pct': round(kelly * 100, 1),
                'regime': regime}
        # F verdict (corrected function only): a LONG under corrected
        # weights IS F's BUY. The alert path pushes an F-buy through
        # the gate; a non-F buy still faces the 60% bar + caution gate.
        if corrected_active:
            _ft = f_terms_for(feats, weights, g_edge, raw_score, score)
            pick['f_verdict'] = 'BUY' if score > 0 else 'NO'
            pick['f_why'] = _ft.pop('why')
            pick['f_terms'] = _ft
        (longs if score > 0 else shorts).append(pick)

    # --- Metals as risk barometer ---
    metals = data.get('metals', {})
    xau = (metals.get('XAU') or {}).get('price')
    if xau:
        # Gold strength = risk-off → temper crypto longs
        risk_off = xau > 4000
        if risk_off:
            explanations.append(f'Gold ${xau:,.0f} — safe-haven bid, trimming long confidence')
            for p in longs: p['confidence'] = max(40, p['confidence'] - 5)

    # --- Forex: USD strength = risk-off for crypto ---
    fx = data.get('forex', {})
    if fx.get('JPY'):
        # JPY per USD high = strong dollar = risk-off
        if fx['JPY'] > 155:
            explanations.append('Strong USD (JPY>155) — headwind for risk assets')
            for p in longs: p['confidence'] = max(40, p['confidence'] - 3)

    # --- Stocks (if Finnhub key present) — same feature model ---
    # SEC EDGAR CIKs for deep-dive filing links (public domain data)
    TICKER_CIK = {
        'SPY': 884394, 'DIA': 1041130,
        'AAPL': 320193, 'MSFT': 789019, 'NVDA': 1045810, 'AMZN': 1018724,
        'META': 1326801, 'GOOGL': 1652044, 'TSLA': 1318605, 'AVGO': 1730168,
        'JPM': 19617, 'V': 1403161, 'MA': 1141391, 'XOM': 2115436,
        'CVX': 93410, 'UNH': 731766, 'LLY': 59478, 'COST': 909832,
        'HD': 354950, 'PG': 80424, 'JNJ': 200406, 'BAC': 70858,
        'WMT': 104169, 'DIS': 1744489, 'NFLX': 1065280, 'CRM': 1108524,
        'ORCL': 1341439, 'PLTR': 1321655, 'MSTR': 1050446, 'COIN': 1679788,
    }
    def edgar_url(sym):
        cik = TICKER_CIK.get(sym)
        if cik:
            return f'https://www.sec.gov/edgar/browse/?CIK={cik}&owner=exclude'
        # Fallback: EDGAR company search for ETFs without direct CIK
        return f'https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&company={sym}&type=&dateb=&owner=include&count=10'
    STOCK_NAMES = {
        'SPY': 'SPDR S&P 500 ETF', 'QQQ': 'Invesco QQQ (Nasdaq 100)', 'DIA': 'SPDR Dow Jones ETF',
        'IWM': 'iShares Russell 2000 ETF', 'XLK': 'Technology Select Sector SPDR', 'XLF': 'Financial Select Sector SPDR',
        'XLE': 'Energy Select Sector SPDR', 'XLV': 'Health Care Select Sector SPDR', 'XLI': 'Industrial Select Sector SPDR',
        'XLU': 'Utilities Select Sector SPDR', 'XLP': 'Consumer Staples Select Sector SPDR', 'XLY': 'Consumer Discretionary Select Sector SPDR',
        'XLRE': 'Real Estate Select Sector SPDR', 'XLB': 'Materials Select Sector SPDR', 'XLC': 'Communication Services Select Sector SPDR',
        'AAPL': 'Apple Inc.', 'MSFT': 'Microsoft Corp.', 'NVDA': 'NVIDIA Corp.', 'AMZN': 'Amazon.com Inc.',
        'META': 'Meta Platforms Inc.', 'GOOGL': 'Alphabet Inc.', 'TSLA': 'Tesla Inc.', 'AVGO': 'Broadcom Inc.',
        'JPM': 'JPMorgan Chase & Co.', 'V': 'Visa Inc.', 'MA': 'Mastercard Inc.', 'XOM': 'Exxon Mobil Corp.',
        'CVX': 'Chevron Corp.', 'UNH': 'UnitedHealth Group Inc.', 'LLY': 'Eli Lilly and Co.', 'COST': 'Costco Wholesale Corp.',
        'HD': 'Home Depot Inc.', 'PG': 'Procter & Gamble Co.', 'JNJ': 'Johnson & Johnson', 'BAC': 'Bank of America Corp.',
        'NRR': 'Bitwise NEAR ETF', 'SCHD': 'Schwab US Dividend Equity ETF',
        'CRM': 'Salesforce Inc.', 'ORCL': 'Oracle Corp.', 'AMD': 'Advanced Micro Devices Inc.', 'NFLX': 'Netflix Inc.',
        'DIS': 'Walt Disney Co.', 'INTC': 'Intel Corp.', 'COIN': 'Coinbase Global Inc.', 'MSTR': 'MicroStrategy Inc.',
        'PLTR': 'Palantir Technologies Inc.', 'VTSAX': 'Vanguard Total Stock Market Index Fund', 'VFIAX': 'Vanguard 500 Index Fund', 'FXAIX': 'Fidelity 500 Index Fund', 'SWPPX': 'Schwab S&P 500 Index Fund', 'VIGAX': 'Vanguard Growth Index Fund', 'VTIAX': 'Vanguard Total International Stock Index Fund', 'VBTLX': 'Vanguard Total Bond Market Index Fund', 'FXNAX': 'Fidelity U.S. Bond Index Fund', 'SWAGX': 'Schwab U.S. Aggregate Bond Index Fund', 'VWELX': 'Vanguard Wellington Fund', 'VGSTX': 'Vanguard STAR Fund',
    }
    # --- Insider flow feed (SEC EDGAR Form 4 buy/sell, Nic 2026-11-01) ---
    # Real per-form parsing (open-market P purchases vs S sales, 90d),
    # replacing the v1 filing-count. DISPLAY + GRADING ONLY — the score
    # never touches live scoring, gates, alerts, or verdicts; the
    # significance ranking grades insider_features as candidates.
    try:
        from insider import get_insider as _get_insider, N_INSIDER as _N_INSIDER
    except (ImportError, AttributeError):
        _get_insider = None
        _N_INSIDER = 3  # len(INSIDER_FEATURE_NAMES); ranking pads to this

    # Asset-group + horizon labels for wake-up positions. Nic wants the
    # system to say plainly whether a result is a quick buy, a 1-year buy,
    # or a 10-year core buy across stocks, crypto, bonds, ETFs, mutual
    # funds, gold, and silver. Horizon is a label on the decision, not a
    # promise: the buy gate still decides.
    _BOND_SYMBOLS = {'TLT', 'IEF', 'SHY', 'BIL', 'LQD', 'HYG', 'AGG', 'BND', 'TIP', 'VBTLX', 'FXNAX', 'SWAGX'}
    _METAL_SYMBOLS = {'GLD', 'SLV', 'GDX', 'DBC'}
    _MUTUAL_FUNDS = {'VTSAX', 'VFIAX', 'FXAIX', 'SWPPX', 'VIGAX', 'VTIAX', 'VBTLX', 'FXNAX', 'SWAGX', 'VWELX', 'VGSTX'}
    _CORE_10Y = {'SPY', 'VOO', 'VTI', 'VTSAX', 'VFIAX', 'FXAIX', 'SWPPX', 'VTIAX', 'AGG', 'BND', 'VBTLX', 'FXNAX', 'SWAGX', 'GLD', 'SCHD'}
    _ETF_SYMBOLS = {x for x in STOCK_SYMBOLS if x not in _MUTUAL_FUNDS and len(x) <= 5 and x.isupper()}
    def asset_group(sym):
        if sym in _MUTUAL_FUNDS: return 'mutual fund'
        if sym in _BOND_SYMBOLS: return 'bond'
        if sym in _METAL_SYMBOLS: return 'metal'
        if sym in {'SPY','QQQ','DIA','IWM','VOO','VTI','RSP','MDY','IJR','EFA','EEM','VEA','VWO','FXI','EWJ','EWZ','INDA','XLK','XLF','XLE','XLV','XLI','XLU','XLP','XLY','XLRE','XLB','XLC','XBI','SMH','SOXX','IGV','KRE','XOP','SCHD','VYM','DVY','QUAL','MTUM','USMV','VUG','VTV','IWF','IWD','ARKK','IBIT','FBTC','ETHA','BITO','NRR','USO','UNG','UUP','FXE'}: return 'ETF'
        return 'stock'
    def horizon_for(sym, score, conf, contract=None, insider=None):
        group = asset_group(sym)
        if score <= 0 or conf < 60:
            return {'horizon': 'watch', 'horizon_label': 'Watch only', 'asset_group': group}
        insider_score = 0
        try:
            insider_score = float((insider or {}).get('features', [0])[0] or 0)
        except Exception:
            insider_score = 0
        if sym in _CORE_10Y and conf >= 60:
            return {'horizon': '10y', 'horizon_label': '10-year core buy', 'asset_group': group}
        if group in ('ETF', 'bond', 'metal', 'mutual fund') and conf >= 60:
            return {'horizon': '1y', 'horizon_label': '1-year buy', 'asset_group': group}
        if contract or insider_score > 0:
            return {'horizon': '1y', 'horizon_label': '1-year buy', 'asset_group': group}
        return {'horizon': 'quick', 'horizon_label': 'Quick buy', 'asset_group': group}

    # --- Contracts watch (Contract Intel): flag mega-awards with tickers ---
    # Major government contractors → ticker mapping
    CONTRACTOR_TICKERS = {
        'lockheed martin': 'LMT', 'boeing': 'BA', 'raytheon': 'RTX', 'rtx corp': 'RTX',
        'northrop grumman': 'NOC', 'general dynamics': 'GD', 'l3harris': 'LHX',
        'huntington ingalls': 'HII', 'leidos': 'LDOS', 'booz allen': 'BAH',
        'caci': 'CACI', 'saic': 'SAIC', 'parsons': 'PSN', 'kbr': 'KBR',
        'fluor': 'FLR', 'jacobs': 'J', 'aecom': 'ACM', 'tetra tech': 'TTEK',
        'palantir': 'PLTR', 'accenture federal': 'ACN', 'deloitte': None,
        'general electric': 'GE', 'honeywell': 'HON', 'textron': 'TXT',
        'osha': None, 'amazon web services': 'AMZN', 'aws': 'AMZN',
        'microsoft': 'MSFT', 'google': 'GOOGL', 'oracle': 'ORCL',
        'humana': 'HUM', 'unitedhealth': 'UNH', 'optum': 'UNH', 'cvs': 'CVS',
        'centene': 'CNC', 'molina': 'MOH', 'elevance': 'ELV', 'anthem': 'ELV',
        'pfizer': 'PFE', 'merck': 'MRK', 'moderna': 'MRNA', 'johnson & johnson': 'JNJ',
        'abbott': 'ABT', 'medtronic': 'MDT', 'becton': 'BDX', 'cardinal health': 'CAH',
        'mckesson': 'MCK', 'cencora': 'COR', 'ibm': 'IBM', 'dell': 'DELL',
        'hewlett packard': 'HPE', 'hp inc': 'HPQ', 'cisco': 'CSCO', 'intel': 'INTC',
        'nvidia': 'NVDA', 'advanced micro devices': 'AMD', 'broadcom': 'AVGO',
        'qualcomm': 'QCOM', 'applied materials': 'AMAT', 'lam research': 'LRCX',
        'texas instruments': 'TXN', 'micron': 'MU', 'salesforce': 'CRM',
        'servicenow': 'NOW', 'workday': 'WDAY', 'adobe': 'ADBE', 'snowflake': 'SNOW',
        'crowdstrike': 'CRWD', 'palo alto networks': 'PANW', 'fortinet': 'FTNT',
        'zscaler': 'ZS', 'okta': 'OKTA', 'cloudflare': 'NET', 'datadog': 'DDOG',
        'exxon': 'XOM', 'chevron': 'CVX', 'conocophillips': 'COP', 'occidental': 'OXY',
        'schlumberger': 'SLB', 'halliburton': 'HAL', 'baker hughes': 'BKR',
        'caterpillar': 'CAT', 'deere': 'DE', 'cummins': 'CMI', 'paccar': 'PCAR',
        'ford': 'F', 'general motors': 'GM', 'tesla': 'TSLA', 'rivian': 'RIVN',
        'fedex': 'FDX', 'united parcel': 'UPS', 'delta air': 'DAL', 'united airlines': 'UAL',
        'american airlines': 'AAL', 'southwest airlines': 'LUV', 'alaska air': 'ALK',
        'marriott': 'MAR', 'hilton': 'HLT', 'walmart': 'WMT', 'target': 'TGT',
        'home depot': 'HD', 'costco': 'COST', 'kroger': 'KR',
        'verizon': 'VZ', 'at&t': 'T', 't-mobile': 'TMUS', 'comcast': 'CMCSA',
        'charter communications': 'CHTR', 'disney': 'DIS', 'netflix': 'NFLX',
        'bank of america': 'BAC', 'jpmorgan': 'JPM', 'wells fargo': 'WFC',
        'citibank': 'C', 'goldman sachs': 'GS', 'morgan stanley': 'MS',
        'american express': 'AXP', 'capital one': 'COF', 'visa': 'V', 'mastercard': 'MA',
        'paychex': 'PAYX', 'automatic data processing': 'ADP',
        'manpower': 'MAN', 'robert half': 'RHI', 'epam': 'EPAM',
        'cognizant': 'CTSH', 'infosys': 'INFY', 'wipro': 'WIT',
        'spacex': None, 'blue origin': None,  # private
    }
    def recipient_ticker(name):
        if not name: return None
        nl = name.lower()
        for key, ticker in CONTRACTOR_TICKERS.items():
            hit = bool(re.search(r'\b' + re.escape(key) + r'\b', nl)) if len(key) <= 3 else key in nl
            if hit:
                return ticker
        return None

    contracts = data.get('contracts', [])
    mega = [c for c in contracts if (c.get('Award Amount') or 0) > 500_000_000]
    # Contract memory: remember awards already shown so repeats are labeled
    # seen instead of looking new every run. Stored in data/ so the loop
    # carries it forward across runs and devices.
    _cm_path = os.path.join(DATA_DIR, 'contracts_memory.json')
    try:
        with open(_cm_path) as _f:
            _cm = json.load(_f)
    except Exception:
        _cm = {'awards': {}}
    _seen = _cm.get('awards') or {}
    _seen_before = set(_seen.keys())
    _now_iso = datetime.now(timezone.utc).isoformat()
    contract_notes = []
    mega_awards = []
    for c in mega:
        _aid = contract_award_id(c)
        mega_awards.append({
            'award_id': _aid,
            'name': c.get('Recipient Name', '?'),
            'ticker': recipient_ticker(c.get('Recipient Name')),
            'amount': c.get('Award Amount'),
            'agency': c.get('Awarding Agency', '?'),
            'is_new': _aid not in _seen_before,
        })
    for c in mega[:5]:
        name = c.get('Recipient Name', '?')
        ticker = recipient_ticker(name)
        tick_str = f' [{ticker}]' if ticker else ''
        _activity = c.get('Last Modified Date') or c.get('Start Date') or 'recent'
        _aid = contract_award_id(c)
        _is_new = _aid not in _seen_before
        _seen[_aid] = {'first_seen': (_seen.get(_aid) or {}).get('first_seen') or _now_iso,
                       'last_seen': _now_iso, 'recipient': name, 'ticker': ticker,
                       'amount': c.get('Award Amount'), 'activity': _activity}
        contract_notes.append(
            f"{'NEW · ' if _is_new else 'SEEN · '}${c['Award Amount']/1e9:.2f}B → {name}{tick_str} ({c.get('Awarding Agency','?')}) · activity {_activity}"
        )
    contracts_ticker_watch = []
    for c in contracts:
        _ticker = recipient_ticker(c.get('Recipient Name'))
        if not _ticker:
            continue
        _activity = c.get('Last Modified Date') or c.get('Start Date')
        _aid = contract_award_id(c)
        contracts_ticker_watch.append({
            'award_id': _aid,
            'recipient': c.get('Recipient Name'),
            'ticker': _ticker,
            'agency': c.get('Awarding Agency'),
            'amount': c.get('Award Amount'),
            'activity': _activity,
            'place': c.get('Place of Performance State Code'),
            'status': 'NEW' if _aid not in _seen_before else 'SEEN',
        })
    contracts_ticker_watch.sort(key=lambda x: x.get('amount') or 0, reverse=True)
    contracts_ticker_watch = contracts_ticker_watch[:25]
    # Aggregate contract wins by ticker for the decision loop: a contract is
    # one variable among many, never a buy by itself. The stock loop below
    # attaches this to the matching ticker pick and records candidate
    # features so the significance ranking can grade whether contract wins
    # actually predict outcomes.
    contract_by_ticker = {}
    for _cw in contracts_ticker_watch:
        _t = _cw['ticker']
        _agg = contract_by_ticker.setdefault(_t, {'ticker': _t, 'total_amount': 0, 'max_amount': 0,
                                                  'count': 0, 'new_count': 0, 'agencies': [],
                                                  'latest_activity': None, 'recipients': []})
        _amt = _cw.get('amount') or 0
        _agg['total_amount'] += _amt
        _agg['max_amount'] = max(_agg['max_amount'], _amt)
        _agg['count'] += 1
        if _cw.get('status') == 'NEW': _agg['new_count'] += 1
        if _cw.get('agency') and _cw['agency'] not in _agg['agencies']: _agg['agencies'].append(_cw['agency'])
        if _cw.get('recipient') and _cw['recipient'] not in _agg['recipients']: _agg['recipients'].append(_cw['recipient'])
        if _cw.get('activity') and (not _agg['latest_activity'] or _cw['activity'] > _agg['latest_activity']): _agg['latest_activity'] = _cw['activity']
        _seen[_cw['award_id']] = {'first_seen': (_seen.get(_cw['award_id']) or {}).get('first_seen') or _now_iso,
                                  'last_seen': _now_iso, 'recipient': _cw.get('recipient'), 'ticker': _t,
                                  'amount': _cw.get('amount'), 'activity': _cw.get('activity')}
    for _agg in contract_by_ticker.values():
        _amt = _agg['total_amount'] or 0
        _agg['contract_score'] = round(max(0.0, min(1.0, (math.log10(max(_amt, 1)) - 6) / 3 + (0.25 if _agg['new_count'] else 0))), 3)
        _agg['amount_log'] = round(max(0.0, min(1.0, (math.log10(max(_amt, 1)) - 6) / 3)), 3)
        _agg['new_flag'] = 1.0 if _agg['new_count'] else 0.0
    try:
        _items = sorted(_seen.items(), key=lambda kv: kv[1].get('last_seen') or '', reverse=True)[:200]
        os.makedirs(os.path.dirname(_cm_path), exist_ok=True)
        with open(_cm_path, 'w') as _f:
            json.dump({'awards': dict(_items), 'updated': _now_iso}, _f, indent=2)
    except Exception:
        pass


    for sym, q in data.get('stocks', {}).items():
        dp = q.get('dp') or 0  # day percent change
        c = q.get('c') or 0
        feats = extract_features(dp, dp * 2, psych_bias, fg_now, fg_delta)
        score = sum(w * f for w, f in zip(weights, feats))
        g_edge, _ = geometric_edge(feats, history)
        score += g_edge * 10.0
        raw_score = score  # pre-tilt, for the F-term decomposition
        if score > 0: score *= adj['long_boost']
        else: score *= adj['short_damp']
        conf = clamp(50 + abs(score) * 2)
        thesis = build_thesis(sym, dp, dp * 2, c, score, conf, regime, fg_now, g_edge, 'equity')
        reason = f'{sym} {dp:+.2f}% today @ ${c:,.2f}. Ensemble score {score:+.1f} (w·x + geo + {regime}).'
        pick = {'asset': sym, 'price': round_price(c), 'score': round(score, 1),
                'confidence': round(conf), 'reason': reason, 'class': 'equity',
                'market': 'stock',
                'name': STOCK_NAMES.get(sym, sym),
                'info_url': f'https://finance.yahoo.com/quote/{sym}',
                'edgar_url': edgar_url(sym),
                'cik': TICKER_CIK.get(sym),
                'tf_align': None,  # Finnhub gives day change only — no multi-window data
                'features': [round(f, 3) for f in feats], 'geo_edge': round(g_edge, 3),
                # Milestone 2: stocks carry round-number stop distance only;
                # the rest need crypto market data (recorded null, fail-open).
                'econ_features': _stock_econ_vals(c, dp),
                'thesis': thesis, 'position_pct': round(kelly * 100, 1),
                'regime': regime}
        # Insider flow (Form 4 buy/sell, 90d) — display + grading candidates.
        # Direction-aware note; the score never feeds live scoring.
        cik = TICKER_CIK.get(sym)
        if cik and _get_insider is not None:
            ins = _get_insider(sym, cik)
            if ins:
                pick['insider'] = ins
                pick['insider_features'] = list(ins.get('features') or [0.0] * _N_INSIDER)
                pick['insider_recent'] = ins.get('n_filings', 0)  # back-compat
                for tag in ins.get('tags', []):
                    pick['reason'] += ' ' + tag
        # Contract win (Contract Intel) — decision input, not a standalone
        # buy. Attach the ticker's recent federal money flow and record
        # candidate features for significance grading; the existing buy
        # gates still decide whether the result is BUY.
        _contract = contract_by_ticker.get(sym)
        if _contract:
            pick['contract'] = _contract
            pick['contract_features'] = [_contract.get('contract_score', 0.0),
                                         _contract.get('amount_log', 0.0),
                                         _contract.get('new_flag', 0.0)]
            _amt = _contract.get('total_amount') or 0
            _amt_txt = f"${_amt/1e9:.2f}B" if _amt >= 1e9 else f"${_amt/1e6:.0f}M"
            pick['reason'] += (f" Contract flow: {_amt_txt} recent federal award money to {sym}"
                               f" ({_contract.get('count', 0)} award(s), {_contract.get('new_count', 0)} new).")
        else:
            pick['contract_features'] = [0.0, 0.0, 0.0]
        pick['day_change'] = round(dp, 3)
        _hz = horizon_for(sym, score, conf, pick.get('contract'), pick.get('insider'))
        pick.update(_hz)
        if _hz['horizon'] != 'watch':
            pick['reason'] += f" Horizon: {_hz['horizon_label']} ({_hz['asset_group']})."
        # F verdict (corrected function only) — see the crypto loop.
        if corrected_active:
            _ft = f_terms_for(feats, weights, g_edge, raw_score, score)
            pick['f_verdict'] = 'BUY' if score > 0 else 'NO'
            pick['f_why'] = _ft.pop('why')
            pick['f_terms'] = _ft
        (longs if score > 0 else shorts).append(pick)

    longs.sort(key=lambda p: -p['score'])
    shorts.sort(key=lambda p: p['score'])

    # --- Correlation-aware top picks (Quantum Lab lesson, 2026-10-25) ---
    # Greedy-by-score over-buys assets that move together — the lab's
    # portfolio QUBO measured it. The top 3 of each side are now chosen
    # with a co-movement haircut on the 5-window return vector, so the
    # Picks page doesn't hand Nic three versions of the same trade.
    longs = select_diverse_top(longs)
    shorts = select_diverse_top(shorts)

    # --- News-risk cross-reference: flag picks named in risk headlines ---
    # Motivated by the ZEC/NU7 miss (2026-10-20): the engine went long ZEC
    # while a "22,309 ZEC stuck for good" headline sat unused in its own feed.
    # If a pick's symbol or full name appears in a headline title that also
    # carries a risk keyword, dock confidence 8 pts (floor 35) and mark it.
    import re as _re
    RISK_KEYWORDS = ['freeze', 'frozen', 'hack', 'hacked', 'exploit', 'breach',
                     'delist', 'delisted', 'lawsuit', 'sued', 'sec', 'fraud',
                     'scam', 'rug', 'bankrupt', 'insolvency', 'halt', 'suspended',
                     'investigation', 'probe', 'crash', 'plunge', 'warning',
                     'stuck', 'vulnerability']
    def news_risk_title(pick):
        sym = pick.get('asset', '')
        name = (pick.get('name') or '').lower()
        for h in data.get('headlines', []):
            title = h.get('title') or ''
            if not title:
                continue
            tl = title.lower()
            if not any(_re.search(r'\b' + _re.escape(kw) + r'\b', tl) for kw in RISK_KEYWORDS):
                continue
            sym_hit = bool(sym) and _re.search(r'\b' + _re.escape(sym) + r'\b', title)
            name_hit = len(name) >= 3 and name in tl
            if sym_hit or name_hit:
                return title
        return None
    for p in longs + shorts:
        ntitle = news_risk_title(p)
        if ntitle:
            p['news_flag'] = ntitle
            p['confidence'] = max(35, p['confidence'] - 8)
            p['reason'] += f' ⚠️ News risk: {ntitle}'
            print(f"  news risk flagged: {p['asset']} — {ntitle[:70]}")

    # Newsletter market flags: the digest pre-scans its headlines for risk
    # terms (hack, SEC, lawsuit, ...). A pick named in one of those flagged
    # headlines gets the exact same news_flag treatment as above — same
    # dock, same reason suffix, same BUY exclusion downstream.
    RISK_FLAG_TERMS = {'hack', 'exploit', 'sec', 'lawsuit', 'ban', 'delist',
                       'fraud', 'breach', 'stolen'}
    digest_flags = [f for f in (data.get('newsletter_digest') or {})
                    .get('market_flags', [])
                    if str(f.get('term', '')).lower() in RISK_FLAG_TERMS]
    for p in longs + shorts:
        if p.get('news_flag'):
            continue
        sym = p.get('asset', '')
        name = (p.get('name') or '').lower()
        for flag in digest_flags:
            title = flag.get('headline') or ''
            if not title:
                continue
            tl = title.lower()
            if (sym and _re.search(r'\b' + _re.escape(sym) + r'\b', title)) or \
               (len(name) >= 3 and name in tl):
                p['news_flag'] = title
                p['confidence'] = max(35, p['confidence'] - 8)
                p['reason'] += f' ⚠️ News risk: {title}'
                print(f"  news risk flagged (newsletter): {p['asset']} — {title[:70]}")
                break

    # --- Empirical calibration ("no fake calibration") ---
    # Pull stated confidence toward the band's REALIZED win rate so a pick
    # stamped 86% isn't really a 59% proposition. Evidence-gated: bands
    # with < 10 scored picks keep the raw value. Runs before alert
    # generation so alerts and pick cards use the same honest number.
    calib_applied = []
    for p in longs + shorts:
        raw = p['confidence']
        cal, label, n, emp = calibrate_confidence(raw, history.get('calibration'))
        p['conf_raw'] = raw  # pre-calibration value, kept for audit
        if cal != raw:
            p['confidence'] = cal
            p['calib_band'] = label
            calib_applied.append(f"{p['asset']} {raw}%→{cal}% ({label}: n={n}, {emp}%)")
    if calib_applied:
        explanations.append('Calibration: ' + '; '.join(calib_applied[:6]))
        print(f"  calibration: {len(calib_applied)} picks adjusted")
    else:
        print('  calibration: no band has enough samples yet — raw confidence kept')

    # --- VE calibration shadow (Nic 2026-11-05, approved; shadow forever) ---
    # Compute the V2 calibrated number alongside the current one and store
    # it as conf_v2 on every pick. Display only: the 60% buy bar reads
    # RAW confidence (Nic's decision) and no gate reads conf_v2, so the
    # shadow cannot change alerts, gates, or sizing. The V2 table is
    # built in remember(); if this history predates it, build it on the
    # fly (read-only) so the first run after deployment still shadows.
    if CALIB_V2:
        calib_v2_rows = history.get('calibration_v2')
        if calib_v2_rows is None:
            calib_v2_rows = calibration_from_picks_v2(
                history.get('picks', []), history.get('calibration_reset_at'),
                history.get('calibration_cumulative'))
        calib_v2_applied = []
        for direction, plist in (('LONG', longs), ('SHORT', shorts)):
            for p in plist:
                raw = p.get('conf_raw', p['confidence'])
                v2, label, n, emp = calibrate_confidence_v2(raw, direction, calib_v2_rows)
                p['conf_v2'] = v2
                if v2 != raw:
                    calib_v2_applied.append(f"{p['asset']} {raw}%→{v2}% ({label}: n={n}, {emp}%)")
        if calib_v2_applied:
            print(f"  calibration v2 (shadow): {len(calib_v2_applied)} picks adjusted")
        else:
            print('  calibration v2 (shadow): no band has enough samples yet — raw confidence kept')

    # --- Swing plans (Nic 2026-12-06): attach here, after calibration,
    # so the plan reads the final confidence (the BUY bar reads RAW
    # confidence — conf_raw when calibration moved it). Only longs that
    # clear the bar get a plan; everything else ships plan: null.
    # Shorts never carry a buy plan (long-only).
    for p in longs:
        _chg24 = 0
        if p.get('tf_vector'):
            _chg24 = p['tf_vector'][1]
        elif p.get('day_change') is not None:
            _chg24 = p['day_change']
        p['plan'] = build_swing_plan(
            p.get('asset'), p.get('price'), _chg24,
            p.get('conf_raw', p.get('confidence')),
            p.get('tf_align'), p.get('tradable'), p.get('thesis'))
        # Coil-first stamp (Dec 12): BUY only with coil evidence
        # from the intraday coil scan + playbook levels + fresh price.
        _cm = (data.get('coil_map') or {}).get(
            (p.get('asset') or '').upper()) or {}
        for _k in ('balance_score', 'coiled', 'coil_plan'):
            if _cm.get(_k) is not None:
                p[_k] = _cm[_k]
        try:
            _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import coil_gate as _cg
            p['coil_gate'] = _cg.evaluate(p, 'swing')
        except Exception:
            p['coil_gate'] = {'alert': False, 'shadow_only': True,
                              'reason': 'shadow-only — gate unavailable'}
    for p in shorts:
        p['plan'] = None

    # --- Generate buy/sell alerts from high-conviction picks ---
    # Nic's rule (2026-10-21): the alerts feed is a push surface, not a
    # research surface. A BUY alert fires only for something he can
    # actually buy on his own venues (the pick carries a Coinbase /
    # Crypto.com listing, or it is a US-listed equity for Schwab); a
    # SELL alert fires only for an asset he actually holds
    # (NIC_HOLDINGS). Everything else stays on the Picks page, badged,
    # and out of his alert stream. The reason string carries the entry
    # price — a signal without a buy price is not actionable.
    alerts = []
    for p in longs[:3] + shorts[:3]:
        if p['confidence'] >= 65:
            action = 'BUY' if p in longs else 'SELL'
            if action == 'BUY':
                if p.get('class') != 'equity' and not (p.get('tradable') or []):
                    continue
                # Coil-first (Dec 12): no coil/trap, no BUY alert.
                if not (p.get('coil_gate') or {}).get('alert'):
                    continue
            elif p['asset'] not in NIC_HOLDINGS:
                continue
            t = p.get('thesis', {})
            alerts.append({
                'type': action,
                'asset': p['asset'],
                'price': p['price'],
                'confidence': p['confidence'],
                'asset_class': p.get('class', 'crypto'),
                'reason': f"{action} signal: {p['asset']} @ ${round_price(p['price'])} (confidence {p['confidence']}%). " +
                          f"Stop ${t.get('stop_loss', '?')}, target ${t.get('take_profit', '?')}.",
                'timestamp': datetime.now(timezone.utc).isoformat(),
                'coil_gate': p.get('coil_gate'),
            })
    # Regime shift alert
    if regime in ('RISK_ON', 'RISK_OFF'):
        alerts.append({
            'type': 'REGIME',
            'asset': 'MARKET',
            'price': 0,
            'confidence': 70,
            'reason': f"Regime: {REGIME_LABELS.get(regime, regime)} — {', '.join(regime_reasons[:3])}.",
            'timestamp': datetime.now(timezone.utc).isoformat(),
        })

    # Contract Intel alerts — built once per award: NEW ticker wins alert
    # and suppress the duplicate mega alert; SEEN mega awards stay quiet.
    # They tell Nic "TICKER just won $X" so the full gate can decide; a
    # contract alone is never a buy call.
    alerts.extend(build_contract_alerts(contracts_ticker_watch, mega_awards,
                                        datetime.now(timezone.utc).isoformat()))

    # Liquidity Engine alerts — significant macro moves
    macro = data.get('macro', {})
    cpi = macro.get('cpi_yoy', {})
    if cpi.get('value'):
        cpi_v = cpi['value']
        if cpi_v > 4:
            alerts.append({
                'type': 'MACRO', 'asset': 'CPI', 'price': cpi_v, 'confidence': 75,
                'asset_class': 'macro',
                'reason': f"CPI YoY at {cpi_v}% — above 4% (hot inflation — tilts conditions toward caution).",
                'timestamp': datetime.now(timezone.utc).isoformat(),
            })
        elif cpi_v < 2:
            alerts.append({
                'type': 'MACRO', 'asset': 'CPI', 'price': cpi_v, 'confidence': 75,
                'asset_class': 'macro',
                'reason': f"CPI YoY at {cpi_v}% — below 2% (cool inflation — tilts conditions toward buying).",
                'timestamp': datetime.now(timezone.utc).isoformat(),
            })
    # Liquidity Engine alert — jobless claims spike (>10% vs prior week)
    icsa = macro.get('jobless_claims', {})
    if icsa.get('change_pct') and icsa['change_pct'] > 10 and icsa.get('value'):
        alerts.append({
            'type': 'MACRO', 'asset': 'ICSA', 'price': icsa['value'], 'confidence': 80,
            'asset_class': 'macro',
            'reason': f"Jobless claims jumped {icsa['change_pct']:+.1f}% to {icsa['value']:,.0f} — labor market cooling fast, tilts conditions toward caution.",
            'timestamp': datetime.now(timezone.utc).isoformat(),
        })

    # --- Regime FLIP alert: compare to previous run ---
    prev_regime = None
    try:
        picks_hist = history.get('picks', [])
        if picks_hist:
            prev_regime = picks_hist[-1].get('regime')
    except Exception:
        pass
    regime_flipped = prev_regime and prev_regime != regime
    if regime_flipped:
        alerts.append({
            'type': 'REGIME_FLIP',
            'asset': 'MARKET',
            'price': 0,
            'confidence': 85,
            'reason': f"🔄 REGIME FLIP: {REGIME_LABELS.get(prev_regime, prev_regime)} → "
                      f"{REGIME_LABELS.get(regime, regime)}. {buy_text}.",
            'timestamp': datetime.now(timezone.utc).isoformat(),
        })
        print(f"  REGIME FLIP: {prev_regime} → {regime}")

    # --- Long-term outlook (30-90d, macro-driven) ---
    macro = data.get('macro', {})
    cpi_yoy = (macro.get('cpi_yoy') or {}).get('value')
    lt_outlook = {
        'horizon': '30-90 days',
        'regime': regime,
        'thesis': [],
    }
    if regime == 'RISK_ON':
        lt_outlook['thesis'].append('Macro favors risk assets — equities and crypto have tailwinds.')
    elif regime == 'RISK_OFF':
        lt_outlook['thesis'].append('Defensive posture — gold, Treasuries, and cash preserve capital.')
    else:
        lt_outlook['thesis'].append('Mixed signals — selective positioning, wait for regime clarity.')
    if cpi_yoy and cpi_yoy > 3:
        lt_outlook['thesis'].append(f'Inflation at {cpi_yoy:.1f}% YoY erodes cash — real assets preferred.')
    if cpi_yoy and cpi_yoy < 2.5:
        lt_outlook['thesis'].append(f'Inflation cool at {cpi_yoy:.1f}% — Fed has room to ease, bullish for duration.')

    # News output: first 5 wire headlines + up to 5 newsletter headlines
    # (tagged with the newsletter name as their source).
    _hl = data.get('headlines', [])
    headlines_out = [{'title': h.get('title'), 'source': h.get('source')}
                     for h in _hl[:5]]
    headlines_out += [{'title': h.get('title'), 'source': h.get('source')}
                      for h in _hl if h.get('via') == 'newsletter'][:5]

    return {
        'longs': longs[:10], 'shorts': shorts[:10],
        'psychology': {'fear_greed': fg_now, 'delta': fg_delta, 'bias': psych_bias,
                       'notes': explanations},
        'weights': [round(w, 4) for w in weights],
        'weight_info': winfo,
        'weights_source': 'corrected' if corrected_active else 'learned',
        'regime': regime,
        'buy_pct': buy_pct,
        'buy_text': buy_text,
        # Capital-protection gate (Nic 2026-12-02): the system previously
        # only gated buys, so caution produced silence while holdings bled.
        # When conditions favor caution, the call is PROTECT: move risk
        # holdings to USDC. Nic executes; the system never places orders.
        'protect_call': (
            f'PROTECT — conditions favor caution ({100 - buy_pct}%): '
            'move risk holdings to USDC until conditions favor buying again.'
            if buy_pct <= 35 else None
        ),
        'regime_v2': regime_v2,
        'buy_pct_v2': buy_pct_v2,
        'buy_text_v2': buy_text_v2,
        'regime_v2_components': regime_v2_components,
        'kelly_pct': round(kelly * 100, 1),
        'contracts_watch': contract_notes,
        'contracts_ticker_watch': contracts_ticker_watch,
        'opportunities': data.get('opportunities', []),
        'opportunities_nonprofit': data.get('opportunities_nonprofit', []),
        'foresight': data.get('foresight', []),
        'fed_commentary': data.get('fed_commentary', []),
        'headlines': headlines_out,
        'alerts': alerts,
        'long_term': lt_outlook,
    }

def _excluded_pick(p):
    """A pick removed from the graded record (e.g. the 9 fake CVX wins
    scored against Chevron's price by the pre-fix symbol collision).
    Excluded picks stay in the file for audit but never count again —
    not in stats, calibration, error, weight training, geometry, or
    Kelly sizing. Nic approved the removal 2026-10-24; the record
    itself carries the correction note."""
    return bool(p.get('excluded'))


def _empty_calibration_cumulative():
    """Zeroed cumulative calibration counters (see
    _fold_calibration_cumulative). JSON-friendly keys so the counters
    persist inside history.json alongside stats/error."""
    return {
        'v1': {b[0]: {'n': 0, 'wins': 0} for b in CONF_BANDS},
        'v2': {f'{d}|{b[0]}': {'n': 0, 'wins': 0}
               for d in ('LONG', 'SHORT') for b in CONF_BANDS},
    }


def _fold_calibration_cumulative(cumulative, picks, reset_at=None):
    """Fold graded picks from runs about to roll off the 90-run history
    cap into the cumulative calibration counters (2026-11-29 fix).

    Calibration used to be rebuilt from the visible picks only, so band
    counts evaporated as old runs trimmed (70-79: n=78 -> 48 in one
    day, 2026-11-28/29) and the empirical rates whipsawed on the
    shrinking window. stats/error already keep cumulative counters;
    calibration now does the same: trimmed legs fold in exactly once
    (the run leaves history['picks'] in the same remember() pass), and
    the table builders add the counters to the visible-pick counts.
    Excluded and ungraded picks never count; runs before a calibration
    regime break are skipped, matching the builders."""
    cum = cumulative or _empty_calibration_cumulative()
    v1 = cum.setdefault('v1', {})
    v2 = cum.setdefault('v2', {})
    for run in picks or []:
        if reset_at and run.get('date') and run['date'] < reset_at:
            continue
        for direction, lst in (('LONG', run.get('longs', [])),
                               ('SHORT', run.get('shorts', []))):
            for p in lst:
                if _excluded_pick(p) or p.get('win') is None:
                    continue
                conf = p.get('confidence')
                if conf is not None:
                    label = next((b[0] for b in CONF_BANDS
                                  if b[1] <= conf <= b[2]), None)
                    if label is not None:
                        c = v1.setdefault(label, {'n': 0, 'wins': 0})
                        c['n'] += 1
                        if p['win']:
                            c['wins'] += 1
                raw = p.get('conf_raw', conf)
                if raw is not None:
                    label = next((b[0] for b in CONF_BANDS
                                  if b[1] <= raw <= b[2]), None)
                    if label is not None:
                        c = v2.setdefault(f'{direction}|{label}',
                                          {'n': 0, 'wins': 0})
                        c['n'] += 1
                        if p['win']:
                            c['wins'] += 1
    return cum


def calibration_from_picks(picks, reset_at=None, cumulative=None):
    """Bucket scored picks by stated confidence band and compare against
    realized win rate — "says 70-79% → actually wins X%". Excluded
    picks never count. Runs dated before reset_at (a calibration regime
    break, set by reset_calibration_tables) are skipped so the table
    never mixes weight regimes."""
    bands = CONF_BANDS
    calib = {b[0]: {'n': 0, 'wins': 0} for b in bands}
    for run in picks:
        if reset_at and run.get('date') and run['date'] < reset_at:
            continue
        for p in run.get('longs', []) + run.get('shorts', []):
            if _excluded_pick(p):
                continue
            if p.get('win') is None or p.get('confidence') is None:
                continue
            for label, lo, hi in bands:
                if lo <= p['confidence'] <= hi:
                    calib[label]['n'] += 1
                    if p['win']: calib[label]['wins'] += 1
                    break
    if cumulative:
        for label, c in (cumulative.get('v1') or {}).items():
            if label in calib:
                calib[label]['n'] += c.get('n') or 0
                calib[label]['wins'] += c.get('wins') or 0
    return [
        {'band': label, 'n': c['n'],
         'win_rate': round(100 * c['wins'] / c['n'], 1) if c['n'] else None}
        for label, c in calib.items()]


def calibration_from_picks_v2(picks, reset_at=None, cumulative=None):
    """VE calibration table (design 2026-11-05): bucket scored picks by
    (direction, RAW band) using conf_raw — falling back to confidence
    for the pre-Oct-21 picks that lack conf_raw — plus pooled rows per
    band for the hierarchical fallback. 8 directional cells + 4 pooled
    rows. Excluded picks never count; picks without a win are skipped;
    runs dated before reset_at (a calibration regime break) are skipped
    so the table never mixes weight regimes."""
    cells = {(d, b[0]): {'n': 0, 'wins': 0}
             for d in ('LONG', 'SHORT') for b in CONF_BANDS}
    pooled = {b[0]: {'n': 0, 'wins': 0} for b in CONF_BANDS}
    for run in picks:
        if reset_at and run.get('date') and run['date'] < reset_at:
            continue
        for direction, lst in (('LONG', run.get('longs', [])),
                               ('SHORT', run.get('shorts', []))):
            for p in lst:
                if _excluded_pick(p):
                    continue
                if p.get('win') is None:
                    continue
                raw = p.get('conf_raw', p.get('confidence'))
                if raw is None:
                    continue
                label = next((b[0] for b in CONF_BANDS if b[1] <= raw <= b[2]), None)
                if label is None:
                    continue
                cells[(direction, label)]['n'] += 1
                pooled[label]['n'] += 1
                if p['win']:
                    cells[(direction, label)]['wins'] += 1
                    pooled[label]['wins'] += 1

    if cumulative:
        for key, c in (cumulative.get('v2') or {}).items():
            direction, _, label = key.partition('|')
            cell = cells.get((direction, label))
            if cell is None:
                continue
            cell['n'] += c.get('n') or 0
            cell['wins'] += c.get('wins') or 0
            pooled[label]['n'] += c.get('n') or 0
            pooled[label]['wins'] += c.get('wins') or 0

    def row(c):
        return {'n': c['n'],
                'win_rate': round(100 * c['wins'] / c['n'], 1) if c['n'] else None}
    return (
        [{'direction': d, 'band': label, **row(cells[(d, label)])}
         for d in ('LONG', 'SHORT') for label, _, _ in CONF_BANDS]
        + [{'direction': None, 'band': label, **row(pooled[label])}
           for label, _, _ in CONF_BANDS]
    )


def reset_calibration_tables(history, reason):
    """Regime break for the calibration tables (design 2026-11-05 §4
    guardrail). Call when self-tune weights are promoted — a
    human-approved event, never automatic: stored conf_raw values were
    computed under the old weights, so the tables would mix weight
    regimes. Marks the break in history['corrections'], records the
    cutoff in history['calibration_reset_at'] (both table builders skip
    earlier runs), and clears the stored tables; the next remember()
    rebuilds them from post-break picks only. Does NOT touch weights,
    gates, or the graded record itself."""
    now = datetime.now(timezone.utc).isoformat()
    history['calibration_reset_at'] = now
    history.setdefault('corrections', []).append({
        'date': now, 'type': 'calibration_regime_break', 'reason': reason})
    history['calibration_cumulative'] = _empty_calibration_cumulative()
    history['calibration'] = calibration_from_picks([])
    history['calibration_v2'] = calibration_from_picks_v2([])
    return history


def _avg_win_loss(history):
    """Mean |win| / |loss| over scored, non-excluded picks. Feeds Kelly
    sizing; a single absurd return (like the +9,000% fake CVX wins)
    used to dominate the average and inflate every position size."""
    wins_r, loss_r = [], []
    for run in history.get('picks', []):
        for p in run.get('longs', []) + run.get('shorts', []):
            if _excluded_pick(p):
                continue
            r = p.get('return_pct')
            if r is not None:
                (wins_r if r > 0 else loss_r).append(abs(r))
    avg_w = sum(wins_r) / len(wins_r) if wins_r else 5.0
    avg_l = sum(loss_r) / len(loss_r) if loss_r else 5.0
    return avg_w, avg_l


def load_history():
    hist_path = os.path.join(DATA_DIR, 'history.json')
    try:
        with open(hist_path) as f: return json.load(f)
    except: return {'picks': [], 'stats': {'wins': 0, 'losses': 0, 'total': 0}}

# ---------------------------------------------------------------- REMEMBER
def _pick_matured(p, today=None):
    """Has this pick reached the horizon its thesis promised?

    Theses project exit at entry + 3 days (a 1-5 day swing). Grading a
    pick on the next loop run (~6h after entry) measures a 6-hour move
    against a 3-day target: the model-error MAE is then dominated by
    the horizon gap, not model skill (2026-11-05: daily MAE 8-13.7 while
    targets run to 50%; median signed error -6 to -8, realized
    systematically below expectation; the two worst recent days were
    just the days with the biggest-target mover picks). A pick becomes
    gradeable once today reaches its thesis projected_exit. Picks
    without a projected_exit (pre-thesis era) keep the old behavior and
    score immediately.
    """
    if today is None:
        today = datetime.now(timezone.utc).date()
    projected = (p.get('thesis') or {}).get('projected_exit')
    if not projected:
        return True
    try:
        return today >= date.fromisoformat(str(projected)[:10])
    except ValueError:
        return True


def remember(data, signals):
    """Score previous picks against current prices; build track record + error metrics."""
    print('REMEMBER: scoring prior picks...')
    history = load_history()
    stats = history.setdefault('stats', {'wins': 0, 'losses': 0, 'total': 0})
    # Error tracking: 5% margin-of-error target — the thesis's stated
    # expected return (%) vs the realized return (%). Both are percents,
    # so MAE reads in %-points and "within 5%" means the call landed
    # within 5 points of its own expectation. (2026-10-26: the old metric
    # compared the unitless ensemble score (~15) against the realized
    # return (%), so MAE printed as 223% and within-5% drifted down to
    # 13.4% — a units mismatch, not model decay. The counters below are
    # reset once by the migration so the series stays honest.)
    err = history.setdefault('error', {'sum_abs_err': 0.0, 'n': 0, 'within_5pct': 0})
    if err.get('metric') != 'return_pct_v1':
        before_err = {k: v for k, v in err.items()}
        history.setdefault('corrections', []).append({
            'date': datetime.now(timezone.utc).isoformat(),
            'action': 'redefined model-error metric (score-vs-return -> expected-return-vs-realized-return)',
            'reason': 'Old metric compared the unitless ensemble score (~15) with the realized return (%), so MAE printed 223% and within-5% drifted to 13.4% — a units mismatch, not model decay. New metric: |thesis expected_return_pct - realized return_pct| (return is direction-adjusted, so a winning short counts positive). Counters reset; old values preserved here.',
            'before': {'error': before_err},
            'after': {'error': {'sum_abs_err': 0.0, 'n': 0, 'within_5pct': 0, 'metric': 'return_pct_v1'}},
        })
        err.clear()
        err.update({'sum_abs_err': 0.0, 'n': 0, 'within_5pct': 0, 'metric': 'return_pct_v1'})

    # Current prices for scoring — keyed by MARKET then symbol. Crypto and
    # stock tickers collide (CVX = Convex Finance AND Chevron; META =
    # MetaDAO AND Meta Platforms). One symbol-keyed dict let the stock
    # quote overwrite the crypto price and scored crypto CVX longs at
    # +9,000% — nine fake wins in the graded record. Keep the books
    # separate and match each pick to its own market's price.
    px_crypto = {}        # symbol -> (price, market_cap): largest cap wins
    px_crypto_by_id = {}  # CoinGecko id -> price (exact match, no collisions)
    for cid, info in data.get('crypto', {}).items():
        if not info.get('usd'):
            continue
        px_crypto_by_id[cid] = info['usd']
        sym = (info.get('symbol') or cid).upper()
        cap = info.get('market_cap') or 0
        # Duplicate symbols exist inside crypto itself: a $0.03 token can
        # share BTC's symbol, and the feed's market-cap order lets the
        # late low-cap impostor overwrite Bitcoin (2026-10-27: a BTC long
        # scored at $0.028489, return -100%). Keep the largest cap.
        if sym not in px_crypto or cap > px_crypto[sym][1]:
            px_crypto[sym] = (info['usd'], cap)
    px_stock = {}
    for sym, q in data.get('stocks', {}).items():
        if q.get('c'): px_stock[sym] = q['c']

    def price_for(p):
        # Picks written before the market field existed fall back to class;
        # crypto is the default (the engine was crypto-only for months).
        market = p.get('market') or ('stock' if p.get('class') == 'equity' else 'crypto')
        if market == 'stock':
            return px_stock.get(p['asset'])
        # Prefer the CoinGecko id the pick was built from (picks carry
        # coin_id since 2026-10-28). If the id is gone from this run's
        # feed (delisted, fell out of the top 1000), do NOT fall back to
        # the symbol map: the symbol may now belong to a different coin,
        # and scoring against the wrong coin's price is the BTC-$0.03 bug
        # all over again. Returning None leaves the pick unscored — a
        # missed grade beats a wrong grade.
        if p.get('coin_id'):
            return px_crypto_by_id.get(p['coin_id'])
        v = px_crypto.get(p['asset'])
        return v[0] if v else None

    # Score any unscored picks from prior runs — but only once they reach
    # the horizon their thesis promised (see _pick_matured). A run is
    # marked scored only when every non-excluded pick in it has been
    # graded; a run with picks still inside their horizon (or temporarily
    # unpriceable) stays open and is retried on later runs instead of
    # stranding its ungraded picks as the old scored_any logic did.
    for run in history['picks']:
        if run.get('scored'): continue
        pending = False
        for p in run.get('longs', []) + run.get('shorts', []):
            if _excluded_pick(p):
                continue  # removed from the graded record — never re-score
            if p.get('return_pct') is not None:
                continue  # graded in an earlier partial pass — don't double-count
            if (p.get('asset') or '').upper() in BLOCKED_SYMBOLS:
                # Blocked pegged/stablecoin picks are cash, not trades.
                # A pick made before its symbol was blocked (A7A5 picked
                # Nov 22, blocked Nov 24, matured Nov 25) must not grade
                # against a feed-glitch price into the record. Exclude
                # it for audit instead of scoring it; already-graded
                # legs keep their grades (handled above).
                p['excluded'] = True
                p['excluded_reason'] = (
                    'Blocked pegged/stablecoin symbol: excluded from grading '
                    'in remember() so a pre-block pick cannot enter the '
                    'record at a feed-glitch price (A7A5 Nov 22 pick graded '
                    'Nov 25 at the $0.00177 aggregator step, +85.14% fake '
                    'win; same fake-grade class as the 6 A7A5 legs excluded '
                    '2026-11-23/24). Leg stays in the file with excluded=true '
                    'for audit; excluded legs are skipped by scoring, '
                    'calibration, weight training, geometry, and Kelly sizing.')
                continue
            if not _pick_matured(p):
                pending = True  # horizon not reached yet — grade on a later run
                continue
            cur = price_for(p)
            if not cur or not p.get('price'):
                pending = True  # no price this run — retry later
                continue
            ret = (cur - p['price']) / p['price'] * 100
            if p in run.get('shorts', []): ret = -ret
            p['exit'] = round_price(cur); p['return_pct'] = round(ret, 2)
            p['win'] = ret > 0
            # Error metric: how far was the thesis's expected return (%) from
            # the realized return (%)? `ret` is direction-adjusted (a winning
            # short is positive), and expected_return_pct is a positive
            # magnitude, so this penalizes wrong-direction calls too. Picks
            # without a thesis expectation (pre-thesis era) skip error
            # tracking — they still count in win/loss.
            exp_ret = (p.get('thesis') or {}).get('expected_return_pct')
            if exp_ret is not None:
                abs_err = abs(abs(exp_ret) - ret)
                err['sum_abs_err'] += abs_err; err['n'] += 1
                if abs_err <= 5.0: err['within_5pct'] += 1
                p['abs_error'] = round(abs_err, 2)
            stats['total'] += 1
            stats['wins' if ret > 0 else 'losses'] += 1
        if not pending: run['scored'] = True

    # Append today's picks as a new run
    now = datetime.now(timezone.utc).isoformat()
    history['picks'].append({
        'date': now, 'scored': False,
        'longs': signals['longs'], 'shorts': signals['shorts'],
        'fear_greed': signals['psychology']['fear_greed'],
        'regime': signals.get('regime'),
    })
    # Keep last 90 runs. Graded legs in the runs rolling off the cap
    # fold into the cumulative calibration counters first, so the
    # calibration tables stop evaporating with the trim (2026-11-29).
    reset_at = history.get('calibration_reset_at')
    if len(history['picks']) > 90:
        dropped = history['picks'][:-90]
        history['calibration_cumulative'] = _fold_calibration_cumulative(
            history.get('calibration_cumulative'), dropped, reset_at)
    history['picks'] = history['picks'][-90:]

    s = stats
    s['win_rate'] = round(100 * s['wins'] / s['total'], 1) if s['total'] else None
    # Calibration: bucket scored picks by stated confidence band and compare
    # against realized win rate — "says 70-79% → actually wins X%"
    cumulative = history.get('calibration_cumulative')
    history['calibration'] = calibration_from_picks(
        history['picks'], reset_at, cumulative)
    # VE shadow table: per-direction raw bands + pooled fallback rows.
    history['calibration_v2'] = calibration_from_picks_v2(
        history['picks'], reset_at, cumulative)
    # Error summary: mean absolute error + % within the 5% target
    if err['n']:
        err['mae'] = round(err['sum_abs_err'] / err['n'], 2)
        err['within_5pct_rate'] = round(100 * err['within_5pct'] / err['n'], 1)
    else:
        err['mae'] = None; err['within_5pct_rate'] = None
    return history

# ---------------------------------------------------------------- PUBLISH
def publish(data, signals, history, data_pulled_at=None):
    now = datetime.now(timezone.utc)
    stamp = now.strftime('%Y-%m-%dT%H-%M')

    # Snapshot raw data (listings sets → lists so JSON can serialize)
    snap_data = dict(data)
    if 'listings' in snap_data:
        snap_data['listings'] = {k: sorted(v) for k, v in snap_data['listings'].items()}
    with open(os.path.join(SNAP_DIR, f'{stamp}.json'), 'w') as f:
        json.dump({'timestamp': now.isoformat(), 'data': snap_data}, f)

    # Key-gated feeds (FRED macro/rates) are skipped on keyless local runs.
    # Don't publish an empty dashboard section because of that: carry the
    # previous run's values forward so the site never regresses to blank
    # between keyed runs. Flags let the frontend label them as carried.
    # FRESHNESS GATE (2026-10-28): the *_carried flags are published but
    # no page ever displays them, so an unbounded carry would serve
    # days-old macro/rates as if fresh. Only carry forward from a
    # previous run published within the last 24h; older than that the
    # section goes blank instead of stale. The carried-from timestamp
    # rides along in latest.json so the age is visible, not implied.
    def _prev_fresh_enough(prev):
        try:
            prev_pub = datetime.fromisoformat(str(prev.get('published_at') or ''))
            if prev_pub.tzinfo is None:
                prev_pub = prev_pub.replace(tzinfo=timezone.utc)
            return (now - prev_pub).total_seconds() < 24 * 3600, prev.get('published_at')
        except Exception:
            return False, None

    macro = data.get('macro') or {}
    rates = data.get('rates') or {}
    macro_carried = rates_carried = False
    macro_carried_from = rates_carried_from = None
    if not macro or not rates:
        try:
            with open(os.path.join(DATA_DIR, 'latest.json')) as f:
                prev = json.load(f)
            fresh, prev_pub = _prev_fresh_enough(prev)
            if not fresh:
                print(f'  publish: previous run too old to carry forward '
                      f'(published {prev_pub}) — macro/rates left blank')
            else:
                if not macro and prev.get('macro'):
                    macro = prev['macro']; macro_carried = True
                    macro_carried_from = prev_pub
                if not rates and prev.get('rates'):
                    rates = prev['rates']; rates_carried = True
                    rates_carried_from = prev_pub
                if macro_carried or rates_carried:
                    print(f'  publish: carried forward macro={macro_carried} rates={rates_carried} '
                          f'from {prev_pub}')
        except Exception as e:
            print(f'  publish: carry-forward unavailable ({e})')

    # Same carry-forward protection for the Kalshi summary: a run where
    # the Kalshi API hiccups must not blank the panel. Same 24h freshness
    # gate — a week-old Kalshi snapshot is not a panel, it's a fossil.
    kalshi = data.get('kalshi') or {}
    kalshi_carried = False
    kalshi_carried_from = None
    if not kalshi:
        try:
            with open(os.path.join(DATA_DIR, 'latest.json')) as f:
                prev_k = json.load(f)
            fresh_k, prev_pub_k = _prev_fresh_enough(prev_k)
            if fresh_k and prev_k.get('kalshi'):
                kalshi = prev_k['kalshi']; kalshi_carried = True
                kalshi_carried_from = prev_pub_k
            elif not fresh_k:
                print(f'  publish: previous Kalshi snapshot too old to carry '
                      f'(published {prev_pub_k})')
        except Exception:
            pass

    # Same protection for SAM.gov opportunities: a keyless local run
    # (or a SAM outage) must not blank the 25 solicitations the last
    # keyed run published. Same 24h freshness gate as macro/rates.
    opportunities = signals.get('opportunities') or []
    opportunities_carried = False
    opportunities_carried_from = None
    if not opportunities:
        try:
            with open(os.path.join(DATA_DIR, 'latest.json')) as f:
                prev_o = json.load(f)
            fresh_o, prev_pub_o = _prev_fresh_enough(prev_o)
            if fresh_o and prev_o.get('opportunities'):
                opportunities = prev_o['opportunities']
                opportunities_carried = True
                opportunities_carried_from = prev_pub_o
                print(f'  publish: carried forward opportunities='
                      f'{len(opportunities)} from {prev_pub_o}')
        except Exception:
            pass

    latest = {
        'generated': now.isoformat(),
        'data_pulled_at': data_pulled_at,
        'published_at': now.isoformat(),
        'fear_greed': signals['psychology']['fear_greed'],
        'longs': signals['longs'], 'shorts': signals['shorts'],
        'psychology': signals['psychology'],
        'weights': signals.get('weights'),
        'weight_info': signals.get('weight_info'),
        'contracts_watch': signals['contracts_watch'],
        'contracts_ticker_watch': signals.get('contracts_ticker_watch', []),
        'opportunities': opportunities,
        'opportunities_carried': opportunities_carried,
        'opportunities_carried_from': opportunities_carried_from,
        'opportunities_nonprofit': signals.get('opportunities_nonprofit', []),
        'foresight': signals.get('foresight', []),
        'fed_commentary': data.get('fed_commentary', []),
        'headlines': signals['headlines'],
        'newsletters': ({'date': data['newsletter_digest'].get('date'),
                         'sources': [s.get('name') for s in
                                     data['newsletter_digest'].get('sources', [])]}
                        if data.get('newsletter_digest') else None),
        'newsletter_flags': (data.get('newsletter_digest') or {}).get('market_flags', []),
        'track_record': history['stats'],
        'model_error': history.get('error', {}),
        'calibration': history.get('calibration', []),
        'calibration_v2': history.get('calibration_v2', []),
        'regime': signals.get('regime'),
        'regime_label': REGIME_LABELS.get(signals.get('regime'), signals.get('regime')),
        'buy_pct': signals.get('buy_pct'),
        'buy_text': signals.get('buy_text'),
        'protect_call': signals.get('protect_call'),
        'regime_v2': signals.get('regime_v2'),
        'buy_pct_v2': signals.get('buy_pct_v2'),
        'buy_text_v2': signals.get('buy_text_v2'),
        'regime_v2_components': signals.get('regime_v2_components', {}),
        'kelly_pct': signals.get('kelly_pct'),
        'macro': macro,
        'macro_carried': macro_carried,
        'macro_carried_from': macro_carried_from,
        'rates': rates,
        'rates_carried': rates_carried,
        'rates_carried_from': rates_carried_from,
        'kalshi': kalshi,
        'kalshi_carried': kalshi_carried,
        'kalshi_carried_from': kalshi_carried_from,
        'alerts': signals.get('alerts', []),
        'long_term': signals.get('long_term', {}),
    }
    with open(os.path.join(DATA_DIR, 'latest.json'), 'w') as f:
        json.dump(latest, f, indent=2)
    with open(os.path.join(DATA_DIR, 'history.json'), 'w') as f:
        json.dump(history, f, indent=2)
    print(f'PUBLISH: data/latest.json written ({len(signals["longs"])}L/{len(signals["shorts"])}S)')

def main():
    global DATA_DIR, SNAP_DIR
    # --reset-calibration "reason": regime break for the calibration
    # tables (design 2026-11-05 §4 guardrail). Run when self-tune
    # weights are promoted — a human-approved event. Marks the break,
    # clears both tables, and exits WITHOUT running the loop.
    # parse_known_args so the existing --check flag still passes through.
    _parser = argparse.ArgumentParser(description='NexIntel loop')
    _parser.add_argument('--reset-calibration', metavar='REASON', default=None,
                         help='Reset calibration tables (regime break) and exit')
    _args, _ = _parser.parse_known_args()
    if _args.reset_calibration:
        history = load_history()
        reset_calibration_tables(history, _args.reset_calibration)
        with open(os.path.join(DATA_DIR, 'history.json'), 'w') as f:
            json.dump(history, f, indent=2)
        print(f"CALIBRATION RESET: regime break recorded ({_args.reset_calibration}); tables cleared.")
        return
    if CHECK_MODE:
        # Redirect every data write to a throwaway dir — reads fall back to
        # their graceful empty defaults (load_history catches the miss, etc.).
        DATA_DIR = tempfile.mkdtemp(prefix='nexintel-check-')
        SNAP_DIR = os.path.join(DATA_DIR, 'snapshots')
        os.makedirs(SNAP_DIR, exist_ok=True)
        print(f'=== CHECK MODE: no writes to the repo data dir (using {DATA_DIR}) ===')
    print('=== NexIntel loop starting ===')
    data = ingest()
    # Market-data pull complete — stamp it so the frontend can show
    # "Data pulled … ET" next to "Published … ET" for cross-referencing.
    pulled_at = datetime.now(timezone.utc).isoformat()
    history = load_history()          # load BEFORE think — weights learn from it
    signals = think(data, history)
    history = remember(data, signals) # remember() reloads + scores + appends
    publish(data, signals, history, pulled_at)
    print('=== NexIntel loop complete ===')

if __name__ == '__main__':
    main()
