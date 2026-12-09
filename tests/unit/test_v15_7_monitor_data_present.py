"""Unit test — v15.7 fix: the seeded run carries monitor.json so the Monitoring
tab's 'Recent failed messages' table is populated with date/time + exception.

This pins the data-side of the v15.2 feature: with a real monitor.json present,
recent_mpl is non-empty and every row carries a formatted ts and an exception.
"""

import json
from pathlib import Path

from orchestrator.dashboard_state import build_full_dashboard

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUNS_ROOT = PROJECT_ROOT / "runs"


def _current_run_monitor() -> Path | None:
    """The monitor.json of whichever run the dashboard treats as current."""
    fs = build_full_dashboard(str(RUNS_ROOT))
    run_id = fs.get("run_id")
    if not run_id:
        return None
    p = RUNS_ROOT / run_id / "monitor.json"
    return p if p.exists() else None


def test_current_run_has_monitor_json():
    p = _current_run_monitor()
    assert p is not None, "current run has no monitor.json"
    data = json.loads(p.read_text())
    assert data.get("events"), "monitor.json has no events"
    failed = [e for e in data["events"]
              if (e["raw"].get("Status", e["raw"].get("status", "")) or "").upper() == "FAILED"]
    assert len(failed) >= 1


def test_recent_mpl_is_populated_with_ts_and_exception():
    fs = build_full_dashboard(str(RUNS_ROOT))
    mpl = fs["monitoring"]["recent_mpl"]
    assert len(mpl) >= 1, "recent_mpl should be populated from the seeded monitor.json"
    for row in mpl:
        assert row.get("ts"), "each row must carry a formatted date/time"
        assert "exception" in row, "each row must carry an exception field"
    # at least one row has a concrete exception class (from the enriched fixture)
    assert any(r.get("exception") for r in mpl)


def test_recent_mpl_newest_first():
    fs = build_full_dashboard(str(RUNS_ROOT))
    mpl = fs["monitoring"]["recent_mpl"]
    ts_values = [r["ts"] for r in mpl if r.get("ts")]
    assert ts_values == sorted(ts_values, reverse=True)
