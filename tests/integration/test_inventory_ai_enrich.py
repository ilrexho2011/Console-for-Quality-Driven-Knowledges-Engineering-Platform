"""Integration tests — AI-enriched operational analysis for interface_inventory.

Governance-safe: the AI enriches ONLY the interpretive operational analysis; the
CPIView design objects (Section 4) and the literal MPL evidence (Section 5) stay
deterministic. Default OFF; deterministic fallback when no provider is available.
"""

import pytest

from platform_a.generators.catalog_artifacts import (
    build_interface_inventory_record, generate_interface_inventory,
)
from platform_a.ai.section_enrich import SectionEnricher
from platform_a.ai.assistant import Provider


class _FakeMPL:
    def __init__(self, status, ts, guid, err=""):
        self.status = status; self.log_end = ts; self.log_start = ts
        self.message_guid = guid; self.integration_flow_name = "IR23_IF00_Call_APIM_with_accessControl"
        self.error_text = err; self.custom_status = ""

    def evidence_line(self):
        return f"{self.log_end} | MessageGuid {self.message_guid}" + (
            f" | Error: {self.error_text}" if self.error_text else "")


class _FakeAssistant:
    """Returns a fixed JSON payload; used to exercise the enabled AI path."""
    def available(self): return True
    def enrich(self, prompt, text):
        return ('{"operational_analysis": ["Failures cluster on SpikeArrest '
                '(HTTP 429): rate-limit pressure; watch the APIM policy quota."]}')


def _rec():
    return build_interface_inventory_record(
        customer_id="RCMO", system_id="CPI-RCMO", sap_sid="CPI",
        object_name="CPI_IR23_IF00_CALL_APIM_ACCESSCONTROL",
        integration_flow_name="IR23_IF00_Call_APIM_with_accessControl",
        package_name="ExploreAPIM", design_context={},
        mpl_records=[_FakeMPL("FAILED", "2026-06-13T18:35:22Z", "A1", "HTTP 429 SpikeArrest POLICY_SIDE"),
                     _FakeMPL("COMPLETED", "2026-06-13T18:31:07Z", "A2")],
        status_breakdown={"FAILED": 1660, "COMPLETED": 39468})


def test_ai_off_adds_no_analysis():
    art = generate_interface_inventory(_rec())  # enricher=None
    text = art.render()
    assert "Operational analysis (AI-assisted)" not in text
    assert art.enrichment_trace is None


def test_ai_requested_without_provider_falls_back():
    art = generate_interface_inventory(_rec(), enricher=SectionEnricher.disabled())
    text = art.render()
    assert "Operational analysis (AI-assisted):" in text
    assert "correlate with the FAILED/SUCCESS evidence" in text  # deterministic fallback
    assert art.enrichment_trace is not None
    assert art.enrichment_trace.get("source") == "template_fallback"
    # literal MPL evidence stays deterministic
    assert "SpikeArrest" in text and "## 5. OPERATIONAL RELEVANCE" in text


def test_ai_enabled_uses_model_bullets():
    enricher = SectionEnricher(assistant=_FakeAssistant(), provider=Provider.CLAUDE, model="test")
    assert enricher.enabled()
    art = generate_interface_inventory(_rec(), enricher=enricher)
    text = art.render()
    assert "Operational analysis (AI-assisted):" in text
    assert "SpikeArrest (HTTP 429): rate-limit pressure" in text
    assert art.enrichment_trace.get("source") == "ai"
    # design + evidence remain deterministic and present
    assert "## 4. CORE EXPLANATION" in text
    assert "Last runtime status: FAILED" in text
