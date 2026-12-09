"""Preliminary classification helpers for Scenario Lab (QDKEP v15.1).

- classify_priority: a preliminary, reviewable priority for a candidate based
  on the error text/exception. Re-classified at actual generation time.
- derive_interface_name: produce a SAP-CPI-style interface name per system kind
  instead of falling back to "UNKNOWN", using whatever identifiers exist.
"""
from __future__ import annotations

import re

# Patterns are checked in order; first match wins.
_P1_PATTERNS = (
    r"\b5\d{2}\b",                # HTTP 5xx
    r"timeout|timed out",
    r"connection (refused|reset|closed)",
    r"out of memory|heap space",
    r"deadlock",
    r"circuit breaker|service unavailable",
)
_P2_PATTERNS = (
    r"\b4(0[1-3]|29)\b",          # 401/402/403/429 auth/rate
    r"unauthorized|forbidden|rate limit|quota",
    r"\b404\b|not found",
    r"saxparse|xml|parse|mapping|transformation|xslt|groovy",
    r"validation|schema",
)
_P3_PATTERNS = (
    r"\b4\d{2}\b",                # other 4xx
    r"warning|deprecated",
)


def classify_priority(error_phrase: str, exception_class: str = "") -> str:
    """Preliminary priority P1..P4. Reviewable at generation time."""
    text = f"{exception_class} {error_phrase}".lower()
    for pat in _P1_PATTERNS:
        if re.search(pat, text):
            return "P1"
    for pat in _P2_PATTERNS:
        if re.search(pat, text):
            return "P2"
    for pat in _P3_PATTERNS:
        if re.search(pat, text):
            return "P3"
    return "P4" if text.strip() else "P3"


# system-kind specific prefixes for SAP-CPI-style interface names
_KIND_PREFIX = {
    "CPI": "IFLOW",
    "PIPO": "ICO",      # Integrated Configuration Object
    "S4": "IDOC",
    "APIM": "APIPROXY",
    "AEM": "EVENT",
}


def derive_interface_name(system_kind: str, *, raw_name: str = "",
                          interface_id: str = "", integration_flow_id: str = "",
                          package_id: str = "") -> str:
    """Return a meaningful interface name, never 'UNKNOWN'.

    Preference order: an explicit raw_name, then flow/interface id, then a
    composed <PREFIX>_<package>_<id> in SAP-CPI style.
    """
    for candidate in (raw_name, integration_flow_id, interface_id):
        c = (candidate or "").strip()
        if c and c.upper() != "UNKNOWN":
            return c
    prefix = _KIND_PREFIX.get(system_kind, "IF")
    parts = [prefix]
    if package_id:
        parts.append(re.sub(r"[^A-Za-z0-9]+", "_", package_id)[:24])
    tail = (interface_id or integration_flow_id or "").strip()
    if tail:
        parts.append(re.sub(r"[^A-Za-z0-9]+", "_", tail)[:24])
    name = "_".join(p for p in parts if p)
    return name if len(name) > len(prefix) else f"{prefix}_UNRESOLVED"
