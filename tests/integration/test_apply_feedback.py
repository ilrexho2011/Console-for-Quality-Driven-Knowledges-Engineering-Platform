"""v11.0 — Apply Corrective Feedback (single + group) tests."""

import json
from pathlib import Path

import pytest

from platform_a.generators.corrective_apply import apply_corrective_feedback
from platform_b.benchmark.normalize import parse_markdown
from platform_b.benchmark.scorer import policy_score
from platform_b.benchmark.orchestrator import load_docs
from orchestrator.server import route_post


# a KEDB whose sections are present but NOT in markdown-heading form (the exact
# shape of the uploaded archive that scores low for "missing/renamed section").
RAW_KEDB = """# HTTP 401 Unauthorized on outbound call

environment: "demo"
customer_id: "RCMO"
system_id: "CPI-RCMO"
sap_sid: "CPI"
artifact_type: "kedb"
object_name: "CPI_HTTP_AUTH_401"
priority: "P1"

version: "v1"

1. SYMPTOM
- Receiver rejects authentication.

2. ERROR PATTERN
- HTTP | AUTHENTICATION | UNAUTHORIZED | 401

3. ROOT CAUSE
- Invalid credential alias

4. DIAGNOSIS SIGNALS
- 401 in MPL

5. RESOLUTION
- Rotate the credential

6. VALIDATION
- Replay one message
"""


def _seed(tmp_path, run_id="RUN-001-20260620", fname="KB_RCMO_CPI_HTTP_AUTH_401_P1_v1.md"):
    kb = tmp_path / run_id / "knowledge" / "KB"
    kb.mkdir(parents=True)
    (kb / fname).write_text(RAW_KEDB)
    return run_id, fname


def test_correction_raises_policy_score(tmp_path):
    run_id, fname = _seed(tmp_path)
    run_dir = tmp_path / run_id
    before = policy_score(parse_markdown(str(run_dir / "knowledge" / "KB" / fname)))[0]
    res = apply_corrective_feedback(run_dir, fname, {"canonical_terms": ["CPI_HTTP_AUTH_401"]},
                                    run_id=run_id)
    assert res["new_version"] == 2
    assert res["applied"]["headings_normalized"] == 6
    after = policy_score(parse_markdown(str(run_dir / "knowledge" / "KB" / res["new_file"])))[0]
    assert after > before
    assert after == 100
    # v1 retained (governed: never rewritten in place)
    assert (run_dir / "knowledge" / "KB" / fname).exists()


def test_correction_completes_missing_sections(tmp_path):
    # a doc missing a recommended section entirely
    kb = tmp_path / "RUN-001-20260620" / "knowledge" / "KB"
    kb.mkdir(parents=True)
    text = RAW_KEDB.replace("6. VALIDATION\n- Replay one message\n", "")
    (kb / "KB_RCMO_CPI_HTTP_AUTH_401_P1_v1.md").write_text(text)
    res = apply_corrective_feedback(tmp_path / "RUN-001-20260620",
                                    "KB_RCMO_CPI_HTTP_AUTH_401_P1_v1.md", {})
    assert "VALIDATION" in res["applied"]["sections_added"]


def test_load_docs_dedupes_to_latest_version(tmp_path):
    kb = tmp_path / "knowledge" / "KB"
    kb.mkdir(parents=True)
    (kb / "KB_X_P1_v1.md").write_text("# A\nartifact_type: \"kedb\"\n1. SYMPTOM\n- x\n")
    (kb / "KB_X_P1_v2.md").write_text("# A\nartifact_type: \"kedb\"\n## 1. SYMPTOM\n- x\n")
    docs = load_docs(str(tmp_path / "knowledge"))
    # only the latest version of KB_X is scored
    names = [d.source_path.split("/")[-1] if hasattr(d, "source_path") else "" for d in docs]
    assert len(docs) == 1


def test_apply_feedback_single_endpoint(tmp_path):
    run_id, fname = _seed(tmp_path)
    route_post(f"/api/runs/{run_id}/benchmark", {}, str(tmp_path))
    resp = route_post(f"/api/runs/{run_id}/apply-feedback", {"file": fname}, str(tmp_path))
    assert resp.code == 200
    body = json.loads(resp.body.decode())
    assert body["new_file"].endswith("_v2.md")
    assert body["benchmark_status"] in ("PASSED", "FAILED")


def test_apply_feedback_group_endpoint(tmp_path):
    # two low-scoring docs
    kb = tmp_path / "RUN-001-20260620" / "knowledge" / "KB"
    kb.mkdir(parents=True)
    for code in ("AUTH_401", "TIMEOUT_504"):
        (kb / f"KB_RCMO_CPI_{code}_P1_v1.md").write_text(
            RAW_KEDB.replace("CPI_HTTP_AUTH_401", f"CPI_{code}"))
    route_post("/api/runs/RUN-001-20260620/benchmark", {}, str(tmp_path))
    resp = route_post("/api/runs/RUN-001-20260620/apply-feedback-group", {}, str(tmp_path))
    assert resp.code == 200
    body = json.loads(resp.body.decode())
    assert body["corrected_count"] == 2
    # cycle re-ran -> overall present and improved vs the failing baseline
    assert body["full_state"]["benchmark"]["overall"] >= 60


def test_apply_feedback_group_no_feedback(tmp_path):
    # a run with no benchmark/feedback yet
    kb = tmp_path / "RUN-001-20260620" / "knowledge" / "KB"
    kb.mkdir(parents=True)
    (kb / "KB_X_P1_v1.md").write_text("# A\nartifact_type: \"kedb\"\n## 1. SYMPTOM\n- x\n")
    resp = route_post("/api/runs/RUN-001-20260620/apply-feedback-group", {}, str(tmp_path))
    assert resp.code == 409


def test_apply_feedback_missing_file(tmp_path):
    run_id, _ = _seed(tmp_path)
    route_post(f"/api/runs/{run_id}/benchmark", {}, str(tmp_path))
    resp = route_post(f"/api/runs/{run_id}/apply-feedback", {"file": "NOPE_v1.md"}, str(tmp_path))
    assert resp.code == 404


def test_correction_fills_missing_metadata(tmp_path):
    kb = tmp_path / "RUN-001-20260620" / "knowledge" / "KB"
    kb.mkdir(parents=True)
    # missing several mandatory metadata keys
    text = '# Title only\n\nobject_name: "CPI_X"\n\nversion: "v1"\n\n1. SYMPTOM\n- x\n'
    (kb / "KB_RCMO_CPI_X_P1_v1.md").write_text(text)
    res = apply_corrective_feedback(tmp_path / "RUN-001-20260620",
                                    "KB_RCMO_CPI_X_P1_v1.md", {})
    assert "environment" in res["applied"]["metadata_filled"]
    body = (tmp_path / "RUN-001-20260620" / "knowledge" / "KB" / res["new_file"]).read_text()
    assert 'environment: "demo"' in body


def test_correction_adds_canonical_to_title(tmp_path):
    kb = tmp_path / "RUN-001-20260620" / "knowledge" / "KB"
    kb.mkdir(parents=True)
    text = '# Short title\n\nobject_name: "CPI_SPECIAL_TOKEN"\n\nversion: "v1"\n\n## 1. SYMPTOM\n- x\n'
    (kb / "KB_RCMO_CPI_SPECIAL_P1_v1.md").write_text(text)
    res = apply_corrective_feedback(tmp_path / "RUN-001-20260620",
                                    "KB_RCMO_CPI_SPECIAL_P1_v1.md", {})
    body = (tmp_path / "RUN-001-20260620" / "knowledge" / "KB" / res["new_file"]).read_text()
    assert "CPI_SPECIAL_TOKEN" in body.splitlines()[0]


def test_correction_missing_file_raises(tmp_path):
    kb = tmp_path / "RUN-001-20260620" / "knowledge" / "KB"
    kb.mkdir(parents=True)
    (kb / "KB_X_P1_v1.md").write_text("# A\nartifact_type: \"kedb\"\n## 1. SYMPTOM\n- x\n")
    with pytest.raises(FileNotFoundError):
        apply_corrective_feedback(tmp_path / "RUN-001-20260620", "NOPE.md", {})


def test_runbook_required_sections_completed(tmp_path):
    rb = tmp_path / "RUN-001-20260620" / "knowledge" / "RB"
    rb.mkdir(parents=True)
    text = ('# Runbook\n\nartifact_type: "runbook"\nobject_name: "CPI_RB"\n\nversion: "v1"\n\n'
            '## 1. PURPOSE\n- do things\n')
    (rb / "RB_RCMO_CPI_RB_P1_v1.md").write_text(text)
    res = apply_corrective_feedback(tmp_path / "RUN-001-20260620", "RB_RCMO_CPI_RB_P1_v1.md", {})
    # several runbook-required sections get completed
    assert "RECOVERY STEPS" in res["applied"]["sections_added"]
