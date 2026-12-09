"""Integration tests — rich source_metadata for PIPO/APIM/AEM (parity with S4H)."""

import json
import os
from pathlib import Path
import pytest

from platform_a.connectors.platform_detect import normalize_record
from platform_a.generators.eligibility import evaluate_candidate
from platform_a.generators.event_bridge import event_to_error_record, _evidence_from_raw
from platform_a.generators.error_artifacts import generate_pair
from platform_b.benchmark.metadata_rules import check_minimal_metadata, required_fields_for

FIX = os.path.join(os.path.dirname(__file__), "..", "fixtures")
GOLDEN = os.path.join(os.path.dirname(__file__), "..", "golden")


def _pair(rel, plat, num):
    raw = json.load(open(os.path.join(FIX, rel)))["results"][0]
    ev = normalize_record(raw, platform=plat)
    cand = evaluate_candidate(ev, evidence=_evidence_from_raw(raw), raw=raw)
    rec = event_to_error_record(ev, cand, "RCMO", plat.upper() + "-RCMO", plat.upper(), raw)
    return generate_pair(rec, number=num)


# ---- PIPO ----

def test_pipo_metadata_fields_present():
    kb, rb = _pair("pipo/adapter_error.json", "pipo", 71)
    for text in (kb.render(), rb.render()):
        assert "channel: CC_SOAP_RECEIVER" in text
        assert "adapter type: SOAP" in text
        assert "interface: SI_CustomerSync" in text
        assert "namespace: urn:acme:crm:customer" in text


def test_pipo_mapping_subtype():
    raw = json.load(open(os.path.join(FIX, "pipo", "mapping_error.json")))["results"][0]
    ev = normalize_record(raw, platform="pipo")
    assert ev.object_name == "PIPO_MAPPING_ERROR"
    assert ev.source_metadata["source_subtype"] == "MAPPING"


# ---- APIM ----

def test_apim_metadata_fields_present():
    kb, rb = _pair("apim/backend_502.json", "apim", 72)
    for text in (kb.render(), rb.render()):
        assert "api proxy: orders-api-v1" in text
        assert "backend: crm-backend" in text
        assert "http method: POST" in text


def test_apim_request_id_not_in_metadata():
    raw = json.load(open(os.path.join(FIX, "apim", "backend_502.json")))["results"][0]
    ev = normalize_record(raw, platform="apim")
    assert "request_id" not in ev.source_metadata
    assert "aa11bb" not in json.dumps(ev.source_metadata)


# ---- AEM ----

def test_aem_metadata_fields_present():
    kb, rb = _pair("aem/delivery_failure.json", "aem", 73)
    for text in (kb.render(), rb.render()):
        assert "broker: BROKER_PROD" in text
        assert "queue: Q.ORDERS.IN" in text
        assert "consumer: order-consumer-1" in text
        assert "delivery count: 3" in text


# ---- no empty section / only non-empty fields ----

def test_only_non_empty_fields_kept():
    ev = normalize_record({"source_platform": "PIPO", "adapter_type": "SOAP",
                           "error_text": "channel error"}, platform="pipo")
    # service/interface/namespace absent -> must not appear
    assert "service" not in ev.source_metadata
    assert "namespace" not in ev.source_metadata
    assert ev.source_metadata.get("adapter_type") == "SOAP"


# ---- golden files ----

@pytest.mark.parametrize("name,rel,plat,num", [
    ("RB_PIPO_ADAPTER_ERROR.golden.md", "pipo/adapter_error.json", "pipo", 71),
    ("RB_APIM_HTTP_502.golden.md", "apim/backend_502.json", "apim", 72),
    ("RB_AEM_DELIVERY_TRANSIENT.golden.md", "aem/delivery_failure.json", "aem", 73),
])
def test_golden_files_match(name, rel, plat, num):
    expected = (Path(GOLDEN) / name).read_text(encoding="utf-8")
    _, rb = _pair(rel, plat, num)
    assert rb.render() == expected, f"{name} drifted; regenerate intentionally if expected"


# ---- benchmark minimal-metadata rules ----

def test_required_fields_per_subtype():
    assert "adapter_type" in required_fields_for("ADAPTER")
    assert "api_proxy" in required_fields_for("BACKEND")
    assert "queue" in required_fields_for("CONSUMER")


def test_complete_metadata_has_no_missing():
    assert check_minimal_metadata({"source_subtype": "BACKEND",
                                   "api_proxy": "p", "backend": "b"}) == []


def test_incomplete_apim_metadata_reports_missing():
    missing = check_minimal_metadata({"source_subtype": "BACKEND", "api_proxy": "p"})
    assert "backend" in missing


def test_incomplete_aem_consumer_reports_missing():
    missing = check_minimal_metadata({"source_subtype": "CONSUMER", "queue": "q"})
    assert "consumer" in missing
