"""Unit tests — unified Error Corpus (Streams A/B).

Pins the structural fix that makes the "Error patterns" tile reflect real
diversity: two different iFlows raising the SAME exception class collapse into
one coarse object_name but must be TWO distinct signatures in the corpus, and
selecting an MPL archive month must fold its records into the same corpus.
"""

import json
from pathlib import Path

from platform_a.connectors.error_corpus import (
    build_error_corpus, list_archive_months, default_store_root,
)


def _cpi_event(flow: str, guid: str, when: str,
               err: str = "com.sap.HttpResponseException: internal server error"):
    """A CPI FAILED monitor.json event (same error text, given iFlow)."""
    return {
        "source_platform": "CPI",
        "object_name": "",  # corpus re-normalizes from raw, so this is ignored
        "taxonomy": "",
        "raw": {
            "MessageGuid": guid, "Status": "FAILED",
            "IntegrationFlowName": flow, "ErrorText": err, "LogEnd": when,
        },
    }


def _write_run(runs_root: Path, run_id: str, events: list[dict]):
    d = runs_root / run_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "pipeline_run.json").write_text(json.dumps({"run_id": run_id}), encoding="utf-8")
    (d / "monitor.json").write_text(
        json.dumps({"run_id": run_id, "event_count": len(events),
                    "failed_events": len(events), "events": events}),
        encoding="utf-8")


def _write_archive_month(store_root: Path, fname: str, records: list[dict]):
    store_root.mkdir(parents=True, exist_ok=True)
    mm, yyyy = fname.replace("mpl_", "").replace(".json", "").split("_")
    (store_root / fname).write_text(
        json.dumps({"month": mm, "year": yyyy, "records": records}), encoding="utf-8")


def test_distinct_iflows_same_exception_are_distinct_signatures(tmp_path):
    runs = tmp_path / "runs"
    _write_run(runs, "RUN-1", [
        _cpi_event("IR10_IF08_Base64_Embed", "G1", "2026-04-08T08:12:00"),
        _cpi_event("IR07_IF03_Invoice_To_Partner", "G2", "2026-04-08T09:00:00"),
    ])
    corpus = build_error_corpus(str(runs))
    # coarse object_name would be 1; the corpus separates the two iFlows.
    assert corpus["distinct_patterns"] == 2
    families = {p["family"] for p in corpus["patterns"]}
    assert len(families) == 1, "same exception class => same family, different signatures"


def test_true_duplicate_collapses(tmp_path):
    runs = tmp_path / "runs"
    _write_run(runs, "RUN-1", [
        _cpi_event("IR10_IF08_Base64_Embed", "G1", "2026-04-08T08:12:00"),
        _cpi_event("IR10_IF08_Base64_Embed", "G2", "2026-04-08T10:00:00"),
    ])
    corpus = build_error_corpus(str(runs))
    assert corpus["distinct_patterns"] == 1
    p = corpus["patterns"][0]
    assert p["count"] == 2
    assert p["first_seen"] <= p["last_seen"]
    assert set(p["sample_message_guids"]) == {"G1", "G2"}


def test_archive_month_folds_into_corpus(tmp_path):
    runs = tmp_path / "runs"
    _write_run(runs, "RUN-1", [
        _cpi_event("IR10_IF08_Base64_Embed", "G1", "2026-04-08T08:12:00"),
    ])
    store = default_store_root(str(runs))  # <tmp>/mpl_store
    _write_archive_month(store, "mpl_04_2026.json", [{
        "MessageGuid": "A1", "Status": "FAILED",
        "IntegrationFlowName": "IR07_IF03_Invoice_To_Partner",
        "ErrorText": "com.sap.HttpResponseException: internal server error",
        "LogEnd": "2026-04-02T07:00:00",
    }])

    months = list_archive_months(store)
    assert [m["file"] for m in months] == ["mpl_04_2026.json"]
    assert months[0]["records"] == 1

    runs_only = build_error_corpus(str(runs), include_archive=False)
    assert runs_only["distinct_patterns"] == 1

    with_archive = build_error_corpus(str(runs), months=["mpl_04_2026.json"])
    assert with_archive["distinct_patterns"] == 2
    srcs = set()
    for p in with_archive["patterns"]:
        srcs.update(p["sources"])
    assert "archive" in srcs and "runs" in srcs


def test_empty_runs_is_safe(tmp_path):
    corpus = build_error_corpus(str(tmp_path / "nope"))
    assert corpus["distinct_patterns"] == 0
    assert corpus["patterns"] == []
    assert corpus["available_months"] == []
