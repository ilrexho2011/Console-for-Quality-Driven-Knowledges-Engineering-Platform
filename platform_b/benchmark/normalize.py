"""Document normalization for the benchmark engine.

Parses a generated .md knowledge artifact into a structured object the
benchmark can score: metadata block, title, numbered sections, evidence tokens,
and the canonical phrase/object_name. Mirrors how the AI4BIZ runtime reads
files (plain text, metadata as key: "value", numbered headings).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

_META_RE = re.compile(r'^\s*([a-z][a-z0-9_]+)\s*:\s*"?(.*?)"?\s*$')
_HEAD_RE = re.compile(r"^#{1,6}\s*(\d+)\.\s*(.+?)\s*$")
_TITLE_RE = re.compile(r"^#\s+(.+?)\s*$")

EVIDENCE_PATTERNS = [
    re.compile(r"\bmessageguid\b", re.I),
    re.compile(r"\bcorrelationid\b", re.I),
    re.compile(r"\bhttp\s*[1-5][0-9]{2}\b", re.I),
    re.compile(r"\b[1-5][0-9]{2}\b"),
    re.compile(r"\b(adapter|sender|receiver|integrationflowname|integration_flow_id|mpl|exception|error)\b", re.I),
]


@dataclass
class ParsedSection:
    number: int
    heading: str            # uppercase canonical, e.g. "ERROR SIGNATURE"
    body: str

    def char_len(self) -> int:
        return len(self.body.strip())


@dataclass
class ParsedDoc:
    path: str
    filename: str
    title: str
    metadata: dict[str, str]
    sections: list[ParsedSection] = field(default_factory=list)
    raw_text: str = ""

    @property
    def document_type(self) -> str:
        return self.metadata.get("document_type", self.metadata.get("artifact_type", ""))

    @property
    def object_name(self) -> str:
        return self.metadata.get("object_name", "")

    @property
    def priority(self) -> str:
        return self.metadata.get("priority", "")

    @property
    def document_id(self) -> str:
        for line in self.raw_text.splitlines():
            if re.match(r"^(RUNBOOK|KEDB|DOC)\s+ID\s*$", line.strip()):
                continue
        # ID is the line after a 'X ID' marker
        lines = self.raw_text.splitlines()
        for i, line in enumerate(lines):
            if re.match(r"^(RUNBOOK|KEDB|DOC) ID$", line.strip()):
                for nxt in lines[i + 1:i + 3]:
                    if nxt.strip():
                        return nxt.strip()
        return Path(self.filename).stem

    def canonical_phrase(self) -> str:
        return self.object_name.replace("_", " ").strip()

    def heading_set(self) -> set[str]:
        return {s.heading for s in self.sections}

    def evidence_count(self) -> int:
        return sum(1 for p in EVIDENCE_PATTERNS if p.search(self.raw_text))

    def source_metadata(self) -> dict:
        """Recover source_metadata bullets rendered as '- key name: value'."""
        md: dict[str, str] = {}
        keys = {
            "system id": "system_id", "client": "client", "transaction": "transaction",
            "function module": "function_module", "destination": "destination",
            "message type": "message_type", "basic type": "basic_type",
            "idoc number": "idoc_number", "idoc status": "idoc_status",
            "queue name": "queue_name", "abap program": "abap_program",
            "channel": "channel", "service": "service", "interface": "interface",
            "namespace": "namespace", "adapter type": "adapter_type",
            "api proxy": "api_proxy", "product": "product", "policy": "policy",
            "backend": "backend", "http method": "http_method",
            "broker": "broker", "queue": "queue", "topic": "topic",
            "consumer": "consumer", "delivery count": "delivery_count",
            "source subtype": "source_subtype",
        }
        for line in self.raw_text.splitlines():
            s = line.strip()
            if not s.startswith("- "):
                continue
            body = s[2:]
            if ":" not in body:
                continue
            label, _, value = body.partition(":")
            key = keys.get(label.strip().lower())
            if key and value.strip():
                md.setdefault(key, value.strip())
        return md

    def section_body(self, heading: str) -> str:
        for s in self.sections:
            if s.heading == heading:
                return s.body
        return ""


def parse_markdown(path: str) -> ParsedDoc:
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()

    title = ""
    metadata: dict[str, str] = {}
    for line in lines[:60]:
        if not title:
            mt = _TITLE_RE.match(line)
            if mt:
                title = mt.group(1).strip()
                continue
        mm = _META_RE.match(line)
        if mm:
            metadata[mm.group(1).strip()] = mm.group(2).strip()

    sections: list[ParsedSection] = []
    current: ParsedSection | None = None
    body_lines: list[str] = []
    for line in lines:
        mh = _HEAD_RE.match(line)
        if mh:
            if current is not None:
                current.body = "\n".join(body_lines).strip()
                sections.append(current)
            current = ParsedSection(
                number=int(mh.group(1)),
                heading=mh.group(2).strip().upper(),
                body="",
            )
            body_lines = []
        elif current is not None:
            body_lines.append(line)
    if current is not None:
        current.body = "\n".join(body_lines).strip()
        sections.append(current)

    return ParsedDoc(
        path=path,
        filename=Path(path).name,
        title=title,
        metadata=metadata,
        sections=sections,
        raw_text=text,
    )
