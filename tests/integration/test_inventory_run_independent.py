"""Integration tests — independent interface_inventory generation (INV-NNN).

interface_inventory is the foundational layer and must generate WITHOUT any prior
RUN/monitor.json. Covers:
  - INV-NNN-YYYYMMDD allocation (independent sequence);
  - generate_inventory_run from injected CPIView iflows + MPL, writing
    inventory_runs/INV-.../knowledge/DOC + inventory_manifest.json + design_index.json,
    with no runs/ folder involved;
  - load_inventory_index reads the latest INV-run;
  - KB-RB generation enriches from the INV index (design fallback + inventory_context).
"""

import tempfile
from pathlib import Path

import pytest

from platform_a.generators.inventory_run import (
    allocate_inventory_run_id, generate_inventory_run,
)
from platform_a.generators.inventory_index import load_inventory_index
from platform_a.generators.event_bridge import build_records_from_raw


class _FakeDC:
    def __init__(self, payload):
        self._p = payload

    def as_payload(self):
        return self._p


class _FakeProvider:
    def __init__(self, payload):
        self._p = payload

    def for_flow(self, flow):
        return _FakeDC(dict(self._p, iflow_name=flow))


class _FakeMPL:
    def __init__(self, status, ts, guid, err=""):
        self.status = status
        self.log_end = ts
        self.log_start = ts
        self.message_guid = guid
        self.integration_flow_name = "IR23_IF00_Call_APIM_with_accessControl"
        self.error_text = err
        self.custom_status = ""

    def evidence_line(self):
        return f"{self.log_end} | MessageGuid {self.message_guid}"


DESIGN = {
    "found": True, "package_id": "ExploreAPIM",
    "senders": [{"system": "SAP API Management", "adapter": "HTTPS"}],
    "receivers": [{"system": "restcountries", "adapter": "HTTP"}],
    "channels": [], "mappings": [{"name": "Req_to_APIM", "type": "MM"}],
    "content_modifiers": [{"name": "SetHeaders"}], "scripts": [], "routers": [],
    "other_steps": [], "source_flags": {},
}


def _fetch(flow):
    if flow == "IR23_IF00_Call_APIM_with_accessControl":
        return [_FakeMPL("FAILED", "2026-06-13T18:35:22Z", "A1", "HTTP 429 SpikeArrest"),
                _FakeMPL("COMPLETED", "2026-06-13T18:31:07Z", "A2")]
    return []


@pytest.fixture
def inv_root(tmp_path):
    root = tmp_path / "inventory_runs"
    summary = generate_inventory_run(
        str(root), sap_sid="CPI",
        iflows=[{"Name": "IR23_IF00_Call_APIM_with_accessControl", "PackageId": "ExploreAPIM"},
                {"Name": "IF_Customer_Sync", "PackageId": "Sales"}],
        design_provider=_FakeProvider(DESIGN), mpl_fetcher=_fetch, mpl_source_label="injected")
    return root, summary, tmp_path


def test_allocation_sequence(tmp_path):
    root = tmp_path / "inventory_runs"
    a = allocate_inventory_run_id(root)
    assert a.startswith("INV-001-")
    (root / a).mkdir(parents=True)
    b = allocate_inventory_run_id(root)
    assert b.startswith("INV-002-")


def test_generation_is_independent_of_runs(inv_root):
    root, summary, tmp = inv_root
    assert summary["status"] == "GENERATED"
    assert summary["documents_created"] == 2
    inv_dir = root / summary["inv_run_id"]
    docs = sorted(p.name for p in (inv_dir / "knowledge" / "DOC").glob("*.md"))
    assert len(docs) == 2 and all(n.endswith("_P3_v1.md") for n in docs)
    assert (inv_dir / "inventory_manifest.json").exists()
    assert (inv_dir / "design_index.json").exists()
    # no RUN folder is created or required
    assert not (tmp / "runs").exists()


def test_index_reads_latest_inv_run(inv_root):
    root, _, _ = inv_root
    idx = load_inventory_index(inv_root=str(root))
    apim = idx["IR23_IF00_Call_APIM_with_accessControl"]
    assert apim["design_context"]["found"] is True
    assert apim["operational"]["last_status"] == "FAILED"
    assert apim["package_name"] == "ExploreAPIM"


def test_kbrb_enriches_from_inventory_index(inv_root):
    root, _, _ = inv_root
    idx = load_inventory_index(inv_root=str(root))
    raw = [
        {"source_platform": "CPI", "IntegrationFlowName": "IR23_IF00_Call_APIM_with_accessControl",
         "MessageGuid": "E1", "Status": "FAILED", "LogEnd": "2026-06-14T09:00:00Z",
         "error_text": "HTTP 404 Not Found"},
        {"source_platform": "CPI", "IntegrationFlowName": "IR23_IF00_Call_APIM_with_accessControl",
         "MessageGuid": "E2", "Status": "FAILED", "LogEnd": "2026-06-14T09:01:00Z",
         "error_text": "HTTP 404 Not Found"},
    ]
    records, _ = build_records_from_raw(raw, inventory_index=idx)
    assert records
    rec = records[0]
    # interface_inventory object_name = normalized flow name WITHOUT the sap_sid
    # prefix (intentional naming convention; the SID lives in the doc filename
    # segment, not the object_name).
    assert rec.inventory_context.get("object_name") == "IR23_IF00_CALL_APIM_WITH_ACCESSCONTROL"
    # live CPIView not configured here -> design falls back to the INV payload
    assert rec.design_context.get("found") is True
    assert rec.design_context["senders"][0]["system"] == "SAP API Management"
