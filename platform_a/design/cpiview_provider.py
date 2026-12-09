"""CPIView design-context provider (QDKEP Faza 4.1).

Reads the CPIView SQLite store (produced by the CPIView Java tool) and returns a
rich, JSON-serialisable DesignContext per iFlow: senders / receivers with their
adapter + address + auth, all communication channels, Groovy scripts, message /
XSLT mappings, routers (ExclusiveGateway), content modifiers and design-time
validation findings.

Grounded in the REAL schema (inspected 47f506eatrial.db, 23 tables):
  - sender/receiver systems  -> bpmn_participant (type EndpointSender/Receiver)
  - adapters/channels        -> bpmn_channel (componentType, address, auth, ...)
  - Groovy scripts           -> bpmn_groovy_script (script = filename, name)
  - message/XSLT mappings     -> bpmn_message_mapping / bpmn_xslt_mapping
  - routers                  -> bpmn_activity WHERE activityType='ExclusiveGateway'
  - content modifiers/steps  -> bpmn_activity (Enricher/Splitter/Filter/...)
  - validations              -> iflow_validation (severity ERROR/WARNING)

Join key: MPL IntegrationFlowName == iflow.Name (fallback iflow.Id). Read-only:
never writes to the CPIView store. Never raises to the caller — a missing DB or
unknown iFlow yields an empty context with source_flags='missing'.
"""
from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

# bpmn_activity.activityType values that are operator-relevant "other steps"
_OTHER_STEP_TYPES = (
    "Enricher", "Splitter", "Gather", "Filter", "Multicast",
    "SequentialMulticast", "Join", "JsonToXmlConverter", "XmlToJsonConverter",
    "CsvToXmlConverter", "XmlToCsvConverter", "Encoder", "Decoder",
    "XmlValidator", "DBstorage", "Variables",
)


def resolve_cpiview_db() -> str:
    """Resolve the CPIView SQLite path from env.

    Priority: CPIVIEW_DB (explicit file) -> CPIVIEW_ROOT/input/<tenant>/<tenant>.db.
    Returns "" when nothing is configured/reachable.
    """
    explicit = os.environ.get("CPIVIEW_DB", "").strip()
    if explicit and Path(explicit).is_file():
        return explicit
    root = os.environ.get("CPIVIEW_ROOT", "").strip()
    tenant = os.environ.get("CPIVIEW_TENANT_ID", "").strip()
    if root and tenant:
        cand = Path(root) / "input" / tenant / f"{tenant}.db"
        if cand.is_file():
            return str(cand)
    return explicit or ""


@dataclass
class DesignContext:
    """Design-time context for one iFlow (JSON-serialisable)."""
    iflow_id: str = ""
    iflow_name: str = ""
    package_id: str = ""
    description: str = ""
    found: bool = False
    senders: list[dict] = field(default_factory=list)
    receivers: list[dict] = field(default_factory=list)
    channels: list[dict] = field(default_factory=list)
    scripts: list[dict] = field(default_factory=list)
    mappings: list[dict] = field(default_factory=list)
    routers: list[dict] = field(default_factory=list)
    content_modifiers: list[dict] = field(default_factory=list)
    other_steps: list[dict] = field(default_factory=list)
    validations: list[dict] = field(default_factory=list)
    # externalized OData configuration parameters (endpoint/query/credential
    # values) for this iFlow: list of {key, value, dataType, description}.
    configurations: list[dict] = field(default_factory=list)
    source_flags: dict = field(default_factory=dict)

    def as_payload(self) -> dict:
        return {
            "iflow_id": self.iflow_id, "iflow_name": self.iflow_name,
            "package_id": self.package_id, "description": self.description,
            "found": self.found,
            "senders": self.senders, "receivers": self.receivers,
            "channels": self.channels, "scripts": self.scripts,
            "mappings": self.mappings, "routers": self.routers,
            "content_modifiers": self.content_modifiers,
            "other_steps": self.other_steps, "validations": self.validations,
            "configurations": self.configurations,
            "source_flags": self.source_flags,
        }


class DesignContextProvider:
    """Read-only accessor over a CPIView SQLite database."""

    def __init__(self, db_path: str | Path):
        self.path = Path(db_path)
        self._tables: Optional[set] = None
        self._name_index: Optional[dict] = None

    # -- low-level ------------------------------------------------------
    def available(self) -> bool:
        return self.path.is_file()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn

    def _tabs(self, c) -> set:
        if self._tables is None:
            self._tables = {r["name"] for r in
                            c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return self._tables

    @staticmethod
    def _rows(c, sql: str, params: tuple = ()) -> list[dict]:
        try:
            return [dict(r) for r in c.execute(sql, params).fetchall()]
        except sqlite3.Error:
            return []

    # -- resolve the iFlow ---------------------------------------------
    def _resolve_iflow(self, c, flow_name: str) -> dict | None:
        if "iflow" not in self._tabs(c):
            return None
        rows = self._rows(
            c, "SELECT Id, Name, PackageId, Description FROM iflow "
               "WHERE Name = ? OR Id = ? LIMIT 1", (flow_name, flow_name))
        return rows[0] if rows else None

    # -- public ---------------------------------------------------------
    def for_flow(self, integration_flow_name: str) -> DesignContext:
        """Return the design context for one iFlow. Never raises."""
        ctx = DesignContext(iflow_name=integration_flow_name or "")
        if not integration_flow_name or not self.available():
            ctx.source_flags = {"cpiview": "missing"}
            return ctx
        try:
            with self._conn() as c:
                base = self._resolve_iflow(c, integration_flow_name)
                if not base:
                    ctx.source_flags = {"cpiview": "iflow_not_found"}
                    return ctx
                iid = base["Id"]
                ctx.iflow_id = iid
                ctx.iflow_name = base.get("Name", integration_flow_name)
                ctx.package_id = base.get("PackageId", "") or ""
                ctx.description = base.get("Description", "") or ""
                ctx.found = True

                channels = self._rows(
                    c, "SELECT name,type,componentType,transportProtocol,system,"
                       "address,authenticationMethod,credentialName,participantName "
                       "FROM bpmn_channel WHERE iflowId = ?", (iid,)) \
                    if "bpmn_channel" in self._tabs(c) else []
                ctx.channels = channels

                def _endpoint(ch: dict) -> dict:
                    return {
                        "system": ch.get("participantName") or ch.get("system") or "",
                        "adapter": ch.get("componentType") or "",
                        "protocol": ch.get("transportProtocol") or "",
                        "address": ch.get("address") or "",
                        "auth": ch.get("authenticationMethod") or "",
                        "credential": ch.get("credentialName") or "",
                    }
                ctx.senders = [_endpoint(ch) for ch in channels
                               if "sender" in (ch.get("type") or "").lower()]
                ctx.receivers = [_endpoint(ch) for ch in channels
                                 if "receiver" in (ch.get("type") or "").lower()]

                # participants without a channel (e.g. Timer/scheduler senders)
                if "bpmn_participant" in self._tabs(c):
                    parts = self._rows(
                        c, "SELECT name,type FROM bpmn_participant WHERE iflowId = ? "
                           "AND type IN ('EndpointSender','EndpointReceiver')", (iid,))
                    have = {(s.get("system") or "").lower()
                            for s in ctx.senders + ctx.receivers}
                    for p in parts:
                        if (p.get("name") or "").lower() in have:
                            continue
                        ep = {"system": p.get("name") or "", "adapter": "",
                              "protocol": "", "address": "", "auth": "", "credential": ""}
                        (ctx.senders if "sender" in (p.get("type") or "").lower()
                         else ctx.receivers).append(ep)

                if "bpmn_groovy_script" in self._tabs(c):
                    ctx.scripts = [{"name": r.get("name") or "", "file": r.get("script") or ""}
                                   for r in self._rows(
                        c, "SELECT name, script FROM bpmn_groovy_script WHERE iflowId = ?", (iid,))]

                if "bpmn_message_mapping" in self._tabs(c):
                    ctx.mappings = [{"name": r.get("mappingname") or r.get("name") or "",
                                     "uri": r.get("mappinguri") or "",
                                     "type": r.get("mappingType") or "MessageMapping"}
                                    for r in self._rows(
                        c, "SELECT name,mappingname,mappingType,mappinguri "
                           "FROM bpmn_message_mapping WHERE iflowId = ?", (iid,))]
                if "bpmn_xslt_mapping" in self._tabs(c):
                    ctx.mappings += [{"name": r.get("name") or "", "uri": "", "type": "XSLT"}
                                     for r in self._rows(
                        c, "SELECT name FROM bpmn_xslt_mapping WHERE iflowId = ?", (iid,))]

                if "bpmn_activity" in self._tabs(c):
                    ctx.routers = [{"name": r.get("name") or "", "id": r.get("id") or ""}
                                   for r in self._rows(
                        c, "SELECT id,name FROM bpmn_activity "
                           "WHERE iflowId = ? AND activityType = 'ExclusiveGateway'", (iid,))]
                    placeholders = ",".join("?" for _ in _OTHER_STEP_TYPES)
                    steps = self._rows(
                        c, f"SELECT name,activityType,subActivityType FROM bpmn_activity "
                           f"WHERE iflowId = ? AND activityType IN ({placeholders})",
                        (iid, *_OTHER_STEP_TYPES))
                    ctx.content_modifiers = [{"name": s.get("name") or ""}
                                             for s in steps if s.get("activityType") == "Enricher"]
                    ctx.other_steps = [{"name": s.get("name") or "", "type": s.get("activityType") or ""}
                                       for s in steps if s.get("activityType") != "Enricher"]

                if "iflow_validation" in self._tabs(c):
                    ctx.validations = self._rows(
                        c, "SELECT severity,message,sourceObject,sourceElementType,sourceProperty "
                           "FROM iflow_validation WHERE iflowId = ? AND "
                           "(severity IN ('ERROR','WARNING') OR validationResult = 'FAILED')", (iid,))

                ctx.source_flags = {
                    "sender": "source-backed" if ctx.senders else "missing",
                    "receiver": "source-backed" if ctx.receivers else "missing",
                    "channels": "source-backed" if ctx.channels else "missing",
                    "mappings": "source-backed" if ctx.mappings else "missing",
                    "routers": "source-backed" if ctx.routers else "missing",
                    "scripts": "source-backed" if ctx.scripts else "missing",
                    "validations": "source-backed" if ctx.validations else "none",
                }
        except Exception:
            ctx.source_flags = {"cpiview": "error"}
        return ctx

    def iflow_package_names(self) -> dict:
        """Return {iFlow Id and Name -> readable package Name}.

        Reliable source: the CPIView `package` table joined on
        `iflow.PackageId = package.Id` (e.g. PackageId 'Converter' ->
        '10 - Message Converters Encoding and Decoding'). Falls back to the
        raw PackageId when the package table is absent. Never raises.
        """
        out: dict = {}
        if not self.available():
            return out
        try:
            with self._conn() as c:
                if "iflow" not in self._tabs(c):
                    return out
                if "package" in self._tabs(c):
                    rows = self._rows(
                        c, "SELECT i.Id AS id, i.Name AS name, "
                           "COALESCE(p.Name, i.PackageId) AS pkg "
                           "FROM iflow i LEFT JOIN package p ON p.Id = i.PackageId")
                else:
                    rows = self._rows(
                        c, "SELECT Id AS id, Name AS name, PackageId AS pkg FROM iflow")
                for r in rows:
                    pkg = (r.get("pkg") or "").strip()
                    if not pkg:
                        continue
                    if r.get("id"):
                        out[r["id"]] = pkg
                    if r.get("name"):
                        out[r["name"]] = pkg
        except Exception:
            pass
        return out


def package_name_map(cpiview_db: str | None = None) -> dict:
    """iFlow (Id or Name) -> readable package Name from CPIView. Best-effort.

    Uses the explicit db when given, else the env-resolved CPIView db (gated by
    CPIVIEW_ENABLED). Returns {} when unavailable so callers degrade gracefully.
    """
    try:
        db = cpiview_db
        if not db and os.environ.get("CPIVIEW_ENABLED", "").strip().lower() \
                in ("1", "true", "yes", "on"):
            db = resolve_cpiview_db()
        if not db:
            return {}
        return DesignContextProvider(db).iflow_package_names()
    except Exception:
        return {}


def design_context_for_flow(flow_name: str, provider) -> dict:
    """Best-effort design context payload for an iFlow name. Never raises.

    Shared by every ErrorRecord-building path (event_bridge, mpl_bridge) so the
    design context is carried uniformly. Returns {} when no provider / no flow /
    nothing found.
    """
    if provider is None or not (flow_name or "").strip():
        return {}
    try:
        return provider.for_flow(flow_name).as_payload()
    except Exception:
        return {}


def provider_from_env():
    """Build the design provider from env (CPIVIEW_ENABLED gate).

    Resolution honours the user's decision: (a) CPIView SQLite is primary; (b) the
    XLSX export (CPIVIEW_OUTPUT_DIR) fills in whenever the SQLite has no row / no
    design for an iFlow. Returns a DesignContextProvider (SQLite only), a
    CombinedDesignProvider (SQLite + XLSX), an XlsxDesignProvider (XLSX only), or
    None when nothing is configured/disabled.
    """
    if (os.environ.get("CPIVIEW_ENABLED", "").strip().lower()
            not in ("1", "true", "yes", "on")):
        return None
    db = resolve_cpiview_db()
    sqlite_p = DesignContextProvider(db) if db else None
    xlsx_p = None
    configs = None
    try:
        from .cpiview_xlsx_provider import xlsx_provider_from_env
        xlsx_p = xlsx_provider_from_env()
    except Exception:
        xlsx_p = None
    try:
        from .cpiview_odata_provider import configs_index_from_env
        configs = configs_index_from_env()
    except Exception:
        configs = None
    if sqlite_p is None and xlsx_p is None:
        return None
    # An XLSX fallback OR an OData configurations overlay warrants the combined
    # provider (SQLite primary, XLSX fallback, OData configurations overlay).
    if xlsx_p is not None or configs is not None:
        from .cpiview_xlsx_provider import CombinedDesignProvider
        return CombinedDesignProvider(sqlite_p, xlsx_p, configs)
    return sqlite_p                # SQLite-only (unchanged behaviour)
