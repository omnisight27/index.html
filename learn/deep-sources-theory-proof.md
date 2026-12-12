# Deep Sources — Theory, Proof, Functions (2026-12-12)

Plain English. Learn ideas from everyone; copy nobody's code, text,
or names. Official keyless APIs only; no prohibited scraping.

## Theory (why each source should help a coil)
- **CFTC COT positioning**: coils break hardest when one side is
  crowded. Noncommercial net % of open interest extreme long =
  flush risk for new longs; extreme short = squeeze fuel. Weekly
  and lagged to Tuesday, so context only, never a timing trigger.
- **BLS CPI/unemployment + Treasury average rates**: funding cost
  and inflation pressure tilt risk appetite. Bills avg >=5% has
  historically squeezed multiples; <=3% is a tailwind. Small tilt.
- **NOAA weather (Houston/Chicago)**: freeze/heat extremes move
  energy demand and supply (wellhead freeze-offs, heating load).
  Context for CL/NG coils only.
- **USGS M5+ quakes**: supply-shock watch. No directional claim;
  recorded so a shock is in memory before price reacts.
- Already wired before this sprint: GDELT headlines, Fear & Greed,
  Cboe put/call + VIX, BTC ETF flows, Hyperliquid funding/OI,
  FINRA short volume, Deribit IV/skew, DefiLlama stablecoins/TVL,
  EDGAR insider, FRED macro, Kalshi, Grants.gov/SAM.gov/USAspending,
  OKX/Kraken/Coinbase/Crypto.com venues, Yahoo futures/stocks.
  Congress trades: no official keyless API found (public datasets
  returned 403) — lagged 30-45d anyway; not wired, not scraped.

## Proof rule
Every deep input enters the brain as one bounded component
(`deep_macro`, -10..+10, missing = 0 and named). Brain calls stay
shadow-only, sealed sha256, auto-graded tp/sl/24h. A deep signal
earns promotion only inside brain calls that grade 30+ decisive,
>=55% wins, positive paper, plus Nic approval. Daily learn report
judges lanes; wrong shows in days.

## Functions
- `Scripts/deep_sources.py`: fetch/parse COT, BLS, Treasury, NOAA,
  USGS (fail-open per source) -> `data/deep_sources.json`, sealed
  snapshot, hourly in the intraday workflow before the brain.
- `deep_component(asset, deep, direction)`: direction-aligned
  bounded points with plain-English note.
- Calibration optimization: confidence shrink now weights lane and
  bucket reality by decisive count — strong evidence pulls harder,
  thin evidence barely moves the number. Cap reality+8 unchanged.

## Optimization backlog (proof-gated)
1. COT percentile vs 1y history instead of raw net % (needs stored
   weekly history; collect from now).
2. Weather degree-days vs seasonal norm for NG/CL.
3. ETF-flow + stablecoin delta joined into brain psych component.
4. Per-component attribution in daily_learn: which component
   actually separated wins from losses; kill components that don't.
