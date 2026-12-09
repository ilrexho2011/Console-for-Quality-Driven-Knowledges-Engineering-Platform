"""Integration tests — generation stage produces valid, paired, policy-compliant output."""

from pathlib import Path
import pytest

from platform_a.connectors.local_mpl import LocalMPLSource
from platform_a.generators.manager import GenerationManager, DuplicatePolicy
from platform_a.generators.pair_builder import build_pairs_from_source


def _build(source, out_root):
    mgr = GenerationManager(
        out_root=Path(out_root),
        duplicate_policy_by_type={"runbook": DuplicatePolicy.BLOCK, "kedb": DuplicatePolicy.BLOCK},
    )
    return build_pairs_from_source(LocalMPLSource(source), "RCMO", "CPI-RCMO", "CPI", mgr), mgr


def test_error_pattern_generates_exactly_one_kedb_runbook_pair(mpl_fixture_path, tmp_out):
    summary, _ = _build(mpl_fixture_path, tmp_out)
    assert summary["pairs"] == 3
    assert summary["kedb"]["written"] == 3
    assert summary["runbook"]["written"] == 3


def test_kedb_and_runbook_share_the_same_pair_id(mpl_fixture_path, tmp_out):
    summary, _ = _build(mpl_fixture_path, tmp_out)
    for d in summary["pairs_detail"]:
        assert d["numeric_match"] is True


def test_generated_markdown_respects_ingestion_policy(mpl_fixture_path, tmp_out):
    from tests.conftest import load_validator
    v = load_validator()
    if v is None:
        import pytest
        pytest.skip("AI4BIZ validator not available in this environment")
    _build(mpl_fixture_path, tmp_out)
    rb_dir = Path(tmp_out) / "knowledge" / "RB"
    for md in rb_dir.glob("*.md"):
        r = v.validate_document(md.parent, md)
        assert r.category_scores["policy_compliance"] == 100, md.name


def test_duplicate_generation_is_blocked(mpl_fixture_path, tmp_out):
    summary1, mgr = _build(mpl_fixture_path, tmp_out)
    # second build on same manager: all blocked
    summary2 = build_pairs_from_source(LocalMPLSource(mpl_fixture_path), "RCMO", "CPI-RCMO", "CPI", mgr)
    assert summary2["kedb"]["skipped_duplicate"] == 3
    assert summary2["runbook"]["skipped_duplicate"] == 3
