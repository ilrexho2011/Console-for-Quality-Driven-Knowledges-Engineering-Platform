"""CPIView integration — read the SQLite store produced by the CPIView utility.

CPIView (a separate Java 17 tool) downloads and analyzes SAP CPI content into a
SQLite database with a rich design-time model: iFlows, packages, BPMN channels
(adapter/protocol/address/auth), Groovy scripts, message/XSLT/value mappings,
content modifiers, configuration, and iflow_validation findings.

QDKEP consumes that SQLite directly (Python's built-in sqlite3 — no Java needed
at harvest time). For each CPI interface, this reader assembles an enrichment
context that makes generated KB-RB pairs far richer: the channel/adapter behind
the error, the Groovy scripts in the iFlow, the mappings, and any design-time
validation findings. It also surfaces iflow_validation rows as design-time
errors that Scenario Lab can stage alongside runtime MPL errors.

Read-only: this module never writes to the CPIView database.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path


# tables we rely on; missing tables are tolerated (older CPIView builds)
_KNOWN_TABLES = {
    "iflow", "package", "bpmn_channel", "bpmn_channel_property",
    "bpmn_groovy_script", "bpmn_message_mapping", "bpmn_xslt_mapping",
    "bpmn_content_modifier", "configuration", "iflow_validation",
    "bpmn_activity", "bpmn_participant",
}


@dataclass
class IflowEnrichment:
    """Design-time context for one iFlow, used to enrich KB-RB generation."""
    iflow_id: str
    iflow_name: str = ""
    package_id: str = ""
    sender: str = ""
    receiver: str = ""
    description: str = ""
    channels: list[dict] = field(default_factory=list)
    scripts: list[dict] = field(default_factory=list)
    mappings: list[dict] = field(default_factory=list)
    content_modifiers: list[dict] = field(default_factory=list)
    validations: list[dict] = field(default_factory=list)

    def as_payload(self) -> dict:
        """Compact payload stored on the staged object (JSON-serializable)."""
        return {
            "iflow_name": self.iflow_name,
            "package_id": self.package_id,
            "sender_system": self.sender,
            "receiver_system": self.receiver,
            "description": self.description,
            "channel_count": len(self.channels),
            "channels": self.channels[:10],
            "script_count": len(self.scripts),
            "scripts": [{"name": s.get("name"), "function": s.get("scriptFunction")}
                        for s in self.scripts[:10]],
            "mapping_count": len(self.mappings),
            "mappings": [{"name": m.get("name") or m.get("mappingname"),
                          "type": m.get("mappingType")} for m in self.mappings[:10]],
            "validation_count": len(self.validations),
        }


class CpiViewReader:
    """Read-only accessor over a CPIView SQLite database."""

    def __init__(self, sqlite_path: str | Path):
        self.path = Path(sqlite_path)
        if not self.path.exists():
            raise FileNotFoundError(f"CPIView database not found: {self.path}")
        self._tables: set[str] | None = None

    def _conn(self) -> sqlite3.Connection:
        # read-only URI connection; never mutate the CPIView store
        conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn

    def tables(self) -> set[str]:
        if self._tables is None:
            with self._conn() as c:
                rows = c.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
                self._tables = {r["name"] for r in rows}
        return self._tables

    def _has(self, table: str) -> bool:
        return table in self.tables()

    def _rows(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._conn() as c:
            try:
                return [dict(r) for r in c.execute(sql, params).fetchall()]
            except sqlite3.Error:
                return []

    # -- iflows ----------------------------------------------------------
    def list_iflows(self) -> list[dict]:
        if not self._has("iflow"):
            return []
        return self._rows(
            "SELECT Id, Name, PackageId, Sender, Receiver, Description FROM iflow"
        )

    def enrich_iflow(self, iflow_id: str) -> IflowEnrichment:
        base = {}
        if self._has("iflow"):
            r = self._rows("SELECT Id, Name, PackageId, Sender, Receiver, Description "
                           "FROM iflow WHERE Id = ?", (iflow_id,))
            base = r[0] if r else {}
        enr = IflowEnrichment(
            iflow_id=iflow_id,
            iflow_name=base.get("Name", ""),
            package_id=base.get("PackageId", ""),
            sender=base.get("Sender", ""),
            receiver=base.get("Receiver", ""),
            description=base.get("Description", ""),
        )
        if self._has("bpmn_channel"):
            enr.channels = self._rows(
                "SELECT name, type, componentType, messageProtocol, transportProtocol, "
                "system, address, authenticationMethod FROM bpmn_channel WHERE iflowId = ?",
                (iflow_id,))
        if self._has("bpmn_groovy_script"):
            enr.scripts = self._rows(
                "SELECT name, scriptFunction, scriptBundleId FROM bpmn_groovy_script "
                "WHERE iflowId = ?", (iflow_id,))
        if self._has("bpmn_message_mapping"):
            enr.mappings = self._rows(
                "SELECT name, mappingname, mappingType, mappingReference "
                "FROM bpmn_message_mapping WHERE iflowId = ?", (iflow_id,))
        if self._has("bpmn_content_modifier"):
            enr.content_modifiers = self._rows(
                "SELECT rowName, rowType, rowValue FROM bpmn_content_modifier LIMIT 50")
        if self._has("iflow_validation"):
            enr.validations = self._rows(
                "SELECT severity, message, sourceObject, sourceElementType, sourceProperty "
                "FROM iflow_validation WHERE iflowId = ?", (iflow_id,))
        return enr

    # -- design-time validation findings as harvestable errors -----------
    def validation_findings(self) -> list[dict]:
        """iflow_validation rows surfaced as design-time errors.

        These complement runtime MPL errors: they are problems CPIView detected
        statically in the iFlow design (e.g. unresolved references, severity
        ERROR/WARNING), keyed by iflow so Scenario Lab can stage them.
        """
        if not self._has("iflow_validation"):
            return []
        return self._rows(
            "SELECT v.iflowId, v.packageId, v.severity, v.message, v.sourceObject, "
            "v.sourceElementType, v.sourceProperty, v.captured_at, "
            "COALESCE(f.Name, v.iflowId) AS iflow_name "
            "FROM iflow_validation v "
            "LEFT JOIN iflow f ON f.Id = v.iflowId "
            "WHERE v.severity IN ('ERROR','WARNING') OR v.validationResult = 'FAILED'"
        )
