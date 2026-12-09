"""Unit tests — v15.2 Monitoring "recent failed iFlow-interfaces" enrichment.

Proposal 1: the Monitoring tab must show the latest failed iFlow-interfaces
with the exception class and the real event date/time, newest first, capped at
five per system (sap_sid). These tests pin that contract.

No data is invented: timestamps come from the event's LogEnd/LogStart and the
exception from the event's raw payload.
"""

import json
from pathlib import Path

import pytest

import orchestrator.dashboard_state as ds
from orchestrator.dashboard_state import _fmt_mpl_ts, build_full_dashboard


@pytest.fixture(autouse=True)
def _no_live_recent(monkeypatch):
    """Disable the live CPI query by default so the runs-based fallback tests are
    deterministic regardless of the local .env / network. The live-first test
    re-patches this with its own rows."""
    monkeypatch.setattr(ds, "_live_recent_failed", lambda limit=5: [])


def _write_run(root: Path, run_id: str, events: list[dict]) -> None:
    run = root / run_id
    run.mkdir(parents=True)
    run.joinpath("run.json").write_text(json.dumps({
        "run_id": run_id, "status": "GENERATED",
        "started_at": "2026-04-08T09:00:00", "current_stage": "generate",
    }))
    run.joinpath("pipeline_run.json").write_text(json.dumps({
        "run_id": run_id, "status": "GENERATED",
    }))
    run.joinpath("monitor.json").write_text(json.dumps({"events": events}))


def _failed(iface: str, sid: str, log_end: str, exc: str, err: str, guid: str) -> dict:
    return {
        "object_name": iface, "sap_sid": sid,
        "raw": {
            "MessageGuid": guid, "Status": "FAILED",
            "IntegrationFlowName": iface, "LogEnd": log_end,
            "exception": exc, "ErrorText": err,
        },
    }


def test_fmt_mpl_ts_formats_iso_to_dd_mm_yyyy():
    assert _fmt_mpl_ts("2026-04-08T08:12:04") == "08-04-2026 08:12:04"
    assert _fmt_mpl_ts("2026-04-06T19:45:56") == "06-04-2026 19:45:56"


def test_fmt_mpl_ts_parses_odata_date():
    # SAP OData v2 /Date(epoch_ms)/ -> dd-mm-yyyy HH-MM-SS (UTC)
    assert _fmt_mpl_ts("/Date(1783453975945)/") == "07-07-2026 19:52:55"
    assert _fmt_mpl_ts("/Date(1783453975945+0000)/") == "07-07-2026 19:52:55"


def test_fmt_mpl_ts_passthrough_on_unparseable():
    assert _fmt_mpl_ts("") == ""
    assert _fmt_mpl_ts("not-a-date") == "not-a-date"


def test_recent_mpl_carries_ts_and_exception(tmp_path):
    events = [
        _failed("IFLOW_ORDER_OUT", "CPI", "2026-04-08T08:12:04",
                "HTTP401", "HTTP 401 Unauthorized", "G1"),
    ]
    _write_run(tmp_path, "RUN-X-1", events)
    fs = build_full_dashboard(str(tmp_path), focus_run="RUN-X-1")
    rows = fs["monitoring"]["recent_mpl"]
    assert len(rows) == 1
    row = rows[0]
    assert row["ts"] == "08-04-2026 08:12:04"
    assert row["exception"] == "HTTP401"
    assert row["iface"] == "IFLOW_ORDER_OUT"
    assert "_ts_sort" not in row  # internal sort key must not leak


def test_recent_mpl_is_newest_first(tmp_path):
    events = [
        _failed("IFLOW_A", "CPI", "2026-04-06T19:45:00", "HTTP404", "old", "G1"),
        _failed("IFLOW_B", "CPI", "2026-04-08T08:12:00", "HTTP401", "new", "G2"),
        _failed("IFLOW_C", "CPI", "2026-04-06T20:01:00", "SAX", "mid", "G3"),
    ]
    _write_run(tmp_path, "RUN-X-2", events)
    fs = build_full_dashboard(str(tmp_path), focus_run="RUN-X-2")
    rows = fs["monitoring"]["recent_mpl"]
    assert [r["iface"] for r in rows] == ["IFLOW_B", "IFLOW_C", "IFLOW_A"]


def test_recent_mpl_shows_all_in_window(tmp_path):
    # 24-h view: all failed messages are shown (scrollable), not capped at 5.
    cpi = [
        _failed(f"IFLOW_{i}", "CPI", f"2026-04-06T19:{40 + i}:00",
                f"HTTP40{i % 3}", f"err {i}", f"G{i}")
        for i in range(7)
    ]
    s4 = [_failed("IDOC_INBOUND", "S4D", "2026-04-07T10:00:00",
                  "IDOC_STATUS_51", "IDoc 51 application error", "DUMP1")]
    _write_run(tmp_path, "RUN-X-3", cpi + s4)
    fs = build_full_dashboard(str(tmp_path), focus_run="RUN-X-3")
    rows = fs["monitoring"]["recent_mpl"]
    cpi_rows = [r for r in rows if r["sap_sid"] == "CPI"]
    s4_rows = [r for r in rows if r["sap_sid"] == "S4D"]
    assert len(cpi_rows) == 7  # all shown (no 5-cap)
    assert len(s4_rows) == 1
    assert cpi_rows[0]["ts"] == "06-04-2026 19:46:00"  # newest first, new format


def test_completed_events_are_excluded(tmp_path):
    events = [
        _failed("IFLOW_OK_PATTERN", "CPI", "2026-04-08T08:00:00",
                "HTTP401", "failed one", "G1"),
        {
            "object_name": "IFLOW_DONE", "sap_sid": "CPI",
            "raw": {"MessageGuid": "G2", "Status": "COMPLETED",
                    "IntegrationFlowName": "IFLOW_DONE",
                    "LogEnd": "2026-04-08T08:30:00", "ErrorText": ""},
        },
    ]
    _write_run(tmp_path, "RUN-X-4", events)
    fs = build_full_dashboard(str(tmp_path), focus_run="RUN-X-4")
    rows = fs["monitoring"]["recent_mpl"]
    assert len(rows) == 1
    assert rows[0]["iface"] == "IFLOW_OK_PATTERN"


def test_recent_mpl_prefers_live_distinct_iflows(tmp_path, monkeypatch):
    """v15.9: when the live CPI query returns rows, the panel shows those (5
    recent errors from distinct iFlows in SAP CI) and ignores the runs view."""
    live = [
        {"guid": "L1", "iface": "IF_LIVE_A", "exception": "HTTP500", "err": "boom",
         "status": "FAILED", "sap_sid": "CPI", "ts": "2026-07-07 10:00"},
        {"guid": "L2", "iface": "IF_LIVE_B", "exception": "SAX", "err": "bad xml",
         "status": "FAILED", "sap_sid": "CPI", "ts": "2026-07-07 09:00"},
    ]
    monkeypatch.setattr(ds, "_live_recent_failed", lambda *a, **k: list(live))
    _write_run(tmp_path, "RUN-LIVE", [
        _failed("IF_RUN", "CPI", "2026-04-06T19:40:00", "HTTP404", "old", "G9"),
    ])
    fs = build_full_dashboard(str(tmp_path), focus_run="RUN-LIVE")
    rows = fs["monitoring"]["recent_mpl"]
    assert [r["iface"] for r in rows] == ["IF_LIVE_A", "IF_LIVE_B"]  # live wins


def test_recent_mpl_fallback_shows_all_occurrences(tmp_path):
    """Fallback (no live): every FAILED message in the window is shown (deduped
    by MessageGuid), newest first — so the same iFlow can appear more than once."""
    _write_run(tmp_path, "RUN-DI", [
        _failed("IFLOW_SYNC", "CPI", "2026-04-06T19:45:00", "HTTP404", "a", "G1"),
        _failed("IFLOW_SYNC", "CPI", "2026-04-06T20:01:00", "SAX", "b", "G2"),  # same iFlow, later
        _failed("IFLOW_ORDER", "CPI", "2026-04-08T08:12:00", "HTTP401", "c", "G3"),
    ])
    fs = build_full_dashboard(str(tmp_path), focus_run="RUN-DI")
    rows = fs["monitoring"]["recent_mpl"]
    # all 3 messages, newest first; IFLOW_SYNC appears twice (G2 then G1)
    assert [r["iface"] for r in rows] == ["IFLOW_ORDER", "IFLOW_SYNC", "IFLOW_SYNC"]
    assert [r["guid"] for r in rows] == ["G3", "G2", "G1"]


def test_recent_mpl_aggregates_across_runs_and_dedupes(tmp_path):
    """v15.9: the panel aggregates FAILED events across ALL runs (not just the
    focused one) and dedupes by MessageGuid, so it always shows the latest real
    errors per system even when the focused run had few."""
    _write_run(tmp_path, "RUN-A", [
        _failed("IFLOW_A", "CPI", "2026-04-06T19:40:00", "HTTP404", "old", "G1"),
    ])
    _write_run(tmp_path, "RUN-B", [
        _failed("IFLOW_B", "CPI", "2026-04-08T20:00:00", "HTTP401", "new", "G2"),
        _failed("IFLOW_A", "CPI", "2026-04-06T19:40:00", "HTTP404", "old", "G1"),  # dup guid
    ])
    fs = build_full_dashboard(str(tmp_path), focus_run="RUN-B")
    rows = fs["monitoring"]["recent_mpl"]
    # G1 deduped -> two distinct failures, newest first
    assert [r["iface"] for r in rows] == ["IFLOW_B", "IFLOW_A"]
    assert sum(1 for r in rows if r["guid"] == "G1") == 1


def test_iface_prefers_actual_iflow_over_object_name(tmp_path):
    """v15.8: the table shows the real iFlow-interface, not the normalized
    object_name. When the two differ, IntegrationFlowName wins."""
    events = [{
        "object_name": "CPI_HTTP_401",  # normalized pattern
        "sap_sid": "CPI",
        "raw": {"MessageGuid": "G1", "Status": "FAILED",
                "IntegrationFlowName": "IFLOW_ORDER_OUT",  # actual iFlow
                "LogEnd": "2026-04-08T08:12:00", "exception": "HTTP401",
                "ErrorText": "HTTP 401 Unauthorized"},
    }]
    _write_run(tmp_path, "RUN-X-IFLOW", events)
    fs = build_full_dashboard(str(tmp_path), focus_run="RUN-X-IFLOW")
    rows = fs["monitoring"]["recent_mpl"]
    assert rows[0]["iface"] == "IFLOW_ORDER_OUT"  # not CPI_HTTP_401
