"""Data models for QDKEP knowledge artifacts.

These models mirror QDKEP Document Contract v1 and the AI4BIZ runtime contract
(document_type in {runbook, kedb, documentation}; mandatory metadata fields).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

# Fixed metadata field order rendered into the file (matches the approved
# model). `document_type` is intentionally NOT rendered: it duplicates
# `artifact_type` and the approved model omits it. The field still exists on
# ArtifactMetadata and is validated / used internally and in JSON indexes.
METADATA_ORDER = [
    "environment",
    "customer_id",
    "system_id",
    "sap_sid",
    "artifact_type",
    "object_name",
    "priority",
    "interface_id",
    "integration_flow_id",
    "integration_flow_name",
    "package_name",
    "review_cycle",
    "version",
]

# Mandatory fields enforced by the schema standard and the validator.
MANDATORY_FIELDS = [
    "environment",
    "customer_id",
    "system_id",
    "sap_sid",
    "artifact_type",
    "object_name",
    "priority",
]

# AI4BIZ upload API accepts only these document_type values.
ALLOWED_DOCUMENT_TYPES = {"runbook", "kedb", "documentation"}

# Artifact types allowed by knowledge_schema_standard.md.
ALLOWED_ARTIFACT_TYPES = {
    "kedb",
    "runbook",
    "architecture",
    "interface_inventory",
    "monitoring_pattern",
    "fix",
    "ticket_template",
    "troubleshooting",
    "documentation",
}

ALLOWED_PRIORITIES = {"P1", "P2", "P3", "P4"}


@dataclass
class ArtifactMetadata:
    """Top-of-file metadata block, emitted as key: "value" lines in fixed order."""

    environment: str
    customer_id: str
    system_id: str
    sap_sid: str
    artifact_type: str
    document_type: str
    object_name: str
    priority: str
    version: str = "v1"
    interface_id: Optional[str] = None
    integration_flow_id: Optional[str] = None
    integration_flow_name: Optional[str] = None
    package_name: Optional[str] = None
    review_cycle: Optional[str] = "monthly"
    # interface_inventory extra fields
    interface_name: Optional[str] = None
    source_system: Optional[str] = None
    target_system: Optional[str] = None
    technology: Optional[str] = None
    interface_type: Optional[str] = None
    status: Optional[str] = None
    # cross-reference to the interface_inventory doc this artifact drew context
    # from (its DOC ID), for traceability + vector-DB linking. Only set on KB-RB
    # when a foundational INV-run context was available.
    inventory_ref: Optional[str] = None

    def validate(self) -> list[str]:
        problems: list[str] = []
        for f in MANDATORY_FIELDS:
            if not getattr(self, f, None):
                problems.append(f"missing mandatory metadata field: {f}")
        if self.document_type not in ALLOWED_DOCUMENT_TYPES:
            problems.append(
                f"document_type '{self.document_type}' not accepted by AI4BIZ "
                f"(allowed: {sorted(ALLOWED_DOCUMENT_TYPES)})"
            )
        if self.artifact_type not in ALLOWED_ARTIFACT_TYPES:
            problems.append(f"artifact_type '{self.artifact_type}' not in schema standard")
        if self.priority not in ALLOWED_PRIORITIES:
            problems.append(f"priority '{self.priority}' must be one of {sorted(ALLOWED_PRIORITIES)}")
        return problems

    def to_block(self) -> str:
        """Render the ordered metadata block as key: "value" lines."""
        lines: list[str] = []
        for key in METADATA_ORDER:
            value = getattr(self, key, None)
            if value is None or value == "":
                continue
            lines.append(f'{key}: "{value}"')
        # interface_inventory extension fields, appended in stable order
        for key in [
            "interface_name",
            "source_system",
            "target_system",
            "technology",
            "interface_type",
            "status",
            "inventory_ref",
        ]:
            value = getattr(self, key, None)
            if value:
                lines.append(f'{key}: "{value}"')
        return "\n".join(lines)


@dataclass
class Section:
    """One numbered section of a knowledge document."""

    number: int
    heading: str  # uppercase canonical heading, e.g. "ERROR SIGNATURE"
    body_lines: list[str] = field(default_factory=list)

    def render(self) -> str:
        head = f"## {self.number}. {self.heading}"
        body = "\n".join(self.body_lines).strip()
        return f"{head}\n\n{body}"


@dataclass
class KnowledgeArtifact:
    """A complete knowledge document ready to be rendered to Markdown."""

    title: str
    metadata: ArtifactMetadata
    id_label: str  # "RUNBOOK ID" / "KEDB ID" / "DOC ID"
    id_value: str
    title_label: str  # "RUNBOOK TITLE" / "KEDB TITLE" / "DOC TITLE"
    sections: list[Section] = field(default_factory=list)
    filename: str = ""
    # v15.4: optional AI-enrichment provenance (provider/model/source/note).
    # Not rendered into the document; recorded in generation.json for auditing.
    enrichment_trace: Optional[dict] = None

    def render(self) -> str:
        parts: list[str] = [f"# {self.title}", "", self.metadata.to_block(), ""]
        parts.append(self.id_label)
        parts.append(self.id_value)
        parts.append("")
        parts.append(self.title_label)
        parts.append(self.title)
        parts.append("")
        # redundant short fields for parser reliability
        parts.append("CUSTOMER")
        parts.append(self.metadata.customer_id)
        parts.append("")
        parts.append("SYSTEM")
        parts.append(self.metadata.sap_sid)
        parts.append("")
        parts.append("PRIORITY")
        parts.append(self.metadata.priority)
        parts.append("")
        parts.append("VERSION")
        parts.append(self.metadata.version)
        parts.append("")
        for section in self.sections:
            parts.append(section.render())
            parts.append("")
        return "\n".join(parts).rstrip() + "\n"
