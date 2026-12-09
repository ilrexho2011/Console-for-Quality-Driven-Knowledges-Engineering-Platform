"""Scenario Lab — governance invariant tests (QDKEP v15.0).

Proves, against the platform's own connectors and a real MPL fixture:
  A. One error signature -> exactly one atomic candidate (even on re-harvest).
  B. Distinct error signatures -> distinct candidates.
  C. Repeated occurrences are deduped; first-seen keeps the earliest time.
  D. The first-seen panel surfaces one row per signature.
  E. Staging never writes governed documents (boundary holds).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from platform_a.scenario_lab import (
    ScenarioLabStore,
    HarvestedError,
    canonical_error_signature,
)
from platform_a.scenario_lab.service import default_store, harvest_system

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "cpi" / "mpl_sample.json"


def _store(tmp_path) -> ScenarioLabStore:
    return default_store(tmp_path)


def test_signature_collapses_volatile_fragments():
    a = canonical_error_signature("IFLOW_X", "HTTP404",
                                  "failed at 2026-04-06T19:45:55 guid GUID-404-A")
    b = canonical_error_signature("iflow_x", "HTTP404",
                                  "failed at 2026-04-06T19:50:01 guid GUID-404-B")
    assert a == b, "timestamps/guids must not change the signature"


def test_harvest_fixture_seeds_atomic_candidates(tmp_path):
    store = _store(tmp_path)
    # harvest the real CPI fixture twice -> dedup + atomicity must hold
    s1 = harvest_system(store, "CPI-RCMO", "runtime_mpl", local_source=str(FIXTURE))
    s2 = harvest_system(store, "CPI-RCMO", "runtime_mpl", local_source=str(FIXTURE))

    assert s1["errors"] > 0, "fixture should yield FAILED records"
    # second identical harvest discovers no NEW first-seen errors
    assert s2["new_errors"] == 0, "re-harvest must not create new first-seen errors"

    candidates = store.candidate_pairs("new")
    sigs = [c["error_signature"] for c in candidates]
    # A + B: one candidate per distinct signature, no duplicates
    assert len(sigs) == len(set(sigs)), "no duplicate candidate per signature"
    assert len(candidates) == s1["new_errors"], "one candidate per first-seen error"


def test_first_seen_one_row_per_signature(tmp_path):
    store = _store(tmp_path)
    harvest_system(store, "CPI-RCMO", "runtime_mpl", local_source=str(FIXTURE))
    rows = store.first_seen_errors("CPI-RCMO")
    sigs = [r["error_signature"] for r in rows]
    assert len(sigs) == len(set(sigs)), "first-seen shows one row per signature"
    assert all(r.get("first_seen_at") for r in rows), "each row has a timestamp"


def test_repeated_occurrence_dedup_keeps_earliest(tmp_path):
    store = _store(tmp_path)
    sig_in = "IFLOW_DUP"
    e_late = HarvestedError(interface_name=sig_in, exception_class="HTTP502",
                            error_phrase="Bad Gateway", occurred_at="2026-04-06T10:00:00")
    e_early = HarvestedError(interface_name=sig_in, exception_class="HTTP502",
                             error_phrase="Bad Gateway", occurred_at="2026-04-06T08:00:00")
    # harvest late first, then early; first_seen_at must end up = earliest
    store.harvest("CPI-RCMO", "CPI", "runtime_mpl", [], [e_late])
    store.harvest("CPI-RCMO", "CPI", "runtime_mpl", [], [e_early])
    rows = [r for r in store.first_seen_errors("CPI-RCMO")
            if r["error_signature"] == e_late.signature()]
    assert len(rows) == 1
    assert rows[0]["first_seen_at"] == "2026-04-06T08:00:00"
    # still exactly one candidate for that signature
    cands = [c for c in store.candidate_pairs(None)
             if c["error_signature"] == e_late.signature()]
    assert len(cands) == 1


def test_staging_writes_no_governed_documents(tmp_path):
    store = _store(tmp_path)
    harvest_system(store, "CPI-RCMO", "runtime_mpl", local_source=str(FIXTURE))
    # the scenario_lab store must not contain any KB/RB governed markdown
    md = list(Path(store.root).rglob("*.md"))
    assert md == [], "Scenario Lab must not write governed documents"
    # governance: only json staging artifacts exist
    assert (Path(store.root) / "candidates.json").exists()
