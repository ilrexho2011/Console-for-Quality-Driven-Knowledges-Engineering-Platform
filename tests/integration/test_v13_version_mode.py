"""v13.0 / v15.8 — corrective feedback / regenerate honour a same/new version mode.

The Control Room asks "apply on the same version, or create a new version?"
before any Apply Corrective Feedback (single + group) or Regenerate (single +
group) action. As corrected in v15.8 the choice changes the VERSION behaviour:

  - "same" (Remediated): keep the same version number; the correction is written
    as a remediated variant of that version (e.g. v1 -> v1, file _v1_remediated).
  - "new"  (Update v++): bump to the next version (e.g. v1 -> v2).

Governance is unchanged in both modes: the prior file on disk is never
overwritten — a new file is always written beside it. These tests lock the
mode -> version/label contract and that the endpoints accept and surface it.
"""

import json
from pathlib import Path

from orchestrator.server import route_post
from platform_a.generators.regenerate import (
    regenerate_document, next_version_name, _version_label,
)
from platform_a.generators.corrective_apply import apply_corrective_feedback


def _seed(tmp_path, run_id="RUN-099-20260623"):
    kb = tmp_path / run_id / "knowledge" / "KB"
    rb = tmp_path / run_id / "knowledge" / "RB"
    kb.mkdir(parents=True); rb.mkdir(parents=True)
    body = ('# T\nartifact_type: "kedb"\nobject_name: "CPI_X"\npriority: "P2"\n'
            'version: "v1"\n\n## 1. SYMPTOM\n- x\n## 2. ERROR PATTERN\n- y\n')
    (kb / "KB_RCMO_CPI_DEMO_P2_v1.md").write_text(body)
    (rb / "RB_RCMO_CPI_DEMO_P2_v1.md").write_text(body.replace("kedb", "runbook"))
    return run_id


def test_version_label_mapping():
    assert _version_label("same", 2) == "Remediated v2"
    assert _version_label("new", 2) == "Update v2"
    # default / unknown -> new revision label
    assert _version_label(None, 3) == "Update v3"
    assert _version_label("", 5) == "Update v5"


def test_regenerate_same_mode_keeps_filename(tmp_path):
    run_id = _seed(tmp_path)
    run_dir = tmp_path / run_id
    res = regenerate_document(run_dir, "KB_RCMO_CPI_DEMO_P2_v1.md", {},
                              run_id=run_id, mode="same")
    # v15.8: same mode keeps the version number AND the same filename (in place)
    assert res["version_label"] == "Remediated v1"
    assert res["new_file"] == "KB_RCMO_CPI_DEMO_P2_v1.md"
    assert res["new_version"] == 1
    # only the one file exists (no extra variant created)
    kb = run_dir / "knowledge" / "KB"
    assert sorted(p.name for p in kb.iterdir()) == ["KB_RCMO_CPI_DEMO_P2_v1.md"]


def test_corrective_apply_same_mode_keeps_filename(tmp_path):
    run_id = _seed(tmp_path)
    run_dir = tmp_path / run_id
    res = apply_corrective_feedback(run_dir, "KB_RCMO_CPI_DEMO_P2_v1.md", {},
                                    run_id=run_id, mode="same")
    assert res["version_label"] == "Remediated v1"
    assert res["new_file"] == "KB_RCMO_CPI_DEMO_P2_v1.md"
    assert res["new_version"] == 1
    kb = run_dir / "knowledge" / "KB"
    assert sorted(p.name for p in kb.iterdir()) == ["KB_RCMO_CPI_DEMO_P2_v1.md"]


def test_corrective_apply_new_mode_bumps_version(tmp_path):
    run_id = _seed(tmp_path)
    run_dir = tmp_path / run_id
    res = apply_corrective_feedback(run_dir, "KB_RCMO_CPI_DEMO_P2_v1.md", {},
                                    run_id=run_id, mode="new")
    assert res["version_label"] == "Update v2"
    assert res["new_file"].endswith("_v2.md")
    assert res["new_version"] == 2
    # prior version retained
    assert (run_dir / "knowledge" / "KB" / "KB_RCMO_CPI_DEMO_P2_v1.md").exists()


def test_apply_feedback_endpoint_accepts_mode(tmp_path):
    run_id = _seed(tmp_path)
    # produce feedback first
    route_post(f"/api/runs/{run_id}/benchmark", {}, str(tmp_path))
    resp = route_post(f"/api/runs/{run_id}/apply-feedback",
                      {"file": "KB_RCMO_CPI_DEMO_P2_v1.md", "mode": "same"},
                      str(tmp_path))
    assert resp.code == 200
    out = json.loads(resp.body.decode())
    assert out.get("mode") == "same"
    assert out.get("version_label", "").startswith("Remediated v")


def test_apply_feedback_group_endpoint_carries_label(tmp_path):
    run_id = _seed(tmp_path)
    route_post(f"/api/runs/{run_id}/benchmark", {}, str(tmp_path))
    resp = route_post(f"/api/runs/{run_id}/apply-feedback-group",
                      {"mode": "new"}, str(tmp_path))
    assert resp.code == 200
    out = json.loads(resp.body.decode())
    assert out.get("mode") == "new"
    # group label reflects the Update bucket
    assert "Update" in (out.get("version_label") or "")


def test_regenerate_endpoint_default_mode_is_new(tmp_path):
    run_id = _seed(tmp_path)
    route_post(f"/api/runs/{run_id}/benchmark", {}, str(tmp_path))
    resp = route_post(f"/api/runs/{run_id}/regenerate",
                      {"file": "KB_RCMO_CPI_DEMO_P2_v1.md"},  # no mode -> new
                      str(tmp_path))
    assert resp.code == 200
    out = json.loads(resp.body.decode())
    assert out.get("mode") == "new"
    assert out.get("version_label", "").startswith("Update v")
