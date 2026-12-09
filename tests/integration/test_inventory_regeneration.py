"""Integration tests — inventory-aware Apply/Regenerate (Increment 6).

An interface_inventory doc is REBUILT from CPIView + MPL (Sections 4/5 refreshed),
not text-patched. Covers:
  - regenerate_inventory_document honors new (v++) and same version;
  - the rebuilt doc keeps P3, refreshes Section 5 from the run's MPL, and adds a
    regeneration provenance footer;
  - regenerate_document and apply_corrective_feedback delegate to the inventory
    path for interface_inventory docs.
"""

import json

import pytest

from orchestrator.run_state import PipelineRun
from orchestrator.handlers import inventory_handler
from platform_a.generators.inventory_regen import (
    regenerate_inventory_document, is_interface_inventory,
)
from platform_a.generators.regenerate import regenerate_document
from platform_a.generators.corrective_apply import apply_corrective_feedback


def _event(flow, status, guid, ts, err=""):
    raw = {"source_platform": "CPI", "IntegrationFlowName": flow, "MessageGuid": guid,
           "Status": status, "LogEnd": ts, "LogStart": ts, "Sender": "S", "Receiver": "R"}
    if err:
        raw["ErrorText"] = err
    return {"raw": raw, "source_platform": "CPI", "object_name": "", "taxonomy": ""}


@pytest.fixture
def run_with_inventory(tmp_path):
    root = tmp_path / "runs"
    run = PipelineRun.create("RUN-220-20260708", str(root))
    flow = "IR23_IF00_Call_APIM_with_accessControl"
    events = [
        _event(flow, "FAILED", "G1", "2026-06-13T18:35:22Z", "HTTP 429 SpikeArrest POLICY_SIDE"),
        _event(flow, "FAILED", "G2", "2026-06-13T18:30:00Z", "HTTP 401 Unauthorized"),
        _event(flow, "COMPLETED", "G3", "2026-06-13T18:31:07Z"),
    ]
    (run.run_dir / "monitor.json").write_text(
        json.dumps({"run_id": run.run_id, "events": events}), encoding="utf-8")
    inventory_handler(run, version="v1", runs_root=str(root))
    src = next((run.run_dir / "knowledge" / "DOC").glob("*ACCESSCONTROL*.md"))
    return run, src


def test_is_interface_inventory(run_with_inventory):
    _, src = run_with_inventory
    assert is_interface_inventory(src.read_text(encoding="utf-8"))


def test_regenerate_new_version_refreshes_and_retains_prior(run_with_inventory):
    run, src = run_with_inventory
    res = regenerate_inventory_document(run.run_dir, src.name, {}, run_id=run.run_id, mode="new")
    assert res["new_file"].endswith("_v2.md")
    assert res["old_version"] == 1 and res["new_version"] == 2
    assert res["version_label"] == "Update v2"
    assert res["mpl_events"] == 3
    assert src.exists(), "prior version must be retained on new"
    text = (src.parent / res["new_file"]).read_text(encoding="utf-8")
    assert 'priority: "P3"' in text
    assert 'version: "v2"' in text
    assert "## 4. CORE EXPLANATION" in text and "## 5. OPERATIONAL RELEVANCE" in text
    assert "SpikeArrest" in text          # Section 5 refreshed from MPL
    assert "REGENERATION PROVENANCE" in text


def test_regenerate_same_version_keeps_filename(run_with_inventory):
    run, src = run_with_inventory
    res = regenerate_inventory_document(run.run_dir, src.name, {}, run_id=run.run_id, mode="same")
    assert res["new_file"] == src.name
    assert res["old_version"] == res["new_version"]
    assert res["version_label"].startswith("Remediated")


def test_regenerate_document_delegates_to_inventory(run_with_inventory):
    run, src = run_with_inventory
    res = regenerate_document(run.run_dir, src.name, {}, run_id=run.run_id, mode="new")
    assert res.get("mpl_events") == 3      # only the inventory path sets this
    assert res["status"] == "regenerated"


def test_apply_corrective_feedback_delegates_to_inventory(run_with_inventory):
    run, src = run_with_inventory
    res = apply_corrective_feedback(
        run.run_dir, src.name, {"fields_to_enrich": ["core_explanation.objects"]},
        run_id=run.run_id, mode="new")
    assert res.get("mpl_events") == 3
    assert res["status"] == "regenerated"
