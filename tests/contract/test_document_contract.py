"""Contract tests — the generated artifacts honor QDKEP Document Contract v1.

These guard the boundary other platforms depend on. If a generator change breaks
the contract, these fail before any downstream stage runs on bad input.
"""

import re
import pytest

from platform_a.generators.error_artifacts import (
    ErrorRecord, generate_pair, generate_runbook, generate_kedb,
    pair_ids, kedb_id_for, runbook_id_for,
)
from platform_a.models.artifact import (
    ALLOWED_DOCUMENT_TYPES, MANDATORY_FIELDS, METADATA_ORDER,
)


@pytest.fixture
def rec():
    return ErrorRecord(
        customer_id="RCMO", system_id="CPI-RCMO", sap_sid="CPI",
        object_name="CPI_ODATA_404",
        title="SAP CPI OData Receiver returns HTTP 404 Not Found",
        priority="P2", error_pattern="HTTP | ODATA | NOT_FOUND | 404",
        symptom="OData receiver returns 404", root_cause="wrong service path",
        fix_steps="correct the receiver address and redeploy",
        integration_flow_id="IFLOW_CUSTOMER_SYNC",
        evidence=["MessageGuid x | Error: HTTP 404 Not Found on receiver OData call"],
    )


def test_document_type_is_accepted_by_ai4biz(rec):
    kb = generate_kedb(rec)
    rb = generate_runbook(rec)
    assert kb.metadata.document_type in ALLOWED_DOCUMENT_TYPES
    assert rb.metadata.document_type in ALLOWED_DOCUMENT_TYPES


def test_mandatory_metadata_present(rec):
    for art in (generate_kedb(rec), generate_runbook(rec)):
        problems = art.metadata.validate()
        assert problems == [], problems


def test_metadata_block_order_preserved(rec):
    block = generate_runbook(rec).metadata.to_block()
    keys = [line.split(":")[0] for line in block.splitlines()]
    present_order = [k for k in METADATA_ORDER if k in keys]
    assert keys[:len(present_order)] == present_order


def test_runbook_has_sacred_headings(rec):
    text = generate_runbook(rec).render()
    for h in ("ERROR SIGNATURE", "DIAGNOSIS STEPS", "RECOVERY STEPS", "ESCALATION CRITERIA"):
        assert h in text, f"missing sacred heading: {h}"


def test_title_contains_canonical_phrase(rec):
    rb = generate_runbook(rec)
    phrase = rec.object_name.replace("_", " ").lower()
    assert phrase in rb.title.lower()


# ---- the sacred rule: one error => one atomic KB+RB pair ----

def test_error_pattern_generates_exactly_one_kedb_runbook_pair(rec):
    kb, rb = generate_pair(rec, number=42)
    assert kb.metadata.document_type == "kedb"
    assert rb.metadata.document_type == "runbook"


def test_kedb_and_runbook_share_the_same_pair_id(rec):
    kb, rb = generate_pair(rec, number=42)
    assert kb.id_value.split("-")[-1] == rb.id_value.split("-")[-1]
    assert kb.id_value == "KEDB-P2-0042"
    assert rb.id_value == "RB-P2-0042"


def test_pair_ids_share_numeric_component():
    kid, rid = pair_ids("P1", 7)
    assert kid == "KEDB-P1-0007" and rid == "RB-P1-0007"
    assert kedb_id_for(rid) == kid
    assert runbook_id_for(kid) == rid


def test_pair_cross_links_are_symmetric(rec):
    kb, rb = generate_pair(rec, number=42)
    kb_text, rb_text = kb.render(), rb.render()
    assert rb.id_value in kb_text, "KEDB must link to its runbook ID"
    assert kb.id_value in rb_text, "Runbook must link to its KEDB ID"
    assert rb.filename in kb_text and kb.filename in rb_text


def test_object_name_contains_platform_prefix(rec):
    # object_name should carry the system short code (CPI) as a prefix signal
    kb, rb = generate_pair(rec, number=1)
    assert rec.object_name.startswith("CPI")
    assert rec.object_name in rb.render()
