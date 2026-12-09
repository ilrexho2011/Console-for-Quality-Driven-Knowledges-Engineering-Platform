"""CPIView design provider backed by the XLSX exports (CPIVIEW_OUTPUT_DIR).

Fallback source for Section 4 (CORE EXPLANATION) when the CPIView SQLite has no
row for an iFlow (or is not configured). Produces the SAME DesignContext shape as
design.cpiview_provider.DesignContextProvider, so the renderer and the record
builder are unchanged.

The RealCore CPIView export is a set of prefixed workbooks under the output dir:
  *_iflow.xlsx (ifw_*), *_iflow_channel.xlsx (chn_*), *_iflow_participant.xlsx
  (par_*), *_iflow_step.xlsx (act_*), *_iflow_step_for_groovy_script.xlsx (gvy_*),
  *_iflow_step_for_message_mapping.xlsx (mmp_*), *_iflow_step_for_xslt_mapping.xlsx
  (xsl_*), *_iflow_validation.xlsx (val_*).
Every table carries `*_iflow_name` / `*_iflow_id`, which is the join key.

Read-only, dependency-light: uses openpyxl if available; if openpyxl or the
output dir is missing, available() is False and the SQLite path is used alone.
"""
from __future__ import annotations

import glob
import os
from pathlib import Path
from typing import Optional

from .cpiview_provider import DesignContext

# operator-relevant "other steps" (mirror cpiview_provider._OTHER_STEP_TYPES)
_OTHER_STEP_TYPES = {
    "Enricher", "Splitter", "Gather", "Filter", "Multicast",
    "SequentialMulticast", "Join", "JsonToXmlConverter", "XmlToJsonConverter",
    "CsvToXmlConverter", "XmlToCsvConverter", "Encoder", "Decoder",
    "XmlValidator", "DBstorage", "Variables",
}


def _clean(v) -> str:
    s = "" if v is None else str(v).strip()
    return "" if s.lower() in ("none", "null") else s


class XlsxDesignProvider:
    """Read-only accessor over the CPIView XLSX export directory."""

    def __init__(self, output_dir: str | Path):
        self.dir = Path(output_dir)
        self._tables: dict[str, list[dict]] | None = None
        self._by_flow: dict[str, dict[str, list[dict]]] | None = None

    # -- availability ---------------------------------------------------
    def available(self) -> bool:
        if not self.dir.is_dir():
            return False
        try:
            import openpyxl  # noqa: F401
        except Exception:
            return False
        return bool(self._find("iflow"))

    def _find(self, suffix: str) -> str:
        hits = glob.glob(str(self.dir / f"*_{suffix}.xlsx"))
        # prefer the exact suffix match (avoid iflow.xlsx matching iflow_step)
        exact = [h for h in hits if Path(h).stem.endswith(f"_{suffix}")]
        return (exact or hits or [""])[0]

    def _load_table(self, suffix: str) -> list[dict]:
        path = self._find(suffix)
        if not path:
            return []
        try:
            import openpyxl
            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        except Exception:
            return []
        try:
            ws = wb.active
            it = ws.iter_rows(values_only=True)
            header = list(next(it, ()) or [])
            out = []
            for row in it:
                out.append({header[i]: row[i] for i in range(min(len(header), len(row)))})
            return out
        finally:
            try:
                wb.close()
            except Exception:
                pass

    def _ensure(self) -> None:
        if self._tables is not None:
            return
        self._tables = {
            "iflow": self._load_table("iflow"),
            "channel": self._load_table("iflow_channel"),
            "participant": self._load_table("iflow_participant"),
            "step": self._load_table("iflow_step"),
            "groovy": self._load_table("iflow_step_for_groovy_script"),
            "mmap": self._load_table("iflow_step_for_message_mapping"),
            "xslt": self._load_table("iflow_step_for_xslt_mapping"),
            "validation": self._load_table("iflow_validation"),
        }

    @staticmethod
    def _index(rows: list[dict], name_key: str) -> dict[str, list[dict]]:
        idx: dict[str, list[dict]] = {}
        for r in rows:
            n = _clean(r.get(name_key))
            if n:
                idx.setdefault(n, []).append(r)
        return idx

    def _flow_index(self) -> dict[str, dict[str, list[dict]]]:
        if self._by_flow is not None:
            return self._by_flow
        self._ensure()
        t = self._tables or {}
        self._by_flow = {
            "channel": self._index(t.get("channel", []), "chn_iflow_name"),
            "participant": self._index(t.get("participant", []), "par_iflow_name"),
            "step": self._index(t.get("step", []), "act_iflow_name"),
            "groovy": self._index(t.get("groovy", []), "gvy_iflow_name"),
            "mmap": self._index(t.get("mmap", []), "mmp_iflow_name"),
            "xslt": self._index(t.get("xslt", []), "xsl_iflow_name"),
            "validation": self._index(t.get("validation", []), "val_iflow_name"),
        }
        return self._by_flow

    # -- public ---------------------------------------------------------
    def for_flow(self, integration_flow_name: str) -> DesignContext:
        """Return a DesignContext for one iFlow (by ifw_name). Never raises."""
        ctx = DesignContext(iflow_name=integration_flow_name or "")
        flow = (integration_flow_name or "").strip()
        if not flow or not self.available():
            ctx.source_flags = {"cpiview_xlsx": "missing"}
            return ctx
        try:
            self._ensure()
            iflows = self._tables.get("iflow", [])
            base = next((r for r in iflows
                         if _clean(r.get("ifw_name")) == flow or _clean(r.get("ifw_id")) == flow), None)
            if base is None:
                ctx.source_flags = {"cpiview_xlsx": "iflow_not_found"}
                return ctx
            fx = self._flow_index()
            ctx.iflow_id = _clean(base.get("ifw_id"))
            ctx.iflow_name = _clean(base.get("ifw_name")) or flow
            ctx.package_id = _clean(base.get("ifw_package_id"))
            ctx.description = _clean(base.get("ifw_description"))
            ctx.found = True

            channels = fx["channel"].get(flow, [])

            def _endpoint(ch: dict) -> dict:
                # In this export chn_component_type is the ADAPTER (SOAP/HTTP/
                # OData/HTTPS/...) and chn_type is the endpoint ROLE
                # (EndpointSender/EndpointReceiver).
                return {
                    "system": _clean(ch.get("chn_participant_name")) or _clean(ch.get("chn_system")),
                    "adapter": _clean(ch.get("chn_component_type")),
                    "protocol": _clean(ch.get("chn_transport_protocol")),
                    "address": _clean(ch.get("chn_address")),
                    "auth": _clean(ch.get("chn_authentication_method")),
                    "credential": _clean(ch.get("chn_credential_name")),
                }

            def _is_sender(ch: dict) -> bool:
                role = (_clean(ch.get("chn_type")) + " " + _clean(ch.get("chn_participant_name"))).lower()
                return "sender" in role

            def _is_receiver(ch: dict) -> bool:
                role = (_clean(ch.get("chn_type")) + " " + _clean(ch.get("chn_participant_name"))).lower()
                return "receiver" in role

            ctx.channels = [{
                "name": _clean(c.get("chn_name")), "type": _clean(c.get("chn_type")),
                "adapter": _clean(c.get("chn_component_type")),
                "componentType": _clean(c.get("chn_component_type")),
                "transportProtocol": _clean(c.get("chn_transport_protocol")),
                "system": _clean(c.get("chn_participant_name")), "address": _clean(c.get("chn_address")),
            } for c in channels]
            ctx.senders = [_endpoint(c) for c in channels if _is_sender(c)]
            ctx.receivers = [_endpoint(c) for c in channels if _is_receiver(c)]
            # participants without a channel (e.g. Timer/scheduler)
            have = {(e.get("system") or "").lower() for e in ctx.senders + ctx.receivers}
            for p in fx["participant"].get(flow, []):
                nm = _clean(p.get("par_name"))
                ty = _clean(p.get("par_type"))
                # only real endpoints — skip the internal 'Integration Process' etc.
                if not nm or ty not in ("EndpointSender", "EndpointReceiver") or nm.lower() in have:
                    continue
                ep = {"system": nm, "adapter": "", "protocol": "", "address": "", "auth": "", "credential": ""}
                (ctx.senders if ty == "EndpointSender" else ctx.receivers).append(ep)

            ctx.scripts = [{"name": _clean(g.get("gvy_name")),
                            "file": _clean(g.get("gvy_script")) or _clean(g.get("gvy_name"))}
                           for g in fx["groovy"].get(flow, [])]
            ctx.mappings = [{"name": _clean(m.get("mmp_mapping_name")) or _clean(m.get("mmp_name")),
                             "uri": _clean(m.get("mmp_mapping_uri")),
                             "type": _clean(m.get("mmp_mapping_type")) or "MessageMapping"}
                            for m in fx["mmap"].get(flow, [])]
            ctx.mappings += [{"name": _clean(x.get("xsl_mapping_name")) or _clean(x.get("xsl_name")),
                              "uri": _clean(x.get("xsl_mapping_uri")), "type": "XSLT"}
                             for x in fx["xslt"].get(flow, [])]

            steps = fx["step"].get(flow, [])
            ctx.routers = [{"name": _clean(s.get("act_name")), "id": _clean(s.get("act_id"))}
                           for s in steps if _clean(s.get("act_activity_type")) == "ExclusiveGateway"]
            ctx.content_modifiers = [{"name": _clean(s.get("act_name"))}
                                     for s in steps if _clean(s.get("act_activity_type")) == "Enricher"]
            ctx.other_steps = [{"name": _clean(s.get("act_name")), "type": _clean(s.get("act_activity_type"))}
                               for s in steps
                               if _clean(s.get("act_activity_type")) in _OTHER_STEP_TYPES
                               and _clean(s.get("act_activity_type")) != "Enricher"]

            ctx.validations = [{"severity": _clean(v.get("val_severity")),
                                "message": _clean(v.get("val_message")),
                                "sourceObject": _clean(v.get("val_source_object")),
                                "sourceElementType": _clean(v.get("val_source_element_type")),
                                "sourceProperty": _clean(v.get("val_source_property"))}
                               for v in fx["validation"].get(flow, [])
                               if _clean(v.get("val_severity")).upper() in ("ERROR", "WARNING")
                               or _clean(v.get("val_validation_result")).upper() == "FAILED"]

            ctx.source_flags = {
                "sender": "source-backed (xlsx)" if ctx.senders else "missing",
                "receiver": "source-backed (xlsx)" if ctx.receivers else "missing",
                "channels": "source-backed (xlsx)" if ctx.channels else "missing",
                "mappings": "source-backed (xlsx)" if ctx.mappings else "missing",
                "routers": "source-backed (xlsx)" if ctx.routers else "missing",
                "scripts": "source-backed (xlsx)" if ctx.scripts else "missing",
                "validations": "source-backed (xlsx)" if ctx.validations else "none",
            }
        except Exception:
            ctx.source_flags = {"cpiview_xlsx": "error"}
        return ctx


def _has_design(ctx: DesignContext) -> bool:
    return bool(ctx and ctx.found and (ctx.senders or ctx.receivers or ctx.channels
                or ctx.scripts or ctx.mappings or ctx.routers or ctx.content_modifiers))


class CombinedDesignProvider:
    """SQLite-first design provider with an XLSX fallback (user's decision (a)+(b)).

    for_flow tries the SQLite provider; if it did not resolve the iFlow or carries
    no design elements, it falls back to the XLSX provider. Either side may be None.
    """

    def __init__(self, sqlite_provider=None, xlsx_provider: XlsxDesignProvider | None = None,
                 configs_index=None):
        self.sqlite = sqlite_provider
        self.xlsx = xlsx_provider
        self.configs = configs_index

    def _overlay_configs(self, ctx: DesignContext) -> DesignContext:
        """Attach the OData externalized configuration params (by iFlow Id)."""
        try:
            if (ctx is not None and self.configs is not None
                    and getattr(ctx, "iflow_id", "") and not ctx.configurations):
                ctx.configurations = self.configs.for_iflow_id(ctx.iflow_id)
        except Exception:
            pass
        return ctx

    def for_flow(self, integration_flow_name: str) -> DesignContext:
        primary = None
        if self.sqlite is not None:
            try:
                primary = self.sqlite.for_flow(integration_flow_name)
            except Exception:
                primary = None
        if _has_design(primary):
            return self._overlay_configs(primary)
        if self.xlsx is not None and self.xlsx.available():
            try:
                fb = self.xlsx.for_flow(integration_flow_name)
                if _has_design(fb) or (fb and fb.found):
                    return self._overlay_configs(fb)
            except Exception:
                pass
        # nothing better than the (possibly empty) primary
        return self._overlay_configs(primary) if primary is not None else DesignContext(
            iflow_name=integration_flow_name or "", source_flags={"cpiview": "unavailable"})


def xlsx_provider_from_env() -> Optional[XlsxDesignProvider]:
    out = os.environ.get("CPIVIEW_OUTPUT_DIR", "").strip()
    if not out:
        return None
    p = XlsxDesignProvider(out)
    return p if p.available() else None
