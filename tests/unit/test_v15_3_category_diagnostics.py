"""Unit tests — v15.3 Benchmark "weak category cause & action" diagnostics.

Proposal 2: under the weighted category bars, the Benchmark tab explains which
categories scored low, why (cause), and what raises them (action). This is
read-only/advisory and must never rewrite a governed document.
"""

import json
from pathlib import Path

from platform_b.feedback.corrective_feedback import (
    CATEGORY_DIAGNOSTICS,
    build_category_diagnostics,
)


def _bench(category_scores: dict, documents: list[dict] | None = None) -> dict:
    return {
        "run_id": "RUN-T",
        "package_id": "PKG-T",
        "overall_score": 80,
        "category_scores": category_scores,
        "documents": documents or [],
    }


def test_no_weak_categories_returns_empty():
    diag = build_category_diagnostics(_bench({
        "policy_compliance": 100, "bm25_readiness": 90, "chunking_quality": 95,
    }), threshold=80)
    assert diag["weak_category_count"] == 0
    assert diag["weak_categories"] == []


def test_weak_category_is_flagged_with_label_weight_and_actions():
    diag = build_category_diagnostics(_bench({
        "policy_compliance": 100, "bm25_readiness": 65, "chunking_quality": 94,
    }), threshold=80)
    assert diag["weak_category_count"] == 1
    w = diag["weak_categories"][0]
    assert w["category"] == "bm25_readiness"
    assert w["label"] == "BM25 readiness"
    assert w["weight"] == 15
    assert w["score"] == 65
    assert w["actions"]  # non-empty grounded actions
    assert w["cause_summary"] == CATEGORY_DIAGNOSTICS["bm25_readiness"]["summary"]
    # advisory governance flags must be present
    assert w["regeneration_hint"]["do_not_rewrite_in_place"] is True


def test_observed_causes_are_aggregated_with_counts_and_severity():
    docs = [
        {"document_id": "KEDB-P1-1", "issues": [
            {"category": "bm25_readiness", "severity": "high",
             "message": "canonical phrase missing from title",
             "recommendation": "Repeat canonical phrase in title and key sections."},
        ]},
        {"document_id": "KEDB-P1-2", "issues": [
            {"category": "bm25_readiness", "severity": "high",
             "message": "canonical phrase missing from title",
             "recommendation": "Repeat canonical phrase in title and key sections."},
            {"category": "bm25_readiness", "severity": "medium",
             "message": "canonical phrase not repeated across sections",
             "recommendation": "Repeat canonical phrase in title and key sections."},
        ]},
    ]
    diag = build_category_diagnostics(
        _bench({"bm25_readiness": 45}, docs), threshold=80)
    w = diag["weak_categories"][0]
    assert w["affected_documents"] == 2
    causes = {c["cause"]: c for c in w["observed_causes"]}
    # the title-missing cause was seen in two documents
    assert causes["canonical phrase missing from title"]["document_count"] == 2
    assert causes["canonical phrase missing from title"]["severity"] == "high"
    # high severity is ordered before medium
    assert w["observed_causes"][0]["severity"] == "high"


def test_weak_categories_sorted_by_lowest_score_then_weight():
    diag = build_category_diagnostics(_bench({
        "policy_compliance": 50,       # score 50, weight 20
        "retrieval_precision": 50,     # score 50, weight 20
        "bm25_readiness": 70,          # score 70, weight 15
    }), threshold=80)
    scores = [w["score"] for w in diag["weak_categories"]]
    assert scores == sorted(scores)  # ascending by score
    assert diag["weak_categories"][-1]["category"] == "bm25_readiness"


def test_unknown_category_gets_generic_guidance():
    diag = build_category_diagnostics(_bench({"some_future_metric": 10}), threshold=80)
    w = diag["weak_categories"][0]
    assert w["actions"]  # generic fallback action present
    assert w["cause_summary"]


def test_endpoint_returns_diagnostics_for_saved_run(tmp_path):
    from orchestrator.server import route_get
    run = tmp_path / "RUN-EP-1"
    run.mkdir()
    run.joinpath("run.json").write_text(json.dumps({"run_id": "RUN-EP-1", "status": "BENCHMARKED"}))
    run.joinpath("benchmark.json").write_text(json.dumps({
        "category_scores": {"policy_compliance": 100, "bm25_readiness": 65, "chunking_quality": 94},
        "documents": [{"document_id": "KEDB-P1-1", "issues": [
            {"category": "bm25_readiness", "severity": "high",
             "message": "canonical phrase missing from title",
             "recommendation": "Repeat canonical phrase in title and key sections."}]}],
    }))
    resp = route_get("/api/runs/RUN-EP-1/category-diagnostics", {}, str(tmp_path))
    assert resp.code == 200
    body = json.loads(resp.body.decode())
    assert body["weak_category_count"] == 1
    assert body["weak_categories"][0]["category"] == "bm25_readiness"


def test_endpoint_404_for_missing_run(tmp_path):
    from orchestrator.server import route_get
    resp = route_get("/api/runs/NOPE/category-diagnostics", {}, str(tmp_path))
    assert resp.code == 404


def test_endpoint_409_when_not_benchmarked(tmp_path):
    from orchestrator.server import route_get
    run = tmp_path / "RUN-NB"
    run.mkdir()
    run.joinpath("run.json").write_text(json.dumps({"run_id": "RUN-NB", "status": "GENERATED"}))
    resp = route_get("/api/runs/RUN-NB/category-diagnostics", {}, str(tmp_path))
    assert resp.code == 409
