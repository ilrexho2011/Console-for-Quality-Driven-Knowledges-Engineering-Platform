"""Integration tests — isolated CLI commands, run state, exit codes."""

import json
import os
from pathlib import Path
import pytest

from orchestrator.cli import main
from orchestrator.run_state import ExitCode, PipelineRun

FIX = os.path.join(os.path.dirname(__file__), "..", "fixtures")
RID = "RUN-TEST-001"


def _runs(tmp_path):
    return str(tmp_path / "runs")


def test_monitor_creates_run_and_state(tmp_path):
    rc = main(["--runs-root", _runs(tmp_path), "monitor", "--run-id", RID,
               "--platform", "cpi", "--source", os.path.join(FIX, "cpi", "mpl_sample.json")])
    assert rc == ExitCode.OK
    run = PipelineRun.load(RID, _runs(tmp_path))
    assert run.status == "MONITORED"
    assert (run.run_dir / "monitor.json").exists()


def test_full_sequence_through_promote(tmp_path):
    runs = _runs(tmp_path)
    assert main(["--runs-root", runs, "monitor", "--run-id", RID, "--platform", "cpi",
                 "--source", os.path.join(FIX, "cpi", "mpl_sample.json")]) == ExitCode.OK
    assert main(["--runs-root", runs, "generate", "--run-id", RID]) == ExitCode.OK
    assert main(["--runs-root", runs, "benchmark", "--run-id", RID, "--threshold", "80"]) == ExitCode.OK
    assert main(["--runs-root", runs, "promote", "--run-id", RID, "--threshold", "80"]) == ExitCode.OK
    run = PipelineRun.load(RID, runs)
    assert run.status == "PROMOTED"
    for f in ("monitor.json", "generation.json", "benchmark.json", "promotion.json"):
        assert (run.run_dir / f).exists()


def test_generate_before_monitor_is_illegal_state(tmp_path):
    runs = _runs(tmp_path)
    PipelineRun.create(RID, runs)  # CREATED, not MONITORED
    rc = main(["--runs-root", runs, "generate", "--run-id", RID])
    assert rc == ExitCode.ILLEGAL_STATE


def test_benchmark_without_run_is_missing_input(tmp_path):
    rc = main(["--runs-root", _runs(tmp_path), "benchmark", "--run-id", "NOPE"])
    assert rc == ExitCode.MISSING_INPUT


def test_monitor_missing_source(tmp_path):
    rc = main(["--runs-root", _runs(tmp_path), "monitor", "--run-id", RID,
               "--platform", "cpi", "--source", "/does/not/exist.json"])
    assert rc == ExitCode.MISSING_INPUT


def test_monitor_is_idempotent(tmp_path):
    runs = _runs(tmp_path)
    args = ["--runs-root", runs, "monitor", "--run-id", RID, "--platform", "cpi",
            "--source", os.path.join(FIX, "cpi", "mpl_sample.json")]
    assert main(args) == ExitCode.OK
    assert main(args) == ExitCode.OK  # re-run allowed
    run = PipelineRun.load(RID, runs)
    assert run.status == "MONITORED"


def test_no_candidates_is_success_not_failure(tmp_path):
    # an all-non-error source (IDoc 64) -> COMPLETED_NO_CANDIDATES, exit 0
    runs = _runs(tmp_path)
    assert main(["--runs-root", runs, "monitor", "--run-id", RID, "--platform", "s4h",
                 "--source", os.path.join(FIX, "s4h", "idoc", "status_64.json")]) == ExitCode.OK
    rc = main(["--runs-root", runs, "generate", "--run-id", RID])
    assert rc == ExitCode.OK  # not GENERATION_FAILED
    run = PipelineRun.load(RID, runs)
    assert run.status == "GENERATED_NO_CANDIDATES"
    gen = json.loads((run.run_dir / "generation.json").read_text())
    assert gen["status"] == "COMPLETED_NO_CANDIDATES"
    assert gen["eligible_count"] == 0
    assert gen["ineligible_count"] >= 1


def test_benchmark_failure_blocks_with_exit_50(tmp_path):
    runs = _runs(tmp_path)
    main(["--runs-root", runs, "monitor", "--run-id", RID, "--platform", "cpi",
          "--source", os.path.join(FIX, "cpi", "mpl_sample.json")])
    main(["--runs-root", runs, "generate", "--run-id", RID])
    rc = main(["--runs-root", runs, "benchmark", "--run-id", RID, "--threshold", "99"])
    assert rc == ExitCode.BENCHMARK_FAILED
    assert PipelineRun.load(RID, runs).status == "BENCHMARK_FAILED"


def test_cli_has_no_platform_branching():
    # the canonical contract: cli source must not contain `if platform ==`
    src = Path("orchestrator/cli.py").read_text(encoding="utf-8")
    assert "if platform ==" not in src
    assert 'platform == "S4H"' not in src
