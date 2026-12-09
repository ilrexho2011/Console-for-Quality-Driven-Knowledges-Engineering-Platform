"""Render + inject the INTEGRATION DESIGN CONTEXT section (QDKEP Faza 4.3).

One shared implementation used by ALL three document paths so the design context
appears uniformly:
  - generation      (error_artifacts.generate_pair)      -> render lines / Section
  - corrective apply (corrective_apply.apply_corrective_feedback) -> inject in text
  - regeneration    (regenerate.regenerate_document)      -> inject in text

Fields are marked source-backed / derived / missing (per DesignContext.source_flags).
Nothing is fabricated: when CPIView is not connected or the iFlow is not found,
the section states that the design context is unavailable.
"""
from __future__ import annotations

import re

HEADING = "INTEGRATION DESIGN CONTEXT"
_SECTION_RE = re.compile(
    r"(?im)^#{0,3}\s*\d*\.?\s*INTEGRATION DESIGN CONTEXT\b.*?(?=^#{1,3}\s|\Z)",
    re.S)
_FLOW_META_RE = re.compile(
    r'(?im)^\s*integration_flow_name:\s*"?([^"\n]+)"?\s*$')
_FLOW_ID_RE = re.compile(
    r'(?im)^\s*integration_flow_id:\s*"?([^"\n]+)"?\s*$')
_MAX_HEADING_RE = re.compile(r"(?im)^#{1,3}\s*(\d+)\.\s")


def _endpoint_line(label: str, ep: dict) -> str:
    parts = [ep.get("system") or "?"]
    if ep.get("adapter"):
        parts.append(f"adapter {ep['adapter']}")
    if ep.get("protocol") and ep.get("protocol") != ep.get("adapter"):
        parts.append(ep["protocol"])
    if ep.get("address"):
        parts.append((ep["address"] or "")[:90])
    if ep.get("auth"):
        parts.append(f"auth {ep['auth']}")
    if ep.get("credential"):
        parts.append(f"credential {ep['credential']}")
    return f"- {label}: " + " · ".join(p for p in parts if p) + "."


def render_design_lines(dc: dict | None) -> list[str]:
    """Return the body bullet lines for the design section."""
    dc = dc or {}
    flags = dc.get("source_flags", {}) or {}

    def fl(k: str) -> str:
        return f"  [{flags.get(k, 'missing')}]"

    if not dc.get("found"):
        return ["- Design context: not available "
                "(CPIView not connected, or iFlow not found in the model).  [missing]"]

    lines: list[str] = []
    for s in dc.get("senders", []) or []:
        lines.append(_endpoint_line("Sender", s) + fl("sender"))
    if not dc.get("senders"):
        lines.append("- Sender: not identified in the design model.  [missing]")
    for r in dc.get("receivers", []) or []:
        lines.append(_endpoint_line("Receiver", r) + fl("receiver"))
    if not dc.get("receivers"):
        lines.append("- Receiver: not identified in the design model.  [missing]")

    chans = dc.get("channels", []) or []
    if chans:
        adapters = sorted({(c.get("adapter") or c.get("componentType") or "")
                           for c in chans} - {""})
        lines.append(f"- Communication channels: {len(chans)} "
                     f"({', '.join(adapters)}).{fl('channels')}")

    maps = dc.get("mappings", []) or []
    if maps:
        rendered = "; ".join(
            (m.get("name") or "?")
            + (f" ({m.get('uri')})" if m.get("uri") else "")
            + (f" [{m.get('type')}]" if m.get("type") else "")
            for m in maps[:8])
        lines.append(f"- Message mappings: {rendered}.{fl('mappings')}")

    routers = dc.get("routers", []) or []
    if routers:
        lines.append("- Routers: "
                     + ", ".join((r.get("name") or "?") for r in routers[:10])
                     + f" (ExclusiveGateway).{fl('routers')}")

    scripts = dc.get("scripts", []) or []
    if scripts:
        lines.append("- Scripts: "
                     + ", ".join((s.get("file") or s.get("name") or "?")
                                 for s in scripts[:12]) + f".{fl('scripts')}")

    cms = dc.get("content_modifiers", []) or []
    others = dc.get("other_steps", []) or []
    if cms or others:
        names = [c.get("name") for c in cms[:5]]
        names += [f"{o.get('name')} ({o.get('type')})" for o in others[:5]]
        rendered = ", ".join(n for n in names if n)
        if rendered:
            lines.append(f"- Content modifiers / steps: {rendered}.  [derived]")

    vals = dc.get("validations", []) or []
    if vals:
        rendered = "; ".join(
            f"{(v.get('severity') or '').strip()} {(v.get('message') or '').strip()}".strip()
            for v in vals[:5])
        lines.append(f"- Design-time validations: {rendered}.{fl('validations')}")

    cfgs = dc.get("configurations", []) or []
    if cfgs:
        rendered = "; ".join(
            (c.get("key") or "?") + (f"={c.get('value')}" if c.get("value") else "")
            for c in cfgs[:10])
        more = f" (+{len(cfgs) - 10} more)" if len(cfgs) > 10 else ""
        lines.append(f"- Externalized configuration ({len(cfgs)}): {rendered}{more}."
                     "  [source-backed (odata)]")

    if dc.get("package_id"):
        lines.append(f"- Package: {dc.get('package_id')}.  [source-backed]")

    return lines or ["- Design context: iFlow found but no design elements captured.  [derived]"]


def design_section_markdown(dc: dict | None, number: int) -> str:
    """Full '## N. INTEGRATION DESIGN CONTEXT' block for text injection."""
    body = "\n".join(render_design_lines(dc))
    return f"## {number}. {HEADING}\n\n{body}"


def _flow_name_from_text(text: str) -> str:
    m = _FLOW_META_RE.search(text) or _FLOW_ID_RE.search(text)
    return (m.group(1).strip() if m else "")


def _next_section_number(text: str) -> int:
    nums = [int(m.group(1)) for m in _MAX_HEADING_RE.finditer(text)]
    return (max(nums) + 1) if nums else 1


def ensure_design_section_in_text(text: str, provider,
                                  flow_name: str | None = None) -> str:
    """Inject or refresh the INTEGRATION DESIGN CONTEXT section in a document.

    Looks up the design context by the document's integration_flow_name (or the
    supplied flow_name) via the provider, renders the section, and replaces an
    existing one or appends a new one. Best-effort: returns the text unchanged on
    any problem. Used by the corrective-apply and regenerate paths (which edit
    document text rather than rebuilding an ErrorRecord).
    """
    try:
        flow = (flow_name or _flow_name_from_text(text) or "").strip()
        dc = {}
        if provider is not None and flow:
            try:
                dc = provider.for_flow(flow).as_payload()
            except Exception:
                dc = {}
        # Only add/refresh when we actually have a CPIView design for this iFlow;
        # otherwise leave the document as-is (no "not available" noise).
        if not dc.get("found"):
            return text
        existing = _SECTION_RE.search(text)
        if existing:
            number_m = re.search(r"(\d+)\.\s*INTEGRATION DESIGN CONTEXT",
                                 existing.group(0), re.I)
            number = int(number_m.group(1)) if number_m else _next_section_number(text)
            block = design_section_markdown(dc, number).strip() + "\n\n"
            return text[:existing.start()] + block + text[existing.end():]
        number = _next_section_number(text)
        block = design_section_markdown(dc, number)
        sep = "" if text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
        return text.rstrip() + "\n\n" + block + "\n"
    except Exception:
        return text
