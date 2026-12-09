"""Success-baseline provider (QDKEP Faza 5).

Provides one known-good (COMPLETED) evidence line per iFlow, so an atomic KB-RB
document can contrast 2 FAILED samples against 1 SUCCESS baseline. Sourced from
the LIVE CPI MPL (Status eq 'COMPLETED', newest first), indexed once by
IntegrationFlowName.

Gated by SUCCESS_BASELINE_ENABLED (default OFF) because it performs a live query;
when disabled or unreachable, no baseline is returned and the document shows the
"no successful transmission recorded yet" marker. Nothing is fabricated — a
baseline appears only when a real COMPLETED message exists.
"""
from __future__ import annotations

import os
from typing import Optional


def _clean(v) -> str:
    v = (str(v) if v is not None else "").strip()
    return v or "n/a"


class SuccessBaselineProvider:
    """Live CPI COMPLETED baseline, indexed by IntegrationFlowName. Never raises."""

    def __init__(self, top: int = 300):
        self._top = top
        self._index: Optional[dict] = None

    def _build_index(self) -> None:
        if self._index is not None:
            return
        self._index = {}
        try:
            from ..connectors.env_loader import load_env
            from ..connectors.connections import build_cpi_config, _placeholder
            load_env()
            cfg = build_cpi_config()
            if cfg is None or _placeholder(cfg.api_base_url):
                return
            from ..connectors.cpi_live import CPILiveSource
            src = CPILiveSource(cfg)
            params = {
                "$filter": "Status eq 'COMPLETED'",
                "$orderby": "LogEnd desc",
                "$top": str(self._top),
                "$select": "MessageGuid,IntegrationFlowName,Status,LogStart,LogEnd,Sender,Receiver",
                "$format": "json",
            }
            data = src._get("MessageProcessingLogs", params).json()
            rows = (data.get("d", {}) or {}).get("results", []) if isinstance(data, dict) else []
            for r in rows:
                flow = (r.get("IntegrationFlowName") or "").strip()
                if flow and flow not in self._index:
                    self._index[flow] = self._line(r)
        except Exception:
            self._index = {}

    @staticmethod
    def _line(r: dict) -> str:
        ts = r.get("LogEnd") or r.get("LogStart") or ""
        return (f"{ts} | MessageGuid {r.get('MessageGuid', '')} | "
                f"Sender {_clean(r.get('Sender'))} | Receiver {_clean(r.get('Receiver'))} | "
                f"Status COMPLETED")

    def for_flow(self, integration_flow_name: str) -> Optional[str]:
        self._build_index()
        return (self._index or {}).get((integration_flow_name or "").strip())


def success_provider_from_env() -> Optional[SuccessBaselineProvider]:
    """Build a provider when SUCCESS_BASELINE_ENABLED is on; else None."""
    if (os.environ.get("SUCCESS_BASELINE_ENABLED", "").strip().lower()
            not in ("1", "true", "yes", "on")):
        return None
    return SuccessBaselineProvider()
