"""Source platform detection and per-platform error normalization.

APIM and AEM are distinct sources even when they later normalize into the same
event model. Detection never defaults an unknown source to CPI — an unknown
source stays UNKNOWN so semantically different signals are not merged.

Platform -> source_type:
    CPI   -> iflow
    PIPO  -> adapter
    APIM  -> api_proxy
    AEM   -> event_broker
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

PLATFORM_SOURCE_TYPE = {
    "CPI": "iflow",
    "PIPO": "adapter",
    "APIM": "api_proxy",
    "AEM": "event_broker",
    "S4H": "transaction",
    "UNKNOWN": "unknown",
}

VALID_PLATFORMS = set(PLATFORM_SOURCE_TYPE) - {"UNKNOWN"}

_HTTP_RE = re.compile(r"\b([1-5][0-9]{2})\b")
_EXC_RE = re.compile(r"([A-Za-z_][\w.]*(?:Exception|Error))")
# dynamic ids to strip from signatures (request ids, guids, correlation ids)
_DYNAMIC_RE = re.compile(
    r"\b([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|req[-_][0-9a-z]+|corr[-_]?[0-9a-z]+|[0-9a-f]{6,})\b", re.I)


@dataclass
class NormalizedEvent:
    """Platform-agnostic normalized error event."""
    source_platform: str
    source_type: str
    object_name: str
    taxonomy: str
    symptom: str
    integration_flow_name: str = ""
    incomplete: bool = False
    reason: str = ""
    source_metadata: dict = field(default_factory=dict)


def detect_platform(record: dict) -> str:
    """Detect the source platform from an explicit field or shape. Never CPI by default."""
    explicit = (record.get("source_platform") or record.get("SourcePlatform") or "").upper()
    if explicit in VALID_PLATFORMS:
        return explicit
    # shape-based hints
    if "ApiProxy" in record or "api_proxy" in record or "proxy_name" in record:
        return "APIM"
    if "QueueName" in record or "queue" in record or "redelivery_count" in record or "consumer" in record:
        # AEM event broker queue vs S4 qRFC/tRFC queue: disambiguate by S4 markers
        if any(k in record for k in ("tcode", "transaction", "idoc_status", "rfc_dest", "queue_type")):
            return "S4H"
        return "AEM"
    if any(k in record for k in ("tcode", "transaction", "idoc_status", "rfc_dest",
                                  "dump_id", "abap_program", "qrfc", "trfc", "sap_object")):
        return "S4H"
    if "AdapterType" in record or "adapter" in record or record.get("channel"):
        return "PIPO"
    if "IntegrationFlowName" in record or "MessageGuid" in record:
        return "CPI"
    return "UNKNOWN"


def strip_dynamic(text: str) -> str:
    return _DYNAMIC_RE.sub("", text or "")


def event_signature(flow_name: str, taxonomy: str) -> str:
    """Fine, stable dedup signature for one error pattern.

    Keys a pattern by the interface/iFlow *and* the taxonomy (which already
    encodes the HTTP status code or the exception class). Two different iFlows
    that raise the same exception class therefore no longer collapse into a
    single candidate the way the coarse ``object_name`` does — that collapse is
    exactly why the KB+RB candidate list used to freeze at a handful of
    fallback patterns.

    Deterministic and human-readable (not hashed) so it can be asserted in
    tests and surfaced in diagnostics. The basis (flow + taxonomy) is chosen so
    the registry can reproduce the identical signature from stored columns,
    keeping in-batch and cross-run dedup in agreement.
    """
    flow = " ".join((flow_name or "").split()).upper()
    tax = " ".join((taxonomy or "").split()).upper()
    return f"{flow}␟{tax}"


def _cpi_subsource(obj: str) -> str:
    """APIM and AEM are sub-sources of CPI. Their object_name (which drives the
    generated filename) must carry the CPI_ prefix, e.g.:
      APIM_PROXY_TARGET_SSL_HANDSHAKE_FAILED -> CPI_APIM_PROXY_TARGET_SSL_HANDSHAKE_FAILED
      AEM_EVENT_BINDING_SERVICE_KEY_MISSING  -> CPI_AEM_EVENT_BINDING_SERVICE_KEY_MISSING
    so files resolve to KB_RCMO_CPI_APIM_..._P1_v1.md / RB_RCMO_CPI_AEM_..._P1_v1.md.
    """
    obj = (obj or "").upper()
    if obj.startswith("CPI_"):
        return obj
    return f"CPI_{obj}"


def _http_signature(text: str, prefix: str) -> tuple[str, str, str] | None:
    m = _HTTP_RE.search(text)
    if not m:
        return None
    code = m.group(1)
    klass = {"401": "AUTHENTICATION", "403": "AUTHORIZATION", "404": "NOT_FOUND",
             "429": "QUOTA", "502": "BACKEND", "503": "BACKEND", "500": "BACKEND"}.get(code, "HTTP")
    return f"{prefix}_HTTP_{code}", f"HTTP | {klass} | ERROR | {code}", f"call failed with HTTP {code}"


def normalize_cpi(rec: dict) -> NormalizedEvent:
    text = strip_dynamic(rec.get("ErrorText", rec.get("error_text", "")))
    flow = rec.get("IntegrationFlowName", rec.get("integration_flow_name", ""))
    sig = _http_signature(text, "CPI")
    if sig:
        obj, tax, sym = sig
    else:
        em = _EXC_RE.search(text)
        if em:
            cls = em.group(1).split(".")[-1].upper()
            obj, tax, sym = f"CPI_{cls}", f"RUNTIME | EXCEPTION | {cls} | FAILED", f"{em.group(1)} raised"
        else:
            obj, tax, sym = "CPI_MESSAGE_FAILED", "MPL | MESSAGE | PROCESSING | FAILED", "message failed"
    return NormalizedEvent("CPI", "iflow", obj, tax, sym, flow)


def normalize_pipo(rec: dict) -> NormalizedEvent:
    text = strip_dynamic(rec.get("error_text", rec.get("ErrorText", "")))
    flow = rec.get("interface_name", rec.get("IntegrationFlowName", ""))
    md = {k: v for k, v in {
        "channel": rec.get("channel", ""),
        "service": rec.get("service", ""),
        "interface": rec.get("interface", rec.get("interface_name", "")),
        "namespace": rec.get("namespace", ""),
        "adapter_type": rec.get("adapter_type", rec.get("adapter", rec.get("AdapterType", ""))),
        "source_subtype": "MAPPING" if "mapping" in text.lower() else "ADAPTER",
    }.items() if v}
    if "mapping" in text.lower():
        return NormalizedEvent("PIPO", "adapter", "PIPO_MAPPING_ERROR",
                               "PIPO | MAPPING | TRANSFORM | FAILED", "mapping transformation failed",
                               flow, source_metadata=md)
    return NormalizedEvent("PIPO", "adapter", "PIPO_ADAPTER_ERROR",
                           "PIPO | ADAPTER | CHANNEL | FAILED", "adapter channel error",
                           flow, source_metadata=md)


def normalize_apim(rec: dict) -> NormalizedEvent:
    proxy = rec.get("proxy_name", rec.get("ApiProxy", ""))
    text = strip_dynamic(rec.get("error_text", rec.get("fault", "")))

    def _md(subtype: str) -> dict:
        return {k: v for k, v in {
            "api_proxy": proxy,
            "product": rec.get("product", ""),
            "policy": rec.get("policy", ""),
            "backend": rec.get("backend", ""),
            "http_method": rec.get("http_method", rec.get("method", "")),
            "source_subtype": subtype,
        }.items() if v}

    if not proxy:
        return NormalizedEvent("APIM", "api_proxy", _cpi_subsource("APIM_INCOMPLETE"),
                               "APIM | UNKNOWN | INCOMPLETE | NA", "missing proxy name",
                               incomplete=True, reason="missing proxy_name",
                               source_metadata=_md("INCOMPLETE"))
    sig = _http_signature(text, "APIM")
    if sig:
        obj, tax, sym = sig
        subtype = "BACKEND"
    elif "quota" in text.lower():
        obj, tax, sym = "APIM_QUOTA", "HTTP | QUOTA | ERROR | 429", "quota exceeded"
        subtype = "QUOTA"
    elif "policy" in text.lower():
        obj, tax, sym = "APIM_POLICY_FAILURE", "APIM | POLICY | EVALUATION | FAILED", "policy evaluation failed"
        subtype = "POLICY"
    else:
        obj, tax, sym = "APIM_FAULT", "APIM | PROXY | FAULT | FAILED", "proxy fault"
        subtype = "FAULT"
    return NormalizedEvent("APIM", "api_proxy", _cpi_subsource(obj), tax, sym, proxy, source_metadata=_md(subtype))


def normalize_aem(rec: dict) -> NormalizedEvent:
    queue = rec.get("queue", rec.get("QueueName", ""))
    kind = (rec.get("event_type", rec.get("kind", "")) or "").lower()
    text = (rec.get("error_text", "") or "").lower()
    transient = rec.get("transient")

    def _md(subtype: str) -> dict:
        return {k: v for k, v in {
            "broker": rec.get("broker", ""),
            "queue": queue,
            "topic": rec.get("topic", ""),
            "consumer": rec.get("consumer", ""),
            "delivery_count": str(rec.get("delivery_count", "")) if rec.get("delivery_count") else "",
            "source_subtype": subtype,
        }.items() if v}

    if "backlog" in kind or "backlog" in text:
        obj, tax, sym = "AEM_QUEUE_BACKLOG", "AEM | QUEUE | BACKLOG | GROWING", "queue backlog is growing"
        subtype = "QUEUE"
    elif "disconnect" in kind or "disconnect" in text or "consumer" in kind:
        obj, tax, sym = "AEM_CONSUMER_DISCONNECT", "AEM | CONSUMER | DISCONNECT | LOST", "consumer disconnected"
        subtype = "CONSUMER"
    elif "deliver" in kind or "deliver" in text:
        flavour = "TRANSIENT" if transient else "PERMANENT"
        obj = f"AEM_DELIVERY_{flavour}"
        tax = f"AEM | DELIVERY | FAILURE | {flavour}"
        sym = f"{flavour.lower()} delivery failure"
        subtype = "DELIVERY"
    else:
        obj, tax, sym = "AEM_EVENT_FAILED", "AEM | EVENT | PROCESSING | FAILED", "event processing failed"
        subtype = "EVENT"
    return NormalizedEvent("AEM", "event_broker", _cpi_subsource(obj), tax, sym, queue, source_metadata=_md(subtype))


def _s4h_source_metadata(rec: dict, source_subtype: str) -> dict:
    """Extract operator-facing S4H metadata; only non-empty fields are kept.

    Empty fields are dropped so documents never render empty sections.
    """
    candidates = {
        "system_id": rec.get("system_id", ""),
        "client": rec.get("client", ""),
        "transaction": (rec.get("tcode", rec.get("transaction", "")) or "").upper() or "",
        "function_module": rec.get("function_module", ""),
        "destination": rec.get("rfc_dest", rec.get("destination", "")),
        "message_type": rec.get("message_type", ""),
        "basic_type": rec.get("basic_type", ""),
        "idoc_number": rec.get("idoc_number", ""),
        "idoc_status": str(rec.get("idoc_status", "")) if rec.get("idoc_status") else "",
        "queue_name": rec.get("queue_name", ""),
        "abap_program": rec.get("abap_program", ""),
        "source_subtype": source_subtype,
    }
    return {k: v for k, v in candidates.items() if v}


def normalize_s4h(rec: dict) -> NormalizedEvent:
    """Normalize S/4HANA signals: transactions, RFC, IDoc, qRFC/tRFC queues."""
    tcode = (rec.get("tcode", rec.get("transaction", "")) or "").upper()
    text = strip_dynamic(rec.get("error_text", "") or "")
    sap_object = rec.get("sap_object", rec.get("rfc_dest", rec.get("queue_name", "")))

    def _ev(obj, tax, sym, flow, subtype, incomplete=False, reason=""):
        return NormalizedEvent("S4H", "transaction", obj, tax, sym, flow,
                               incomplete=incomplete, reason=reason,
                               source_metadata=_s4h_source_metadata(rec, subtype))

    # empty / meaningless record -> incomplete, never an incident
    meaningful = any(rec.get(k) for k in (
        "tcode", "transaction", "idoc_status", "rfc_dest", "dump_id",
        "abap_program", "qrfc", "trfc", "queue_name", "error_text"))
    if not meaningful:
        return _ev("S4H_INCOMPLETE", "S4H | UNKNOWN | INCOMPLETE | NA",
                   "incomplete S4H record", "", "UNKNOWN",
                   incomplete=True, reason="incomplete S4H record")

    # qRFC/tRFC queue backlog: distinguish a stopped/stuck queue from a normal one
    if rec.get("queue_name") and (rec.get("event_type", "").lower() == "backlog" or "backlog" in text.lower()):
        if not rec.get("stuck") and str(rec.get("backlog_level", "")).lower() in ("normal", "low", ""):
            return _ev("S4H_QUEUE_BACKLOG", "S4H | QUEUE | BACKLOG | NORMAL",
                       "queue backlog within normal range",
                       sap_object or rec.get("queue_name", ""), "QUEUE")

    # ABAP short dump (ST22)
    if tcode == "ST22" or "dump_id" in rec or "abap_program" in rec or "dump" in text.lower():
        exc = rec.get("exception", rec.get("dump_type", "RUNTIME_ERROR"))
        cls = re.sub(r"[^A-Z0-9]+", "_", str(exc).upper()).strip("_") or "RUNTIME_ERROR"
        return _ev(f"S4H_ABAP_DUMP_{cls}", f"S4H | ABAP | SHORT_DUMP | {cls}",
                   f"ABAP short dump {exc} in ST22", sap_object or "ST22", "ST22")

    # tRFC/qRFC monitor (SM58 / SMQ1 / SMQ2)
    if tcode in ("SM58", "SMQ1", "SMQ2") or "trfc" in rec or "qrfc" in rec or "rfc_dest" in rec:
        status = (rec.get("rfc_status", rec.get("status_text", "")) or "").lower()
        if "sysfail" in status or "sysfail" in text.lower():
            obj, tax, sym = "S4H_TRFC_SYSFAIL", "S4H | TRFC | EXECUTION | SYSFAIL", "tRFC call failed with SYSFAIL"
        elif "cpic" in status or "connection" in text.lower():
            obj, tax, sym = "S4H_RFC_CONN_ERROR", "S4H | RFC | CONNECTION | FAILED", "RFC connection error"
        else:
            obj, tax, sym = "S4H_TRFC_FAILED", "S4H | TRFC | EXECUTION | FAILED", "tRFC/qRFC entry failed"
        return _ev(obj, tax, sym, sap_object or tcode, tcode or "SM58")

    # application log (SLG1 / BALHDR) — check before IDoc because the log
    # object/subobject text may legitimately contain "IDOC"
    if tcode == "SLG1" or "slg1" in text.lower():
        return _ev("S4H_SLG1_ERROR", "S4H | APPLOG | SLG1 | ERROR",
                   "application log error (SLG1)", sap_object or "SLG1", "SLG1")

    # IDoc processing (WE02 / WE05 / BD87)
    idoc_status = str(rec.get("idoc_status", "") or "")
    if idoc_status or "idoc" in text.lower() or tcode in ("WE02", "WE05", "BD87"):
        st = idoc_status.strip()
        # Inbound (>=50 domain) / outbound (<50 domain) error statuses, kept in
        # sync with the RFC source's _IDOC_INBOUND_ERR / _IDOC_OUTBOUND_ERR so the
        # OData and RFC transports classify identically and no fetched status is
        # left uncounted (previously 61/68 inbound and 05/25 outbound were missed).
        if st in ("51", "56", "61", "63", "65", "68"):
            obj, tax, sym = f"S4H_IDOC_INBOUND_{st}", f"S4H | IDOC | INBOUND | {st}", f"inbound IDoc error status {st}"
        elif st in ("02", "04", "05", "25", "26", "29"):
            obj, tax, sym = f"S4H_IDOC_OUTBOUND_{st}", f"S4H | IDOC | OUTBOUND | {st}", f"outbound IDoc error status {st}"
        else:
            obj, tax, sym = "S4H_IDOC_ERROR", "S4H | IDOC | PROCESSING | FAILED", "IDoc processing error"
        return _ev(obj, tax, sym, sap_object or "IDOC", "IDOC")

    # update termination (SM13) or generic transaction failure
    if tcode == "SM13" or "update" in text.lower():
        return _ev("S4H_UPDATE_TERMINATION", "S4H | UPDATE | TASK | TERMINATED",
                   "update task terminated", sap_object or "SM13", "SM13")

    if tcode:
        safe_tcode = re.sub(r"[^A-Z0-9]+", "_", tcode)
        return _ev(f"S4H_TXN_{safe_tcode}_ERROR", f"S4H | TRANSACTION | {safe_tcode} | FAILED",
                   f"error in transaction {tcode}", sap_object or tcode, tcode)

    return _ev("S4H_PROCESS_FAILED", "S4H | PROCESS | EXECUTION | FAILED",
               "S/4HANA process failed", sap_object, "PROCESS")


_NORMALIZERS = {
    "CPI": normalize_cpi, "PIPO": normalize_pipo,
    "APIM": normalize_apim, "AEM": normalize_aem, "S4H": normalize_s4h,
}


def normalize_record(rec: dict, platform: str | None = None) -> NormalizedEvent:
    p = (platform or detect_platform(rec)).upper()
    if p == "UNKNOWN":
        return NormalizedEvent("UNKNOWN", "unknown", "UNKNOWN_SOURCE",
                               "UNKNOWN | SOURCE | UNCLASSIFIED | NA", "unknown source",
                               incomplete=True, reason="unknown source platform")
    return _NORMALIZERS[p](rec)
