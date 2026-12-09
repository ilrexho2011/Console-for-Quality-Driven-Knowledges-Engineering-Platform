"""Convert a CPI MPL XML export (RealCore archive) to the JSON the inventory
generator ingests.

The archive XML wraps `<MessageError>` records under
`<MessageErrors><multimap:Messages><multimap:MessageN>...`, and (as exported)
embeds a stray `<?xml ...?>` declaration mid-document — which is not valid XML.
So this parser is tolerant: it extracts each `<MessageError>` block and its child
tags with regex, never requiring a well-formed document.

Output shape (consumed by inventory_run._extract_mpl_dicts):
    {"extracted_message_errors": [ {MessageGuid, LogStart, LogEnd, Sender,
        Receiver, IntegrationFlowName, Status, ErrorMessage}, ... ],
     "record_count": N}

Usage:
    python -m scripts.mpl_xml_to_json in.xml [out.json]
    python -m scripts.mpl_xml_to_json --dir /path/to/xmls   # convert every *.xml
"""
from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path

_ERR_RE = re.compile(r"<MessageError>(.*?)</MessageError>", re.S | re.I)
_FIELDS = ("MessageGuid", "LogStart", "LogEnd", "Sender", "Receiver",
           "IntegrationFlowName", "Status", "ErrorMessage")


def _tag(block: str, tag: str) -> str:
    m = re.search(rf"<{tag}>(.*?)</{tag}>", block, re.S | re.I)
    if not m:
        return ""  # covers self-closing <Sender/> and missing tags
    return html.unescape(m.group(1)).strip()


def parse_xml(text: str) -> list[dict]:
    """Return the list of MPL record dicts from a MessageErrors XML export."""
    records: list[dict] = []
    for block in _ERR_RE.findall(text):
        rec = {f: _tag(block, f) for f in _FIELDS}
        if rec.get("MessageGuid") or rec.get("IntegrationFlowName"):
            records.append(rec)
    return records


def convert_file(xml_path: str | Path, json_path: str | Path | None = None) -> dict:
    xml_path = Path(xml_path)
    records = parse_xml(xml_path.read_text(encoding="utf-8", errors="replace"))
    payload = {"source_file": xml_path.name,
               "conversion": "mpl_xml_to_json",
               "extracted_message_errors": records,
               "record_count": len(records)}
    out = Path(json_path) if json_path else xml_path.with_suffix(".json")
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
                   encoding="utf-8")
    return {"input": str(xml_path), "output": str(out), "records": len(records)}


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(__doc__)
        return 2
    if argv[0] == "--dir":
        d = Path(argv[1])
        total = 0
        for f in sorted(d.glob("*.xml")):
            r = convert_file(f)
            print(f"  {r['input']} -> {r['output']} ({r['records']} records)")
            total += r["records"]
        print(f"converted {total} records from {d}")
        return 0
    r = convert_file(argv[0], argv[1] if len(argv) > 1 else None)
    print(f"{r['input']} -> {r['output']} ({r['records']} records)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
