"""Indexing layer for the benchmark: chunking + BM25 + embedding + hybrid.

- Heading-aware chunking matches the AI4BIZ default for KEDB/runbooks.
- BM25 (Okapi) over tokenized chunks, no external deps.
- A deterministic hashing embedding gives an offline, reproducible vector index
  so retrieval recall/precision can be measured without a network model. (Swap
  for a real embedding service in production; the interface is the same.)
- Hybrid score combines normalized BM25 and cosine similarity.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field

from ..benchmark.normalize import ParsedDoc

_TOKEN_RE = re.compile(r"[a-z0-9]+")
EMBED_DIM = 256


def tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


@dataclass
class Chunk:
    doc_id: str
    object_name: str
    document_type: str
    priority: str
    integration_flow_id: str
    section_heading: str
    text: str
    chunk_index: int

    def metadata_preserved(self) -> bool:
        return bool(self.object_name and self.priority and self.document_type)


def heading_aware_chunks(doc: ParsedDoc, max_chars: int = 500) -> list[Chunk]:
    """One chunk per section, split further if a section exceeds max_chars."""
    chunks: list[Chunk] = []
    idx = 0
    flow = doc.metadata.get("integration_flow_id", "")
    for sec in doc.sections:
        body = f"{sec.heading}\n{sec.body}".strip()
        if not body:
            continue
        pieces = [body]
        if len(body) > max_chars:
            pieces = _split_by_size(body, max_chars)
        for piece in pieces:
            chunks.append(Chunk(
                doc_id=doc.document_id,
                object_name=doc.object_name,
                document_type=doc.document_type,
                priority=doc.priority,
                integration_flow_id=flow,
                section_heading=sec.heading,
                text=piece,
                chunk_index=idx,
            ))
            idx += 1
    return chunks


def _split_by_size(text: str, size: int) -> list[str]:
    lines = text.split("\n")
    out, cur = [], ""
    for ln in lines:
        if len(cur) + len(ln) + 1 > size and cur:
            out.append(cur.strip())
            cur = ln
        else:
            cur = f"{cur}\n{ln}".strip()
    if cur:
        out.append(cur.strip())
    return out


def embed(text: str, dim: int = EMBED_DIM) -> list[float]:
    """Deterministic hashing embedding (offline, reproducible)."""
    vec = [0.0] * dim
    for tok in tokenize(text):
        h = hash(tok) % dim
        vec[h] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


@dataclass
class HybridIndex:
    chunks: list[Chunk] = field(default_factory=list)
    _tok_chunks: list[list[str]] = field(default_factory=list)
    _df: Counter = field(default_factory=Counter)
    _avgdl: float = 0.0
    _vectors: list[list[float]] = field(default_factory=list)
    k1: float = 1.5
    b: float = 0.75

    def build(self, chunks: list[Chunk]) -> "HybridIndex":
        self.chunks = chunks
        self._tok_chunks = [tokenize(c.text) for c in chunks]
        self._df = Counter()
        for toks in self._tok_chunks:
            for t in set(toks):
                self._df[t] += 1
        self._avgdl = (sum(len(t) for t in self._tok_chunks) / len(self._tok_chunks)) if self._tok_chunks else 0.0
        self._vectors = [embed(c.text) for c in chunks]
        return self

    def _bm25_scores(self, query: str) -> list[float]:
        q = tokenize(query)
        n = len(self._tok_chunks)
        scores = [0.0] * n
        for i, toks in enumerate(self._tok_chunks):
            tf = Counter(toks)
            dl = len(toks) or 1
            s = 0.0
            for term in q:
                if term not in tf:
                    continue
                df = self._df.get(term, 0) or 1
                idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
                num = tf[term] * (self.k1 + 1)
                den = tf[term] + self.k1 * (1 - self.b + self.b * dl / (self._avgdl or 1))
                s += idf * num / den
            scores[i] = s
        return scores

    def _dense_scores(self, query: str) -> list[float]:
        qv = embed(query)
        return [cosine(qv, v) for v in self._vectors]

    @staticmethod
    def _normalize(scores: list[float]) -> list[float]:
        mx = max(scores) if scores else 0.0
        if mx <= 0:
            return [0.0] * len(scores)
        return [s / mx for s in scores]

    def search(self, query: str, top_k: int = 5, alpha: float = 0.5, mode: str = "hybrid"):
        """Return [(chunk, score)] sorted desc. mode: bm25 | dense | hybrid."""
        bm = self._normalize(self._bm25_scores(query))
        dn = self._normalize(self._dense_scores(query))
        if mode == "bm25":
            combined = bm
        elif mode == "dense":
            combined = dn
        else:
            combined = [alpha * b + (1 - alpha) * d for b, d in zip(bm, dn)]
        order = sorted(range(len(combined)), key=lambda i: -combined[i])
        return [(self.chunks[i], combined[i]) for i in order[:top_k]]
