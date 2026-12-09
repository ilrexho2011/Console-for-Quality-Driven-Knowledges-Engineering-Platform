"""Integration tests — dashboard state aggregation from real PipelineRuns."""

import os
import pytest

from orchestrator.full_pipeline import run_full_pipeline, PipelineOptions
from orchestrator.dashboard_state import build_dashboard_state, build_run_card
from pathlib import Path

FIX = os.path.join(os.path.dirname(__file__), "..", "fixtures")
CPI = os.path.join(FIX, "cpi", "mpl_sample.json")
IDOC64 = os.path.join(FIX, "s4h", "idoc", "status_64.json")


def _seed(tmp_path):
    run_full_pipeline(PipelineOptions(platform="cpi", source=CPI, promote=True),
                      str(tmp_path), run_id="RUN-A")
    run_full_pipeline(PipelineOptions(platform="cpi", source=CPI, promote=True, threshold=99),
                      str(tmp_path), run_id="RUN-B")
    run_full_pipeline(PipelineOptions(platform="s4h", source=IDOC64, promote=True),
                      str(tmp_path), run_id="RUN-C")


def test_dashboard_state_collects_all_runs(tmp_path):
    _seed(tmp_path)
    state = build_dashboard_state(str(tmp_path))
    assert state["run_count"] == 3
    ids = {r["run_id"] for r in state["runs"]}
    assert ids == {"RUN-A", "RUN-B", "RUN-C"}


def test_current_run_is_most_recent(tmp_path):
    _seed(tmp_path)
    state = build_dashboard_state(str(tmp_path))
    assert state["current_run"] is not None
    assert len(state["previous_runs"]) == 2


def test_run_card_has_lifecycle_stages(tmp_path):
    _seed(tmp_path)
    card = build_run_card(Path(tmp_path) / "RUN-A")
    stage_names = [s["stage"] for s in card["stages"]]
    assert stage_names == ["monitor", "generate", "benchmark", "promote"]
    assert card["status"] == "COMPLETED"
    assert card["duration_seconds"] is not None


def test_promoted_run_cannot_resume(tmp_path):
    _seed(tmp_path)
    card = build_run_card(Path(tmp_path) / "RUN-A")
    assert card["can_resume"] is False
    assert card["can_retry_failed"] is False


def test_failed_benchmark_run_can_retry(tmp_path):
    _seed(tmp_path)
    card = build_run_card(Path(tmp_path) / "RUN-B")
    assert card["status"] == "STOPPED_BY_POLICY"
    assert card["can_retry_failed"] is True
    assert card["benchmark"]["overall_score"] is not None


def test_no_candidate_run_has_no_documents(tmp_path):
    _seed(tmp_path)
    card = build_run_card(Path(tmp_path) / "RUN-C")
    assert card["document_count"] == 0
    assert card["eligibility"]["eligible"] == 0
    assert card["eligibility"]["ineligible"] >= 1


def test_eligibility_reasons_surfaced(tmp_path):
    _seed(tmp_path)
    card = build_run_card(Path(tmp_path) / "RUN-C")
    assert "NON_ERROR_STATUS" in card["eligibility"]["reasons"]


def test_documents_listed_for_promoted_run(tmp_path):
    _seed(tmp_path)
    card = build_run_card(Path(tmp_path) / "RUN-A")
    assert card["document_count"] > 0
    types = {d["type"] for d in card["documents"]}
    assert types == {"RB", "KB"}


def test_empty_runs_root(tmp_path):
    state = build_dashboard_state(str(tmp_path / "nonexistent"))
    assert state["run_count"] == 0
    assert state["current_run"] is None
