"""End-to-end S4H tests — the generation bridge as Definition of Done.

Each major S4H family flows through normalize -> classify -> eligibility ->
generate -> benchmark. Eligible cases produce exactly one KB+RB pair; non-error
operational states produce no documents.
"""

import os
import pytest

from orchestrator.pipeline import run_event_pipeline

FIX = os.path.join(os.path.dirname(__file__), "..", "fixtures", "s4h")


def _run(rel, tmp_path):
    return run_event_pipeline(
        source=os.path.join(FIX, rel), platform="s4h",
        out_root=str(tmp_path / "out"), threshold=80,
    )


def test_s4h_st22_generates_kedb_runbook_pair(tmp_path):
    r = _run("st22/timeout_dump.json", tmp_path)
    assert r.normalized.source_platform == "S4H"
    assert r.normalized.source_type == "transaction"
    assert r.pattern.event_family == "ABAP_RUNTIME_ERROR"
    assert r.pattern.signature
    assert r.generation.eligible is True
    assert len(r.documents) == 2
    kedb, runbook = r.documents
    assert kedb.pair_id == runbook.pair_id
    assert kedb.object_name.startswith("S4H_")
    assert runbook.object_name == kedb.object_name
    assert r.benchmark.passed is True


def test_s4h_sm58_rfc_logon_failure_is_eligible(tmp_path):
    r = _run("sm58/rfc_logon_failure.json", tmp_path)
    assert r.normalized.source_platform == "S4H"
    assert r.generation.eligible is True
    assert len(r.documents) == 2
    assert r.documents[0].object_name.startswith("S4H_")


def test_s4h_rfc_destination_unavailable_is_eligible(tmp_path):
    r = _run("rfc/destination_unavailable.json", tmp_path)
    assert r.generation.eligible is True
    assert len(r.documents) == 2


def test_s4h_idoc_status_51_generates_documents(tmp_path):
    r = _run("idoc/status_51.json", tmp_path)
    assert r.pattern.event_family == "IDOC_APPLICATION_ERROR"
    assert r.generation.eligible is True
    assert len(r.documents) == 2
    assert r.documents[0].object_name == "S4H_IDOC_INBOUND_51"


def test_s4h_idoc_status_64_does_not_generate_documents(tmp_path):
    r = _run("idoc/status_64.json", tmp_path)
    assert r.generation.eligible is False
    assert r.documents == []
    assert r.generation.reason_code == "NON_ERROR_STATUS"


def test_s4h_stopped_queue_is_eligible(tmp_path):
    r = _run("queues/inbound_queue_stopped.json", tmp_path)
    assert r.normalized.source_platform == "S4H"
    assert r.generation.eligible is True
    assert len(r.documents) == 2


def test_s4h_normal_backlog_does_not_generate_documents(tmp_path):
    r = _run("queues/normal_backlog.json", tmp_path)
    assert r.generation.eligible is False
    assert r.documents == []
    assert r.generation.reason_code == "NORMAL_BACKLOG"


def test_s4h_pair_shares_object_name_and_pair_id(tmp_path):
    r = _run("st22/authorization_dump.json", tmp_path)
    assert len(r.documents) == 2
    kedb, runbook = r.documents
    assert kedb.pair_id == runbook.pair_id
    assert kedb.object_name == runbook.object_name


def test_s4h_malformed_record_does_not_stop_batch(tmp_path):
    # a directory with one good + handling of malformed is covered in bridge;
    # here ensure a single malformed file yields no crash and no documents
    import json
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"results": [{}]}), encoding="utf-8")
    r = run_event_pipeline(source=str(bad), platform="s4h",
                           out_root=str(tmp_path / "out"), threshold=80)
    assert r.documents == []
    assert r.generation.eligible is False
