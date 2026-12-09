"""Unit tests — multi-platform source detection and normalization (APIM, AEM, …)."""

import json
import os

import pytest

from platform_a.connectors.platform_detect import (
    detect_platform, normalize_record, normalize_apim, normalize_aem,
    PLATFORM_SOURCE_TYPE,
)

FIX = os.path.join(os.path.dirname(__file__), "..", "fixtures")


def _load(platform, name):
    with open(os.path.join(FIX, platform, name), encoding="utf-8") as f:
        return json.load(f)["results"]


# ---------- APIM ----------

def test_apim_source_type_is_api_proxy():
    rec = _load("apim", "backend_502.json")[0]
    ev = normalize_record(rec)
    assert ev.source_platform == "APIM"
    assert ev.source_type == "api_proxy"


def test_apim_quota_is_classified_as_quota_failure():
    ev = normalize_record(_load("apim", "quota_exceeded.json")[0])
    assert "QUOTA" in ev.taxonomy
    assert ev.object_name in ("CPI_APIM_HTTP_429", "CPI_APIM_QUOTA")


def test_apim_policy_failure_classified():
    ev = normalize_record(_load("apim", "policy_failure.json")[0])
    assert "POLICY" in ev.taxonomy
    assert ev.object_name == "CPI_APIM_POLICY_FAILURE"


def test_apim_dynamic_request_ids_are_removed_from_signature():
    ev = normalize_record(_load("apim", "backend_502.json")[0])
    assert "aa11bb" not in ev.object_name
    assert "req" not in ev.object_name.lower()


def test_apim_missing_proxy_name_is_marked_incomplete():
    ev = normalize_record(_load("apim", "missing_proxy.json")[0])
    assert ev.incomplete is True
    assert "proxy" in ev.reason.lower()


def test_apim_same_backend_error_is_not_generated_twice():
    a = normalize_record(_load("apim", "backend_502.json")[0])
    b = normalize_record(_load("apim", "backend_502.json")[0])
    assert a.object_name == b.object_name


# ---------- AEM ----------

def test_aem_source_type_is_event_broker():
    ev = normalize_record(_load("aem", "queue_backlog.json")[0])
    assert ev.source_platform == "AEM"
    assert ev.source_type == "event_broker"


def test_aem_queue_backlog_is_not_classified_as_http_failure():
    ev = normalize_record(_load("aem", "queue_backlog.json")[0])
    assert "HTTP" not in ev.taxonomy
    assert ev.object_name == "CPI_AEM_QUEUE_BACKLOG"


def test_aem_consumer_disconnect_generates_distinct_pattern():
    backlog = normalize_record(_load("aem", "queue_backlog.json")[0])
    disc = normalize_record(_load("aem", "disconnected_consumer.json")[0])
    assert disc.object_name == "CPI_AEM_CONSUMER_DISCONNECT"
    assert disc.object_name != backlog.object_name


def test_aem_transient_and_permanent_failures_are_distinguished():
    t = normalize_record(_load("aem", "delivery_failure.json")[0])
    p = normalize_record(_load("aem", "delivery_permanent.json")[0])
    assert t.object_name == "CPI_AEM_DELIVERY_TRANSIENT"
    assert p.object_name == "CPI_AEM_DELIVERY_PERMANENT"
    assert t.object_name != p.object_name


def test_aem_redelivery_count_is_not_in_signature():
    ev = normalize_record(_load("aem", "delivery_failure.json")[0])
    assert "3" not in ev.object_name


# ---------- cross-platform edge cases ----------

def test_unknown_source_does_not_default_to_cpi():
    ev = normalize_record({"weird_field": "x", "error_text": "something"})
    assert ev.source_platform == "UNKNOWN"
    assert ev.source_platform != "CPI"


def test_platform_source_is_detected_correctly():
    assert detect_platform({"source_platform": "APIM", "proxy_name": "p"}) == "APIM"
    assert detect_platform({"source_platform": "AEM", "queue": "q"}) == "AEM"
    assert detect_platform({"IntegrationFlowName": "f", "MessageGuid": "g"}) == "CPI"
    assert detect_platform({"adapter": "SOAP", "channel": "c"}) == "PIPO"


def test_empty_monitoring_response_is_valid():
    # an empty results list normalizes to nothing, without raising
    records = []
    out = [normalize_record(r) for r in records]
    assert out == []


def test_malformed_record_does_not_raise():
    ev = normalize_record({})
    assert ev.source_platform == "UNKNOWN"
    assert ev.incomplete is True


def test_all_platforms_have_source_type_mapping():
    for p in ("CPI", "PIPO", "APIM", "AEM"):
        assert p in PLATFORM_SOURCE_TYPE


def test_malformed_record_does_not_stop_the_complete_batch():
    # a batch with one bad record still normalizes the rest
    batch = [
        {"source_platform": "APIM", "proxy_name": "p", "error_text": "HTTP 502"},
        {},  # malformed
        {"source_platform": "AEM", "queue": "q", "event_type": "backlog"},
    ]
    out = []
    for r in batch:
        try:
            out.append(normalize_record(r))
        except Exception:
            out.append(None)
    assert out[0].source_platform == "APIM"
    assert out[1].source_platform == "UNKNOWN"
    assert out[2].source_platform == "AEM"
    assert all(e is not None for e in out)


# ---------- S4H (S/4HANA) ----------

def test_s4h_source_type_is_transaction():
    ev = normalize_record(_load("s4h", "abap_dump_st22.json")[0])
    assert ev.source_platform == "S4H"
    assert ev.source_type == "transaction"


def test_s4h_abap_dump_is_classified_from_st22():
    ev = normalize_record(_load("s4h", "abap_dump_st22.json")[0])
    assert "ABAP" in ev.taxonomy and "SHORT_DUMP" in ev.taxonomy
    assert ev.object_name.startswith("S4H_ABAP_DUMP_")
    assert "MESSAGE_TYPE_X" in ev.object_name


def test_s4h_dump_id_is_not_in_signature():
    ev = normalize_record(_load("s4h", "abap_dump_st22.json")[0])
    assert "20260618" not in ev.object_name


def test_s4h_trfc_sysfail_distinct_from_idoc():
    trfc = normalize_record(_load("s4h", "trfc_sm58_sysfail.json")[0])
    idoc = normalize_record(_load("s4h", "idoc_inbound_51.json")[0])
    assert trfc.object_name == "S4H_TRFC_SYSFAIL"
    assert idoc.object_name == "S4H_IDOC_INBOUND_51"
    assert trfc.object_name != idoc.object_name


def test_s4h_idoc_inbound_status_in_pattern():
    ev = normalize_record(_load("s4h", "idoc_inbound_51.json")[0])
    assert "IDOC" in ev.taxonomy and "INBOUND" in ev.taxonomy
    assert ev.object_name == "S4H_IDOC_INBOUND_51"


def test_s4h_qrfc_connection_error_classified():
    ev = normalize_record(_load("s4h", "qrfc_smq2_conn.json")[0])
    assert ev.source_platform == "S4H"
    assert "RFC" in ev.taxonomy or "TRFC" in ev.taxonomy


def test_s4h_queue_is_not_classified_as_aem():
    # an S4 qRFC queue must not be detected as an AEM event broker queue
    rec = _load("s4h", "qrfc_smq2_conn.json")[0]
    assert detect_platform(rec) == "S4H"


def test_s4h_is_not_classified_as_cpi():
    ev = normalize_record(_load("s4h", "trfc_sm58_sysfail.json")[0])
    assert ev.source_platform == "S4H"
    assert not ev.object_name.startswith("CPI")


def test_s4h_update_termination_sm13():
    ev = normalize_record({"source_platform": "S4H", "tcode": "SM13", "error_text": "update task terminated"})
    assert ev.object_name == "S4H_UPDATE_TERMINATION"


def test_s4h_generic_transaction_failure():
    ev = normalize_record({"source_platform": "S4H", "tcode": "VA01", "error_text": "sales order create failed"})
    assert ev.object_name == "S4H_TXN_VA01_ERROR"


def test_s4h_idoc_outbound_status():
    ev = normalize_record({"source_platform": "S4H", "idoc_status": "02", "sap_object": "ORDERS05"})
    assert ev.object_name == "S4H_IDOC_OUTBOUND_02"


def test_pipo_mapping_vs_adapter():
    m = normalize_record({"source_platform": "PIPO", "adapter": "SOAP", "error_text": "mapping runtime exception"})
    a = normalize_record({"source_platform": "PIPO", "adapter": "SOAP", "error_text": "channel connection refused"})
    assert m.object_name == "PIPO_MAPPING_ERROR"
    assert a.object_name == "PIPO_ADAPTER_ERROR"
