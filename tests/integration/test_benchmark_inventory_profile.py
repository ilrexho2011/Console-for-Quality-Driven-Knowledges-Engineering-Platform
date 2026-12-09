"""Integration tests — adapted Benchmark profile + auto query-set for inventory.

Covers:
  - interface_inventory docs get an auto query-set (design + operational +
    negative), so retrieval metrics are populated;
  - an inventory-only package is scored with the adapted profile
    (Policy25/BM2520/Chunk15/RetPrec20/RetRec15/Cit5), Faithfulness N/A;
  - a KB-RB (or mixed) package keeps the standard 7-category profile unchanged.
"""

import json

import pytest

from orchestrator.run_state import PipelineRun
from orchestrator.handlers import inventory_handler
from platform_a.generators.error_artifacts import ErrorRecord, generate_pair
from platform_b.benchmark.orchestrator import (
    run_benchmark, INVENTORY_WEIGHTS, WEIGHTS, _detect_profile, clamp,
)
from platform_b.benchmark.normalize import parse_markdown
from platform_b.benchmark.query_set import build_query_set, queries_for_inventory


def _event(flow, status, guid, ts, err=""):
    raw = {"source_platform": "CPI", "IntegrationFlowName": flow, "MessageGuid": guid,
           "Status": status, "LogEnd": ts, "LogStart": ts, "Sender": "S", "Receiver": "R"}
    if err:
        raw["ErrorText"] = err
    return {"raw": raw, "source_platform": "CPI", "object_name": "", "taxonomy": ""}


@pytest.fixture
def inventory_package(tmp_path):
    root = tmp_path / "runs"
    run = PipelineRun.create("RUN-444-20260708", str(root))
    events = []
    for i, flow in enumerate(["IR23_IF00_Call_APIM_with_accessControl",
                              "IF_Customer_Sync", "IF_Invoice_Out"]):
        events += [
            _event(flow, "FAILED", f"G{i}a", f"2026-06-13T18:3{i}:22Z",
                   f"HTTP 429 SpikeArrest POLICY_SIDE on {flow}"),
            _event(flow, "COMPLETED", f"G{i}b", f"2026-06-13T18:3{i}:07Z"),
        ]
    (run.run_dir / "monitor.json").write_text(
        json.dumps({"run_id": run.run_id, "events": events}), encoding="utf-8")
    inventory_handler(run, version="v1", runs_root=str(root))
    return run.run_dir / "knowledge" / "DOC"


def test_detect_profile():
    assert _detect_profile([]) == "standard"
    class D:
        def __init__(self, t): self._t = t
        @property
        def document_type(self): return self._t
    assert _detect_profile([D("interface_inventory"), D("interface_inventory")]) == "interface_inventory"
    assert _detect_profile([D("interface_inventory"), D("runbook")]) == "standard"


def test_inventory_docs_get_query_set(inventory_package):
    docs = [parse_markdown(str(p)) for p in inventory_package.glob("*.md")]
    assert docs and all(d.document_type == "interface_inventory" for d in docs)
    per_doc = queries_for_inventory(docs[0])
    kinds = {q.kind for q in per_doc}
    assert {"design", "operational", "negative"} <= kinds
    assert len([q for q in per_doc if not q.is_negative]) >= 3
    qs = build_query_set(docs)
    assert len(qs) >= 3 * len(docs)


def test_inventory_package_uses_adapted_profile(inventory_package):
    r = run_benchmark(str(inventory_package), package_id="inv")
    assert r["profile"] == "interface_inventory"
    assert "faithfulness" not in r["category_scores"]
    assert r["faithfulness_status"].startswith("N/A")
    # overall equals the adapted weighted sum
    exp = clamp(sum(INVENTORY_WEIGHTS[k] * r["category_scores"][k] for k in INVENTORY_WEIGHTS))
    assert r["overall_score"] == exp
    # retrieval is actually exercised (queries evaluated > 0)
    assert r["retrieval_metrics"]["evaluated_queries"] > 0


def test_kbrb_package_keeps_standard_profile(tmp_path):
    d = tmp_path / "kn"
    d.mkdir()
    rec = ErrorRecord(
        customer_id="RCMO", system_id="CPI-RCMO", sap_sid="CPI",
        object_name="CPI_HTTP_404", title="HTTP 404 on receiver", priority="P2",
        error_pattern="HTTP | STATUS | ERROR | 404",
        symptom="the call failed with HTTP 404", root_cause="endpoint path wrong",
        fix_steps="Check the receiver endpoint. Correct the path. Replay one message.",
        interface_name="IF_X", integration_flow_id="IF_X",
        evidence=["2026-06-13 | MessageGuid G | Error: HTTP 404"])
    kb, rb = generate_pair(rec, number=1)
    (d / kb.filename).write_text(kb.render(), encoding="utf-8")
    (d / rb.filename).write_text(rb.render(), encoding="utf-8")
    r = run_benchmark(str(d), package_id="kbrb")
    assert r["profile"] == "standard"
    assert "faithfulness" in r["category_scores"]
    exp = clamp(sum(WEIGHTS[k] * r["category_scores"][k] for k in WEIGHTS))
    assert r["overall_score"] == exp
