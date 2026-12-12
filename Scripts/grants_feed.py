"""Grants.gov grant radar — platform layer #1 (Nic 2026-12-12,
design: ~/workspace/your_files/platform-layer-scrub-2026-12-12.md).

DISPLAY-ONLY. This module never touches a buy gate, never files
anything, and never contacts an agency. It reads the official
Grants.gov search2 API (keyless, U.S. federal public data — the
official API only, never site scraping) and publishes a plain-
English radar: what is open, who can apply, when it closes.

Two lanes, matching Nic's two entities:
  * nonprofit (eligibility 12 = 501(c)(3)) — NicNacs lane
  * small business (eligibility 23) — Long Solutions LLC lane

Fit score is a transparent keyword + deadline read, not a promise:
relevance words for community/thrift/housing/food/workforce/small-
business/fintech work, plus how much runway is left before close.
"Can we apply?" stays honest: eligibility lane matches, but the
full notice (fiscal sponsor, SAM.gov registration, match funds)
decides — the radar says so on every row.

Fail-open: a dead endpoint or bad payload degrades to an empty
radar with an error note, never an exception, never a blocked run.
Day-cached by the caller in intraday.json['grants_cache'] (grants
move on days, not hours — one call set per day is plenty).
"""

import json
import urllib.request
from datetime import datetime, timezone

SEARCH2_URL = 'https://api.grants.gov/v1/api/search2'
ROWS_PER_LANE = 25
MAX_RADAR_ROWS = 20

LANES = {
    'nonprofit': {'eligibility': '12',
                  'label': 'Nonprofit 501(c)(3) — NicNacs lane'},
    'small_business': {'eligibility': '23',
                       'label': 'Small business — Long Solutions lane'},
}

# Relevance vocabulary for Nic's lanes. Transparent on purpose:
# every point is traceable to a word in the title/agency.
RELEVANCE_WORDS = (
    'community', 'thrift', 'housing', 'food', 'workforce', 'youth',
    'veteran', 'disability', 'health', 'education', 'small business',
    'entrepreneur', 'financial', 'technology', 'digital', 'energy',
    'environment', 'recycling', 'reuse', 'arts', 'rural', 'urban',
    'economic development', 'capacity building', 'general operating',
)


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


def search_payload(eligibility, rows=ROWS_PER_LANE):
    return {'rows': rows, 'keyword': '', 'oppStatuses': 'posted',
            'eligibilities': eligibility, 'sortBy': 'closeDate|asc'}


def _parse_date(s):
    try:
        return datetime.strptime(s, '%m/%d/%Y').replace(
            tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def relevance_hits(title, agency):
    text = f'{title or ""} {agency or ""}'.lower()
    return [w for w in RELEVANCE_WORDS if w in text]


def fit_score(hits, days_left):
    """0-100 transparent fit: relevance words (up to 60) + deadline
    runway (up to 40; 14-90 days out is the sweet spot — enough time
    to write, close enough to matter). Pure."""
    rel = min(60, len(hits) * 15)
    if days_left is None or days_left < 0:
        runway = 0
    elif days_left < 7:
        runway = 5        # closing this week — scramble
    elif days_left < 14:
        runway = 20
    elif days_left <= 90:
        runway = 40
    elif days_left <= 180:
        runway = 25
    else:
        runway = 10
    return rel + runway


def parse_search2(payload, lane, now):
    """Radar rows from one search2 response. [] on bad input."""
    rows = []
    try:
        hits = ((payload or {}).get('data') or {}).get('oppHits') or []
    except Exception:
        return rows
    for h in hits:
        if not isinstance(h, dict):
            continue
        close = _parse_date(h.get('closeDate'))
        days_left = ((close - now).days if close else None)
        if days_left is not None and days_left < 0:
            continue  # already closed — radar shows open doors only
        hits_words = relevance_hits(h.get('title'), h.get('agency'))
        rows.append({
            'lane': lane,
            'id': str(h.get('id') or ''),
            'number': h.get('number'),
            'title': (h.get('title') or '').strip(),
            'agency': h.get('agency'),
            'open_date': h.get('openDate'),
            'close_date': h.get('closeDate'),
            'days_left': days_left,
            'cfda': h.get('cfdaList') or [],
            'relevance': hits_words,
            'fit_score': fit_score(hits_words, days_left),
            'can_we_apply': (
                'Eligibility lane matches — full notice decides '
                '(SAM.gov registration, fiscal sponsor, match).'),
            'url': ('https://www.grants.gov/search-results-detail/'
                    + str(h.get('id') or '')),
        })
    return rows


def fetch_radar(fetch_post=None, now=None):
    """Both lanes, merged, deduped by opportunity id (a grant open
    to both lanes keeps the higher fit and both lane tags), ranked
    by fit then deadline. Fail-open per lane."""
    fetch_post = fetch_post or _post_json
    now = now or datetime.now(timezone.utc)
    merged = {}
    errors = []
    hit_counts = {}
    for lane, cfg in LANES.items():
        try:
            payload = fetch_post(SEARCH2_URL,
                                 search_payload(cfg['eligibility']))
            if not payload:
                errors.append(f'{lane}: no response')
                continue
            hit_counts[lane] = ((payload.get('data') or {})
                                .get('hitCount'))
            for row in parse_search2(payload, lane, now):
                key = row['id'] or row['number'] or row['title']
                if key in merged:
                    prev = merged[key]
                    lanes = sorted(set(prev['lanes'] + [lane]))
                    if row['fit_score'] > prev['fit_score']:
                        row['lanes'] = lanes
                        merged[key] = row
                    else:
                        prev['lanes'] = lanes
                else:
                    row['lanes'] = [lane]
                    merged[key] = row
        except Exception as e:
            errors.append(f'{lane}: {str(e)[:120]}')
    rows = sorted(merged.values(),
                  key=lambda r: (-r['fit_score'],
                                 r['days_left']
                                 if r['days_left'] is not None else 9999))
    return {
        'as_of': now.isoformat(),
        'rows': rows[:MAX_RADAR_ROWS],
        'hit_counts': hit_counts,
        'errors': errors,
        'source': ('Grants.gov search2 API (official, keyless); '
                   'eligibility 12 nonprofit / 23 small business'),
        'plain': pulse_line(rows[:MAX_RADAR_ROWS], hit_counts),
    }


def pulse_line(rows, hit_counts=None):
    if not rows:
        return 'Grants radar: no open matches read this run'
    top = rows[0]
    total = sum(v for v in (hit_counts or {}).values()
                if isinstance(v, int))
    return (f"Grants radar: {total} open in our lanes; top fit "
            f"{top['fit_score']} — {top['title'][:70]} "
            f"(closes {top['close_date']}, {top['days_left']}d)")
