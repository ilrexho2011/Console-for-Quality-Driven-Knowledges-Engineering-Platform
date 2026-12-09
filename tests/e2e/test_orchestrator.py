"""End-to-end tests — the full pipeline orchestrator."""

import json
import os
from pathlib import Path
import pytest

from orchestrator.full_pipeline import run_full_pipeline, PipelineOptions
from orchestrator.run_state import ExitCode, PipelineRun
from orchestrator.platform_registry import resolve, enabled_platforms

FIX = os.path.join(os.path.dirname(__file__), "..", "fixtures")
CPI = os.path.join(FIX, "cpi", "mpl_sample.json")
IDOC64 = os.path.join(FIX, "s4h", "idoc", "status_64.json")


def _opts(source, **kw):
    return PipelineOptions(platform=kw.pop("platform", "cpi"), source=source, **kw)


def test_pipeline_runs_all_stages_with_same_run_id(tmp_path):
    rc, stages = run_full_pipeline(_opts(CPI, promote=True), str(tmp_path), run_id="R1")
    assert rc == ExitCode.OK
    run = PipelineRun.load("R1", str(tmp_path))
    assert run.status == "PROMOTED"
    assert all(k in stages for k in ("monitor", "generate", "benchmark", "promote"))


def test_pipeline_stops_after_failed_benchmark(tmp_path):
    rc, stages = run_full_pipeline(
        _opts(CPI, promote=True, threshold=99, stop_on_benchmark_failure=True),
        str(tmp_path), run_id="R2")
    assert rc == ExitCode.BENCHMARK_FAILED
    assert stages["promote"]["status"] == "NOT_ATTEMPTED"


def test_pipeline_never_promotes_failed_benchmark(tmp_path):
    rc, stages = run_full_pipeline(
        _opts(CPI, promote=True, threshold=99, stop_on_benchmark_failure=False),
        str(tmp_path), run_id="R3")
    assert rc == ExitCode.BENCHMARK_FAILED
    assert stages["promote"]["status"] in ("BLOCKED", "NOT_ATTEMPTED")
    run = PipelineRun.load("R3", str(tmp_path))
    assert run.status != "PROMOTED"


def test_pipeline_completes_when_no_candidates_exist(tmp_path):
    rc, stages = run_full_pipeline(
        _opts(IDOC64, platform="s4h", promote=True), str(tmp_path), run_id="R4")
    assert rc == ExitCode.OK
    assert stages["benchmark"]["status"] == "SKIPPED"
    assert stages["promote"]["status"] == "SKIPPED"
    assert PipelineRun.load("R4", str(tmp_path)).status == "GENERATED_NO_CANDIDATES"


def test_pipeline_persists_state_after_each_stage(tmp_path):
    run_full_pipeline(_opts(CPI, promote=True), str(tmp_path), run_id="R5")
    run = PipelineRun.load("R5", str(tmp_path))
    for stage in ("monitor", "generate", "benchmark", "promote"):
        assert run.stages[stage]["status"] in ("COMPLETED", "BLOCKED")


def test_pipeline_writes_summary(tmp_path):
    run_full_pipeline(_opts(CPI, promote=True), str(tmp_path), run_id="R6")
    summary = json.loads((Path(tmp_path) / "R6" / "pipeline-summary.json").read_text())
    assert summary["run_id"] == "R6"
    assert summary["status"] == "COMPLETED"
    assert summary["exit_code"] == 0
    assert "stages" in summary


def test_pipeline_resume_skips_completed_stages(tmp_path):
    # run monitor+generate only by stopping at benchmark failure with high threshold... 
    # instead: full run, then resume should skip everything
    run_full_pipeline(_opts(CPI, promote=True), str(tmp_path), run_id="R7")
    rc, stages = run_full_pipeline(
        PipelineOptions(platform="cpi", source=CPI, promote=True, resume=True),
        str(tmp_path), run_id="R7")
    assert rc == ExitCode.OK
    assert "SKIPPED_RESUME" in stages["monitor"]["status"]


def test_platform_all_uses_enabled_registry():
    assert resolve("all") == enabled_platforms()
    assert resolve("cpi,pipo") == ["CPI", "PIPO"]
    assert resolve("bogus") == []  # unknown dropped, never CPI default


def test_pipeline_failure_does_not_destroy_previous_outputs(tmp_path):
    # benchmark failure must leave monitor.json and documents intact
    run_full_pipeline(
        _opts(CPI, promote=True, threshold=99), str(tmp_path), run_id="R8")
    run_dir = Path(tmp_path) / "R8"
    assert (run_dir / "monitor.json").exists()
    assert (run_dir / "knowledge").exists()
    assert any((run_dir / "knowledge" / "RB").glob("*.md"))


def test_promotion_is_idempotent(tmp_path):
    run_full_pipeline(_opts(CPI, promote=True), str(tmp_path), run_id="R9")
    run = PipelineRun.load("R9", str(tmp_path))
    docs_before = sorted((Path(tmp_path) / "R9" / "knowledge" / "RB").glob("*.md"))
    # resume promote: should not duplicate
    run_full_pipeline(PipelineOptions(platform="cpi", source=CPI, promote=True, resume=True),
                      str(tmp_path), run_id="R9")
    docs_after = sorted((Path(tmp_path) / "R9" / "knowledge" / "RB").glob("*.md"))
    assert docs_before == docs_after


def test_pipeline_without_promote_does_not_promote(tmp_path):
    rc, stages = run_full_pipeline(_opts(CPI, promote=False), str(tmp_path), run_id="R10")
    assert rc == ExitCode.OK
    assert stages["promote"]["status"] == "NOT_REQUESTED"
    assert PipelineRun.load("R10", str(tmp_path)).status == "BENCHMARKED"


def test_orchestrator_has_no_platform_branching():
    from pathlib import Path
    for f in ("full_pipeline.py", "handlers.py", "cli.py"):
        src = Path("orchestrator") / f
        text = src.read_text(encoding="utf-8")
        assert "if platform ==" not in text, f"{f} has platform branching"
        assert 'platform == "S4H"' not in text
        assert 'platform == "CPI"' not in text


def test_propagates_benchmark_exit_code(tmp_path):
    from orchestrator.run_state import ExitCode
    rc, _ = run_full_pipeline(_opts(CPI, promote=True, threshold=99), str(tmp_path), run_id="RC1")
    assert rc == ExitCode.BENCHMARK_FAILED  # 50


def test_summary_written_on_technical_failure(tmp_path):
    from orchestrator.run_state import ExitCode
    import json
    rc, _ = run_full_pipeline(_opts("/no/such.json", promote=True), str(tmp_path), run_id="RC2")
    assert rc == ExitCode.MISSING_INPUT  # 10
    summary = json.loads((Path(tmp_path) / "RC2" / "pipeline-summary.json").read_text())
    assert summary["status"] == "FAILED"
