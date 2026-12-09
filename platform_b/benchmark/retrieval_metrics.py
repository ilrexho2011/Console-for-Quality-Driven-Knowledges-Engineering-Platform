"""Retrieval metrics computed from the query set against the hybrid index."""

from __future__ import annotations

from dataclasses import dataclass

from ..benchmark.query_set import Query
from ..indexing.hybrid_index import HybridIndex


@dataclass
class RetrievalMetrics:
    hit_at_1: float
    hit_at_3: float
    hit_at_5: float
    mrr: float
    context_precision: float
    context_recall: float
    noise_ratio: float
    evaluated_queries: int


def _doc_ids_in_order(results) -> list[str]:
    seen: list[str] = []
    for chunk, _ in results:
        if chunk.doc_id not in seen:
            seen.append(chunk.doc_id)
    return seen


def _pair_match(doc_id: str, expected_id: str) -> bool:
    """True if doc_id is the expected doc or its atomic pair.

    KB and RB of one error share the same numeric ID component (sacred rule);
    a chunk from the paired document is relevant to the same query intent.
    """
    if doc_id == expected_id:
        return True
    num = expected_id.split("-")[-1] if "-" in expected_id else ""
    return bool(num) and doc_id.split("-")[-1] == num and doc_id[:2] in ("RB", "KE") and expected_id[:2] in ("RB", "KE")


def evaluate_retrieval(
    index: HybridIndex, queries: list[Query], top_k: int = 5, mode: str = "hybrid"
) -> RetrievalMetrics:
    pos = [q for q in queries if not q.is_negative and q.expected_doc_id]
    neg = [q for q in queries if q.is_negative]

    h1 = h3 = h5 = 0
    rr_sum = 0.0
    prec_sum = 0.0
    rec_sum = 0.0

    for q in pos:
        results = index.search(q.query, top_k=top_k, mode=mode)
        ranked_docs = _doc_ids_in_order(results)
        # a hit is the expected doc OR its atomic pair
        def is_hit(d: str) -> bool:
            return _pair_match(d, q.expected_doc_id)
        if ranked_docs[:1] and is_hit(ranked_docs[0]):
            h1 += 1
        if any(is_hit(d) for d in ranked_docs[:3]):
            h3 += 1
        if any(is_hit(d) for d in ranked_docs[:5]):
            h5 += 1
        # MRR over first hit position (expected or pair)
        rank = next((i for i, d in enumerate(ranked_docs) if is_hit(d)), None)
        if rank is not None:
            rr_sum += 1.0 / (rank + 1)
        # context precision: fraction of retrieved chunks from the expected doc or pair
        rel = [c for c, _ in results if is_hit(c.doc_id)]
        prec_sum += len(rel) / max(1, len(results))
        # context recall: was the expected doc (or pair) retrieved at all
        rec_sum += 1.0 if any(is_hit(d) for d in ranked_docs) else 0.0

    n = len(pos) or 1
    # noise ratio: negative query that surfaces a strong, confident top hit
    noise = 0.0
    if neg:
        wrong = 0
        for q in neg:
            results = index.search(q.query, top_k=top_k, mode=mode)
            # absolute confidence gate: hybrid top score must clearly exceed the runner-up
            if len(results) >= 2 and results[0][1] > 0.75 and (results[0][1] - results[1][1]) > 0.25:
                wrong += 1
            elif len(results) == 1 and results[0][1] > 0.9:
                wrong += 1
        noise = wrong / len(neg)

    return RetrievalMetrics(
        hit_at_1=h1 / n,
        hit_at_3=h3 / n,
        hit_at_5=h5 / n,
        mrr=rr_sum / n,
        context_precision=prec_sum / n,
        context_recall=rec_sum / n,
        noise_ratio=noise,
        evaluated_queries=len(pos),
    )
