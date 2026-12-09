"""Unified, signature-keyed Error Corpus across all failure sources.

Merges the three previously-disconnected views of failed integration messages
into ONE normalized, de-duplicated corpus so the Monitoring tile and the KB+RB
candidate list reflect the TRUE diversity of error patterns instead of a handful
of coarse ``object_name`` buckets:

  1. runs/*/monitor.json    — historical pipeline harvest (what the old tile counted)
  2. MPL Archive            — mpl_<MM>_<YYYY>.json monthly store (now selectable)
  3. Live / Recent Failed   — optional, current CPI tenant (opt-in)

Every occurrence is retained (count, first/last seen, distinct interfaces,
sample MessageGuids) but grouped by the fine signature — the SAME key the
eligibility gate uses (interface/iFlow + taxonomy). That is what turns the
frozen "4" into the real number of distinct patterns: two different iFlows that
raise the same exception class are two signatures here, where the coarse
``object_name`` collapsed them into one.

Design rules honored: read-only discovery (no mutation), deterministic,
evidence-anchored (nothing fabricated), never raises for a bad record — a
malformed row is skipped, not fatal.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator

from .mpl_store import MPLStore, SEEN_INDEX_NAME
from .platform_detect import normalize_record, event_signature

_ODATA_DATE_RE = re.compile(r"/Date\((-?\d+)")


# --------------------------------------------------------------------------- #
# store-root resolution
# --------------------------------------------------------------------------- #
def default_store_root(runs_root: str | Path) -> Path:
    """Resolve where the monthly MPL archive lives.

    Order: explicit env override, then the conventional ``mpl_store`` sibling of
    runs/. Returns a Path even when it does not exist yet (callers treat a
    missing store as "no archive months"), so the archive selector degrades to
    an empty list instead of failing.
    """
    override = (os.environ.get("QDKEP_MPL_STORE_ROOT", "") or "").strip()
    if override:
        return Path(override)
    runs = Path(runs_root)
    project_root = runs.parent if runs.name else runs
    return project_root / "mpl_store"


# --------------------------------------------------------------------------- #
# timestamps
# --------------------------------------------------------------------------- #
def _parse_ts(value: str) -> datetime | None:
    """Parse an ISO string or a SAP OData v2 '/Date(epoch_ms)/' value. Never raises."""
    if not value:
        return None
    m = _ODATA_DATE_RE.search(str(value))
    if m:
        try:
            return datetime.fromtimestamp(int(m.group(1)) / 1000, tz=timezone.utc)
        except Exception:
            return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except Exception:
        return None


def _ts_key(value: str) -> str:
    """A lexicographically-sortable key for a timestamp; '' when unparseable."""
    dt = _parse_ts(value)
    return dt.astimezone(timezone.utc).isoformat() if dt else ""


def _raw_ts(raw: dict) -> str:
    return (raw.get("LogEnd") or raw.get("log_end")
            or raw.get("LogStart") or raw.get("log_start") or "")


def _raw_guid(raw: dict) -> str:
    return (raw.get("MessageGuid") or raw.get("message_guid")
            or raw.get("dump_id") or raw.get("request_id") or "")


# --------------------------------------------------------------------------- #
# source iterators — each yields (raw_record, platform_hint, source_tag)
# --------------------------------------------------------------------------- #
def iter_runs_records(runs_root: str | Path) -> Iterator[tuple[dict, str | None, str]]:
    """Yield raw FAILED records from every runs/*/monitor.json."""
    root = Path(runs_root)
    if not root.exists():
        return
    for monitor_file in root.glob("*/monitor.json"):
        try:
            data = json.loads(monitor_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        for ev in data.get("events", []):
            raw = ev.get("raw", {}) or {}
            status = (raw.get("status", raw.get("Status", "")) or "").upper()
            if status and status != "FAILED":
                continue
            yield raw, ev.get("source_platform"), "runs"


def list_archive_months(store_root: str | Path) -> list[dict]:
    """List available MPL archive months with a per-file record count.

    Returns [] when the store does not exist yet. Newest-first by filename.
    """
    root = Path(store_root)
    if not root.exists():
        return []
    store = MPLStore(str(root))
    out: list[dict] = []
    for name in store.list_month_files():
        path = root / name
        records = 0
        mm = yyyy = ""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            records = len(data.get("records", []))
            mm, yyyy = data.get("month", ""), data.get("year", "")
        except Exception:
            pass
        out.append({"file": name, "month": mm, "year": yyyy, "records": records})
    out.sort(key=lambda d: (d.get("year", ""), d.get("month", "")), reverse=True)
    return out


def iter_archive_records(
    store_root: str | Path, months: Iterable[str] | None = None
) -> Iterator[tuple[dict, str | None, str]]:
    """Yield raw FAILED records from selected monthly archive files.

    months: iterable of file names (mpl_MM_YYYY.json) or 'MM_YYYY' selectors;
    None means all months in the store.
    """
    root = Path(store_root)
    if not root.exists():
        return
    wanted = None
    if months is not None:
        wanted = {m if m.endswith(".json") else f"mpl_{m}.json" for m in months if m}
    for path in sorted(root.glob("mpl_*.json")):
        if path.name == SEEN_INDEX_NAME:
            continue
        if wanted is not None and path.name not in wanted:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        for rec in data.get("records", []):
            status = (rec.get("Status", rec.get("status", "")) or "").upper()
            if status and status != "FAILED":
                continue
            yield rec, None, "archive"  # archive rows are CPI-style -> auto-detect


# --------------------------------------------------------------------------- #
# aggregation
# --------------------------------------------------------------------------- #
@dataclass
class CorpusPattern:
    """One error pattern, keyed by the fine signature, with occurrence stats."""
    signature: str
    family: str                       # coarse object_name rollup, for display
    taxonomy: str
    source_platform: str
    count: int = 0
    first_seen: str = ""
    last_seen: str = ""
    distinct_interfaces: list[str] = field(default_factory=list)
    sample_message_guids: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "signature": self.signature,
            "family": self.family,
            "taxonomy": self.taxonomy,
            "source_platform": self.source_platform,
            "count": self.count,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "distinct_interfaces": self.distinct_interfaces,
            "distinct_interface_count": len(self.distinct_interfaces),
            "sample_message_guids": self.sample_message_guids,
            "sources": sorted(self.sources),
        }


def _aggregate(
    records: Iterable[tuple[dict, str | None, str]],
    max_guids_per_pattern: int = 3,
) -> dict[str, CorpusPattern]:
    patterns: dict[str, CorpusPattern] = {}
    for raw, platform, source_tag in records:
        try:
            ev = normalize_record(raw, platform=platform)
        except Exception:
            continue
        if ev.incomplete or ev.source_platform == "UNKNOWN" or not ev.object_name:
            continue
        flow = ev.integration_flow_name or ev.object_name
        sig = event_signature(flow, ev.taxonomy)
        p = patterns.get(sig)
        if p is None:
            p = CorpusPattern(signature=sig, family=ev.object_name,
                              taxonomy=ev.taxonomy, source_platform=ev.source_platform)
            patterns[sig] = p
        p.count += 1
        if source_tag not in p.sources:
            p.sources.append(source_tag)
        iface = ev.integration_flow_name or raw.get("IntegrationFlowName", "") or ev.object_name
        if iface and iface not in p.distinct_interfaces:
            p.distinct_interfaces.append(iface)
        guid = _raw_guid(raw)
        if guid and guid not in p.sample_message_guids \
                and len(p.sample_message_guids) < max_guids_per_pattern:
            p.sample_message_guids.append(guid)
        tk = _ts_key(_raw_ts(raw))
        if tk:
            if not p.first_seen or tk < p.first_seen:
                p.first_seen = tk
            if not p.last_seen or tk > p.last_seen:
                p.last_seen = tk
    return patterns


def build_error_corpus(
    runs_root: str | Path,
    store_root: str | Path | None = None,
    months: Iterable[str] | None = None,
    include_runs: bool = True,
    include_archive: bool = True,
    include_live: bool = False,
    live_records: Iterable[dict] | None = None,
) -> dict:
    """Build the unified, signature-keyed error corpus.

    Parameters
    ----------
    runs_root : the runs/ directory (historical harvest).
    store_root : MPL archive root; defaults to default_store_root(runs_root).
    months : archive month selectors to include; None = all months in the store.
    include_archive : when a month selection is given, archive is included even
        if this is left default True; set False to count runs only.
    include_live : reserved for the live tenant; live_records may be supplied by
        the caller (dashboard) to avoid a second network call.

    Returns a dashboard-ready summary. Never raises.
    """
    store_root = Path(store_root) if store_root else default_store_root(runs_root)

    def _sources() -> Iterator[tuple[dict, str | None, str]]:
        if include_runs:
            yield from iter_runs_records(runs_root)
        if include_archive:
            yield from iter_archive_records(store_root, months=months)
        if include_live and live_records:
            for rec in live_records:
                yield rec, rec.get("source_platform"), "live"

    patterns = _aggregate(_sources())
    ordered = sorted(patterns.values(), key=lambda p: (-p.count, p.signature))

    by_source: dict[str, int] = {}
    by_platform: dict[str, int] = {}
    total_occurrences = 0
    for p in ordered:
        total_occurrences += p.count
        by_platform[p.source_platform] = by_platform.get(p.source_platform, 0) + 1
        for s in p.sources:
            by_source[s] = by_source.get(s, 0) + 1

    return {
        "distinct_patterns": len(ordered),
        "total_occurrences": total_occurrences,
        "patterns": [p.as_dict() for p in ordered],
        "top_patterns": [p.as_dict() for p in ordered[:20]],
        "by_source": by_source,
        "by_platform_distinct": by_platform,
        "selected_months": sorted(months) if months else [],
        "available_months": list_archive_months(store_root),
        "store_root": str(store_root),
    }
