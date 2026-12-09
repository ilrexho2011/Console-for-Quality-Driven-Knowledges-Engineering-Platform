"""Unit tests — v15.6 enriched S4H seed + default local-source resolution.

Proposal 4, step 2: the bundled S4H seed now carries a realistic spread of
IDOC / RFC / qRFC / ST22 / SM58 failures, and Scenario Lab resolves a default
local export (env override, then bundled seed) when none is passed, so the rich
material is harvestable out of the box.
"""

import json
import os
import tempfile
from pathlib import Path

from platform_a.connectors.platform_detect import normalize_record
from platform_a.scenario_lab.service import (
    _default_local_source,
    _harvest_platform_aware,
    default_store,
    harvest_system,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
S4H_SEED = PROJECT_ROOT / "seed" / "s4h" / "s4h_rcmo_local.json"

EXPECTED_OBJECTS = {
    "S4H_IDOC_INBOUND_51",
    "S4H_IDOC_INBOUND_56",
    "S4H_IDOC_INBOUND_63",
    "S4H_IDOC_OUTBOUND_02",
    "S4H_IDOC_OUTBOUND_26",
    "S4H_TRFC_SYSFAIL",
    "S4H_RFC_CONN_ERROR",
    "S4H_TRFC_FAILED",
    "S4H_ABAP_DUMP_CONVT_NO_NUMBER",
    "S4H_ABAP_DUMP_TIME_OUT",
    "S4H_UPDATE_TERMINATION",
}


def test_seed_file_is_valid_json_with_failed_and_success():
    d = json.loads(S4H_SEED.read_text())
    results = d["results"]
    failed = [r for r in results if r.get("status") == "FAILED"]
    success = [r for r in results if r.get("status") == "SUCCESS"]
    assert len(failed) >= 12  # rich spread of incidents
    assert len(success) >= 1  # healthy traffic preserved


def test_seed_covers_all_supported_s4h_families():
    objs, errs = _harvest_platform_aware(str(S4H_SEED), "S4")
    names = {o.object_name for o in objs}
    assert EXPECTED_OBJECTS <= names, EXPECTED_OBJECTS - names


def test_seed_signatures_are_unique_per_incident():
    _objs, errs = _harvest_platform_aware(str(S4H_SEED), "S4")
    sigs = [e.signature() for e in errs]
    # one error -> one signature; the spread should be (near) all-distinct
    assert len(set(sigs)) == len(sigs)


def test_idoc_inbound_51_carries_rich_metadata():
    objs, _errs = _harvest_platform_aware(str(S4H_SEED), "S4")
    idoc = next(o for o in objs if o.object_name == "S4H_IDOC_INBOUND_51")
    md = idoc.payload.get("source_metadata", {})
    assert md.get("transaction") == "WE02"
    assert md.get("idoc_status") == "51"
    assert md.get("message_type")  # e.g. ORDERS


def test_sm13_is_update_termination_not_abap_dump():
    """Regression: the SM13 record must not be hijacked by the ST22 branch."""
    objs, _errs = _harvest_platform_aware(str(S4H_SEED), "S4")
    names = {o.object_name for o in objs}
    assert "S4H_UPDATE_TERMINATION" in names
    assert "S4H_ABAP_DUMP_RUNTIME_ERROR" not in names


# ---- default local-source resolution --------------------------------------

def test_default_source_returns_bundled_seed_for_s4():
    resolved = _default_local_source("S4")
    assert resolved is not None
    assert resolved.endswith("s4h_rcmo_local.json")


def test_default_source_none_for_cpi():
    # CPI is never auto-seeded here (it uses CPIView / live MPL).
    assert _default_local_source("CPI") is None


def test_env_override_takes_precedence(monkeypatch, tmp_path):
    override = tmp_path / "custom_s4h.json"
    override.write_text(json.dumps({"results": [
        {"source_platform": "S4H", "status": "FAILED", "tcode": "WE02",
         "idoc_status": "51", "error_text": "inbound IDoc error 51"},
    ]}))
    monkeypatch.setenv("S4H_LOCAL_MPL", str(override))
    assert _default_local_source("S4") == str(override)


def test_harvest_with_no_source_uses_bundled_seed(tmp_path):
    store = default_store(str(tmp_path))
    summary = harvest_system(store, "S4-RCMO", "full")  # no local_source/cpiview
    assert summary["errors"] >= 12
    assert summary["new_errors"] >= 12
    assert len(store.candidate_pairs("new")) >= 12
