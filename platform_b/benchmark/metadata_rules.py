"""Minimal source_metadata requirements per source_type.

The benchmark checks that documents derived from a given source carry the
operator-critical fields for that source family. Missing required fields are a
medium-severity readiness issue, not a hard failure, so existing CPI documents
(which have no S4H metadata) are unaffected.
"""

from __future__ import annotations

# Required keys by source subtype (operator-critical fields).
REQUIRED_BY_SUBTYPE = {
    # S4H
    "ST22": ["system_id", "abap_program"],
    "SM58": ["system_id", "function_module", "destination"],
    "SMQ1": ["system_id", "queue_name"],
    "SMQ2": ["system_id", "queue_name"],
    "IDOC": ["system_id", "message_type", "idoc_status"],
    "SM13": ["system_id"],
    # PIPO
    "ADAPTER": ["adapter_type", "interface"],
    "MAPPING": ["interface"],
    # APIM
    "BACKEND": ["api_proxy", "backend"],
    "QUOTA": ["api_proxy"],
    "POLICY": ["api_proxy", "policy"],
    "FAULT": ["api_proxy"],
    # AEM
    "QUEUE": ["queue"],
    "CONSUMER": ["queue", "consumer"],
    "DELIVERY": ["queue", "delivery_count"],
    "EVENT": ["queue"],
}


def required_fields_for(source_subtype: str) -> list[str]:
    return REQUIRED_BY_SUBTYPE.get((source_subtype or "").upper(), [])


def check_minimal_metadata(source_metadata: dict) -> list[str]:
    """Return the list of missing required fields for this metadata's subtype.

    Empty list means the metadata satisfies its minimal requirements (or the
    subtype has no requirements, e.g. non-S4H sources).
    """
    md = source_metadata or {}
    subtype = md.get("source_subtype", "")
    required = required_fields_for(subtype)
    return [f for f in required if not md.get(f)]
