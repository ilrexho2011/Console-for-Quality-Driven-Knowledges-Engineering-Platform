"""Local MPL source: reads previously downloaded MPL JSON from a local folder.

Supports the 'Local MPL' selection and acts as an offline fallback when no live
connector is configured. Accepts either:
  - a folder of CPI OData JSON responses ({"d": {"results": [...]}}), or
  - a flat JSON list of MPL record dicts.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .base import (
    InterfaceInventoryRecord, KnowledgeSource, MPLQuery, MPLRecord,
)


def _parse_dt(value: str) -> datetime | None:
    if not value:
        return None
    v = value.strip()
    if v.startswith("/Date(") and v.endswith(")/"):
        try:
            ms = int(v[6:-2].split("+")[0].split("-")[0])
            return datetime.utcfromtimestamp(ms / 1000)
        except Exception:
            return None
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(v[:26], fmt)
        except Exception:
            continue
    return None


def _row_to_record(row: dict) -> MPLRecord:
    return MPLRecord(
        message_guid=row.get("MessageGuid", row.get("message_guid", "")),
        correlation_id=row.get("CorrelationId", row.get("correlation_id", "")),
        integration_flow_name=row.get("IntegrationFlowName", row.get("integration_flow_name", "")),
        status=row.get("Status", row.get("status", "")),
        log_start=row.get("LogStart", row.get("log_start", "")),
        log_end=row.get("LogEnd", row.get("log_end", "")),
        sender=row.get("Sender", row.get("sender", "")),
        receiver=row.get("Receiver", row.get("receiver", "")),
        application_message_id=row.get("ApplicationMessageId", ""),
        integration_artifact=row.get("IntegrationArtifact", ""),
        log_level=row.get("LogLevel", ""),
        custom_status=row.get("CustomStatus", ""),
        transaction_id=row.get("TransactionId", ""),
        error_text=row.get("ErrorText", row.get("error_text", "")),
    )


class LocalMPLSource(KnowledgeSource):
    def __init__(self, mpl_path: str, inventory_path: str = ""):
        self.mpl_path = Path(mpl_path)
        self.inventory_path = Path(inventory_path) if inventory_path else None
        self._records: list[MPLRecord] = []
        self._load()

    def _load(self) -> None:
        files: list[Path] = []
        if self.mpl_path.is_dir():
            files = sorted(self.mpl_path.glob("*.json"))
        elif self.mpl_path.is_file():
            files = [self.mpl_path]
        for f in files:
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            rows = []
            if isinstance(data, dict):
                rows = data.get("d", {}).get("results", []) or data.get("results", [])
            elif isinstance(data, list):
                rows = data
            for row in rows:
                if isinstance(row, dict):
                    self._records.append(_row_to_record(row))

    def _match(self, rec: MPLRecord, query: MPLQuery) -> bool:
        if query.status and rec.status != query.status:
            return False
        if query.integration_flow_name and rec.integration_flow_name != query.integration_flow_name:
            return False
        start = _parse_dt(rec.log_start) or _parse_dt(rec.log_end)
        if start is not None and start.tzinfo is None:
            # local exports may carry naive timestamps; treat them as UTC so they
            # compare cleanly against the tz-aware window from MPLQuery.last_hours.
            from datetime import timezone as _tz
            start = start.replace(tzinfo=_tz.utc)
        if query.since and start and start < query.since:
            return False
        if query.until and start and start > query.until:
            return False
        return True

    def fetch_mpl(self, query: MPLQuery) -> Iterable[MPLRecord]:
        count = 0
        for rec in self._records:
            if self._match(rec, query):
                yield rec
                count += 1
                if count >= query.top:
                    break

    def fetch_error_text(self, message_guid: str) -> str:
        for rec in self._records:
            if rec.message_guid == message_guid:
                return rec.error_text
        return ""

    def fetch_inventory(self) -> Iterable[InterfaceInventoryRecord]:
        if self.inventory_path and self.inventory_path.exists():
            data = json.loads(self.inventory_path.read_text(encoding="utf-8"))
            for row in (data if isinstance(data, list) else data.get("results", [])):
                yield InterfaceInventoryRecord(
                    object_name=row.get("object_name", row.get("Id", "")).upper(),
                    integration_flow_id=row.get("integration_flow_id", row.get("Id", "")),
                    package_name=row.get("package_name", row.get("PackageName", "")),
                    package_id=row.get("package_id", row.get("PackageId", "")),
                    resolved_version=row.get("version", "Active"),
                )
            return
        # derive a minimal inventory from observed MPL flow names
        seen: set[str] = set()
        for rec in self._records:
            name = rec.integration_flow_name
            if name and name not in seen:
                seen.add(name)
                yield InterfaceInventoryRecord(
                    object_name=name.upper(), integration_flow_id=name,
                    package_name="(derived from MPL)",
                )

    def status_counts(self, query: MPLQuery) -> dict[str, int]:
        counts: dict[str, int] = {}
        for rec in self._records:
            base = MPLQuery(
                integration_flow_name=query.integration_flow_name,
                since=query.since, until=query.until, top=10**9,
            )
            if self._match(rec, base):
                counts[rec.status] = counts.get(rec.status, 0) + 1
        return counts
