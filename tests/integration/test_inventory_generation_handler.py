"""Integration tests — interface_inventory generation handler + server route.

Covers the Generation-screen "Generate interface_inventory_docs" flow:
  - one atomic interface_inventory doc per distinct iFlow in monitor.json;
  - written to knowledge/DOC via GenerationManager (P3 constant);
  - recorded in generation_inventory.json and the interface_inventory block on
    generation.json;
  - POST /api/runs/<id>/generate-inventory returns 200 (and 409 without input).
"""

import json

import pytest

from orchestrator.run_state import PipelineRun
from orchestrator.handlers import inventory_handler
from orchestrator import server


def _event(flow, status, guid, ts, err=""):
    raw = {"source_platform": "CPI", "IntegrationFlowName": flow,
           "MessageGuid": guid, "Status": status, "LogEnd": ts, "LogStart": ts,
           "Sender": "S", "Receiver": "R"}
    if err:
        raw["ErrorText"] = err
    return {"raw": raw, "source_platform": "CPI", "object_name": "", "taxonomy": ""}


@pytest.fixture
def run_with_monitor(tmp_path):
    root = tmp_path / "runs"
    run = PipelineRun.create("RUN-777-20260708", str(root))
    events = [
        _event("IR23_IF00_Call_APIM_with_accessControl", "FAILED", "G1",
               "2026-06-13T18:35:22Z", "HTTP 429 SpikeArrest POLICY_SIDE"),
        _event("IR23_IF00_Call_APIM_with_accessControl", "FAILED", "G2",
               "2026-06-13T18:30:00Z", "HTTP 401 Unauthorized"),
        _event("IR23_IF00_Call_APIM_with_accessControl", "COMPLETED", "G3",
               "2026-06-13T18:31:07Z"),
        _event("IF_Customer_Sync", "COMPLETED", "G4", "2026-06-13T10:00:00Z"),
    ]
    (run.run_dir / "monitor.json").write_text(
        json.dumps({"run_id": run.run_id, "events": events}), encoding="utf-8")
    return root, run


def test_handler_generates_one_doc_per_interface(run_with_monitor):
    root, run = run_with_monitor
    res = inventory_handler(run, version="v1", runs_root=str(root))
    assert res.status == "GENERATED"
    assert res.metrics["interfaces"] == 2
    assert res.metrics["documents_created"] == 2
    docs = sorted(p.name for p in (run.run_dir / "knowledge" / "DOC").glob("*.md"))
    assert len(docs) == 2
    assert all(name.endswith("_P3_v1.md") for name in docs)


def test_generation_json_gets_interface_inventory_block(run_with_monitor):
    root, run = run_with_monitor
    inventory_handler(run, version="v1", runs_root=str(root))
    gen = json.loads((run.run_dir / "generation.json").read_text())
    assert gen["interface_inventory"]["count"] == 2
    geni = json.loads((run.run_dir / "generation_inventory.json").read_text())
    assert geni["interfaces"] == 2
    assert {d["priority"] for d in geni["docs"]} == {"P3"}


def test_doc_carries_design_and_operational_sections(run_with_monitor):
    root, run = run_with_monitor
    inventory_handler(run, version="v1", runs_root=str(root))
    doc = next((run.run_dir / "knowledge" / "DOC").glob("*ACCESSCONTROL*.md"))
    text = doc.read_text()
    assert 'artifact_type: "interface_inventory"' in text
    assert 'priority: "P3"' in text
    assert "## 4. CORE EXPLANATION" in text
    assert "## 5. OPERATIONAL RELEVANCE" in text
    assert "FAILED evidence" in text
    assert "SpikeArrest" in text                 # literal MPL error preserved
    assert "Last runtime status" in text


def test_route_generate_inventory_ok(run_with_monitor):
    root, run = run_with_monitor
    resp = server.route_post(
        f"/api/runs/{run.run_id}/generate-inventory", {"version": "v1"}, str(root))
    assert resp.code == 200
    payload = json.loads(resp.body)
    assert payload["status"] == "GENERATED"


def test_route_generate_inventory_without_monitor_is_409(tmp_path):
    root = tmp_path / "runs"
    run = PipelineRun.create("RUN-776-20260708", str(root))
    resp = server.route_post(
        f"/api/runs/{run.run_id}/generate-inventory", {}, str(root))
    assert resp.code == 409
