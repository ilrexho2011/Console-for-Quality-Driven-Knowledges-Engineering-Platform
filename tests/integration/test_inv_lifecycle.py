"""Integration tests — INV-run lifecycle (benchmark/feedback on inventory_runs).

Increment 7c closes the loop for the independent inventory layer: the existing
benchmark/feedback handlers operate on an INV-run adopted from inventory_runs/,
with the adapted interface_inventory profile auto-applied. No runs/ folder is
touched.
"""

import json
import tempfile
from pathlib import Path

import pytest

from platform_a.generators.inventory_run import generate_inventory_run
from orchestrator.run_state import PipelineRun
from orchestrator.handlers import benchmark_handler, promote_handler


class _FakeDC:
    def __init__(self, p): self._p = p
    def as_payload(self): return self._p


class _FakeProvider:
    def __init__(self, p): self._p = p
    def for_flow(self, f): return _FakeDC(dict(self._p, iflow_name=f))


class _FakeMPL:
    def __init__(self, st, ts, g, err=""):
        self.status = st; self.log_end = ts; self.log_start = ts; self.message_guid = g
        self.integration_flow_name = "IR23_IF00_Call_APIM_with_accessControl"
        self.error_text = err; self.custom_status = ""

    def evidence_line(self):
        base = f"{self.log_end} | MessageGuid {self.message_guid}"
        return base + (f" | Error: {self.error_text}" if self.error_text else "")


DESIGN = {
    "found": True, "package_id": "ExploreAPIM",
    "senders": [{"system": "SAP API Management", "adapter": "HTTPS"}],
    "receivers": [{"system": "restcountries", "adapter": "HTTP"}],
    "channels": [], "mappings": [{"name": "Req_to_APIM", "type": "MM"}],
    "content_modifiers": [{"name": "SetHeaders"}], "scripts": [],
    "routers": [{"name": "RouteByStatus"}], "other_steps": [], "source_flags": {},
}


@pytest.fixture
def inv_run(tmp_path):
    inv_root = tmp_path / "inventory_runs"
    (tmp_path / "runs").mkdir()  # sibling runs root, kept empty
    summary = generate_inventory_run(
        str(inv_root), sap_sid="CPI",
        iflows=[{"Name": "IR23_IF00_Call_APIM_with_accessControl", "PackageId": "ExploreAPIM"},
                {"Name": "IF_Customer_Sync", "PackageId": "Sales"}],
        design_provider=_FakeProvider(DESIGN),
        mpl_fetcher=lambda f: ([_FakeMPL("FAILED", "2026-06-13T18:35:22Z", "A1", "HTTP 429 SpikeArrest"),
                                _FakeMPL("COMPLETED", "2026-06-13T18:31:07Z", "A2")] if "IR23" in f else []),
        mpl_source_label="injected")
    return tmp_path, inv_root, summary["inv_run_id"]


def test_adopt_inv_run_from_inventory_root(inv_run):
    tmp_path, inv_root, inv_id = inv_run
    run = PipelineRun.load_or_adopt(inv_id, str(inv_root))
    assert run.run_dir == inv_root / inv_id
    assert run.status == "ADOPTED"


def test_benchmark_inv_run_uses_adapted_profile(inv_run):
    tmp_path, inv_root, inv_id = inv_run
    run = PipelineRun.load_or_adopt(inv_id, str(inv_root))
    benchmark_handler(run, 80)
    bench = json.loads((run.run_dir / "benchmark.json").read_text())
    assert bench["profile"] == "interface_inventory"
    assert "faithfulness" not in bench["category_scores"]
    promote_handler(run, 80)
    assert (run.run_dir / "promotion.json").exists()
    # the independent runs/ root stays untouched
    assert not any((tmp_path / "runs").glob("*"))
