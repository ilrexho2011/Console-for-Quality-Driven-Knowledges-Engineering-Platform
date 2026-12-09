"""Unit tests — v15.8 corrected same/new version behaviour (screenshot-driven).

The Apply Corrective Feedback / Regenerate dialog choices change the VERSION
behaviour:
  - "Same version (Remediated)"  -> apply on the SAME version and the SAME file:
    the filename is unchanged (no suffix), the content is rewritten in place.
  - "New version (Update v++)"    -> write a new version beside the source
    (v1 -> v2); the prior file is retained.
"""

from pathlib import Path

from platform_a.generators.regenerate import (
    resolve_version_target,
    regenerate_document,
)
from platform_a.generators.corrective_apply import apply_corrective_feedback


def _seed(tmp_path, run_id="RUN-158-20260628"):
    kb = tmp_path / run_id / "knowledge" / "KB"
    kb.mkdir(parents=True)
    body = ('# T\nartifact_type: "kedb"\nobject_name: "CPI_X"\npriority: "P2"\n'
            'version: "v1"\n\n## 1. SYMPTOM\n- x\n## 2. ERROR PATTERN\n- y\n')
    (kb / "KB_RCMO_CPI_DEMO_P2_v1.md").write_text(body)
    return run_id


# ---- resolve_version_target -----------------------------------------------

def test_same_mode_keeps_identical_filename():
    name, old, target = resolve_version_target("KB_RCMO_CPI_HTTP_404_P1_v1.md", "same")
    assert name == "KB_RCMO_CPI_HTTP_404_P1_v1.md"  # unchanged
    assert old == 1 and target == 1


def test_same_mode_is_idempotent_on_filename():
    # applying again on an already-corrected file keeps the same name
    name, _old, target = resolve_version_target(
        "KB_RCMO_CPI_HTTP_404_P1_v1.md", "same")
    assert name == "KB_RCMO_CPI_HTTP_404_P1_v1.md"
    assert target == 1


def test_new_mode_bumps_version():
    name, old, target = resolve_version_target("KB_RCMO_CPI_HTTP_404_P1_v1.md", "new")
    assert name == "KB_RCMO_CPI_HTTP_404_P1_v2.md"
    assert old == 1 and target == 2


def test_default_mode_is_new():
    name, _old, target = resolve_version_target("KB_RCMO_CPI_HTTP_404_P1_v1.md", "")
    assert name.endswith("_v2.md") and target == 2


# ---- end-to-end through the generators ------------------------------------

def test_apply_same_overwrites_same_file_and_keeps_metadata(tmp_path):
    run_id = _seed(tmp_path)
    run_dir = tmp_path / run_id
    kb = run_dir / "knowledge" / "KB"
    before = sorted(p.name for p in kb.iterdir())
    res = apply_corrective_feedback(run_dir, "KB_RCMO_CPI_DEMO_P2_v1.md", {},
                                    run_id=run_id, mode="same")
    after = sorted(p.name for p in kb.iterdir())
    # same filename, no new file created
    assert res["new_file"] == "KB_RCMO_CPI_DEMO_P2_v1.md"
    assert after == before
    assert res["new_version"] == 1
    # metadata version stays v1 in same mode
    assert 'version: "v1"' in (kb / "KB_RCMO_CPI_DEMO_P2_v1.md").read_text()


def test_apply_new_bumps_to_v2(tmp_path):
    run_id = _seed(tmp_path)
    run_dir = tmp_path / run_id
    res = apply_corrective_feedback(run_dir, "KB_RCMO_CPI_DEMO_P2_v1.md", {},
                                    run_id=run_id, mode="new")
    assert res["new_file"].endswith("_v2.md")
    new_path = run_dir / "knowledge" / "KB" / res["new_file"]
    assert 'version: "v2"' in new_path.read_text()
    # prior v1 retained
    assert (run_dir / "knowledge" / "KB" / "KB_RCMO_CPI_DEMO_P2_v1.md").exists()


def test_regenerate_same_keeps_filename(tmp_path):
    run_id = _seed(tmp_path)
    run_dir = tmp_path / run_id
    res = regenerate_document(run_dir, "KB_RCMO_CPI_DEMO_P2_v1.md", {},
                              run_id=run_id, mode="same")
    assert res["new_version"] == 1
    assert res["new_file"] == "KB_RCMO_CPI_DEMO_P2_v1.md"
