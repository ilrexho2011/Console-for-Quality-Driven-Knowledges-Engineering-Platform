"""Static per-document scoring: policy, BM25 readiness, chunking quality.

This is the controlled scoring formula for Platform B. Unlike the skill's static
validator (whose chunking branch caps at 70 for compliant runbooks), this
chunking score reflects the real chunk structure produced by our heading-aware
chunker against the AI4BIZ runtime constraints:
  - every required section present and non-empty
  - no chunk below the indexer MIN_CHUNK_LENGTH (50 chars)
  - metadata preserved on every chunk
  - no oversized paragraph that would force mixed chunks
"""

from __future__ import annotations

import re

from ..benchmark.normalize import ParsedDoc
from ..indexing.hybrid_index import heading_aware_chunks

MIN_CHUNK_LENGTH = 50

RUNBOOK_REQUIRED = [
    "PURPOSE", "BUSINESS CONTEXT", "TECHNICAL LANDSCAPE",
    "MONITORING AND MPL EVIDENCE", "ERROR SIGNATURE", "KNOWN ROOT CAUSES",
    "PREREQUISITES FOR INVESTIGATION", "DIAGNOSIS STEPS", "RECOVERY STEPS",
    "ESCALATION CRITERIA", "POST-FIX VALIDATION",
]
KEDB_RECOMMENDED = [
    "SYMPTOM", "ERROR PATTERN", "ROOT CAUSE", "DIAGNOSIS SIGNALS",
    "RESOLUTION", "VALIDATION",
]
MANDATORY_META = [
    "environment", "customer_id", "system_id", "sap_sid",
    "artifact_type", "object_name", "priority",
]
ACTION_VERBS = ("check", "verify", "confirm", "compare", "replay", "restart",
                "restore", "escalate", "apply", "inspect", "validate", "solution", "fix")


def clamp(v: float) -> int:
    return int(max(0, min(100, round(v))))


def _longest_paragraph_words(text: str) -> int:
    return max((len(p.split()) for p in re.split(r"\n\s*\n", text)), default=0)


def policy_score(doc: ParsedDoc) -> tuple[int, list[str]]:
    issues: list[str] = []
    score = 100
    missing_meta = [f for f in MANDATORY_META if not doc.metadata.get(f)]
    score -= 8 * len(missing_meta)
    for f in missing_meta:
        issues.append(f"missing mandatory metadata: {f}")

    required = RUNBOOK_REQUIRED if doc.document_type == "runbook" else (
        KEDB_RECOMMENDED if doc.document_type == "kedb" else [])
    missing_sec = [s for s in required if not _section_present(doc.heading_set(), s)]
    score -= 6 * len(missing_sec)
    for s in missing_sec:
        issues.append(f"missing/renamed section: {s}")
    return clamp(score), issues


def _section_present(headings: set[str], required: str) -> bool:
    """A required section counts as present if a heading equals it OR contains it
    as a "/"-separated part. This tolerates intentional combined headings such as
    "VALIDATION / POST-FIX VALIDATION" (satisfies both "VALIDATION" and
    "POST-FIX VALIDATION") without hardcoding the merged name.
    """
    if required in headings:
        return True
    return any(required in (p.strip() for p in h.split("/")) for h in headings)


def bm25_readiness_score(doc: ParsedDoc) -> tuple[int, list[str]]:
    issues: list[str] = []
    phrase = doc.canonical_phrase().lower()
    title = doc.title.lower()
    blob = doc.raw_text.lower()
    score = 20
    if phrase and phrase in title:
        score += 30
    else:
        issues.append("canonical phrase missing from title")
    # repetition across sections
    reps = blob.count(phrase) if phrase else 0
    score += min(30, reps * 10)
    if reps < 2:
        issues.append("canonical phrase not repeated across sections")
    if doc.evidence_count() >= 2:
        score += 15
    else:
        issues.append("weak runtime evidence")
    if _longest_paragraph_words(doc.raw_text) <= 100:
        score += 5
    return clamp(score), issues


def chunking_quality_score(doc: ParsedDoc) -> tuple[int, list[str]]:
    """Controlled chunking score based on the real heading-aware chunks."""
    issues: list[str] = []
    chunks = heading_aware_chunks(doc)
    if not chunks:
        return 0, ["no chunks produced"]

    required = RUNBOOK_REQUIRED if doc.document_type == "runbook" else (
        KEDB_RECOMMENDED if doc.document_type == "kedb" else [])

    # 1) section completeness (40)
    if required:
        present = len([s for s in required if s in doc.heading_set()])
        completeness = 40 * present / len(required)
    else:
        completeness = 40  # documentation: no required runbook sections

    # 2) no undersized chunk (20)
    undersized = [c for c in chunks if len(c.text.strip()) < MIN_CHUNK_LENGTH]
    chunk_size_ok = 20 * (len(chunks) - len(undersized)) / len(chunks)
    if undersized:
        issues.append(f"{len(undersized)} chunk(s) below {MIN_CHUNK_LENGTH} chars")

    # 3) metadata preserved on every chunk (20)
    preserved = [c for c in chunks if c.metadata_preserved()]
    meta_ok = 20 * len(preserved) / len(chunks)
    if len(preserved) < len(chunks):
        issues.append("some chunks miss metadata (object_name/priority/type)")

    # 4) heading boundaries respected: one heading per chunk (10)
    boundary_ok = 10 if all(c.section_heading for c in chunks) else 5

    # 5) no oversized paragraph forcing mixed chunks (10)
    para_ok = 10 if _longest_paragraph_words(doc.raw_text) <= 120 else 4
    if para_ok < 10:
        issues.append("an oversized paragraph may create mixed chunks")

    total = completeness + chunk_size_ok + meta_ok + boundary_ok + para_ok
    return clamp(total), issues
