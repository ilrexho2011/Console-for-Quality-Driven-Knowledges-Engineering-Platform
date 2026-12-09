"""Persistent, incremental store for FAILED Message Processing Logs.

Requirement (Component 1):
- Only FAILED MPL records seen for the FIRST TIME are persisted.
- Records are written to a monthly file named mpl_<MM>_<YYYY>.json, where the
  month/year come from the EXECUTION time (now), not the message timestamp.
- First-time detection uses BOTH a global seen-index (all MessageGuids ever
  seen, across all months) AND the monthly files.

Layout under the store root:
    mpl_seen_index.json        global index: {"message_guids": [...], ...}
    mpl_04_2026.json           monthly file: {"month": "04", "year": "2026",
                                              "records": [ {MPLRecord...}, ... ]}

The monthly file format is a flat list of record dicts under "records" so the
existing LocalMPLSource can also read these files directly when pointed at one.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from ..connectors.base import MPLRecord

SEEN_INDEX_NAME = "mpl_seen_index.json"
FAILED_STATUS = "FAILED"


def monthly_filename(when: datetime | None = None) -> str:
    """Return mpl_<MM>_<YYYY>.json based on execution time (now by default)."""
    when = when or datetime.now(timezone.utc)
    return f"mpl_{when.month:02d}_{when.year}.json"


class MPLStore:
    """Append-only, deduplicating store for first-seen FAILED MPL records."""

    def __init__(self, root: str):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.seen_path = self.root / SEEN_INDEX_NAME
        self._seen: set[str] = self._load_seen()

    def _load_seen(self) -> set[str]:
        if not self.seen_path.exists():
            return set()
        try:
            data = json.loads(self.seen_path.read_text(encoding="utf-8"))
            return set(data.get("message_guids", []))
        except Exception:
            return set()

    def _save_seen(self) -> None:
        payload = {
            "message_guids": sorted(self._seen),
            "count": len(self._seen),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        self.seen_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    def _load_month(self, filename: str) -> dict:
        path = self.root / filename
        if not path.exists():
            mm, yyyy = self._parse_month_year(filename)
            return {"month": mm, "year": yyyy, "records": []}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if "records" not in data:
                data["records"] = []
            return data
        except Exception:
            mm, yyyy = self._parse_month_year(filename)
            return {"month": mm, "year": yyyy, "records": []}

    @staticmethod
    def _parse_month_year(filename: str) -> tuple[str, str]:
        stem = Path(filename).stem  # mpl_04_2026
        parts = stem.split("_")
        if len(parts) >= 3:
            return parts[1], parts[2]
        return "00", "0000"

    def _save_month(self, filename: str, data: dict) -> None:
        (self.root / filename).write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    def is_new(self, message_guid: str) -> bool:
        return bool(message_guid) and message_guid not in self._seen

    def persist_new_failed(
        self,
        records: Iterable[MPLRecord],
        when: datetime | None = None,
    ) -> dict:
        """Persist only first-seen FAILED records into the current monthly file.

        Returns a summary: counts of scanned, new_failed, skipped_dup,
        skipped_non_failed, plus the monthly filename written.
        """
        filename = monthly_filename(when)
        month_data = self._load_month(filename)
        existing_in_month = {r.get("MessageGuid", "") for r in month_data["records"]}

        scanned = new_failed = skipped_dup = skipped_non_failed = 0
        appended: list[dict] = []

        for rec in records:
            scanned += 1
            if (rec.status or "").upper() != FAILED_STATUS:
                skipped_non_failed += 1
                continue
            guid = rec.message_guid
            if not self.is_new(guid) or guid in existing_in_month:
                skipped_dup += 1
                continue
            row = _record_to_row(rec)
            month_data["records"].append(row)
            existing_in_month.add(guid)
            self._seen.add(guid)
            appended.append(row)
            new_failed += 1

        if appended:
            month_data["updated_at"] = datetime.now(timezone.utc).isoformat()
            self._save_month(filename, month_data)
            self._save_seen()

        return {
            "monthly_file": filename,
            "scanned": scanned,
            "new_failed": new_failed,
            "skipped_duplicate": skipped_dup,
            "skipped_non_failed": skipped_non_failed,
            "month_total_records": len(month_data["records"]),
            "global_seen_total": len(self._seen),
        }

    def list_month_files(self) -> list[str]:
        return sorted(
            p.name for p in self.root.glob("mpl_*.json")
            if p.name != SEEN_INDEX_NAME
        )


def _record_to_row(rec: MPLRecord) -> dict:
    """Serialize an MPLRecord to the CPI-style field names for round-tripping."""
    return {
        "MessageGuid": rec.message_guid,
        "CorrelationId": rec.correlation_id,
        "IntegrationFlowName": rec.integration_flow_name,
        "Status": rec.status,
        "LogStart": rec.log_start,
        "LogEnd": rec.log_end,
        "Sender": rec.sender,
        "Receiver": rec.receiver,
        "ApplicationMessageId": rec.application_message_id,
        "IntegrationArtifact": rec.integration_artifact,
        "LogLevel": rec.log_level,
        "CustomStatus": rec.custom_status,
        "TransactionId": rec.transaction_id,
        "ErrorText": rec.error_text,
    }
