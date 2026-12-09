"""Documented-error repository (QDKEP Faza 2).

A small, dependency-light persistence layer for the `documented_error` registry.

- Default backend: local SQLite (built-in `sqlite3`, zero setup). The schema
  mirrors db/knowledge_registry/postgresql/V001 (a practical subset), with the
  two JSON payloads stored as TEXT.
- Optional backend: PostgreSQL via `psycopg` when `REGISTRY_DB_URL` is set to a
  postgres URL and the driver is importable (the production DDL already lives in
  db/knowledge_registry/). MSSQL can be added the same way.

Idempotency: rows are keyed by a deterministic `content_hash`; re-running the
backfill or forward-registration never inserts duplicates.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

# Ordered columns of the registry (kept in sync with the SQL DDL).
COLUMNS = [
    "error_uid", "source_of_record", "run_id", "registered_at", "updated_at",
    "system_kind", "customer_id", "system_id", "sap_sid",
    "integration_flow_name", "integration_flow_id", "interface_id", "package_name",
    "message_guid", "correlation_id", "log_start", "log_end",
    "sender", "receiver", "status", "error_message",
    "error_phrase", "exception_class", "http_status_code",
    "object_name", "taxonomy", "priority",
    "kedb_id", "runbook_id", "pair_number",
    "kb_filename", "rb_filename", "document_version",
    "raw_payload", "design_payload", "occurred_at", "content_hash",
]

_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS documented_error (
    error_uid            TEXT PRIMARY KEY,
    source_of_record     TEXT NOT NULL,
    run_id               TEXT,
    registered_at        TEXT NOT NULL,
    updated_at           TEXT NOT NULL,
    system_kind          TEXT,
    customer_id          TEXT,
    system_id            TEXT,
    sap_sid              TEXT,
    integration_flow_name TEXT,
    integration_flow_id  TEXT,
    interface_id         TEXT,
    package_name         TEXT,
    message_guid         TEXT,
    correlation_id       TEXT,
    log_start            TEXT,
    log_end              TEXT,
    sender               TEXT,
    receiver             TEXT,
    status               TEXT,
    error_message        TEXT,
    error_phrase         TEXT,
    exception_class      TEXT,
    http_status_code     INTEGER,
    object_name          TEXT,
    taxonomy             TEXT,
    priority             TEXT,
    kedb_id              TEXT,
    runbook_id           TEXT,
    pair_number          INTEGER,
    kb_filename          TEXT,
    rb_filename          TEXT,
    document_version     TEXT,
    raw_payload          TEXT NOT NULL DEFAULT '{}',
    design_payload       TEXT NOT NULL DEFAULT '{}',
    occurred_at          TEXT,
    content_hash         TEXT NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS ix_de_system   ON documented_error (system_kind, occurred_at);
CREATE INDEX IF NOT EXISTS ix_de_flow     ON documented_error (integration_flow_id);
CREATE INDEX IF NOT EXISTS ix_de_object   ON documented_error (object_name);
CREATE INDEX IF NOT EXISTS ix_de_kedb     ON documented_error (kedb_id);
CREATE INDEX IF NOT EXISTS ix_de_run      ON documented_error (run_id);
"""


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class DocumentedError:
    """One documented error occurrence (mirrors the registry columns)."""
    source_of_record: str = "runs_backfill"
    run_id: str = ""
    system_kind: str = ""
    customer_id: str = ""
    system_id: str = ""
    sap_sid: str = ""
    integration_flow_name: str = ""
    integration_flow_id: str = ""
    interface_id: str = ""
    package_name: str = ""
    message_guid: str = ""
    correlation_id: str = ""
    log_start: str = ""
    log_end: str = ""
    sender: str = ""
    receiver: str = ""
    status: str = ""
    error_message: str = ""
    error_phrase: str = ""
    exception_class: str = ""
    http_status_code: Optional[int] = None
    object_name: str = ""
    taxonomy: str = ""
    priority: str = ""
    kedb_id: str = ""
    runbook_id: str = ""
    pair_number: Optional[int] = None
    kb_filename: str = ""
    rb_filename: str = ""
    document_version: str = ""
    raw_payload: dict = field(default_factory=dict)
    design_payload: dict = field(default_factory=dict)
    occurred_at: str = ""

    def content_hash(self) -> str:
        """Deterministic identity: system + object + guid + time + message."""
        basis = "|".join([
            self.system_id, self.object_name, self.message_guid,
            self.occurred_at or self.log_start, (self.error_message or "")[:200],
        ])
        return hashlib.sha256(basis.encode("utf-8")).hexdigest()

    def to_row(self) -> dict:
        now = _utcnow()
        row = {k: getattr(self, k, None) for k in COLUMNS
               if k not in ("error_uid", "registered_at", "updated_at",
                            "raw_payload", "design_payload", "content_hash")}
        row["error_uid"] = str(uuid.uuid4())
        row["registered_at"] = now
        row["updated_at"] = now
        row["raw_payload"] = json.dumps(self.raw_payload or {}, ensure_ascii=False)
        row["design_payload"] = json.dumps(self.design_payload or {}, ensure_ascii=False)
        row["content_hash"] = self.content_hash()
        return row


class DocumentedErrorRepository:
    """SQLite-backed repository. Idempotent upsert keyed by content_hash."""

    def __init__(self, db_path: str):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SQLITE_DDL)
        self._conn.commit()

    def upsert(self, doc: DocumentedError) -> bool:
        """Insert one documented error; skip if the same content_hash exists.

        Returns True when a new row was inserted, False when it already existed
        (dedup). On an existing row, refreshes updated_at.
        """
        row = doc.to_row()
        placeholders = ",".join("?" for _ in COLUMNS)
        cols = ",".join(COLUMNS)
        try:
            self._conn.execute(
                f"INSERT INTO documented_error ({cols}) VALUES ({placeholders})",
                [row[c] for c in COLUMNS],
            )
            self._conn.commit()
            return True
        except sqlite3.IntegrityError:
            self._conn.execute(
                "UPDATE documented_error SET updated_at=? WHERE content_hash=?",
                [row["updated_at"], row["content_hash"]],
            )
            self._conn.commit()
            return False

    def upsert_many(self, docs: Iterable[DocumentedError]) -> dict:
        inserted = skipped = 0
        for d in docs:
            if self.upsert(d):
                inserted += 1
            else:
                skipped += 1
        return {"inserted": inserted, "skipped_duplicates": skipped}

    def count(self) -> int:
        cur = self._conn.execute("SELECT COUNT(*) AS n FROM documented_error")
        return int(cur.fetchone()["n"])

    def documented_object_names(self, system_id: str | None = None) -> set:
        """Distinct object_names already documented (for cross-run dedup)."""
        if system_id:
            cur = self._conn.execute(
                "SELECT DISTINCT object_name FROM documented_error "
                "WHERE object_name <> '' AND system_id = ?", (system_id,))
        else:
            cur = self._conn.execute(
                "SELECT DISTINCT object_name FROM documented_error WHERE object_name <> ''")
        return {r["object_name"] for r in cur.fetchall()}

    def documented_signatures(self, system_id: str | None = None) -> set:
        """Distinct fine signatures already documented (for cross-run dedup).

        Recomputed from the stored integration_flow_name + taxonomy so it
        matches the in-batch candidate_signature exactly, without a schema
        change. Falls back to object_name when no flow name was recorded, which
        mirrors candidate_signature's own fallback.
        """
        from platform_a.connectors.platform_detect import event_signature
        if system_id:
            cur = self._conn.execute(
                "SELECT DISTINCT integration_flow_name, object_name, taxonomy "
                "FROM documented_error WHERE system_id = ?", (system_id,))
        else:
            cur = self._conn.execute(
                "SELECT DISTINCT integration_flow_name, object_name, taxonomy "
                "FROM documented_error")
        out: set = set()
        for r in cur.fetchall():
            flow = r["integration_flow_name"] or r["object_name"] or ""
            out.add(event_signature(flow, r["taxonomy"] or ""))
        return out

    def documented_interface_keys(self, system_id: str | None = None) -> set:
        """Distinct (interface, exception/code) keys already documented.

        Lets Scenario Lab flag a corpus candidate as already covered by an
        existing KEDB/RB. Key = 'FLOW|EXC' where EXC is the exception class when
        present, else the HTTP status code — the same basis a candidate builds
        from its interface_name + exception_class.
        """
        if system_id:
            cur = self._conn.execute(
                "SELECT DISTINCT integration_flow_name, object_name, "
                "exception_class, http_status_code FROM documented_error "
                "WHERE system_id = ?", (system_id,))
        else:
            cur = self._conn.execute(
                "SELECT DISTINCT integration_flow_name, object_name, "
                "exception_class, http_status_code FROM documented_error")
        out: set = set()
        for r in cur.fetchall():
            flow = (r["integration_flow_name"] or r["object_name"] or "").strip().upper()
            exc = (r["exception_class"] or "").strip().upper()
            code = str(r["http_status_code"] or "").strip()
            token = exc or code
            if flow:
                out.add(f"{flow}|{token}")
        return out

    def coverage(self) -> dict:
        """How much of the fundamental fields was recoverable (managerial view)."""
        q = """
        SELECT
          COUNT(*) AS total,
          SUM(CASE WHEN message_guid <> '' THEN 1 ELSE 0 END) AS have_guid,
          SUM(CASE WHEN sender       <> '' THEN 1 ELSE 0 END) AS have_sender,
          SUM(CASE WHEN receiver     <> '' THEN 1 ELSE 0 END) AS have_receiver,
          SUM(CASE WHEN log_end      <> '' THEN 1 ELSE 0 END) AS have_log_end
        FROM documented_error
        """
        r = self._conn.execute(q).fetchone()
        return {k: (r[k] or 0) for k in r.keys()}

    def export_json(self, path: str) -> str:
        """Dump the whole registry to a JSON array (keeps the JSON copy)."""
        cur = self._conn.execute(f"SELECT {','.join(COLUMNS)} FROM documented_error")
        out = []
        for row in cur.fetchall():
            d = dict(row)
            for jk in ("raw_payload", "design_payload"):
                try:
                    d[jk] = json.loads(d[jk]) if d[jk] else {}
                except Exception:
                    pass
            out.append(d)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
        return path

    def close(self) -> None:
        self._conn.close()


def open_repository(db_path: Optional[str] = None) -> DocumentedErrorRepository:
    """Open the registry. Default: local SQLite under the project.

    REGISTRY_DB_URL is reserved for a future Postgres/MSSQL backend (the DDL
    already exists in db/knowledge_registry/); today the SQLite backend is the
    zero-setup default so backfill/forward-registration work out of the box.
    """
    if db_path is None:
        db_path = os.environ.get(
            "REGISTRY_SQLITE_PATH",
            str(Path(__file__).resolve().parents[2] / "runs" / "knowledge_registry.sqlite"),
        )
    return DocumentedErrorRepository(db_path)
