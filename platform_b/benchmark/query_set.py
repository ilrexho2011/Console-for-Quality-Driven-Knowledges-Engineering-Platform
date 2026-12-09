"""Generate a benchmark query set per the orchestration brief.

For each KEDB/Runbook document, produce queries that are NOT identical to the
title, so retrieval is genuinely tested:
  - >=3 queries for KEDB, >=5 for Runbook
  - 1 negative / distractor query (expected NOT to match this doc)
  - 1 synonym query
  - 1 dirty MPL error-text query (long, with prefixes and MessageGuid)

Each query carries the expected_doc_id so precision/recall can be computed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..benchmark.normalize import ParsedDoc

SYNONYMS = {
    "unauthorized": "access denied",
    "not found": "missing resource",
    "timeout": "no response in time",
    "malformed": "invalid format",
    "failed": "did not succeed",
    "parse": "read structure",
}


@dataclass
class Query:
    test_id: str
    query: str
    expected_doc_id: str          # "" for negative/distractor
    expected_object_name: str
    kind: str                     # signature | dirty_mpl | synonym | section | negative
    priority: str = ""
    is_negative: bool = False


def _first_evidence_line(doc: ParsedDoc) -> str:
    body = doc.section_body("MONITORING AND MPL EVIDENCE") or doc.section_body("DIAGNOSIS SIGNALS")
    for line in body.splitlines():
        if "Error:" in line or "MessageGuid" in line:
            return re.sub(r"^[-*\s]+", "", line).strip()
    return ""


def _synonym_query(phrase: str) -> str:
    out = phrase.lower()
    for k, v in SYNONYMS.items():
        if k in out:
            out = out.replace(k, v)
    return out


def queries_for_doc(doc: ParsedDoc, min_q: int | None = None) -> list[Query]:
    phrase = doc.canonical_phrase()
    obj = doc.object_name
    did = doc.document_id
    prio = doc.priority
    dtype = doc.document_type
    qs: list[Query] = []

    base_n = 0
    # 1) canonical signature (reworded from title, not identical)
    qs.append(Query(f"{did}-Q{base_n:02d}", f"how to resolve {phrase} in SAP CPI", did, obj, "signature", prio))
    base_n += 1
    # 2) object_name driven
    qs.append(Query(f"{did}-Q{base_n:02d}", f"what causes {obj} and how to fix it", did, obj, "signature", prio))
    base_n += 1
    # 3) section-targeted (recovery)
    qs.append(Query(f"{did}-Q{base_n:02d}", f"recovery steps for {phrase}", did, obj, "section", prio))
    base_n += 1

    # Runbooks get more (>=5)
    target = min_q if min_q else (5 if dtype == "runbook" else 3)
    if dtype == "runbook":
        qs.append(Query(f"{did}-Q{base_n:02d}", f"diagnosis procedure for {phrase}", did, obj, "section", prio))
        base_n += 1
        qs.append(Query(f"{did}-Q{base_n:02d}", f"when to escalate {phrase} incident", did, obj, "section", prio))
        base_n += 1

    # synonym query
    syn = _synonym_query(phrase)
    if syn != phrase.lower():
        qs.append(Query(f"{did}-Q{base_n:02d}", syn, did, obj, "synonym", prio))
        base_n += 1

    # dirty MPL error text
    ev = _first_evidence_line(doc)
    if ev:
        qs.append(Query(f"{did}-Q{base_n:02d}", ev, did, obj, "dirty_mpl", prio))
        base_n += 1

    # ensure minimum count
    while len([q for q in qs if not q.is_negative]) < target:
        qs.append(Query(f"{did}-Q{base_n:02d}", f"{phrase} troubleshooting in {dtype}", did, obj, "signature", prio))
        base_n += 1

    # negative / distractor (expected NOT to be this doc)
    qs.append(Query(
        f"{did}-QNEG", "how to configure scheduled batch export to SFTP server",
        "", obj, "negative", prio, is_negative=True,
    ))
    return qs


def queries_for_inventory(doc: ParsedDoc) -> list[Query]:
    """Discovery/impact query set for an interface_inventory doc.

    Inventory docs have no resolution flow; they are retrieved for discovery
    ("which adapter/mapping does X use") and impact/monitoring ("last failed
    status of X"). Produces >=3 non-negative queries (design + operational) that
    are NOT identical to the title, plus one negative/distractor.
    """
    obj = doc.object_name
    did = doc.document_id
    prio = doc.priority
    flow = doc.metadata.get("integration_flow_id") or doc.metadata.get("interface_id") or obj
    phrase = doc.canonical_phrase()
    qs: list[Query] = []
    n = 0

    # design / discovery (Section 4)
    qs.append(Query(f"{did}-Q{n:02d}",
                    f"which sender and receiver adapter does {flow} use", did, obj, "design", prio)); n += 1
    qs.append(Query(f"{did}-Q{n:02d}",
                    f"which message mappings, scripts and routers are in {flow}", did, obj, "design", prio)); n += 1
    qs.append(Query(f"{did}-Q{n:02d}",
                    f"which package and system does {phrase} belong to", did, obj, "design", prio)); n += 1
    # operational / impact (Section 5)
    qs.append(Query(f"{did}-Q{n:02d}",
                    f"what was the last failed status and error for {flow}", did, obj, "operational", prio)); n += 1
    qs.append(Query(f"{did}-Q{n:02d}",
                    f"current runtime status and MPL evidence for {flow}", did, obj, "operational", prio)); n += 1
    # negative / distractor (expected NOT to be this doc)
    qs.append(Query(f"{did}-QNEG",
                    "how to configure scheduled batch export to SFTP server",
                    "", obj, "negative", prio, is_negative=True))
    return qs


def build_query_set(docs: list[ParsedDoc]) -> list[Query]:
    out: list[Query] = []
    for doc in docs:
        if doc.document_type in ("runbook", "kedb"):
            out.extend(queries_for_doc(doc))
        elif doc.document_type == "interface_inventory":
            out.extend(queries_for_inventory(doc))
    return out
