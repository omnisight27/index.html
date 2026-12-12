"""Freshness guard tests (Queen B, 2026-12-12).

Bug: a fresh 7:48 AM local run was replaced by older pulled data
because freshness was judged by `generated` (publish stamp) instead
of `data_pulled_at` (when market data was actually fetched).
Rule: compare data-pulled time, keep the newest, never regress
data/intraday.json to an older generation.
"""
import importlib.util
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import intraday


def _feed(pulled, generated):
    return {"data_pulled_at": pulled, "generated": generated, "longs": []}


FRESH_LOCAL = _feed("2026-12-12T12:48:00+00:00", "2026-12-12T12:57:00+00:00")
# Older pull, but published later -> newer `generated`. This is the bug.
STALE_PULLED = _feed("2026-12-12T08:34:00+00:00", "2026-12-12T13:05:00+00:00")


def test_pulled_at_beats_generated():
    assert intraday.feed_pulled_at(STALE_PULLED).hour == 8
    assert intraday.would_regress(STALE_PULLED, FRESH_LOCAL) is True
    assert intraday.would_regress(FRESH_LOCAL, STALE_PULLED) is False


def test_equal_or_unknown_never_blocks():
    assert intraday.would_regress(FRESH_LOCAL, dict(FRESH_LOCAL)) is False
    assert intraday.would_regress({}, FRESH_LOCAL) is False
    assert intraday.would_regress(FRESH_LOCAL, None) is False
    assert intraday.would_regress(FRESH_LOCAL, {}) is False


def test_legacy_generated_fallback_and_z_suffix():
    legacy_new = {"generated": "2026-12-12T13:00:00Z"}
    legacy_old = {"generated": "2026-12-12T09:00:00Z"}
    assert intraday.would_regress(legacy_old, legacy_new) is True
    assert intraday.would_regress(legacy_new, legacy_old) is False


def test_write_keeps_fresher_existing_file(tmp_path):
    path = str(tmp_path / "intraday.json")
    assert intraday.write_intraday_feed(FRESH_LOCAL, path) is True
    # Older pull arriving later must not overwrite the fresh local run.
    assert intraday.write_intraday_feed(STALE_PULLED, path) is False
    with open(path) as f:
        assert json.load(f)["data_pulled_at"] == FRESH_LOCAL["data_pulled_at"]
    # A genuinely newer pull still writes.
    newer = _feed("2026-12-12T13:48:00+00:00", "2026-12-12T13:57:00+00:00")
    assert intraday.write_intraday_feed(newer, path) is True
    with open(path) as f:
        assert json.load(f)["data_pulled_at"] == newer["data_pulled_at"]


def test_sync_insights_pick_freshest():
    """sync-insights.py lives outside the repo; load it directly."""
    sync_path = os.path.expanduser("~/workspace/sync-insights.py")
    if not os.path.exists(sync_path):
        return
    spec = importlib.util.spec_from_file_location("sync_insights", sync_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    data, prov = mod.pick_freshest(STALE_PULLED, FRESH_LOCAL)
    assert prov == "local" and data is FRESH_LOCAL
    data, prov = mod.pick_freshest(FRESH_LOCAL, STALE_PULLED)
    assert prov == "live" and data is FRESH_LOCAL
    data, prov = mod.pick_freshest(None, FRESH_LOCAL)
    assert prov == "local"
    data, prov = mod.pick_freshest(FRESH_LOCAL, None)
    assert prov == "live"
