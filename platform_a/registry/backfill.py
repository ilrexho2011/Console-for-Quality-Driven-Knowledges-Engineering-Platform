"""Backfill the documented-error registry from existing runs/ documents.

Parses every runs/RUN-*/knowledge/{KB,RB}/*.md, reconstructs the fundamental
error fields (MessageGuid, LogStart/LogEnd, Sender, Receiver, Status,
ErrorMessage + metadata + KEDB/RB ids), pairs KB+RB by their shared numeric id,
and writes one `documented_error` row per error. Unrecoverable fields stay empty
(e.g. Sender/Receiver 'n/a', LogEnd often absent). Also emits a JSON copy.

Idempotent: re-running never duplicates (content_hash dedup).

Usage:
    python -m platform_a.registry.backfill [--runs-root runs] [--db PATH] [--json PATH]
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

from .repository import DocumentedError, open_repository

_EMPTY = {"", "n/a", "na", "none", "-", "—", "–"}

_META_RE = re.compile(r'^([a-z_]+):\s*"?(.*?)"?\s*$', re.M)
_KEDB_RE = re.compile(r'\bKEDB-P[1-4]-\d{3,5}\b')
_RB_RE = re.compile(r'\bRB-P[1-4]-\d{3,5}\b')
_EVIDENCE_RE = re.compile(r'Evidence:\s*([^\n]+)')
_PATTERN_RE = re.compile(r'^\s*[\*\-]\s*([A-Z0-9_]+(?:\s*\|\s*[^\n]+){2,})\s*$', re.M)
_EXC_RE = re.compile(r'([A-Za-z_][\w.]*(?:Exception|Error))')
_HTTP_RE = re.compile(r'\b([1-5][0-9]{2})\b')
_NUM_RE = re.compile(r'-(\d{3,5})\b')


def _clean(value: str) -> str:
    v = (value or "").strip()
    return "" if v.lower() in _EMPTY else v


def _field_after(part: str, label: str) -> str:
    """From 'Sender NW_ODATA' -> 'NW_ODATA'; from 'Sender n/a' -> ''."""
    rest = part[len(label):].strip()
    return _clean(rest)


def parse_document(path: Path) -> dict:
    """Extract fields from one KB/RB markdown document."""
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return {}
    meta = {m.group(1): m.group(2) for m in _META_RE.finditer(text)}
    out = {
        "object_name": meta.get("object_name", ""),
        "integration_flow_id": meta.get("integration_flow_id", ""),
        "integration_flow_name": meta.get("integration_flow_name", ""),
        "interface_id": meta.get("interface_id", ""),
        "package_name": meta.get("package_name", ""),
        "priority": meta.get("priority", ""),
        "sap_sid": meta.get("sap_sid", ""),
        "system_id": meta.get("system_id", ""),
        "customer_id": meta.get("customer_id", ""),
        "document_version": meta.get("version", ""),
        "taxonomy": "",
        "message_guid": "", "log_start": "", "log_end": "",
        "sender": "", "receiver": "", "error_message": "",
    }
    km = _KEDB_RE.search(text)
    rm = _RB_RE.search(text)
    out["kedb_id"] = km.group(0) if km else ""
    out["runbook_id"] = rm.group(0) if rm else ""
    pid = out["kedb_id"] or out["runbook_id"]
    nm = _NUM_RE.search(pid)
    out["pair_number"] = int(nm.group(1)) if nm else None

    pm = _PATTERN_RE.search(text)
    if pm:
        out["taxonomy"] = pm.group(1).strip()

    em = _EVIDENCE_RE.search(text)
    if em:
        parts = [p.strip() for p in em.group(1).split("|")]
        if parts:
            out["log_start"] = _clean(parts[0])
        for p in parts[1:]:
            low = p.lower()
            if low.startswith("messageguid"):
                out["message_guid"] = _field_after(p, "MessageGuid")
            elif low.startswith("interface"):
                iface = _field_after(p, "Interface")
                if iface and not out["integration_flow_name"]:
                    out["integration_flow_name"] = iface
            elif low.startswith("sender"):
                out["sender"] = _field_after(p, "Sender")
            elif low.startswith("receiver"):
                out["receiver"] = _field_after(p, "Receiver")
            elif low.startswith("error"):
                out["error_message"] = _clean(p.split(":", 1)[1]) if ":" in p else ""
    return out


def _exception_of(text: str) -> str:
    m = _EXC_RE.search(text or "")
    if m:
        return m.group(1).split(".")[-1]
    h = _HTTP_RE.search(text or "")
    return f"HTTP{h.group(1)}" if h else ""


def _http_of(text: str):
    h = _HTTP_RE.search(text or "")
    return int(h.group(1)) if h else None


def _system_kind(sap_sid: str, object_name: str) -> str:
    obj = (object_name or "").upper()
    if obj.startswith("CPI_APIM"):
        return "APIM"
    if obj.startswith("CPI_AEM"):
        return "AEM"
    if obj.startswith("CPI"):
        return "CPI"
    if obj.startswith("PIPO"):
        return "PIPO"
    if obj.startswith("S4H"):
        return "S4"
    sid = (sap_sid or "").upper()
    return {"CPI": "CPI", "PIPO": "PIPO"}.get(sid, "S4" if sid else "")


def backfill(runs_root: str = "runs", db_path: str | None = None,
             json_path: str | None = None) -> dict:
    root = Path(runs_root)
    repo = open_repository(db_path)
    # merge KB + RB per (run, pair_number)
    merged: dict[tuple, dict] = {}
    docs_seen = 0
    for md in sorted(root.glob("*/knowledge/*/*.md")):
        run_id = md.parts[md.parts.index(root.name) + 1] if root.name in md.parts else md.parent.parent.parent.name
        parsed = parse_document(md)
        if not parsed:
            continue
        docs_seen += 1
        pair = parsed.get("pair_number")
        key = (run_id, pair if pair is not None else md.stem)
        rec = merged.setdefault(key, {"run_id": run_id})
        # KB vs RB filename
        is_kb = md.parent.name.upper() == "KB" or md.name.upper().startswith("KB")
        rec["kb_filename" if is_kb else "rb_filename"] = md.name
        # fill fields, preferring non-empty (KB usually richer for evidence)
        for k, v in parsed.items():
            if v and not rec.get(k):
                rec[k] = v

    docs = []
    for (run_id, _pair), rec in merged.items():
        err = rec.get("error_message", "")
        doc = DocumentedError(
            source_of_record="runs_backfill",
            run_id=rec.get("run_id", ""),
            system_kind=_system_kind(rec.get("sap_sid", ""), rec.get("object_name", "")),
            customer_id=rec.get("customer_id", ""),
            system_id=rec.get("system_id", ""),
            sap_sid=rec.get("sap_sid", ""),
            integration_flow_name=rec.get("integration_flow_name", ""),
            integration_flow_id=rec.get("integration_flow_id", ""),
            interface_id=rec.get("interface_id", ""),
            package_name=rec.get("package_name", ""),
            message_guid=rec.get("message_guid", ""),
            log_start=rec.get("log_start", ""),
            log_end=rec.get("log_end", ""),
            sender=rec.get("sender", ""),
            receiver=rec.get("receiver", ""),
            status="FAILED",
            error_message=err,
            error_phrase=(rec.get("object_name", "") or "").replace("_", " ").strip(),
            exception_class=_exception_of(err),
            http_status_code=_http_of(err),
            object_name=rec.get("object_name", ""),
            taxonomy=rec.get("taxonomy", ""),
            priority=rec.get("priority", ""),
            kedb_id=rec.get("kedb_id", ""),
            runbook_id=rec.get("runbook_id", ""),
            pair_number=rec.get("pair_number"),
            kb_filename=rec.get("kb_filename", ""),
            rb_filename=rec.get("rb_filename", ""),
            document_version=rec.get("document_version", ""),
            occurred_at=rec.get("log_start", ""),
            raw_payload={"source": "runs_backfill",
                         "evidence": {k: rec.get(k, "") for k in
                                      ("message_guid", "log_start", "sender",
                                       "receiver", "error_message")}},
        )
        docs.append(doc)

    result = repo.upsert_many(docs)
    result["documents_parsed"] = docs_seen
    result["errors_registered"] = len(docs)
    result["registry_total"] = repo.count()
    result["coverage"] = repo.coverage()
    if json_path is None:
        json_path = str(root / "knowledge_registry_backfill.json")
    result["json_export"] = repo.export_json(json_path)
    result["db_path"] = repo.db_path
    repo.close()
    return result


def main() -> None:
    ap = argparse.ArgumentParser(description="Backfill documented_error from runs/")
    ap.add_argument("--runs-root", default="runs")
    ap.add_argument("--db", default=None, help="SQLite path (default: runs/knowledge_registry.sqlite)")
    ap.add_argument("--json", default=None, help="JSON export path")
    args = ap.parse_args()
    res = backfill(args.runs_root, args.db, args.json)
    print("Backfill complete:")
    for k in ("documents_parsed", "errors_registered", "inserted",
              "skipped_duplicates", "registry_total", "db_path", "json_export"):
        print(f"  {k}: {res.get(k)}")
    print(f"  coverage: {res.get('coverage')}")


if __name__ == "__main__":
    main()
