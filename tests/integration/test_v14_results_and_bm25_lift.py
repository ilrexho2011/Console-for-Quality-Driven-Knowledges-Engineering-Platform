"""v14.0 — read-only results endpoint + policy-grounded BM25 corrective lifts.

Two features:

1. `GET /api/runs/<id>/results` returns a run's *saved* benchmark/feedback/
   packages without recomputing — powering the "Display existing" choice for
   runs that were already benchmarked on a prior platform version.

2. Apply Corrective Feedback now additionally (a) repeats the canonical phrase
   across key sections (BM25 Rule 4), (b) guarantees >=2 literal evidence
   tokens without inventing runtime values (BM25 Rule 7/12), and (c) breaks
   long narrative paragraphs into action-led bullets (BM25 Rule 8/10). The net
   effect lifts the policy/bm25/chunking scores of a weak document.
"""

import json
from pathlib import Path

from orchestrator.server import route_get, route_post
from platform_a.generators.corrective_apply import (
    apply_corrective_feedback, _reinforce_canonical_in_sections,
    _ensure_evidence, _split_long_paragraphs, _evidence_tokens,
)


# ---- weak KEDB seed: bare headings, no evidence, no canonical repetition ----
WEAK_KB = (
    '# Datastore retention\n'
    'artifact_type: "kedb"\n'
    'object_name: "CPI_DATASTORE_RETENTION_EXPIRED"\n'
    'priority: "P3"\n'
    'version: "v1"\n'
    '\n'
    '1. SYMPTOM\n'
    '- Records disappear.\n'
    '2. RESOLUTION\n'
    '- Extend retention.\n'
)


def _seed_weak(tmp_path, run_id="RUN-140-20260623"):
    kb = tmp_path / run_id / "knowledge" / "KB"
    kb.mkdir(parents=True)
    (kb / "KB_RCMO_CPI_DATASTORE_RETENTION_EXPIRED_P3_v1.md").write_text(WEAK_KB)
    return run_id


# ------------------------- feature 1: results endpoint -------------------------

def test_results_endpoint_returns_saved_benchmark(tmp_path):
    run_id = _seed_weak(tmp_path)
    # produce + save a benchmark first
    route_post(f"/api/runs/{run_id}/benchmark", {}, str(tmp_path))
    resp = route_get(f"/api/runs/{run_id}/results", {}, str(tmp_path))
    assert resp.code == 200
    out = json.loads(resp.body.decode())
    assert out["source"] == "existing"
    assert out["full_state"]["benchmark"].get("overall") is not None


def test_results_endpoint_409_without_benchmark(tmp_path):
    run_id = _seed_weak(tmp_path)  # seeded but never benchmarked
    resp = route_get(f"/api/runs/{run_id}/results", {}, str(tmp_path))
    assert resp.code == 409


def test_results_endpoint_404_for_unknown_run(tmp_path):
    resp = route_get("/api/runs/RUN-DOES-NOT-EXIST/results", {}, str(tmp_path))
    assert resp.code == 404


def test_results_endpoint_does_not_recompute(tmp_path):
    """Reading results must not overwrite benchmark.json (read-only)."""
    run_id = _seed_weak(tmp_path)
    route_post(f"/api/runs/{run_id}/benchmark", {}, str(tmp_path))
    bj = tmp_path / run_id / "benchmark.json"
    before = bj.read_bytes()
    mtime_before = bj.stat().st_mtime_ns
    route_get(f"/api/runs/{run_id}/results", {}, str(tmp_path))
    assert bj.read_bytes() == before
    assert bj.stat().st_mtime_ns == mtime_before


# ------------------------- feature 2: BM25 corrective lift -------------------------

def test_canonical_reinforced_across_sections():
    t, n = _reinforce_canonical_in_sections(WEAK_KB.replace("1. SYMPTOM", "## 1. SYMPTOM")
                                             .replace("2. RESOLUTION", "## 2. RESOLUTION"),
                                             "CPI_DATASTORE_RETENTION_EXPIRED")
    assert n >= 1
    assert "cpi datastore retention expired" in t.lower()


def test_evidence_block_added_when_poor():
    assert _evidence_tokens(WEAK_KB) < 2
    t, added = _ensure_evidence(WEAK_KB, "CPI_DATASTORE_RETENTION_EXPIRED")
    assert added is True
    assert _evidence_tokens(t) >= 2
    # governance: concrete runtime values are NOT invented
    assert "not invented" in t


def test_evidence_block_not_added_when_present():
    rich = WEAK_KB + "\n## 3. EVIDENCE\n- HTTP 404 from receiver\n- SAXParseException seen\n"
    t, added = _ensure_evidence(rich, "X")
    assert added is False


def test_long_paragraph_split_into_bullets():
    para = "## 1. PURPOSE\n\n" + (" ".join(["alpha"] * 130) +
           ". Second operational sentence. Third operational sentence.")
    t, split = _split_long_paragraphs(para, max_words=100)
    assert split == 1
    assert "\n- " in t or t.lstrip().startswith("- ")


def test_apply_feedback_lifts_weak_document(tmp_path):
    run_id = _seed_weak(tmp_path)
    route_post(f"/api/runs/{run_id}/benchmark", {}, str(tmp_path))
    bj = json.loads((tmp_path / run_id / "benchmark.json").read_text())
    before = {d["filename"]: d["category_scores"] for d in bj["documents"]}
    f = "KB_RCMO_CPI_DATASTORE_RETENTION_EXPIRED_P3_v1.md"
    b = before[f]

    res = apply_corrective_feedback(tmp_path / run_id, f, {}, run_id=run_id)
    new_file = res["new_file"]
    # the new fields are reported
    assert "canonical_sections_reinforced" in res["applied"]
    assert "evidence_block_added" in res["applied"]
    assert "paragraphs_split" in res["applied"]

    # re-benchmark and confirm the corrected version scores strictly higher
    route_post(f"/api/runs/{run_id}/benchmark", {}, str(tmp_path))
    bj2 = json.loads((tmp_path / run_id / "benchmark.json").read_text())
    after = {d["filename"]: d["category_scores"] for d in bj2["documents"]}
    assert new_file in after, "corrected version should supersede in the benchmark"
    a = after[new_file]
    assert a["policy_compliance"] >= b["policy_compliance"]
    assert a["bm25_readiness"] > b["bm25_readiness"]
    assert a["chunking_quality"] > b["chunking_quality"]


def test_no_runtime_values_fabricated(tmp_path):
    """The evidence block must use placeholders, never invented GUIDs/hosts."""
    run_id = _seed_weak(tmp_path)
    f = "KB_RCMO_CPI_DATASTORE_RETENTION_EXPIRED_P3_v1.md"
    res = apply_corrective_feedback(tmp_path / run_id, f, {}, run_id=run_id)
    new_path = next((tmp_path / run_id / "knowledge").rglob(res["new_file"]))
    body = new_path.read_text()
    if res["applied"]["evidence_block_added"]:
        assert "not invented" in body
        # no fabricated concrete guid-like or url-like tokens
        assert "https://" not in body
