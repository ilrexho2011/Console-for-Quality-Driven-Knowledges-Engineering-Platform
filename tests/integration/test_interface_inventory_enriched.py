"""Integration tests — enriched interface_inventory docs (8-section model).

Covers the new requirements for the interface_inventory_docs category:
  1. priority is a constant P3 for the whole category;
  2. Section 4 CORE EXPLANATION carries the CPIView design objects
     (adapters, channels, content modifiers, message mappings, scripts,
     routers, other steps) plus the inter-object wiring;
  3. Section 5 OPERATIONAL RELEVANCE carries FAILED + SUCCESS evidence with
     timestamps and the current-moment status.
"""

import pytest

from platform_a.generators.catalog_artifacts import (
    InterfaceRecord,
    generate_interface_inventory,
    build_interface_inventory_record,
)


class _FakeMPL:
    """Duck-typed MPLRecord for evidence tests."""

    def __init__(self, status, ts, guid, err=""):
        self.status = status
        self.log_end = ts
        self.log_start = ts
        self.message_guid = guid
        self.integration_flow_name = "IR23_IF00_Call_APIM_with_accessControl"
        self.error_text = err
        self.custom_status = ""

    def evidence_line(self):
        parts = [self.log_end, f"MessageGuid {self.message_guid}",
                 f"Interface {self.integration_flow_name}"]
        if self.error_text:
            parts.append(f"Error: {self.error_text}")
        return " | ".join(parts)


@pytest.fixture
def design_payload():
    return {
        "found": True, "package_id": "ExploreAPIM",
        "senders": [{"system": "SAP API Management", "adapter": "HTTPS",
                     "address": "/http/accesscontrol", "auth": "ClientCertificate",
                     "credential": "APIM_CERT"}],
        "receivers": [{"system": "restcountries", "adapter": "HTTP",
                       "address": "https://restcountries.eu", "auth": "None",
                       "credential": ""}],
        "channels": [{"name": "CC_Sender", "type": "Sender"},
                     {"name": "CC_Receiver", "type": "Receiver"}],
        "mappings": [{"name": "Req_to_APIM", "type": "MessageMapping"}],
        "content_modifiers": [{"name": "SetHeaders"}],
        "scripts": [{"name": "signPayload", "file": "signPayload.groovy"}],
        "routers": [{"name": "RouteByStatus", "id": "gw1"}],
        "other_steps": [{"name": "Splitter1", "type": "Splitter"}],
        "source_flags": {"sender": "source-backed", "receiver": "source-backed",
                         "channels": "source-backed", "mappings": "source-backed",
                         "routers": "source-backed", "scripts": "source-backed"},
    }


@pytest.fixture
def mpl_records():
    return [
        _FakeMPL("FAILED", "2026-06-13T18:35:22Z", "APIM-3edc98f6c91f8e91",
                 "API Proxy restcountries_by_code returned HTTP 429 on POLICY_SIDE "
                 "for PolicyName SpikeArrest"),
        _FakeMPL("FAILED", "2026-06-13T18:30:00Z", "APIM-aaa", "HTTP 401 Unauthorized"),
        _FakeMPL("COMPLETED", "2026-06-13T18:31:07Z", "APIM-bbb"),
    ]


@pytest.fixture
def rec(design_payload, mpl_records):
    return build_interface_inventory_record(
        customer_id="RCMO", system_id="CPI-RCMO", sap_sid="CPI",
        object_name="CPI_IR23_IF00_CALL_APIM_ACCESSCONTROL",
        integration_flow_name="IR23_IF00_Call_APIM_with_accessControl",
        package_name="ExploreAPIM", design_context=design_payload,
        mpl_records=mpl_records,
        status_breakdown={"UNKNOWN": 2, "FAILED": 1660, "COMPLETED": 39468,
                          "DISCARDED": 156},
        tenant_fallback_total=41286, source_mode="live_mpl",
        runtime_source_file="resources/mpl/apim_signatures_20260613T183522Z.json",
        runtime_evidence_scope="tenant_level_fallback_no_exact_interface_match",
        runtime_evidence_modes="archived_mpl, live_mpl", technology="SAP CPI",
    )


def test_priority_is_constant_p3(rec):
    # even if a caller sets another priority, the category forces P3
    rec.priority = "P1"
    doc = generate_interface_inventory(rec)
    assert doc.metadata.priority == "P3"
    assert doc.filename.endswith("_P3_v1.md")


def test_metadata_is_interface_inventory_and_valid(rec):
    doc = generate_interface_inventory(rec)
    assert doc.metadata.artifact_type == "interface_inventory"
    assert doc.metadata.document_type == "documentation"
    assert doc.metadata.validate() == []


def test_eight_sections_present(rec):
    text = generate_interface_inventory(rec).render()
    for h in ("## 1. PURPOSE", "## 2. SCOPE", "## 3. KEY TERMS",
              "## 4. CORE EXPLANATION", "## 5. OPERATIONAL RELEVANCE",
              "## 6. RELATED ARTIFACTS", "## 7. TRACEABILITY",
              "## 8. RISKS AND OPEN POINTS"):
        assert h in text, h


def test_section4_has_design_objects_and_wiring(rec):
    text = generate_interface_inventory(rec).render()
    for token in ("SetHeaders", "Req_to_APIM", "RouteByStatus",
                  "signPayload.groovy", "Splitter1 (Splitter)"):
        assert token in text, token
    assert "Sequence flow: Sender ->" in text
    assert "Receiver" in text


def test_section5_has_failed_success_and_current_status(rec):
    text = generate_interface_inventory(rec).render()
    assert "FAILED evidence:" in text
    assert "SpikeArrest" in text                      # literal error phrase preserved
    assert "APIM-3edc98f6c91f8e91" in text            # MessageGuid preserved
    assert "SUCCESS evidence:" in text
    assert "Last runtime status: FAILED" in text
    assert "Last observed timestamp: 2026-06-13T18:35:22Z" in text


def test_no_fabrication_when_inputs_missing():
    bare = InterfaceRecord(
        customer_id="RCMO", system_id="CPI-RCMO", sap_sid="CPI",
        object_name="IFLOW_X", interface_name="IFLOW_X",
        integration_flow_id="IFLOW_X", package_name="pkg")
    text = generate_interface_inventory(bare).render()
    assert "Not available from tenant metadata" in text
    assert "no successful transmission recorded yet" in text
    # risks section flags the missing evidence
    assert "No per-event MPL evidence captured" in text
