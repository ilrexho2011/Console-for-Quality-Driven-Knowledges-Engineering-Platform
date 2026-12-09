"""Unit tests — v15.5 Scenario Lab platform-aware harvest (Proposal 4, step 1).

S4H / APIM / AEM exports carry platform-specific fields the generic MPL reader
flattens away. The platform-aware harvest runs raw records through the existing
normalize_record so the rich object_name, taxonomy and source_metadata survive,
while CPI / PIPO keep their proven path. Staging-only; nothing governed is
written here.
"""

import json

from platform_a.scenario_lab.service import (
    _exception_for,
    _harvest_local,
    _harvest_platform_aware,
)


def _write(tmp_path, name: str, records: list[dict]) -> str:
    p = tmp_path / name
    p.write_text(json.dumps({"results": records}))
    return str(p)


# ---- S4H -------------------------------------------------------------------

def test_s4h_trfc_sysfail_keeps_rich_object_name(tmp_path):
    src = _write(tmp_path, "s4h.json", [
        {"source_platform": "S4H", "status": "FAILED", "tcode": "SM58",
         "rfc_dest": "RFC_CRM_PROD", "trfc": True, "rfc_status": "SYSFAIL",
         "LogStart": "2026-06-19T07:49:41",
         "error_text": "tRFC unit SYSFAIL function module Z_SYNC not found"},
    ])
    objs, errs = _harvest_platform_aware(src, "S4")
    assert len(errs) == 1
    assert any(o.object_name == "S4H_TRFC_SYSFAIL" for o in objs)
    assert errs[0].interface_name == "RFC_CRM_PROD"
    assert errs[0].exception_class == "TRFC_SYSFAIL"


def test_s4h_idoc_inbound_status_preserved(tmp_path):
    src = _write(tmp_path, "s4h.json", [
        {"source_platform": "S4H", "status": "FAILED", "tcode": "WE02",
         "idoc_status": "51", "LogStart": "2026-06-19T07:39:41",
         "error_text": "inbound IDoc application error status 51 ORDERS05"},
    ])
    objs, errs = _harvest_platform_aware(src, "S4")
    assert any(o.object_name == "S4H_IDOC_INBOUND_51" for o in objs)
    assert errs[0].exception_class == "INBOUND_51"


def test_s4h_success_records_are_skipped(tmp_path):
    src = _write(tmp_path, "s4h.json", [
        {"source_platform": "S4H", "status": "SUCCESS", "tcode": "SM58",
         "LogStart": "2026-06-19T08:13:41", "error_text": ""},
    ])
    objs, errs = _harvest_platform_aware(src, "S4")
    assert errs == []


def test_platform_aware_beats_generic_on_s4h(tmp_path):
    """The rich harvest yields a meaningful object/exception where the generic
    reader produced an UNRESOLVED interface and a raw-text class."""
    src = _write(tmp_path, "s4h.json", [
        {"source_platform": "S4H", "status": "FAILED", "tcode": "SM58",
         "rfc_dest": "RFC_CRM_PROD", "trfc": True, "rfc_status": "SYSFAIL",
         "LogStart": "2026-06-19T07:49:41",
         "error_text": "tRFC unit SYSFAIL function module Z_SYNC not found"},
    ])
    rich_objs, rich_errs = _harvest_platform_aware(src, "S4")
    gen_objs, gen_errs = _harvest_local(src, "S4")
    assert len(rich_objs) == 1 and len(gen_objs) == 0
    assert rich_errs[0].exception_class == "TRFC_SYSFAIL"
    assert "UNRESOLVED" not in rich_errs[0].interface_name


# ---- APIM / AEM (emitted under CPI) ---------------------------------------

def test_apim_quota_maps_under_cpi(tmp_path):
    src = _write(tmp_path, "apim.json", [
        {"source_platform": "APIM", "status": "FAILED", "api_proxy": "Orders_API",
         "proxy_name": "Orders_API", "policy": "SpikeArrest",
         "error_text": "quota exceeded for plan Gold",
         "LogStart": "2026-06-20T10:00:00"},
    ])
    objs, errs = _harvest_platform_aware(src, "APIM")
    assert any(o.object_name == "CPI_APIM_QUOTA" for o in objs)
    assert errs[0].interface_name == "Orders_API"


def test_aem_queue_backlog_maps_under_cpi(tmp_path):
    src = _write(tmp_path, "aem.json", [
        {"source_platform": "AEM", "status": "FAILED", "queue": "Q.ORDERS",
         "QueueName": "Q.ORDERS",
         "error_text": "queue backlog is growing past threshold",
         "LogStart": "2026-06-20T11:00:00"},
    ])
    objs, errs = _harvest_platform_aware(src, "AEM")
    assert any(o.object_name == "CPI_AEM_QUEUE_BACKLOG" for o in objs)


# ---- dedup signature & robustness -----------------------------------------

def test_distinct_object_names_dedup_to_one_object_each(tmp_path):
    src = _write(tmp_path, "s4h.json", [
        {"source_platform": "S4H", "status": "FAILED", "tcode": "WE02",
         "idoc_status": "51", "error_text": "inbound IDoc error 51", "LogStart": "2026-06-19T07:39:41"},
        {"source_platform": "S4H", "status": "FAILED", "tcode": "WE02",
         "idoc_status": "51", "error_text": "inbound IDoc error 51 again", "LogStart": "2026-06-19T07:40:41"},
    ])
    objs, errs = _harvest_platform_aware(src, "S4")
    # same object_name -> one staged object, but both errors captured
    assert len([o for o in objs if o.object_name == "S4H_IDOC_INBOUND_51"]) == 1
    assert len(errs) == 2


def test_missing_source_returns_empty(tmp_path):
    objs, errs = _harvest_platform_aware(str(tmp_path / "nope.json"), "S4")
    assert objs == [] and errs == []


def test_exception_for_uses_object_name_tail():
    class _Ev:
        object_name = "CPI_APIM_QUOTA"
        symptom = "quota exceeded"
    assert _exception_for(_Ev(), {"error_text": "quota exceeded"}) == "APIM_QUOTA"
