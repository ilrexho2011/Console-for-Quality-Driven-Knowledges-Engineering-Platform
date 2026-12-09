"""Integration tests — KB-RB cross-reference to the interface_inventory source.

Every atomic KB-RB that drew context from a foundational INV-run must cite that
interface_inventory doc (RELATED ARTIFACTS line + inventory_ref metadata) for
traceability and vector-DB linking. When no INV context is available, nothing is
added (no fabrication).
"""

from platform_a.generators.error_artifacts import ErrorRecord, generate_pair


def _rec(inventory_context=None):
    return ErrorRecord(
        customer_id="RCMO", system_id="CPI-RCMO", sap_sid="CPI",
        object_name="CPI_HTTP_404", title="HTTP 404 on receiver", priority="P2",
        error_pattern="HTTP | STATUS | ERROR | 404",
        symptom="the call failed with HTTP 404", root_cause="endpoint path wrong",
        fix_steps="Check the receiver endpoint. Correct the path. Replay one message.",
        interface_name="IR23_IF00_Call_APIM_with_accessControl",
        integration_flow_id="IR23_IF00_Call_APIM_with_accessControl",
        evidence=["2026-06-14 | MessageGuid E1 | Error: HTTP 404"],
        inventory_context=inventory_context)


INV_CTX = {
    "doc_id": "CAT-CPI-CPI_IR23_IF00_CALL_APIM_ACCESSCONTROL",
    "inv_doc": "DOC_RCMO_CPIRCMO_CPI_IR23_IF00_CALL_APIM_WITH_ACCESSCONTROL_P3_v1.md",
    "inv_run_id": "INV-001-20260708",
    "object_name": "CPI_IR23_IF00_CALL_APIM_WITH_ACCESSCONTROL",
    "operational": {"last_status": "FAILED", "last_timestamp": "2026-06-13T18:35:22Z"},
}


def test_kb_rb_cite_inventory_source():
    kb, rb = generate_pair(_rec(INV_CTX), number=1)
    for art in (kb, rb):
        text = art.render()
        assert ("Sourced from interface_inventory: "
                "CAT-CPI-CPI_IR23_IF00_CALL_APIM_ACCESSCONTROL") in text
        assert "INV-001-20260708" in text
        assert "Interface last runtime status (from inventory): FAILED" in text
        assert ('inventory_ref: "CAT-CPI-CPI_IR23_IF00_CALL_APIM_ACCESSCONTROL"') in text


def test_no_inventory_context_adds_nothing():
    kb, rb = generate_pair(_rec(None), number=2)
    for art in (kb, rb):
        text = art.render()
        assert "Sourced from interface_inventory" not in text
        assert "inventory_ref:" not in text
        assert "## " in text  # still a valid multi-section doc
        assert "INVENTORY CONTEXT" not in text


def test_inventory_context_block_rendered():
    ctx = dict(INV_CTX, package_name="ExploreAPIM",
               source_system="SAP API Management", target_system="restcountries")
    ctx["operational"] = {"last_status": "FAILED", "last_timestamp": "2026-06-13T18:35:22Z",
                          "status_breakdown": {"FAILED": 1660, "COMPLETED": 39468}}
    kb, rb = generate_pair(_rec(ctx), number=3)
    for art in (kb, rb):
        text = art.render()
        assert "## " in text and "INVENTORY CONTEXT" in text
        assert "Package: ExploreAPIM" in text
        assert "Systems: source SAP API Management, target restcountries" in text
        assert "Current runtime status: FAILED @ 2026-06-13T18:35:22Z" in text
        assert "Inventory source: CAT-CPI-CPI_IR23_IF00_CALL_APIM_ACCESSCONTROL" in text
