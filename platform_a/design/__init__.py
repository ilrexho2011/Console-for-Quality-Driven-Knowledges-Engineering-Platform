"""Design intelligence (QDKEP Faza 4).

Carries the CPI design-time model (sender/receiver, adapters/channels, message
mappings, routers, Groovy/JS scripts) out of the Scenario Lab staging path and
into KB-RB generation, so each atomic document can carry accurate integration
design context. Source: the CPIView SQLite store (read-only).
"""
from .cpiview_provider import (
    DesignContext, DesignContextProvider, design_context_for_flow,
    provider_from_env, resolve_cpiview_db,
)

__all__ = [
    "DesignContext", "DesignContextProvider", "design_context_for_flow",
    "provider_from_env", "resolve_cpiview_db",
]
