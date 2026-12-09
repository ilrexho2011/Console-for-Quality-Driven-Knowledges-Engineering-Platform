"""Integration tests — GenerationManager version, dedup and confirmed overwrite.

Covers the user-facing rules:
- selectable version applied to filename and metadata
- duplicate blocking per type (generation mode)
- update mode: overwrite happens ONLY after the confirm callback returns True;
  a callback that returns False (or no callback) leaves the file untouched
- write_many fan-out
"""

from pathlib import Path

from platform_a.connectors.local_mpl import LocalMPLSource
from platform_a.generators.manager import (
    GenerationManager, DuplicatePolicy, WriteOutcome, set_version,
)
from platform_a.generators.error_artifacts import generate_pair
from platform_a.generators.mpl_bridge import build_error_records


def _one_pair(source):
    recs = build_error_records(LocalMPLSource(source), "RCMO", "CPI-RCMO", "CPI")
    rec = list(recs)[0]
    return generate_pair(rec, number=42)


def test_version_applied_to_filename(mpl_fixture_path, tmp_path):
    kb, _ = _one_pair(mpl_fixture_path)
    set_version(kb, "v3")
    assert kb.metadata.version == "v3"
    assert kb.filename.endswith("_v3.md")


def test_block_duplicate_second_write(mpl_fixture_path, tmp_path):
    mgr = GenerationManager(out_root=tmp_path,
        duplicate_policy_by_type={"kedb": DuplicatePolicy.BLOCK})
    kb, _ = _one_pair(mpl_fixture_path)
    o1, _ = mgr.write(kb, "v1")
    o2, _ = mgr.write(kb, "v1")
    assert o1 == WriteOutcome.WRITTEN
    assert o2 == WriteOutcome.SKIPPED_DUPLICATE


def test_overwrite_requires_confirmation(mpl_fixture_path, tmp_path):
    # no confirm callback -> existing file is never overwritten
    mgr = GenerationManager(out_root=tmp_path,
        duplicate_policy_by_type={"kedb": DuplicatePolicy.BLOCK})
    kb, _ = _one_pair(mpl_fixture_path)
    mgr.write(kb, "v1")
    outcome, _ = mgr.write(kb, "v1", update=True)   # file exists, no callback
    assert outcome == WriteOutcome.SKIPPED_NO_CONFIRM


def test_overwrite_declined_keeps_file(mpl_fixture_path, tmp_path):
    seen = {}
    mgr = GenerationManager(out_root=tmp_path,
        duplicate_policy_by_type={"kedb": DuplicatePolicy.BLOCK},
        confirm_overwrite=lambda p, k: seen.setdefault("asked", True) and False)
    kb, _ = _one_pair(mpl_fixture_path)
    mgr.write(kb, "v1")
    outcome, _ = mgr.write(kb, "v1", update=True)
    assert outcome == WriteOutcome.SKIPPED_NO_CONFIRM
    assert seen["asked"] is True


def test_overwrite_confirmed_replaces_file(mpl_fixture_path, tmp_path):
    mgr = GenerationManager(out_root=tmp_path,
        duplicate_policy_by_type={"kedb": DuplicatePolicy.BLOCK},
        confirm_overwrite=lambda p, k: True)
    kb, _ = _one_pair(mpl_fixture_path)
    o1, path = mgr.write(kb, "v1")
    o2, _ = mgr.write(kb, "v1", update=True)
    assert o1 == WriteOutcome.WRITTEN
    assert o2 == WriteOutcome.OVERWRITTEN
    assert Path(path).exists()


def test_write_many_fans_out(mpl_fixture_path, tmp_path):
    mgr = GenerationManager(out_root=tmp_path,
        duplicate_policy_by_type={"kedb": DuplicatePolicy.BLOCK,
                                  "runbook": DuplicatePolicy.BLOCK})
    kb, rb = _one_pair(mpl_fixture_path)
    result = mgr.write_many([kb, rb], version="v1")
    assert len(result[WriteOutcome.WRITTEN.value]) == 2


def test_registry_persists_across_instances(mpl_fixture_path, tmp_path):
    kb, _ = _one_pair(mpl_fixture_path)
    GenerationManager(out_root=tmp_path,
        duplicate_policy_by_type={"kedb": DuplicatePolicy.BLOCK}).write(kb, "v1")
    # a fresh manager loads the registry and still blocks the duplicate
    mgr2 = GenerationManager(out_root=tmp_path,
        duplicate_policy_by_type={"kedb": DuplicatePolicy.BLOCK})
    outcome, _ = mgr2.write(kb, "v1")
    assert outcome == WriteOutcome.SKIPPED_DUPLICATE
