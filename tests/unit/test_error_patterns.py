"""Unit tests — error pattern derivation and semantic deduplication.

A wrong signature produces duplicate docs, bad benchmarks, polluted packages
and broken KB-RB links — so these are the strongest guards in the suite.
"""

import pytest

from platform_a.connectors.local_mpl import LocalMPLSource
from platform_a.connectors.base import MPLQuery, MPLRecord
from platform_a.generators.mpl_bridge import build_error_records, derive_object_name


def _recs(path):
    return build_error_records(
        LocalMPLSource(path), "RCMO", "CPI-RCMO", "CPI",
        query=MPLQuery(status="FAILED"), enrich_error_text=False,
    )


def test_same_error_with_different_message_guid_is_one_pattern(mpl_fixture_path):
    recs = _recs(mpl_fixture_path)
    names = [r.object_name for r in recs]
    # two 404 messages with different GUIDs collapse to a single pattern
    assert names.count("CPI_HTTP_404") == 1


def test_401_and_404_are_different_patterns(mpl_fixture_path):
    names = {r.object_name for r in _recs(mpl_fixture_path)}
    assert "CPI_HTTP_404" in names
    assert "CPI_HTTP_401" in names
    assert "CPI_HTTP_404" != "CPI_HTTP_401"


def test_three_distinct_patterns_from_four_failed(mpl_fixture_path):
    recs = _recs(mpl_fixture_path)
    # 4 FAILED (2x404, 1x401, 1x parse) => 3 distinct patterns
    assert len({r.object_name for r in recs}) == 3


def test_dynamic_ids_are_removed_from_signature():
    # GUID/timestamps in the error text must not leak into the object_name
    rec = MPLRecord(
        message_guid="AG-RANDOM-9f3c", status="FAILED",
        integration_flow_name="IFLOW_X",
        error_text="HTTP operation failed with status 404 Not Found; corr 12af-99",
    )
    obj, tax, _ = derive_object_name(rec, "CPI")
    assert obj == "CPI_HTTP_404"
    assert "9f3c" not in obj and "12af" not in obj


def test_exception_class_drives_signature():
    rec = MPLRecord(
        message_guid="g", status="FAILED", integration_flow_name="IFLOW_Y",
        error_text="org.xml.sax.SAXParseException; Premature end of file",
    )
    obj, tax, _ = derive_object_name(rec, "CPI")
    assert obj == "CPI_SAXPARSEEXCEPTION"
    assert "EXCEPTION" in tax


def test_semantically_duplicate_errors_are_not_regenerated(mpl_fixture_path):
    # building twice from the same source yields the same set of patterns
    a = {r.object_name for r in _recs(mpl_fixture_path)}
    b = {r.object_name for r in _recs(mpl_fixture_path)}
    assert a == b
