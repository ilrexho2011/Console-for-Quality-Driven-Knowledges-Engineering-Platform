"""v12.0 — benchmark/packages rows expose id + file for the new UI columns.

The dashboard prefixes the Benchmark section titles with the run name and adds
View/Download on each per-document row, and the Packages tab shows a Document ID
column next to the file. All of that relies on every benchmark/package document
carrying both `id` and `file`. These tests lock that contract.
"""

import json
from pathlib import Path

import pytest

from orchestrator.server import route_post


def _seed(tmp_path, run_id="RUN-003-20260620"):
    kb = tmp_path / run_id / "knowledge" / "KB"
    rb = tmp_path / run_id / "knowledge" / "RB"
    kb.mkdir(parents=True); rb.mkdir(parents=True)
    body = ('# T\nartifact_type: "kedb"\nobject_name: "CPI_X"\npriority: "P2"\n'
            'version: "v1"\n\n## 1. SYMPTOM\n- x\n## 2. ERROR PATTERN\n- y\n')
    (kb / "KB_RCMO_CPI_DATASTORE_409_CONTEXT_ALREADY_EXISTS_P3_v1.md").write_text(body)
    (rb / "RB_RCMO_CPI_DATASTORE_409_CONTEXT_ALREADY_EXISTS_P3_v1.md").write_text(
        body.replace("kedb", "runbook"))
    return run_id


def test_benchmark_documents_have_id_and_file(tmp_path):
    run_id = _seed(tmp_path)
    resp = route_post(f"/api/runs/{run_id}/benchmark", {}, str(tmp_path))
    fs = json.loads(resp.body.decode())["full_state"]
    docs = fs["benchmark"]["documents"]
    assert docs, "expected per-document scores"
    for d in docs:
        assert d.get("id"), "each benchmark row needs a document id (for the ID column)"
        assert d.get("file"), "each benchmark row needs a file (for View/Download)"


def test_packages_documents_have_id_and_file(tmp_path):
    run_id = _seed(tmp_path)
    resp = route_post(f"/api/runs/{run_id}/benchmark", {}, str(tmp_path))
    fs = json.loads(resp.body.decode())["full_state"]
    pkgs = fs["packages"]
    assert pkgs
    for p in pkgs:
        assert p.get("id")     # Document ID column
        assert p.get("file")   # filename shown beside the id


def test_doc_endpoint_serves_per_doc_file(tmp_path):
    run_id = _seed(tmp_path)
    route_post(f"/api/runs/{run_id}/benchmark", {}, str(tmp_path))
    # the View button calls the doc endpoint; confirm it returns content
    from orchestrator.server import route_get
    resp = route_get(f"/api/runs/{run_id}/doc",
                     {"file": ["KB_RCMO_CPI_DATASTORE_409_CONTEXT_ALREADY_EXISTS_P3_v1.md"]},
                     str(tmp_path))
    assert resp.code == 200
    body = json.loads(resp.body.decode())
    assert "SYMPTOM" in body.get("content", "")
