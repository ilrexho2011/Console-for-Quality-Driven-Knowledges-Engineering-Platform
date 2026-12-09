"""Unit tests — eligibility gate, one positive + one edge per reason code."""

import os, json
import pytest

from platform_a.connectors.platform_detect import normalize_record, NormalizedEvent
from platform_a.generators.eligibility import (
    evaluate_candidate, candidate_signature, IneligibilityReason,
)

FIX = os.path.join(os.path.dirname(__file__), "..", "fixtures", "s4h")


def _ev(rel):
    with open(os.path.join(FIX, rel), encoding="utf-8") as f:
        raw = json.load(f)["results"][0]
    return normalize_record(raw, platform="s4h"), raw


def _evaluate(rel, **kw):
    ev, raw = _ev(rel)
    ev_evidence = [raw["error_text"]] if raw.get("error_text") else []
    return evaluate_candidate(ev, evidence=ev_evidence, raw=raw, **kw)


# ---- ELIGIBLE baseline ----

def test_eligible_case_has_eligible_true():
    c = _evaluate("st22/timeout_dump.json")
    assert c.eligible is True
    assert c.reason_code == "ELIGIBLE"
    assert c.documents_allowed is True


# ---- NON_ERROR_STATUS ----

def test_idoc_status_64_is_not_eligible():
    c = _evaluate("idoc/status_64.json")
    assert c.eligible is False
    assert c.reason_code == IneligibilityReason.NON_ERROR_STATUS.value
    assert c.documents_allowed is False


def test_idoc_status_51_is_eligible_edge():
    c = _evaluate("idoc/status_51.json")
    assert c.eligible is True


# ---- NORMAL_BACKLOG ----

def test_normal_backlog_is_not_eligible():
    c = _evaluate("queues/normal_backlog.json")
    assert c.reason_code == IneligibilityReason.NORMAL_BACKLOG.value


def test_stopped_queue_is_eligible_edge():
    c = _evaluate("queues/inbound_queue_stopped.json")
    assert c.eligible is True


# ---- TRANSIENT_BELOW_THRESHOLD ----

def test_sm58_transient_failure_below_threshold_is_not_eligible():
    c = _evaluate("sm58/transient_failure_first_occurrence.json", occurrence_count=1, recurrence_threshold=2)
    assert c.eligible is False
    assert c.reason_code == IneligibilityReason.TRANSIENT_BELOW_THRESHOLD.value


def test_transient_failure_at_threshold_is_eligible_edge():
    c = _evaluate("sm58/transient_failure_first_occurrence.json", occurrence_count=2, recurrence_threshold=2)
    assert c.eligible is True


# ---- INSUFFICIENT_EVIDENCE ----

def test_insufficient_evidence_is_not_eligible():
    ev = NormalizedEvent("S4H", "transaction", "S4H_TXN_ZZZ_ERROR",
                         "S4H | TRANSACTION | ZZZ | FAILED", "", "ZZZ")
    c = evaluate_candidate(ev, evidence=[], raw={"tcode": "ZZZ"})
    assert c.reason_code == IneligibilityReason.INSUFFICIENT_EVIDENCE.value


# ---- MALFORMED_SOURCE_RECORD ----

def test_malformed_record_is_not_eligible():
    ev = normalize_record({}, platform="s4h")
    c = evaluate_candidate(ev, evidence=[], raw={})
    assert c.reason_code == IneligibilityReason.MALFORMED_SOURCE_RECORD.value


# ---- MANUALLY_SUPPRESSED ----

def test_manually_suppressed_is_not_eligible():
    ev, raw = _ev("st22/timeout_dump.json")
    raw = dict(raw); raw["suppressed"] = True
    c = evaluate_candidate(ev, evidence=["x"], raw=raw)
    assert c.reason_code == IneligibilityReason.MANUALLY_SUPPRESSED.value


# ---- ALREADY_DOCUMENTED ----

def test_already_documented_is_not_eligible():
    ev, raw = _ev("st22/timeout_dump.json")
    c = evaluate_candidate(ev, evidence=["x"], raw=raw,
                           already_documented={candidate_signature(ev)})
    assert c.reason_code == IneligibilityReason.ALREADY_DOCUMENTED.value


# ---- DUPLICATE_PATTERN ----

def test_duplicate_pattern_in_batch_is_not_eligible():
    ev, raw = _ev("st22/timeout_dump.json")
    c = evaluate_candidate(ev, evidence=["x"], raw=raw,
                           seen_in_batch={candidate_signature(ev)})
    assert c.reason_code == IneligibilityReason.DUPLICATE_PATTERN.value


# ---- UNSUPPORTED_EVENT_TYPE ----

def test_unsupported_event_type_is_not_eligible():
    ev = NormalizedEvent("S4H", "transaction", "S4H_WEIRD",
                         "WEIRD | UNMAPPED | THING | NA", "weird", "obj")
    c = evaluate_candidate(ev, evidence=["x"], raw={})
    assert c.reason_code == IneligibilityReason.UNSUPPORTED_EVENT_TYPE.value


# ---- ineligibility is not a technical failure ----

def test_ineligible_produces_no_documents_but_is_not_error():
    from platform_a.generators.event_bridge import build_records_from_raw
    raw = json.load(open(os.path.join(FIX, "idoc", "status_64.json")))["results"]
    records, candidates = build_records_from_raw(raw, platform="s4h")
    assert records == []
    assert all(not c.eligible for c in candidates)
