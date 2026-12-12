# OmniSight — plain status

Last verified: 2026-12-12 (afternoon ET)

## The point

See it before it happens. Coil first. Trap entry. Stop below normal
wiggle. Bank half, runner trails. Every call sealed and graded —
wins and losses. Learn from proof. Paper until precision is proven.

## What runs, every hour

GitHub Actions "NexIntel Intraday Loop", cron `15 * * * *` (hourly),
in this order:

1. `Scripts/intraday.py` — coils, movers, signals, stocks,
   commodities, psychology, positioning, Proof Book grading.
2. `Scripts/futures_feed.py` — ES/NQ/GC/CL, no install, keyless.
3. `Scripts/daily_learn.py` — learn → correct → understand → decide,
   every lane, plain English in `data/daily_learn.json`.
4. `Scripts/ideas_sprint.py` — Proof Marks, Coil Charge board,
   benchmark grading, onboarding model.
5. `Scripts/deep_sources.py` — CFTC COT, BLS, Treasury, NOAA, USGS.
6. `Scripts/brain.py` — one brain: buy / sell / watch per asset,
   plain reason, calibrated confidence, full card (buy, stop, bank
   half, runner, trail, out-by). Shadow only, sealed grading.

Then it commits the data files. NexIntel swing loop runs every
6 hours. Jekyll workflow is disabled. Repo is public (free Actions
minutes); GitHub Pages is OFF — the website stays down.

Verified end-to-end locally 2026-12-12: futures → daily learn →
ideas → deep sources → brain all exit 0 on current data.

## The record (graded, sealed)

| Lane | Win % | Paper $ | Decision |
|---|---|---|---|
| Crypto coils | 67.8 | +1,141.73 | BUY lane — only one |
| Crypto movers | 29.0 | −792.97 | Killed as direct BUY |
| Crypto signals | 40.0 | −190.33 | Shadow |
| Stocks | 49.1 | −307.08 | Shadow |
| Commodities | 0.0 (0/10) | −83.60 | Shadow |
| Futures | no graded calls yet | 0 | Shadow, gate hard off |
| Derivatives/positioning | no graded calls yet | 0 | Shadow |
| Psychology | 33.3 | −84.00 | Shadow |
| Grants | radar only | 0 | Shadow/watch |

Benchmark: beat BTC 42.8%, beat SPY 38.9% — below benchmark.
Honest read: coil lane positive, everything else not proven.

Brain now: 5 buy / 0 sell / 29 watch. Top: WLFI, STRK, VVV, SENT,
MON — all coils, Fear & Greed 7. Futures levels ready, market
closed Saturday: ES 7,068.75, NQ 26,322.5, GC 3,743.7, CL 77.20.

## Rules the system follows

- BUY only from coil/trap setups. Movers and signals never BUY
  directly — shadow grading only, they must earn promotion.
- Fresh-price recheck before any alert; missing price fails closed.
- Coil window by charge: loaded 24h, loading 72h, early 7d
  (366 of 425 old setups expired untriggered in a 3–6h window).
- Corrections tune shadow thresholds only, never a buy gate.
- Promotion: 30+ decisive graded calls, ≥55% wins, positive paper,
  Nic's approval. Futures gate stays off until 30+ graded.
- No real-money trading, no funding, no paid plans without Nic's
  explicit approval of the exact thing.

## Tests

2026-12-12: **952 passed, 1 skipped** (skip = harness report lives
outside the repo; parser behavior pinned by other tests).
7 slow tests that run the full intraday engine end-to-end
(`test_main_*`) plus the check-mode test were deselected for the
quick run — they take as long as a full engine run, they are not
known failures. JS mirrors (`picks.js`, `ticker-tape.js`,
`live-alerts.js`, `proof-book.js`) pass `node --check`.

Fixed in this pass: duplicate AVGO/QCOM in the stock universe;
diversity dock too weak after corrected weights shrank scores
(0.10 → 0.16, relative recording threshold); thesis expected
return clamped at the 50% credible bound under adaptive RR;
stale test expectations after gate/tail/adaptive-RR changes;
live-data tests made invariant instead of pinning cells that
rotate out of the record.

## Next

- Daily proof numbers decide: lane promotes, stays shadow, or dies.
- Coil timing variants (24h/72h/7d) grade sealed; best horizon
  picked by proof at 30+ decisive.
- Brain/mover-retest/signal-confirmed/futures shadow ledgers
  collect to promotion thresholds.
