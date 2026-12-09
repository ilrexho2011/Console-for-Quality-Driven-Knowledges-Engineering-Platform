"""Scenario Lab — Case Prediction engine (F3).

Deterministically predicts, for ONE iFlow, a test matrix of:
  * negative cases  — provoked errors (>=5 "when design allows"), each with a
    method, a config delta and/or a synthetic payload, the taxonomy it should
    provoke, a confidence and a source; and
  * positive cases  — a schema-valid payload + baseline config that should reach
    COMPLETED.

Grounded in the REAL CPIView design context (adapters/auth/endpoint, message
mappings, routers, groovy scripts, validations, externalized configurations) and
boosted by the F2 corpus priors (taxonomies actually observed for the iFlow).

Governance: this only PRODUCES material to run MANUALLY in SAP CI. It never
executes anything, never mutates a live system, and never fabricates runtime
evidence. Synthetic payloads carry only placeholder data (no real business data).

Payloads: when a real XSD is resolvable for the iFlow (xsd_resolver), a valid and
a schema-violating instance are synthesised from it; otherwise a design-derived
template is used and the case is marked source="design_template" (lower
confidence) so the operator knows to attach a real schema.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Callable, Optional

_XS = "{http://www.w3.org/2001/XMLSchema}"

# ---------------------------------------------------------------------------
# XSD -> sample XML synthesis (best-effort, standard library only)
# ---------------------------------------------------------------------------

def _placeholder(xsd_type: str) -> str:
    t = (xsd_type or "").split(":")[-1].lower()
    return {
        "string": "SAMPLE", "normalizedstring": "SAMPLE", "token": "SAMPLE",
        "int": "1", "integer": "1", "long": "1", "short": "1",
        "decimal": "1.0", "double": "1.0", "float": "1.0",
        "boolean": "true", "date": "2026-01-01",
        "datetime": "2026-01-01T00:00:00", "time": "00:00:00",
    }.get(t, "SAMPLE")


def _local(tag: str) -> str:
    return (tag or "").split(":")[-1]


def _build_element(el, ctypes: dict, omit_mandatory: list) -> str:
    name = _local(el.get("name") or "item")
    typ = el.get("type")
    ct = el.find(f"{_XS}complexType")
    if ct is None and typ and _local(typ) in ctypes:
        ct = ctypes[_local(typ)]
    if ct is not None:
        seq = ct.find(f"{_XS}sequence")
        if seq is None:
            seq = ct.find(f"{_XS}all")
        kids = seq.findall(f"{_XS}element") if seq is not None else []
        inner = ""
        for k in kids:
            min_occ = k.get("minOccurs", "1")
            if omit_mandatory[0] and min_occ != "0":
                omit_mandatory[0] = False   # drop exactly one mandatory element
                continue
            inner += _build_element(k, ctypes, omit_mandatory)
        return f"<{name}>{inner}</{name}>"
    return f"<{name}>{_placeholder(typ)}</{name}>"


def xsd_to_samples(xsd_text: str) -> Optional[tuple[str, str]]:
    """Return (valid_xml, violating_xml) synthesised from an XSD, or None.

    valid_xml     : a minimal instance with every mandatory element present.
    violating_xml : the same instance with one mandatory element removed (a
                    schema violation that provokes a validation/parse failure).
    Best-effort: returns None when the XSD cannot be parsed.
    """
    try:
        root = ET.fromstring(xsd_text)
    except Exception:
        return None
    ctypes = {ct.get("name"): ct for ct in root.findall(f"{_XS}complexType")
              if ct.get("name")}
    top = root.findall(f"{_XS}element")
    if not top:
        return None
    root_el = top[0]
    valid = _build_element(root_el, ctypes, [False])
    violating = _build_element(root_el, ctypes, [True])
    if violating == valid:
        # no mandatory child to drop -> inject an unexpected element instead
        violating = valid.replace(">", "><__unexpected__>x</__unexpected__>", 1)
    header = '<?xml version="1.0" encoding="UTF-8"?>\n'
    return header + valid, header + violating


# ---------------------------------------------------------------------------
# Design-derived template payload (fallback when no XSD is available)
# ---------------------------------------------------------------------------

def _template_payload(dc: dict, *, valid: bool = True) -> str:
    """A generic payload derived from the iFlow name + mapping fields.

    Not schema-accurate — used only when a real XSD is not resolvable. The
    violating variant omits the first field.
    """
    flow = dc.get("iflow_name") or dc.get("iflow_id") or "Message"
    root = "".join(ch for ch in flow.title().replace("_", "") if ch.isalnum()) or "Message"
    fields = []
    for m in (dc.get("mappings") or [])[:1]:
        fields.append(_local(m.get("name") or "Field1"))
    if not fields:
        fields = ["Field1", "Field2"]
    body = ""
    for i, f in enumerate(fields):
        if not valid and i == 0:
            continue  # violating: drop the first (mandatory) field
        body += f"<{f}>SAMPLE</{f}>"
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<{root}>{body}</{root}>'


# ---------------------------------------------------------------------------
# Case prediction
# ---------------------------------------------------------------------------

def _adapters(dc: dict) -> list[dict]:
    return (dc.get("channels") or []) or (
        (dc.get("senders") or []) + (dc.get("receivers") or []))


def _has_auth(dc: dict):
    for ch in _adapters(dc):
        a = (ch.get("auth") or ch.get("authenticationMethod") or "").strip()
        if a and a.lower() not in ("none", "nonespecified"):
            return ch
    return None


def _http_receiver(dc: dict):
    for ch in (dc.get("receivers") or _adapters(dc)):
        proto = (ch.get("protocol") or ch.get("transportProtocol") or "").upper()
        adp = (ch.get("adapter") or ch.get("componentType") or "").upper()
        if "HTTP" in proto or "HTTP" in adp or "ODATA" in adp or "SOAP" in adp \
                or ch.get("address"):
            return ch
    return None


def predict_cases(design_context: dict, *, priors: dict | None = None,
                  xsd_resolver: Optional[Callable[[str], Optional[str]]] = None,
                  min_negative: int = 5) -> dict:
    """Predict the test matrix for one iFlow.

    design_context : DesignContext.as_payload() dict (found=True expected).
    priors         : the F2 corpus priors block for this iFlow, or None.
    xsd_resolver   : optional callable(iflow_name) -> XSD text (real CPIView
                     schema). When it yields an XSD, payloads are synthesised
                     from it; otherwise a design template is used.
    min_negative   : target negative-case count "when design allows".

    Returns {"iflow", "package", "adapters", "negative": [...], "positive": [...],
             "meta": {...}}. Never raises.
    """
    dc = design_context or {}
    flow = dc.get("iflow_name") or dc.get("iflow_id") or ""
    priors = priors or {}
    covered_tax: set[str] = set()

    # -- payloads (real XSD when available, else design template) -----------
    xsd_text = None
    if xsd_resolver:
        try:
            xsd_text = xsd_resolver(flow)
        except Exception:
            xsd_text = None
    samples = xsd_to_samples(xsd_text) if xsd_text else None
    if samples:
        valid_payload, violating_payload = samples
        payload_source, payload_conf = "cpiview_xsd", 0.9
    else:
        valid_payload = _template_payload(dc, valid=True)
        violating_payload = _template_payload(dc, valid=False)
        payload_source, payload_conf = "design_template", 0.55

    neg: list[dict] = []

    def add(method, taxonomy, *, config_delta=None, payload=None, confidence,
            source, how_to_run):
        covered_tax.add(taxonomy)
        neg.append({
            "id": f"neg-{len(neg) + 1:02d}", "method": method,
            "provokes": taxonomy, "config_delta": config_delta or {},
            "payload": payload, "confidence": round(confidence, 2),
            "source": source, "how_to_run": how_to_run,
        })

    # 1) invalid auth -> 401
    ch = _has_auth(dc)
    if ch is not None:
        cred = ch.get("credential") or ch.get("credentialName") or "receiver credential"
        add("invalid_auth", "HTTP|AUTHENTICATION|ERROR|401",
            config_delta={"credential_alias": f"{cred} -> expired/invalid"},
            payload=None, confidence=0.9, source="design(auth)",
            how_to_run=f"Point '{cred}' to an expired/invalid secret, send one "
                       "valid message, expect HTTP 401 Unauthorized.")
    # 2) wrong endpoint -> 404
    rc = _http_receiver(dc)
    if rc is not None:
        addr = rc.get("address") or "<receiver address>"
        add("wrong_endpoint", "HTTP|NOT_FOUND|ERROR|404",
            config_delta={"address": f"{addr} + '/__invalid_path'"},
            payload=None, confidence=0.85, source="design(endpoint)",
            how_to_run="Append an invalid path segment to the receiver address, "
                       "send one valid message, expect HTTP 404.")
    # 3) schema violation -> SAXParse
    if xsd_text or dc.get("mappings") or dc.get("validations"):
        add("schema_violation", "RUNTIME|EXCEPTION|SAXPARSEEXCEPTION|FAILED",
            payload=violating_payload,
            confidence=0.85 if xsd_text else 0.6,
            source="design(xsd)" if xsd_text else "design(mapping)",
            how_to_run="Send the schema-violating payload below; expect a parse/"
                       "schema validation failure.")
    # 4) missing mandatory field -> mapping error
    if dc.get("mappings"):
        add("missing_mandatory_field", "RUNTIME|MAPPING|ERROR|FAILED",
            payload=violating_payload, confidence=0.75, source="design(mapping)",
            how_to_run="Send a payload missing a mandatory mapped field; expect a "
                       "message mapping runtime error.")
    # 5) script exception
    if dc.get("scripts"):
        s0 = (dc["scripts"][0] or {}).get("name") or "groovy script"
        add("script_exception", "RUNTIME|EXCEPTION|SCRIPT|FAILED",
            payload="<?xml version=\"1.0\"?>\n<empty/>", confidence=0.6,
            source="design(script)",
            how_to_run=f"Send an empty/unexpected body so '{s0}' throws; expect a "
                       "script runtime exception.")
    # 6) routing no-match
    if dc.get("routers"):
        r0 = (dc["routers"][0] or {}).get("name") or "router"
        add("routing_no_match", "RUNTIME|ROUTING|NO_ROUTE|FAILED",
            payload=valid_payload, confidence=0.6, source="design(router)",
            how_to_run=f"Send a value that matches no branch of '{r0}'; expect a "
                       "no-matching-route error (unless a default branch exists).")
    # 7) unreachable backend -> 503 (only if an HTTP receiver exists)
    if rc is not None:
        add("backend_unavailable", "HTTP|SERVER|ERROR|503",
            config_delta={"address": "point receiver to an unreachable host"},
            payload=None, confidence=0.5, source="design(endpoint)",
            how_to_run="Temporarily point the receiver to an unreachable host; "
                       "expect a 5xx/timeout.")

    # -- corpus priors: guarantee the REAL observed taxonomies are represented,
    #    and use them to reach min_negative "when design allows".
    prior_tax = sorted((priors.get("taxonomies") or {}).items(),
                       key=lambda kv: -kv[1])
    for tax, count in prior_tax:
        if tax in covered_tax or tax == "UNCLASSIFIED":
            continue
        add("observed_pattern", tax, payload=valid_payload,
            confidence=min(0.95, 0.5 + count / 100.0), source="corpus_prior",
            how_to_run="This taxonomy was observed in the corpus for this iFlow; "
                       "reproduce the originating condition to re-provoke it.")

    # rank by confidence desc, then keep a reasonable ceiling
    neg.sort(key=lambda c: -c["confidence"])
    neg = neg[:max(min_negative, 8)]

    positive = [{
        "id": "pos-01", "method": "valid_payload", "config": {"baseline": True},
        "payload": valid_payload, "expected_status": "COMPLETED",
        "confidence": payload_conf,
        "source": ("design+cpiview_xsd" if samples else "design_template"),
        "how_to_run": "Send the schema-valid payload below with baseline config; "
                      "expect the message to reach COMPLETED.",
    }]

    design_allows = len(neg)
    return {
        "iflow": flow, "package": dc.get("package_id") or "",
        "adapters": sorted({(c.get("adapter") or c.get("componentType") or "")
                            for c in _adapters(dc) if (c.get("adapter") or c.get("componentType"))}),
        "negative": neg, "positive": positive,
        "meta": {
            "payload_source": payload_source,
            "negative_count": design_allows,
            "meets_min_negative": design_allows >= min_negative,
            "min_negative_target": min_negative,
            "design_found": bool(dc.get("found")),
            "used_corpus_priors": bool(prior_tax),
        },
    }
