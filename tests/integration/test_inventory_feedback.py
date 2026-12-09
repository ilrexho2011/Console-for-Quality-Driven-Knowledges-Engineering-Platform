"""Integration tests — corrective feedback for interface_inventory docs.

Covers Increment 5 (feedback backend):
  - a thin inventory doc (no CPIView design, no MPL evidence) raises the two
    inventory-specific categories during benchmark;
  - build_feedback emits document_type 'interface_inventory' and regeneration
    hints pointing at the interface_inventory template + the design/evidence fields.
"""

import tempfile
from pathlib import Path

from platform_a.generators.catalog_artifacts import (
    build_interface_inventory_record, generate_interface_inventory,
)
from platform_b.benchmark.orchestrator import run_benchmark, inventory_issues
from platform_b.benchmark.normalize import parse_markdown
from platform_b.feedback.corrective_feedback import build_feedback


def _thin_inventory_dir() -> Path:
    """A package with one interface_inventory doc that has no design/MPL evidence."""
    d = Path(tempfile.mkdtemp()) / "DOC"
    d.mkdir(parents=True)
    rec = build_interface_inventory_record(
        customer_id="RCMO", system_id="CPI-RCMO", sap_sid="CPI",
        object_name="CPI_IF_THIN", integration_flow_name="IF_Thin_Flow",
        package_name="pkg", design_context={}, mpl_records=[],
        runtime_evidence_scope="tenant_level_fallback_no_exact_interface_match")
    art = generate_interface_inventory(rec)
    (d / art.filename).write_text(art.render(), encoding="utf-8")
    return d


def test_inventory_issues_detect_thin_sections():
    d = _thin_inventory_dir()
    doc = parse_markdown(str(next(d.glob("*.md"))))
    cats = {i["category"] for i in inventory_issues(doc)}
    assert "core_explanation_completeness" in cats
    assert "operational_evidence_accuracy" in cats


def test_feedback_carries_inventory_categories_and_template():
    d = _thin_inventory_dir()
    bench = run_benchmark(str(d), package_id="inv")
    fb = build_feedback(bench, threshold=80)
    assert fb["feedback"], "a thin inventory doc must produce corrective feedback"
    item = fb["feedback"][0]
    assert item["document_type"] == "interface_inventory"
    issue_cats = {i["category"] for i in item["issues"]}
    assert {"core_explanation_completeness", "operational_evidence_accuracy"} & issue_cats
    hints = item["regeneration_hints"]
    assert "interface_inventory_template" in hints["templates_to_adjust"]
    fields = hints["fields_to_enrich"]
    assert any("core_explanation" in f for f in fields)
    assert any("operational_relevance" in f for f in fields)


def test_inventory_issues_empty_for_non_inventory():
    class D:
        document_type = "runbook"
        def section_body(self, h): return ""
    assert inventory_issues(D()) == []
