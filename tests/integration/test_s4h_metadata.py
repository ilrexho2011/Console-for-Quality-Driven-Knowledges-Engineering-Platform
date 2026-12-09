"""Integration tests — rich S4H source_metadata in KB+RB, golden files, benchmark rules."""

import json
import os
from pathlib import Path
import pytest

from platform_a.connectors.platform_detect import normalize_record
from platform_a.generators.eligibility import evaluate_candidate
from platform_a.generators.event_bridge import event_to_error_record, _evidence_from_raw
from platform_a.generators.error_artifacts import (
    ErrorRecord, generate_pair, generate_runbook, _source_metadata_lines,
)
from platform_b.benchmark.metadata_rules import check_minimal_metadata, required_fields_for

FIX = os.path.join(os.path.dirname(__file__), "..", "fixtures", "s4h")
GOLDEN = os.path.join(os.path.dirname(__file__), "..", "golden")


def _pair_from(rel, number=1):
    raw = json.load(open(os.path.join(FIX, rel)))["results"][0]
    ev = normalize_record(raw, platform="s4h")
    cand = evaluate_candidate(ev, evidence=_evidence_from_raw(raw), raw=raw)
    # sap_sid must be "S4H" — the real system SID (SAP_S4H_SID) and what the
    # golden fixtures + scripts/regenerate_golden emit. (Was "S4D", an outlier
    # that drifted the title to "SAP S4D …" and broke the golden match.)
    rec = event_to_error_record(ev, cand, "RCMO", "S4H-RCMO", "S4H", raw)
    return generate_pair(rec, number=number)


def test_sm58_metadata_in_both_documents():
    kb, rb = _pair_from("sm58/rfc_logon_failure.json", 42)
    for text in (kb.render(), rb.render()):
        assert "function module: Z_SEND_ORDER" in text
        assert "destination: CPI_RFC" in text
        assert "transaction: SM58" in text


def test_idoc_metadata_in_documents():
    kb, rb = _pair_from("idoc/status_51.json", 51)
    assert "message type: ORDERS" in kb.render()
    assert "basic type: ORDERS05" in kb.render()


def test_no_empty_section_when_metadata_absent():
    rec = ErrorRecord(customer_id="RCMO", system_id="CPI-RCMO", sap_sid="CPI",
        object_name="CPI_HTTP_404", title="404 (cpi http 404)", priority="P2",
        error_pattern="HTTP | STATUS | ERROR | 404", symptom="404",
        root_cause="x", fix_steps="y", evidence=["Error: HTTP 404"])
    assert _source_metadata_lines(rec) == []
    text = generate_runbook(rec).render()
    # no stray "- system id:" style empty bullets
    assert "system id:" not in text


def test_metadata_only_non_empty_fields():
    raw = json.load(open(os.path.join(FIX, "sm58", "rfc_logon_failure.json")))["results"][0]
    ev = normalize_record(raw, platform="s4h")
    # message_type/basic_type are not present for SM58 -> must be absent
    assert "message_type" not in ev.source_metadata
    assert "basic_type" not in ev.source_metadata


# ---- golden file tests ----

@pytest.mark.parametrize("name", [
    "KB_S4H_IDOC_INBOUND_51.golden.md",
    "RB_S4H_IDOC_INBOUND_51.golden.md",
])
def test_golden_file_matches(name):
    golden = Path(GOLDEN) / name
    expected = golden.read_text(encoding="utf-8")
    # pair number 74 matches scripts/regenerate_golden CASES (the golden's source
    # of truth); the number appears in the pair IDs (KB-P2-0074 / RB-P2-0074).
    kb, rb = _pair_from("idoc/status_51.json", 74)
    actual = kb.render() if name.startswith("KB") else rb.render()
    assert actual == expected, f"{name} drifted from golden; regenerate intentionally if change is expected"


# ---- benchmark minimal-metadata rules ----

def test_required_fields_per_subtype():
    assert "function_module" in required_fields_for("SM58")
    assert "message_type" in required_fields_for("IDOC")
    assert required_fields_for("CPI") == []  # non-S4H: no requirement


def test_complete_sm58_metadata_has_no_missing():
    md = {"source_subtype": "SM58", "system_id": "S4D",
          "function_module": "Z", "destination": "D"}
    assert check_minimal_metadata(md) == []


def test_incomplete_sm58_metadata_reports_missing():
    md = {"source_subtype": "SM58", "system_id": "S4D"}
    missing = check_minimal_metadata(md)
    assert "function_module" in missing
    assert "destination" in missing


def test_non_s4h_metadata_has_no_requirements():
    assert check_minimal_metadata({}) == []
    assert check_minimal_metadata({"source_subtype": ""}) == []


def test_sensitive_fields_can_be_masked():
    rec = ErrorRecord(customer_id="RCMO", system_id="S4H-RCMO", sap_sid="S4D",
        object_name="S4H_SM58_X", title="x (s4h sm58 x)", priority="P2",
        error_pattern="S4H | TRFC | EXECUTION | SYSFAIL", symptom="sysfail",
        root_cause="x", fix_steps="y", evidence=["Error: SYSFAIL"],
        source_metadata={"source_subtype": "SM58", "system_id": "S4D",
                         "function_module": "Z_SEND_ORDER", "destination": "CPI_RFC", "client": "100"})
    clear = _source_metadata_lines(rec, mask_sensitive=False)
    masked = _source_metadata_lines(rec, mask_sensitive=True)
    assert any("Z_SEND_ORDER" in l for l in clear)
    assert not any("Z_SEND_ORDER" in l for l in masked)
    assert any("Z_***" in l for l in masked)
    # system_id is not maskable
    assert any("system id: S4D" in l for l in masked)
