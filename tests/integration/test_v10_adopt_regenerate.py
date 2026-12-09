"""v10.0 — adopt knowledge-only runs, RUN-NNN-YYYYMMDD ids, regeneration."""

import json
import os
from pathlib import Path

import pytest

from orchestrator.run_state import PipelineRun
from orchestrator.pipeline import make_run_id
from orchestrator.server import route_get, route_post
from platform_a.generators.regenerate import regenerate_document, next_version_name


# ---------- RUN-NNN-YYYYMMDD naming ----------

def test_run_id_new_format():
    from datetime import datetime, timezone
    w = datetime(2026, 6, 21, tzinfo=timezone.utc)
    assert make_run_id(when=w, seq=1) == "RUN-001-20260621"
    assert make_run_id(when=w, seq=42) == "RUN-042-20260621"


def test_run_id_progressive_global(tmp_path):
    from datetime import datetime, timezone
    w = datetime(2026, 6, 21, tzinfo=timezone.utc)
    (tmp_path / "RUN-001-20260620").mkdir()
    (tmp_path / "RUN-002-20260619").mkdir()
    # next is global max+1 regardless of date
    assert make_run_id(when=w, runs_root=str(tmp_path)) == "RUN-003-20260621"


def test_run_id_accepts_legacy_format(tmp_path):
    from datetime import datetime, timezone
    w = datetime(2026, 6, 21, tzinfo=timezone.utc)
    (tmp_path / "RUN-20260620-005").mkdir()   # legacy RUN-YYYYMMDD-NNN
    assert make_run_id(when=w, runs_root=str(tmp_path)) == "RUN-006-20260621"


# ---------- load_or_adopt knowledge-only folders ----------

def _seed_knowledge_only(root: Path, run_id: str, n=3):
    kb = root / run_id / "knowledge" / "KB"
    rb = root / run_id / "knowledge" / "RB"
    kb.mkdir(parents=True); rb.mkdir(parents=True)
    for i in range(n):
        (kb / f"KB_RCMO_CPI_ERR_{i}_P1_v1.md").write_text(
            f"# KB {i}\nartifact_type: \"kedb\"\nobject_name: \"CPI_ERR_{i}\"\nversion: \"v1\"\n")
        (rb / f"RB_RCMO_CPI_ERR_{i}_P1_v1.md").write_text(
            f"# RB {i}\nartifact_type: \"runbook\"\nobject_name: \"CPI_ERR_{i}\"\nversion: \"v1\"\n")


def test_load_or_adopt_knowledge_only(tmp_path):
    _seed_knowledge_only(tmp_path, "RUN-001-20260620")
    # plain load fails (no pipeline_run.json)
    with pytest.raises(FileNotFoundError):
        PipelineRun.load("RUN-001-20260620", str(tmp_path))
    # adopt succeeds
    run = PipelineRun.load_or_adopt("RUN-001-20260620", str(tmp_path))
    assert run.status == "ADOPTED"
    assert run.stages["generate"]["status"] == "COMPLETED"


def test_load_or_adopt_missing(tmp_path):
    with pytest.raises(FileNotFoundError):
        PipelineRun.load_or_adopt("RUN-999-20260620", str(tmp_path))


def test_benchmark_adopted_run(tmp_path):
    _seed_knowledge_only(tmp_path, "RUN-001-20260620", n=4)
    resp = route_post("/api/runs/RUN-001-20260620/benchmark", {}, str(tmp_path))
    assert resp.code == 200
    body = json.loads(resp.body.decode())
    # benchmark ran on the adopted folder (status present, packages built)
    assert body["benchmark_status"] in ("PASSED", "FAILED")
    assert len(body["full_state"]["packages"]) == 8


def test_runs_list_includes_adopted(tmp_path):
    _seed_knowledge_only(tmp_path, "RUN-001-20260620", n=2)
    resp = route_get("/api/runs", {}, str(tmp_path))
    runs = json.loads(resp.body.decode())["runs"]
    assert any(r["run_id"] == "RUN-001-20260620" and r["documents"] == 4 for r in runs)


# ---------- regeneration ----------

def test_next_version_name():
    assert next_version_name("RB_X_v1.md") == ("RB_X_v2.md", 1, 2)
    assert next_version_name("KB_Y_v3.md") == ("KB_Y_v4.md", 3, 4)


def test_regenerate_creates_new_version_keeps_old(tmp_path):
    _seed_knowledge_only(tmp_path, "RUN-001-20260620", n=1)
    run_dir = tmp_path / "RUN-001-20260620"
    hints = {"fields_to_enrich": ["evidence"], "canonical_terms": ["CPI_ERR_0"],
             "templates_to_adjust": ["kedb"]}
    res = regenerate_document(run_dir, "KB_RCMO_CPI_ERR_0_P1_v1.md", hints, run_id="RUN-001-20260620")
    assert res["new_version"] == 2
    kb = run_dir / "knowledge" / "KB"
    assert (kb / "KB_RCMO_CPI_ERR_0_P1_v2.md").exists()
    assert (kb / "KB_RCMO_CPI_ERR_0_P1_v1.md").exists()   # original retained
    body = (kb / "KB_RCMO_CPI_ERR_0_P1_v2.md").read_text()
    assert "REGENERATION ENRICHMENT" in body
    assert 'version: "v2"' in body


def test_regenerate_endpoint(tmp_path):
    _seed_knowledge_only(tmp_path, "RUN-001-20260620", n=2)
    # benchmark first to produce promotion.json with feedback
    route_post("/api/runs/RUN-001-20260620/benchmark", {}, str(tmp_path))
    resp = route_post("/api/runs/RUN-001-20260620/regenerate",
                      {"file": "KB_RCMO_CPI_ERR_0_P1_v1.md"}, str(tmp_path))
    assert resp.code == 200
    body = json.loads(resp.body.decode())
    assert body["new_file"] == "KB_RCMO_CPI_ERR_0_P1_v2.md"


def test_regenerate_missing_file(tmp_path):
    _seed_knowledge_only(tmp_path, "RUN-001-20260620", n=1)
    resp = route_post("/api/runs/RUN-001-20260620/regenerate",
                      {"file": "NOPE_v1.md"}, str(tmp_path))
    assert resp.code == 404


def test_regenerate_requires_file(tmp_path):
    _seed_knowledge_only(tmp_path, "RUN-001-20260620", n=1)
    resp = route_post("/api/runs/RUN-001-20260620/regenerate", {}, str(tmp_path))
    assert resp.code == 400
