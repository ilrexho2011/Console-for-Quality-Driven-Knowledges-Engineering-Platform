"""Unit tests — monitoring layer (normalization, first-seen store, sources)."""

import json
from datetime import datetime, timezone

import pytest

from platform_a.connectors.local_mpl import LocalMPLSource
from platform_a.connectors.base import MPLQuery
from platform_a.connectors.mpl_store import MPLStore, monthly_filename
from platform_a.connectors.mpl_sync import sync_failed_mpl


def test_failed_messages_are_normalized(mpl_fixture_path):
    src = LocalMPLSource(mpl_fixture_path)
    failed = list(src.fetch_mpl(MPLQuery(status="FAILED")))
    assert len(failed) == 4
    r = failed[0]
    assert r.message_guid and r.integration_flow_name and r.status == "FAILED"


def test_completed_are_excluded_from_failed_query(mpl_fixture_path):
    src = LocalMPLSource(mpl_fixture_path)
    statuses = {r.status for r in src.fetch_mpl(MPLQuery(status="FAILED"))}
    assert statuses == {"FAILED"}


def test_status_counts_reports_both(mpl_fixture_path):
    src = LocalMPLSource(mpl_fixture_path)
    counts = src.status_counts(MPLQuery())
    assert counts.get("FAILED") == 4
    assert counts.get("COMPLETED") == 2


def test_first_seen_message_is_stored_once(mpl_fixture_path, tmp_store):
    when = datetime(2026, 4, 18, tzinfo=timezone.utc)
    s1 = sync_failed_mpl(LocalMPLSource(mpl_fixture_path), tmp_store, when=when, enrich_error_text=False)
    assert s1["new_failed"] == 4
    # re-run: nothing new
    s2 = sync_failed_mpl(LocalMPLSource(mpl_fixture_path), tmp_store, when=when, enrich_error_text=False)
    assert s2["new_failed"] == 0
    assert s2["skipped_duplicate"] == 4


def test_existing_error_is_not_counted_as_new(mpl_fixture_path, tmp_store, tmp_path):
    when = datetime(2026, 4, 18, tzinfo=timezone.utc)
    sync_failed_mpl(LocalMPLSource(mpl_fixture_path), tmp_store, when=when, enrich_error_text=False)
    # a new file containing one old guid + one brand new guid
    new_file = tmp_path / "more.json"
    new_file.write_text(json.dumps({"d": {"results": [
        {"MessageGuid": "GUID-404-A", "Status": "FAILED", "IntegrationFlowName": "IFLOW_CUSTOMER_SYNC", "LogStart": "2026-04-19T00:00:00"},
        {"MessageGuid": "GUID-NEW-Z", "Status": "FAILED", "IntegrationFlowName": "IFLOW_NEW", "LogStart": "2026-04-19T00:01:00"},
    ]}}), encoding="utf-8")
    s = sync_failed_mpl(LocalMPLSource(str(new_file)), tmp_store, when=when, enrich_error_text=False)
    assert s["new_failed"] == 1
    assert s["skipped_duplicate"] == 1


def test_monthly_filename_uses_execution_time():
    assert monthly_filename(datetime(2026, 4, 5, tzinfo=timezone.utc)) == "mpl_04_2026.json"
    assert monthly_filename(datetime(2026, 12, 31, tzinfo=timezone.utc)) == "mpl_12_2026.json"


def test_cross_month_dedup_via_global_index(mpl_fixture_path, tmp_store, tmp_path):
    april = datetime(2026, 4, 18, tzinfo=timezone.utc)
    may = datetime(2026, 5, 3, tzinfo=timezone.utc)
    sync_failed_mpl(LocalMPLSource(mpl_fixture_path), tmp_store, when=april, enrich_error_text=False)
    new_file = tmp_path / "may.json"
    new_file.write_text(json.dumps({"d": {"results": [
        {"MessageGuid": "GUID-404-A", "Status": "FAILED", "IntegrationFlowName": "IFLOW_CUSTOMER_SYNC", "LogStart": "2026-05-01T00:00:00"},
        {"MessageGuid": "GUID-MAY-1", "Status": "FAILED", "IntegrationFlowName": "IFLOW_X", "LogStart": "2026-05-01T00:00:00"},
    ]}}), encoding="utf-8")
    s = sync_failed_mpl(LocalMPLSource(str(new_file)), tmp_store, when=may, enrich_error_text=False)
    assert s["new_failed"] == 1
    store = MPLStore(tmp_store)
    assert set(store.list_month_files()) == {"mpl_04_2026.json", "mpl_05_2026.json"}


def test_local_source_derives_inventory_from_flow_names(mpl_fixture_path):
    src = LocalMPLSource(mpl_fixture_path)
    names = {i.integration_flow_id for i in src.fetch_inventory()}
    assert "IFLOW_CUSTOMER_SYNC" in names
    assert "IFLOW_ORDER_OUT" in names


def test_duplicate_events_from_two_imports_are_stored_once(mpl_fixture_path, tmp_store):
    from datetime import datetime, timezone
    when = datetime(2026, 4, 18, tzinfo=timezone.utc)
    # two separate imports of the same file
    sync_failed_mpl(LocalMPLSource(mpl_fixture_path), tmp_store, when=when, enrich_error_text=False)
    s2 = sync_failed_mpl(LocalMPLSource(mpl_fixture_path), tmp_store, when=when, enrich_error_text=False)
    store = MPLStore(tmp_store)
    import json
    data = json.load(open(f"{tmp_store}/mpl_04_2026.json"))
    guids = [r["MessageGuid"] for r in data["records"]]
    assert len(guids) == len(set(guids))  # no duplicates stored
    assert s2["new_failed"] == 0
