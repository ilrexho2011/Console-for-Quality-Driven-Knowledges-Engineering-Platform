"""Integration tests — benchmark and promotion quality gate."""

from pathlib import Path
import pytest

from platform_b.benchmark.orchestrator import run_benchmark
from platform_b.feedback.corrective_feedback import build_feedback


def _weak_pkg(tmp_path):
    d = tmp_path / "knowledge" / "RB"
    d.mkdir(parents=True)
    (d / "RB_RCMO_CPI_BROKEN_P2_v1.md").write_text(
        '# broken\n\nenvironment: "demo"\ncustomer_id: "RCMO"\nartifact_type: "runbook"\n'
        'document_type: "runbook"\nobject_name: "CPI_BROKEN"\npriority: "P2"\nversion: "v1"\n\n'
        "RUNBOOK ID\nRB-P2-0001\n\n## 1. PURPOSE\nMissing most required sections.\n",
        encoding="utf-8")
    return tmp_path / "knowledge"


def test_document_below_threshold_cannot_be_promoted(tmp_path):
    pkg = _weak_pkg(tmp_path)
    bench = run_benchmark(str(pkg), package_id="weak")
    fb = build_feedback(bench, threshold=80)
    assert fb["promotion_decision"] == "hold_for_remediation"
    assert fb["failing_document_count"] >= 1


def test_good_package_is_promoted(mpl_fixture_path, tmp_path):
    from platform_a.connectors.local_mpl import LocalMPLSource
    from platform_a.generators.manager import GenerationManager, DuplicatePolicy
    from platform_a.generators.pair_builder import build_pairs_from_source
    out = tmp_path / "out"
    mgr = GenerationManager(out_root=out,
        duplicate_policy_by_type={"runbook": DuplicatePolicy.BLOCK, "kedb": DuplicatePolicy.BLOCK})
    build_pairs_from_source(LocalMPLSource(mpl_fixture_path), "RCMO", "CPI-RCMO", "CPI", mgr)
    bench = run_benchmark(str(out / "knowledge"), package_id="good")
    fb = build_feedback(bench, threshold=80)
    assert fb["promotion_decision"] == "promote"


def test_failed_benchmark_does_not_create_package(tmp_path):
    from orchestrator.pipeline import run_pipeline
    import json
    src = tmp_path / "bad.json"
    src.write_text(json.dumps({"d": {"results": [
        {"MessageGuid": "g1", "Status": "FAILED", "IntegrationFlowName": "", "ErrorText": ""}
    ]}}), encoding="utf-8")
    # force a high threshold so benchmark fails
    res = run_pipeline("cpi", str(src), str(tmp_path / "out"), promote=True, threshold=99)
    assert res.benchmark.passed is False
    assert res.package_created is False
