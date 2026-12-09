"""Dynamic corrective feedback for Platform B.

Critical principle (orchestration brief): the benchmark platform does NOT
rewrite governed documents. It emits corrective feedback JSON with regeneration
hints; controlled regeneration happens in the generator (Platform A) under user
approval.

Output conforms to corrective_feedback_schema.json:
  package_id, document_id, document_type, overall_score, status, issues,
  regeneration_hints.
"""

from __future__ import annotations

from typing import Optional

# Map our category names to the generator template knobs / metadata fields.
CATEGORY_TO_TEMPLATE = {
    "policy_compliance": "metadata_and_sections",
    "bm25_readiness": "title_and_canonical_terms",
    "chunking_quality": "section_sizing",
    "retrieval_precision": "canonical_term_disambiguation",
    "retrieval_recall": "evidence_and_synonyms",
    # interface_inventory-specific categories (Increment 5)
    "core_explanation_completeness": "interface_inventory_template",
    "operational_evidence_accuracy": "interface_inventory_template",
}

CATEGORY_TO_FIELDS = {
    "policy_compliance": ["metadata", "required_sections"],
    "bm25_readiness": ["title", "error_signature", "diagnosis_steps", "recovery_steps"],
    "chunking_quality": ["section_bodies"],
    "retrieval_precision": ["object_name", "error_pattern"],
    "retrieval_recall": ["monitoring_and_mpl_evidence", "key_terms"],
    # interface_inventory-specific categories (Increment 5)
    "core_explanation_completeness": ["core_explanation.objects", "sender_adapter",
                                      "receiver_adapter", "mappings", "routers", "scripts"],
    "operational_evidence_accuracy": ["operational_relevance.evidence",
                                      "failed_samples", "success_samples", "status_breakdown"],
}

# Human-readable labels for the seven weighted categories, matching the
# dashboard's CAT_LABELS so the Benchmark panel reads consistently.
CATEGORY_LABELS = {
    "policy_compliance": "Policy compliance",
    "bm25_readiness": "BM25 readiness",
    "chunking_quality": "Chunking quality",
    "retrieval_precision": "Retrieval precision",
    "retrieval_recall": "Retrieval recall",
    "faithfulness": "Faithfulness",
    "citation_accuracy": "Citation accuracy",
    "core_explanation_completeness": "Core explanation completeness",
    "operational_evidence_accuracy": "Operational evidence accuracy",
}

# Default cause -> action guidance per category, grounded in the AI4BIZ
# ingestion guide and the BM25 runbook authoring guideline. These are the
# fallback explanations shown when a category is weak; concrete per-document
# issue messages (when present) are surfaced alongside them. This is advisory
# only — it never rewrites a governed document.
CATEGORY_DIAGNOSTICS = {
    "policy_compliance": {
        "summary": "Documents miss mandatory metadata fields or required section headings.",
        "actions": [
            "Restore the mandatory metadata block in the fixed order (environment, customer_id, system_id, sap_sid, artifact_type, object_name, priority, interface_id, integration_flow_id, integration_flow_name, package_name, review_cycle).",
            "Add or rename any missing approved section headings; do not change heading wording between documents.",
        ],
    },
    "bm25_readiness": {
        "summary": "The canonical retrieval phrase is missing from the title or is not repeated across key sections, and/or literal runtime evidence is weak.",
        "actions": [
            "Place the exact canonical phrase (error signature / HTTP status / exception class) in the title (Rule 2).",
            "Repeat the same canonical term consistently across title, error signature, diagnosis and recovery (Rule 4); avoid synonyms.",
            "Preserve at least two literal evidence tokens from the MPL (exact error text, status code, exception class).",
        ],
    },
    "chunking_quality": {
        "summary": "Heading-aware chunks are undersized, miss metadata, or an oversized paragraph forces mixed chunks.",
        "actions": [
            "Split long paragraphs into short, action-led bullets so no oversized paragraph forces a mixed chunk.",
            "Ensure every section produces a chunk above the minimum length with metadata (object_name, priority, type) preserved.",
        ],
    },
    "retrieval_precision": {
        "summary": "The object_name or error_pattern is ambiguous, so unrelated documents are retrieved for the query intent.",
        "actions": [
            "Disambiguate object_name and error_pattern so one document maps to one query intent (Rule 1).",
            "Remove overlapping canonical terms shared with neighbouring error families.",
        ],
    },
    "retrieval_recall": {
        "summary": "Key terms and MPL evidence are too sparse, so relevant documents are not retrieved for valid queries.",
        "actions": [
            "Add the monitoring/MPL evidence and the key technical terms an operator would search for.",
            "Include common phrasings of the same error without diluting the single canonical term.",
        ],
    },
    "faithfulness": {
        "summary": "Answer content is not fully grounded in the document evidence.",
        "actions": [
            "Keep diagnosis and recovery strictly traceable to the preserved MPL evidence; never introduce values not present in evidence.",
        ],
    },
    "citation_accuracy": {
        "summary": "Cited sections do not align tightly with the supporting evidence.",
        "actions": [
            "Align each cited heading with the exact evidence it supports so citations point to the right section.",
        ],
    },
    "core_explanation_completeness": {
        "summary": "Section 4 (CORE EXPLANATION) is missing design objects from CPIView (adapters, channels, message mappings, scripts, routers) or the inter-object wiring.",
        "actions": [
            "Run a CPIView export for this iFlow and fill sender/receiver adapters, channels, message mappings, scripts and routers.",
            "Add the inter-object wiring (sequence flow, header/property propagation); mark any element still unavailable rather than fabricating it.",
        ],
    },
    "operational_evidence_accuracy": {
        "summary": "Section 5 (OPERATIONAL RELEVANCE) lacks per-event FAILED/SUCCESS evidence with timestamps and MessageGuid, or the current status is missing.",
        "actions": [
            "Populate FAILED and SUCCESS evidence from a live or local MPL export: literal error text, ISO-8601 timestamp and MessageGuid.",
            "Record the current-moment status (last MessageGuid, last timestamp, last runtime status) and the MPL status breakdown.",
        ],
    },
}



def _status_for(score: float) -> str:
    if score >= 90:
        return "Enterprise Ready"
    if score >= 80:
        return "Ready with minor improvements"
    if score >= 70:
        return "Conditional readiness"
    if score >= 60:
        return "Needs remediation"
    return "Not ready for RAG ingestion"


def _weak_categories(doc_result: dict, threshold: int = 80) -> list[str]:
    cats = doc_result.get("category_scores", {})
    return [c for c, v in cats.items() if v is not None and v < threshold]


def doc_overall(doc_result: dict) -> int:
    """Static-only document score (policy/bm25/chunking) for feedback purposes."""
    cs = doc_result.get("category_scores", {})
    parts = [cs.get("policy_compliance"), cs.get("bm25_readiness"), cs.get("chunking_quality")]
    parts = [p for p in parts if p is not None]
    return int(round(sum(parts) / len(parts))) if parts else 0


def build_feedback_for_doc(
    package_id: str, doc_result: dict, threshold: int = 80
) -> Optional[dict]:
    """Return a corrective-feedback object, or None if the doc passes."""
    overall = doc_overall(doc_result)
    weak = _weak_categories(doc_result, threshold)
    all_issues = list(doc_result.get("issues", []))
    blocking_issues = [i for i in all_issues if i.get("severity") in ("high", "critical")]

    # Qualitative categories (e.g. the interface_inventory ones) are NOT scored
    # 0-100 — they are raised only as issues. Fold such a category into `weak` on
    # a medium+ issue so an inventory doc with missing design/MPL evidence is
    # flagged even when its static score passes. IMPORTANT: this must exclude the
    # SCORED categories (policy_compliance/bm25_readiness/chunking_quality), which
    # already drive `weak` via their numeric score in `_weak_categories`.
    # Otherwise a high-scoring doc (bm25 >= threshold) would be held for
    # remediation over a minor medium issue like "weak runtime evidence".
    scored = set((doc_result.get("category_scores") or {}).keys())
    issue_cats = [i.get("category") for i in all_issues
                  if i.get("severity") in ("high", "critical", "medium")]
    for c in issue_cats:
        if c in CATEGORY_TO_TEMPLATE and c not in scored and c not in weak:
            weak.append(c)

    # A document passes if it meets the threshold, has no weak category, and no
    # blocking issue. Minor (low/medium) issues on a high-scoring doc are noted
    # but do not force remediation.
    if overall >= threshold and not weak and not blocking_issues:
        return None

    issues = blocking_issues if blocking_issues else all_issues

    templates = sorted({CATEGORY_TO_TEMPLATE.get(c, "general") for c in weak})
    fields: list[str] = []
    for c in weak:
        fields.extend(CATEGORY_TO_FIELDS.get(c, []))
    # de-dup, stable order
    seen, ordered_fields = set(), []
    for f in fields:
        if f not in seen:
            seen.add(f); ordered_fields.append(f)

    canonical = [doc_result.get("object_name", "")]
    pattern = doc_result.get("error_pattern", "")
    if pattern:
        canonical.append(pattern)

    return {
        "package_id": package_id,
        "document_id": doc_result.get("document_id", ""),
        "filename": doc_result.get("filename", ""),
        "document_type": doc_result.get("document_type", ""),
        "overall_score": overall,
        "status": _status_for(overall),
        "issues": issues if issues else [{
            "category": weak[0] if weak else "general",
            "severity": "medium",
            "message": "Document scored below the readiness threshold.",
            "recommendation": "Apply the regeneration hints and re-run the benchmark.",
        }],
        "regeneration_hints": {
            "template_to_adjust": templates[0] if templates else "general",
            "templates_to_adjust": templates,
            "fields_to_enrich": ordered_fields or ["evidence"],
            "priority": doc_result.get("priority", ""),
            "canonical_terms": [c for c in canonical if c],
            "do_not_rewrite_in_place": True,
            "regenerate_in_generator_with_approval": True,
        },
    }


def build_feedback(benchmark_result: dict, threshold: int = 80) -> dict:
    """Produce a feedback bundle for all failing documents in a benchmark run."""
    package_id = benchmark_result.get("package_id", "")
    feedback_items = []
    for doc_result in benchmark_result.get("documents", []):
        fb = build_feedback_for_doc(package_id, doc_result, threshold)
        if fb is not None:
            feedback_items.append(fb)
    return {
        "package_id": package_id,
        "run_id": benchmark_result.get("run_id", ""),
        "threshold": threshold,
        "failing_document_count": len(feedback_items),
        "promotion_decision": "promote" if not feedback_items else "hold_for_remediation",
        "feedback": feedback_items,
    }


# ---------------------------------------------------------------------------
# v15.3 (Proposal 2): run-level category diagnostics for the Benchmark tab.
#
# READ-ONLY / ADVISORY. This aggregates an already-saved benchmark result into a
# per-weak-category "cause & action" view shown under the weighted category
# bars. It does NOT rewrite any governed document and does not regenerate; it
# only explains why weak categories scored low and what would raise them.
# ---------------------------------------------------------------------------

CATEGORY_WEIGHTS = {
    "policy_compliance": 20,
    "bm25_readiness": 15,
    "chunking_quality": 15,
    "retrieval_precision": 20,
    "retrieval_recall": 15,
    "faithfulness": 10,
    "citation_accuracy": 5,
    # advisory-only inventory categories (not part of the weighted score)
    "core_explanation_completeness": 0,
    "operational_evidence_accuracy": 0,
}


def _collect_category_issues(benchmark_result: dict, category: str) -> tuple[list[dict], int]:
    """Collect distinct (message -> recommendation) issue pairs for a category.

    Returns (causes, affected_doc_count). Causes are de-duplicated by message
    and carry the document count and worst severity observed for that message.
    """
    by_message: dict[str, dict] = {}
    affected_docs: set[str] = set()
    sev_rank = {"low": 0, "medium": 1, "high": 2, "critical": 3}
    for doc in benchmark_result.get("documents", []):
        doc_id = doc.get("document_id", doc.get("filename", ""))
        for issue in doc.get("issues", []):
            if issue.get("category") != category:
                continue
            msg = issue.get("message", "").strip()
            if not msg:
                continue
            affected_docs.add(doc_id)
            entry = by_message.setdefault(msg, {
                "cause": msg,
                "recommendation": issue.get("recommendation", "").strip(),
                "severity": issue.get("severity", "medium"),
                "document_count": 0,
            })
            entry["document_count"] += 1
            if sev_rank.get(issue.get("severity", "medium"), 1) > sev_rank.get(entry["severity"], 1):
                entry["severity"] = issue.get("severity", "medium")
            if not entry["recommendation"] and issue.get("recommendation"):
                entry["recommendation"] = issue["recommendation"].strip()
    causes = sorted(
        by_message.values(),
        key=lambda c: (-sev_rank.get(c["severity"], 1), -c["document_count"], c["cause"]),
    )
    return causes, len(affected_docs)


def build_category_diagnostics(benchmark_result: dict, threshold: int = 80) -> dict:
    """Explain weak weighted categories of a benchmark run (cause & action).

    For every run-level category scoring below ``threshold`` it returns:
      - score, weight, human label,
      - a short cause summary (grounded in the ingestion / BM25 guidelines),
      - the concrete per-document issue messages observed (deduplicated, with
        document counts and severity), when the benchmark recorded any,
      - the recommended actions to raise the score,
      - the generator template/fields the regeneration would touch (advisory).

    The result is purely advisory: governed documents are never rewritten here.
    """
    cats = benchmark_result.get("category_scores", {})
    weak_categories = []
    for category, score in cats.items():
        if score is None or score >= threshold:
            continue
        causes, affected = _collect_category_issues(benchmark_result, category)
        guidance = CATEGORY_DIAGNOSTICS.get(category, {
            "summary": "Category scored below the readiness threshold.",
            "actions": ["Apply the relevant authoring guideline and re-run the benchmark."],
        })
        weak_categories.append({
            "category": category,
            "label": CATEGORY_LABELS.get(category, category.replace("_", " ").title()),
            "score": score,
            "weight": CATEGORY_WEIGHTS.get(category, 0),
            "threshold": threshold,
            "cause_summary": guidance["summary"],
            "observed_causes": causes,
            "affected_documents": affected,
            "actions": list(guidance["actions"]),
            "regeneration_hint": {
                "template_to_adjust": CATEGORY_TO_TEMPLATE.get(category, "general"),
                "fields_to_enrich": CATEGORY_TO_FIELDS.get(category, []),
                "do_not_rewrite_in_place": True,
                "regenerate_in_generator_with_approval": True,
            },
        })
    # heaviest impact first: lowest score, then highest weight
    weak_categories.sort(key=lambda c: (c["score"], -c["weight"]))
    return {
        "run_id": benchmark_result.get("run_id", ""),
        "package_id": benchmark_result.get("package_id", ""),
        "threshold": threshold,
        "overall_score": benchmark_result.get("overall_score", 0),
        "weak_category_count": len(weak_categories),
        "weak_categories": weak_categories,
    }
