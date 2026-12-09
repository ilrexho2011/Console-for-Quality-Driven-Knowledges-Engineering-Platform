"""Benchmark orchestrator for Platform B.

Runs the full closed-loop assessment over a knowledge package folder:
  normalize -> chunk -> index (BM25 + dense + hybrid) -> query set ->
  retrieval metrics -> per-doc static scores -> weighted readiness score.

Produces a result dict matching benchmark_result_schema.json plus per-document
detail used by the corrective feedback generator.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .normalize import ParsedDoc, parse_markdown
from .query_set import build_query_set
from .retrieval_metrics import evaluate_retrieval
from .scorer import (
    bm25_readiness_score, chunking_quality_score, clamp, policy_score,
)
from ..indexing.hybrid_index import HybridIndex, heading_aware_chunks

WEIGHTS = {
    "policy_compliance": 0.20,
    "bm25_readiness": 0.15,
    "chunking_quality": 0.15,
    "retrieval_precision": 0.20,
    "retrieval_recall": 0.15,
    "faithfulness": 0.10,
    "citation_accuracy": 0.05,
}

# Adapted profile for interface_inventory (descriptive docs, no answer-generation
# flow): Faithfulness is N/A and its weight is redistributed to the meaningful
# dimensions. Weights sum to 1.0 without a faithfulness term.
INVENTORY_WEIGHTS = {
    "policy_compliance": 0.25,
    "bm25_readiness": 0.20,
    "chunking_quality": 0.15,
    "retrieval_precision": 0.20,
    "retrieval_recall": 0.15,
    "citation_accuracy": 0.05,
}


def _detect_profile(docs) -> str:
    """'interface_inventory' when every scored doc is an inventory doc, else 'standard'."""
    if docs and all(d.document_type == "interface_inventory" for d in docs):
        return "interface_inventory"
    return "standard"


_NA_MARK = "Not available from tenant metadata"


def inventory_issues(doc) -> list[dict]:
    """Qualitative corrective issues for an interface_inventory doc (Increment 5).

    Advisory only — never rewrites. Emits two inventory-specific categories that
    the corrective-feedback generator maps to the interface_inventory template:
      - core_explanation_completeness: Section 4 missing CPIView design objects;
      - operational_evidence_accuracy: Section 5 missing FAILED/SUCCESS evidence.
    """
    if doc.document_type != "interface_inventory":
        return []
    issues: list[dict] = []
    core = doc.section_body("CORE EXPLANATION")
    op = doc.section_body("OPERATIONAL RELEVANCE")
    na = _NA_MARK
    if (f"Sender adapter={na}" in core or f"Receiver adapter={na}" in core
            or core.count(na) >= 3):
        issues.append({
            "category": "core_explanation_completeness", "severity": "medium",
            "message": "Section 4 CORE EXPLANATION is missing design objects "
                       "(adapters/channels/mappings/routers) from CPIView.",
            "recommendation": "Run a CPIView export for this iFlow and fill sender/"
                              "receiver adapters, channels, message mappings, scripts "
                              "and routers.",
        })
    if ("no successful transmission recorded yet" in op
            or "per-event evidence not captured" in op
            or f"Last runtime status: {na}" in op):
        issues.append({
            "category": "operational_evidence_accuracy", "severity": "medium",
            "message": "Section 5 OPERATIONAL RELEVANCE lacks per-event FAILED/SUCCESS "
                       "evidence with timestamps and MessageGuid, or the current status.",
            "recommendation": "Populate FAILED and SUCCESS evidence from a live/local MPL "
                              "export: literal error, ISO-8601 timestamp, MessageGuid.",
        })
    return issues


def status_for(score: float) -> str:
    if score >= 90:
        return "Enterprise Ready"
    if score >= 80:
        return "Ready with minor improvements"
    if score >= 70:
        return "Conditional readiness"
    if score >= 60:
        return "Needs remediation"
    return "Not ready for RAG ingestion"


_DOC_VERSION_RE = re.compile(r"^(.*)_v(\d+)\.md$")


def load_docs(package_dir: str) -> list[ParsedDoc]:
    root = Path(package_dir)
    # keep only the highest version of each logical document. A document is
    # identified by its filename stem without the _vN suffix, so v1 and v2 of
    # the same artifact are not both scored (the corrected version supersedes).
    latest: dict[str, tuple[int, Path]] = {}
    for p in root.rglob("*.md"):
        m = _DOC_VERSION_RE.match(p.name)
        if m:
            stem, ver = m.group(1), int(m.group(2))
        else:
            stem, ver = p.stem, 1
        key = str(p.parent / stem)
        if key not in latest or ver > latest[key][0]:
            latest[key] = (ver, p)
    files = sorted(path for _, path in latest.values())
    return [parse_markdown(str(p)) for p in files]


def run_benchmark(package_dir: str, package_id: str = "", mode: str = "hybrid",
                  profile: str = "auto") -> dict:
    docs = load_docs(package_dir)
    package_id = package_id or Path(package_dir).name
    run_id = str(uuid.uuid4())

    # Choose the scoring profile. 'auto' picks the adapted interface_inventory
    # profile only when every scored doc is an inventory doc; mixed/KB-RB packages
    # keep the standard 7-category model unchanged.
    profile_used = _detect_profile(docs) if profile == "auto" else profile
    weights = INVENTORY_WEIGHTS if profile_used == "interface_inventory" else WEIGHTS

    # Build the corpus index from all chunks
    all_chunks = []
    for doc in docs:
        all_chunks.extend(heading_aware_chunks(doc))
    index = HybridIndex().build(all_chunks)

    # Query set + retrieval metrics (corpus-level)
    queries = build_query_set(docs)
    rm = evaluate_retrieval(index, queries, top_k=5, mode=mode)

    # Per-document static scores
    doc_results = []
    sum_static = {"policy_compliance": 0, "bm25_readiness": 0, "chunking_quality": 0}
    for doc in docs:
        pol, pol_iss = policy_score(doc)
        bm, bm_iss = bm25_readiness_score(doc)
        ch, ch_iss = chunking_quality_score(doc)
        from .metadata_rules import check_minimal_metadata
        missing_md = check_minimal_metadata(doc.source_metadata())
        sum_static["policy_compliance"] += pol
        sum_static["bm25_readiness"] += bm
        sum_static["chunking_quality"] += ch
        doc_results.append({
            "document_id": doc.document_id,
            "filename": doc.filename,
            "document_type": doc.document_type,
            "object_name": doc.object_name,
            "priority": doc.priority,
            "category_scores": {
                "policy_compliance": pol,
                "bm25_readiness": bm,
                "chunking_quality": ch,
            },
            "issues": [
                {"category": "policy_compliance", "severity": "high", "message": m,
                 "recommendation": "Fix metadata/sections per the contract."} for m in pol_iss
            ] + [
                {"category": "bm25_readiness",
                 "severity": "high" if "title" in m else "medium", "message": m,
                 "recommendation": "Repeat canonical phrase in title and key sections."} for m in bm_iss
            ] + [
                {"category": "chunking_quality", "severity": "medium", "message": m,
                 "recommendation": "Adjust section sizes and keep headings clean."} for m in ch_iss
            ] + [
                {"category": "source_metadata", "severity": "medium",
                 "message": f"missing required source field: {f}",
                 "recommendation": "Enrich the source_metadata for this source_type."} for f in missing_md
            ] + inventory_issues(doc),
        })

    n = len(docs) or 1
    cat = {
        "policy_compliance": clamp(sum_static["policy_compliance"] / n),
        "bm25_readiness": clamp(sum_static["bm25_readiness"] / n),
        "chunking_quality": clamp(sum_static["chunking_quality"] / n),
        "retrieval_precision": clamp(rm.context_precision * 100),
        "retrieval_recall": clamp(rm.context_recall * 100),
        # Faithfulness/citation require answer traces; approximate from retrieval
        # quality and evidence presence so the gate is not silently inflated.
        "faithfulness": clamp(rm.context_recall * 100 * 0.9),
        "citation_accuracy": clamp(rm.context_precision * 100 * 0.9),
    }

    faithfulness_status = "scored"
    if profile_used == "interface_inventory":
        # Faithfulness is N/A for descriptive inventory docs — drop it so it does
        # not silently deflate the readiness score, and score on the adapted weights.
        cat.pop("faithfulness", None)
        faithfulness_status = "N/A (descriptive inventory doc — no answer-generation flow)"

    overall = clamp(sum(weights[k] * cat[k] for k in weights))

    return {
        "package_id": package_id,
        "run_id": run_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "retrieval_mode": mode,
        "profile": profile_used,
        "faithfulness_status": faithfulness_status,
        "overall_score": overall,
        "status": status_for(overall),
        "category_scores": cat,
        "retrieval_metrics": {
            "hit_at_1": round(rm.hit_at_1, 3),
            "hit_at_3": round(rm.hit_at_3, 3),
            "hit_at_5": round(rm.hit_at_5, 3),
            "mrr": round(rm.mrr, 3),
            "context_precision": round(rm.context_precision, 3),
            "context_recall": round(rm.context_recall, 3),
            "noise_ratio": round(rm.noise_ratio, 3),
            "evaluated_queries": rm.evaluated_queries,
        },
        "documents": doc_results,
        "query_count": len(queries),
    }
