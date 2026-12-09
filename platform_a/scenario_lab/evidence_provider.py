"""F4 — Evidence provider for generation (evidence-first gate).

Reads the Signals Evidence index (F1/F2) and hands the KB-RB generator the
contrastive evidence it needs — up to 2 FAILED + 1 SUCCESS model-style lines per
iFlow — plus a readiness flag so generation can be GATED to iFlows that can
actually prove their failure AND recovery (>=2 FAILED & >=1 SUCCESS).

Read-only; never fabricates. Lines are formatted to match the approved model
evidence line so Section 4 (MONITORING AND MPL EVIDENCE) stays consistent.
"""
from __future__ import annotations

import json
from pathlib import Path


def _fmt(flow: str, s: dict, default_status: str) -> str:
    """Render one evidence sample as an approved-model evidence line."""
    parts = [s.get("ts") or "n/a", f"MessageGuid {s.get('message_guid') or 'n/a'}"]
    if flow:
        parts.append(f"Interface {flow}")
    if s.get("sender"):
        parts.append(f"Sender {s['sender']}")
    if s.get("receiver"):
        parts.append(f"Receiver {s['receiver']}")
    parts.append(f"Status {s.get('status') or default_status}")
    if s.get("error"):
        parts.append(f"Error: {s['error']}")
    return " | ".join(parts)


class EvidenceProvider:
    """Flat iFlow -> evidence lookup across every system in the index."""

    def __init__(self, store):
        self._flows: dict = {}
        # Read every evidence file directly (independent of sources.json), so an
        # index written by F1/F2 is always visible to the generation gate.
        evdir = Path(store.root) / "evidence"
        if not evdir.is_dir():
            return
        for path in evdir.glob("*.json"):
            try:
                sysdoc = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            for pkg in (sysdoc.get("packages") or {}).values():
                for flow, node in (pkg.get("iflows") or {}).items():
                    prev = self._flows.get(flow)
                    if prev is None or self._score(node) > self._score(prev):
                        self._flows[flow] = node

    @staticmethod
    def _score(node: dict) -> int:
        return ((node.get("negative", {}) or {}).get("count", 0)
                + (node.get("positive", {}) or {}).get("count", 0))

    def __bool__(self) -> bool:
        return bool(self._flows)

    def has(self, flow: str) -> bool:
        return flow in self._flows

    def for_flow(self, flow: str):
        """Return {failed_lines[<=2], success_line|None, ready, failed_count,
        success_count} for an iFlow, or None when the index has nothing."""
        node = self._flows.get(flow)
        if not node:
            return None
        neg = node.get("negative", {}) or {}
        pos = node.get("positive", {}) or {}
        failed = [_fmt(flow, s, "FAILED") for s in (neg.get("samples") or [])][:2]
        pos_samples = pos.get("samples") or []
        success = _fmt(flow, pos_samples[-1], "COMPLETED") if pos_samples else None
        ready = bool((node.get("readiness") or {}).get("generation_ready"))
        return {"failed_lines": failed, "success_line": success, "ready": ready,
                "failed_count": neg.get("count", 0),
                "success_count": pos.get("count", 0)}


def evidence_provider_from_runs_root(runs_root):
    """Build an EvidenceProvider from the scenario_lab store (sibling of runs/).
    Returns None when the index is absent/empty. Never raises."""
    try:
        from .store import ScenarioLabStore
        root = Path(runs_root).resolve().parent / "scenario_lab"
        if not root.is_dir():
            return None
        prov = EvidenceProvider(ScenarioLabStore(root))
        return prov if prov else None
    except Exception:
        return None
