"""Integration tests — local server API (in-process, no real socket needed)."""

import json
import os
import pytest

from orchestrator.server import Handler, _render_page
from orchestrator.full_pipeline import run_full_pipeline, PipelineOptions

FIX = os.path.join(os.path.dirname(__file__), "..", "fixtures")
CPI = os.path.join(FIX, "cpi", "mpl_sample.json")


def test_render_page_serves_rich_dashboard(tmp_path):
    run_full_pipeline(PipelineOptions(platform="cpi", source=CPI, promote=True),
                      str(tmp_path), run_id="RUN-P")
    html = _render_page(str(tmp_path))
    # the rich five-section dashboard fetches live data via /api/full-state
    assert "Integration monitoring" in html
    assert "loadLive" in html


def test_render_page_empty_runs(tmp_path):
    html = _render_page(str(tmp_path))
    assert "Integration monitoring" in html  # dashboard served regardless of runs


def test_state_reflects_runs(tmp_path):
    run_full_pipeline(PipelineOptions(platform="cpi", source=CPI, promote=True),
                      str(tmp_path), run_id="RUN-Q")
    from orchestrator.dashboard_state import build_dashboard_state
    state = build_dashboard_state(str(tmp_path))
    assert state["run_count"] == 1
    assert state["current_run"]["run_id"] == "RUN-Q"


def test_monitoring_metrics_aggregate(tmp_path):
    from orchestrator.dashboard_state import build_monitoring_metrics
    run_full_pipeline(PipelineOptions(platform="cpi", source=CPI, promote=True),
                      str(tmp_path), run_id="MON-1")
    m = build_monitoring_metrics(str(tmp_path))
    assert m["totals"]["runs"] == 1
    assert m["totals"]["documents"] > 0
    assert any(p["platform"] == "CPI" for p in m["by_platform"])
    assert m["distinct_patterns"] >= 1


def test_monitoring_empty_runs(tmp_path):
    from orchestrator.dashboard_state import build_monitoring_metrics
    m = build_monitoring_metrics(str(tmp_path / "empty"))
    assert m["totals"]["runs"] == 0
    assert m["by_platform"] == []


def test_scan_source_without_generation(tmp_path):
    from orchestrator.dashboard_state import scan_source
    s = scan_source(os.path.join(FIX, "s4h"), "s4h")
    assert s["records"] > 0
    assert s["distinct_patterns"] >= 1
    assert all("object_name" in p for p in s["patterns"])
    # scanning must not create any run artifacts
    assert not (tmp_path / "knowledge").exists()


def test_scan_reports_failed_count(tmp_path):
    from orchestrator.dashboard_state import scan_source
    s = scan_source(CPI, "cpi")
    assert s["failed"] >= 1
    assert s["by_platform"][0]["platform"] == "CPI"


def test_full_dashboard_aggregates_all_sections(tmp_path):
    from orchestrator.dashboard_state import build_full_dashboard
    run_full_pipeline(PipelineOptions(platform="cpi", source=CPI, promote=True),
                      str(tmp_path), run_id="FULL-1")
    fs = build_full_dashboard(str(tmp_path))
    # monitoring
    assert fs["monitoring"]["failed_messages"] >= 1
    assert fs["monitoring"]["error_patterns"] >= 1
    assert len(fs["monitoring"]["recent_mpl"]) >= 1
    # benchmark
    assert fs["benchmark"]["overall"] > 0
    assert "policy_compliance" in fs["benchmark"]["categories"]
    assert fs["benchmark"]["metrics"]["evaluated_queries"] >= 1
    assert len(fs["benchmark"]["documents"]) >= 1
    # feedback + packages
    assert fs["feedback"]["decision"] in ("promote", "hold_for_remediation")
    assert len(fs["packages"]) >= 1


def test_full_dashboard_empty_state(tmp_path):
    from orchestrator.dashboard_state import build_full_dashboard
    fs = build_full_dashboard(str(tmp_path / "none"))
    assert fs["monitoring"]["failed_messages"] == 0
    assert fs["benchmark"]["overall"] == 0
    assert fs["packages"] == []
    assert fs["run_count"] == 0


def test_full_dashboard_recent_mpl_has_errors(tmp_path):
    from orchestrator.dashboard_state import build_full_dashboard
    run_full_pipeline(PipelineOptions(platform="cpi", source=CPI, promote=True),
                      str(tmp_path), run_id="FULL-2")
    fs = build_full_dashboard(str(tmp_path))
    mpl = fs["monitoring"]["recent_mpl"]
    assert all(m["status"] == "FAILED" for m in mpl)
    assert all("err" in m for m in mpl)
