"""Integration tests — catalog docs and interface inventory generation."""

from pathlib import Path
import pytest

from platform_a.generators.catalog_artifacts import (
    InterfaceRecord, generate_catalog_doc, generate_interface_inventory, make_doc_filename,
)


@pytest.fixture
def iface():
    return InterfaceRecord(
        customer_id="RCMO", system_id="CPI-RCMO", sap_sid="CPI",
        object_name="IFLOW_CUSTOMER_SYNC", interface_name="IFLOW_CUSTOMER_SYNC",
        integration_flow_id="IFLOW_CUSTOMER_SYNC",
        package_name="01 - Configurations", package_id="FIRST", priority="P3",
        sender_system="S4-RCMO", receiver_system="CPI-RCMO",
        sender_adapter="HTTPS", receiver_adapter="OData",
        mappings=["CustomerSync_MM"], endpoint_address="/odata/v2/Customers",
        credential_alias="RCMO_OAUTH", runtime_failed_count=2, runtime_completed_count=120,
        error_signals=["CPI_HTTP_404"],
    )


def test_catalog_doc_is_documentation_type(iface):
    doc = generate_catalog_doc(iface)
    assert doc.metadata.document_type == "documentation"
    assert doc.metadata.artifact_type == "documentation"
    assert doc.metadata.validate() == []


def test_interface_inventory_keeps_artifact_type(iface):
    inv = generate_interface_inventory(iface)
    assert inv.metadata.document_type == "documentation"
    assert inv.metadata.artifact_type == "interface_inventory"
    assert inv.metadata.interface_name == "IFLOW_CUSTOMER_SYNC"


def test_interface_inventory_includes_configuration(iface):
    text = generate_interface_inventory(iface).render()
    assert "HTTPS" in text          # sender adapter
    assert "OData" in text          # receiver adapter
    assert "CustomerSync_MM" in text  # mapping
    assert "/odata/v2/Customers" in text  # endpoint


def test_catalog_doc_reflects_mpl_error_signals(iface):
    text = generate_catalog_doc(iface).render()
    assert "CPI_HTTP_404" in text


def test_doc_filename_matches_convention(iface):
    name = make_doc_filename(iface)
    assert name.startswith("DOC_RCMO_") and name.endswith("_P3_v1.md")


def test_catalog_doc_passes_policy(iface, tmp_path):
    from tests.conftest import load_validator
    v = load_validator()
    if v is None:
        import pytest
        pytest.skip("AI4BIZ validator not available in this environment")
    doc = generate_catalog_doc(iface)
    d = tmp_path / "DOC"; d.mkdir()
    p = d / doc.filename
    p.write_text(doc.render(), encoding="utf-8")
    r = v.validate_document(p.parent, p)
    assert r.category_scores["policy_compliance"] >= 90


def test_not_available_when_field_missing():
    rec = InterfaceRecord(customer_id="RCMO", system_id="CPI-RCMO", sap_sid="CPI",
        object_name="IFLOW_X", interface_name="IFLOW_X", integration_flow_id="IFLOW_X",
        package_name="pkg")
    text = generate_interface_inventory(rec).render()
    assert "Not available from tenant metadata" in text
