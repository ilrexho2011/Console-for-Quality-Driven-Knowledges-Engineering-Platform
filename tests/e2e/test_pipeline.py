"""End-to-end pipeline test — the whole cycle on one fixture, one run_id."""

import pytest

from orchestrator.pipeline import run_pipeline, make_run_id


def test_complete_pipeline(mpl_fixture_path, tmp_path):
    result = run_pipeline(
        platform="cpi",
        source=mpl_fixture_path,
        out_root=str(tmp_path / "out"),
        promote=True,
        threshold=80,
    )
    assert result.monitor.failed == 4
    assert result.monitor.patterns == 3
    assert result.generation.kedb_count == 3
    assert result.generation.runbook_count == 3
    assert result.benchmark.passed is True
    assert result.promotion.decision == "promote"
    assert result.promotion.promoted_count == 6
    assert result.package_created is True


def test_run_id_propagates_through_stages(mpl_fixture_path, tmp_path):
    rid = make_run_id(seq=7)
    result = run_pipeline("cpi", mpl_fixture_path, str(tmp_path / "out"),
                          promote=True, run_id=rid)
    assert result.run_id == rid
    assert rid.startswith("RUN-007-") and len(rid.split("-")[-1]) == 8


def test_pipeline_without_promote_waits(mpl_fixture_path, tmp_path):
    result = run_pipeline("cpi", mpl_fixture_path, str(tmp_path / "out"),
                          promote=False, threshold=80)
    assert result.benchmark.passed is True
    assert result.promotion.status == "WAITING"
    assert result.package_created is False


def test_stop_on_benchmark_failure_blocks_promotion(mpl_fixture_path, tmp_path):
    result = run_pipeline("cpi", mpl_fixture_path, str(tmp_path / "out"),
                          promote=True, threshold=99, stop_on_benchmark_failure=True)
    assert result.benchmark.passed is False
    assert result.package_created is False
    assert result.promotion.status == "WAITING"
