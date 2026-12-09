"""Scenario Lab harvest service (QDKEP v15.0).

Bridges the platform's existing connectors/monitoring into the Scenario Lab
staging store. Read-only-first discovery; the only mutation is the staging
write. Reuses scan_source / probe_all so harvesting reflects the same data
Monitoring already sees, instead of a parallel data path.
"""
from __future__ import annotations

import re
from pathlib import Path

from .store import (
    HarvestedError,
    HarvestedObject,
    ScenarioLabStore,
    SYSTEM_KINDS,
)

# Source registry mirrors the Control Room. Order per v15.1: CPI first, then
# its sub-sources APIM and AEM, then PIPO and S4. APIM/AEM carry sap_sid="CPI"
# so documents generated for their errors are attributed to the CPI tenant.
DEFAULT_SOURCES = [
    {"system_id": "CPI-RCMO", "customer_id": "RCMO", "sap_sid": "RO2",
     "system_kind": "CPI", "display_name": "SAP CPI (RCMO)", "parent": "", "connected": True},
    {"system_id": "APIM-RCMO", "customer_id": "RCMO", "sap_sid": "CPI",
     "system_kind": "APIM", "display_name": "SAP APIM (RCMO)", "parent": "CPI-RCMO", "connected": True},
    {"system_id": "AEM-RCMO", "customer_id": "RCMO", "sap_sid": "CPI",
     "system_kind": "AEM", "display_name": "SAP AEM (RCMO)", "parent": "CPI-RCMO", "connected": False},
    {"system_id": "PIPO-RCMO", "customer_id": "RCMO", "sap_sid": "RO2",
     "system_kind": "PIPO", "display_name": "SAP PI/PO (RCMO)", "parent": "", "connected": True},
    {"system_id": "S4-RCMO", "customer_id": "RCMO", "sap_sid": "RO2",
     "system_kind": "S4", "display_name": "S/4HANA (RCMO)", "parent": "", "connected": True},
]


def default_store(project_root: str | Path) -> ScenarioLabStore:
    """Store sibling to runs/ so it shares the project's data conventions."""
    store = ScenarioLabStore(Path(project_root) / "scenario_lab")
    if not store.list_sources():
        store.seed_sources(DEFAULT_SOURCES)
    return store


def _records_from_scan(scan: dict) -> tuple[list[HarvestedObject], list[HarvestedError]]:
    """Map a scan_source() result into staged objects + errors.

    scan_source already normalizes records and groups by pattern; we lift its
    patterns into harvested objects and its failed records into errors.
    """
    objects: list[HarvestedObject] = []
    for p in scan.get("patterns", []):
        objects.append(HarvestedObject(
            object_name=p["object_name"],
            category="design",
            payload={"observed_count": p["count"]},
        ))
    return objects, []  # errors are harvested from MPL below, not the scan summary


def harvest_system(store: ScenarioLabStore, system_id: str, mode: str,
                   *, local_source: str | None = None,
                   cpiview_db: str | None = None,
                   triggered_by: str = "operator") -> dict:
    """Harvest one system.

    Sources, in priority order:
      1. cpiview_db   — a CPIView SQLite store (rich CPI design-time + validation)
      2. local_source — a local MPL/export file/dir (the platform's connector)
    For CPI, a CPIView database both enriches objects and yields design-time
    validation findings as harvestable errors. Without any source, the run is
    audited but empty rather than failing.
    """
    src = next((s for s in store.list_sources() if s["system_id"] == system_id), None)
    if src is None:
        raise ValueError(f"unknown system_id: {system_id}")
    kind = src["system_kind"]

    objects: list[HarvestedObject] = []
    errors: list[HarvestedError] = []
    mode_used = "local"

    # v15.6: when no explicit local_source is given, fall back to a configured
    # local export (env override) or the bundled seed for S4/PIPO/AEM, so the
    # enriched seed material is harvestable out of the box. CPI keeps its
    # CPIView/MPL flow and is not auto-seeded here. This mirrors the platform's
    # "graceful fallback to local seed exports" behaviour for VPN-only hosts.
    if not local_source and not cpiview_db:
        local_source = _default_local_source(kind)

    # 1) CPIView enrichment (CPI and its sub-sources APIM/AEM)
    if cpiview_db:
        cpi_objs, cpi_errs = _harvest_cpiview(cpiview_db, kind, system_id)
        objects.extend(cpi_objs)
        errors.extend(cpi_errs)
        mode_used = "cpiview"

    # 2) local MPL/export.
    # v15.5: S4H, APIM and AEM exports carry platform-specific fields (tcode,
    # rfc_dest, idoc_status, api_proxy, queue, ...) that the generic MPL reader
    # flattens away. For those systems we harvest "platform-aware": read the raw
    # records and run them through the existing normalize_record, preserving the
    # rich object_name, taxonomy and source_metadata. CPI and PIPO keep their
    # proven MPL/CPIView path unchanged.
    if local_source:
        if kind in ("S4", "APIM", "AEM"):
            loc_objs, loc_errs = _harvest_platform_aware(local_source, kind)
        else:
            loc_objs, loc_errs = _harvest_local(local_source, kind)
        objects.extend(loc_objs)
        errors.extend(loc_errs)

    if not (cpiview_db or local_source):
        mode_used = "live"  # audited empty run; live extraction is controlled

    summary = store.harvest(
        system_id=system_id, system_kind=kind, mode=mode,
        objects=objects, errors=errors,
        triggered_by=triggered_by, mpl_source_mode=mode_used,
    )
    # F1: populate the Signals Evidence index (negative FAILED + positive
    # COMPLETED) per System>Package>iFlow. Additive and best-effort — never
    # blocks the harvest, never mutates live systems, never fabricates.
    try:
        summary["evidence"] = build_evidence(
            store, system_id, kind, local_source=local_source, objects=objects,
            cpiview_db=cpiview_db)
    except Exception:
        summary["evidence"] = {"negative": 0, "positive": 0}
    return summary


def harvest_group(store: ScenarioLabStore, system_ids: list[str], mode: str,
                  *, local_source: str | None = None, cpiview_db: str | None = None,
                  triggered_by: str = "operator") -> dict:
    """Harvest several systems in one action; returns an aggregate summary."""
    runs = []
    for sid in system_ids:
        try:
            runs.append(harvest_system(store, sid, mode, local_source=local_source,
                                       cpiview_db=cpiview_db, triggered_by=triggered_by))
        except ValueError:
            continue
    agg = {
        "systems": len(runs),
        "objects": sum(r["objects"] for r in runs),
        "errors": sum(r["errors"] for r in runs),
        "new_errors": sum(r["new_errors"] for r in runs),
        "runs": runs,
    }
    return agg


_PLATFORM_BASE = {"CPI": "CPI", "PIPO": "PIPO", "S4H": "S4", "APIM": "APIM", "AEM": "AEM"}


def _iflow_package_map(objects) -> dict:
    """iFlow identifier -> package_id, from harvested design objects (CPIView).

    Keyed on every identifier an MPL record might carry (integration_flow_id,
    object_name, interface_id) so the Package level of the evidence tree
    resolves even when the MPL flow name differs from the CPIView Id.
    """
    m: dict = {}
    for o in objects or []:
        pkg = getattr(o, "package_id", "") or ""
        if not pkg:
            continue
        for key in (getattr(o, "integration_flow_id", ""),
                    getattr(o, "object_name", ""),
                    getattr(o, "interface_id", "")):
            if key:
                m.setdefault(key, pkg)
    return m


_ODATA_TS_RE = re.compile(r"/Date\((-?\d+)")


def _clean_ts(value) -> str:
    """Normalize a timestamp to 'yyyy-mm-dd HH:MM:SS'.

    Handles SAP OData epochs (/Date(1784307050344)/ ms or /Date(1784307050)/ s)
    and ISO strings, so the evidence index stores readable timestamps at source.
    """
    s = str(value or "").strip()
    if not s:
        return ""
    m = _ODATA_TS_RE.search(s)
    if m:
        try:
            import datetime as _dt
            n = int(m.group(1))
            if len(str(abs(n))) <= 11:      # seconds -> ms
                n *= 1000
            return _dt.datetime.utcfromtimestamp(n / 1000).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return s
    return s.replace("T", " ")[:19]


def build_evidence(store, system_id: str, kind: str, *,
                   local_source: str | None = None, objects=None,
                   cpiview_db: str | None = None) -> dict:
    """Populate the Signals Evidence index (F1) from a LOCAL MPL/export.

    Records negative (FAILED) and positive (COMPLETED) samples per
    System>Package>iFlow. Governed-safe: reads a local file only, never mutates
    a live system, never fabricates. Returns {"negative": n, "positive": n}.
    """
    from orchestrator.handlers import _load_raw
    from platform_a.connectors.platform_detect import normalize_record

    pkg_map = _iflow_package_map(objects)
    # Reliable package NAME from CPIView (iflow JOIN package); e.g. 'Converter'
    # -> '10 - Message Converters Encoding and Decoding'.
    from ..design.cpiview_provider import package_name_map
    pkg_names = package_name_map(cpiview_db)
    platform_hint = {"CPI": "CPI", "PIPO": "PIPO", "S4": "S4H",
                     "APIM": "APIM", "AEM": "AEM"}.get(kind)
    recorded = {"negative": 0, "positive": 0}
    src = local_source or _default_local_source(kind)
    if not src or not Path(src).exists():
        return recorded
    try:
        raw_records = list(_load_raw(Path(src)))
    except Exception:
        return recorded

    for rec in raw_records:
        status = (rec.get("status", rec.get("Status", "")) or "").upper()
        if status == "FAILED":
            case = "negative"
        elif status in ("COMPLETED", "SUCCESS"):
            case = "positive"
        else:
            continue
        flow = (rec.get("IntegrationFlowName") or rec.get("integration_flow_name")
                or rec.get("integrationFlow") or "")
        taxonomy, error = "", ""
        if case == "negative":
            try:
                ev = normalize_record(rec, platform=platform_hint)
                flow = ev.integration_flow_name or flow or ev.object_name
                taxonomy = ev.taxonomy
                error = ev.symptom or strip_or_empty(rec.get("error_text"))
            except Exception:
                pass
        flow = flow or "UNKNOWN_IFLOW"
        package = (pkg_names.get(flow) or pkg_map.get(flow)
                   or rec.get("PackageName") or rec.get("package") or "UNKNOWN")
        sample = {
            "ts": _clean_ts(rec.get("LogStart") or rec.get("log_start")
                            or rec.get("LogEnd") or rec.get("log_end") or ""),
            "message_guid": rec.get("MessageGuid") or rec.get("message_guid") or "",
            "sender": rec.get("Sender") or rec.get("sender") or "",
            "receiver": rec.get("Receiver") or rec.get("receiver") or "",
            "status": status,
        }
        if case == "negative":
            sample["taxonomy"] = taxonomy or "UNCLASSIFIED"
            sample["error"] = (error or "")[:500]
        if store.record_evidence(system_id, package, flow, case, sample):
            recorded[case] += 1
    return recorded


def _corpus_package(inv_index: dict, flow: str) -> str:
    """Resolve an iFlow's package from the foundational inventory index (best-
    effort); 'UNKNOWN' when the iFlow is not catalogued yet."""
    ctx = (inv_index or {}).get(flow) or {}
    dc = ctx.get("design_context") or ctx
    return (dc.get("package_id") or dc.get("package_name")
            or ctx.get("package") or "UNKNOWN")


def _priority_score(total: int, last_seen: str) -> int:
    """Prevalence-driven priority: corpus occurrence count is the primary signal
    (recency is the UI tie-break via last_seen). Deterministic; no fabrication."""
    return int(total)


def enrich_evidence_from_corpus(store: ScenarioLabStore, runs_root, *,
                                customer: str = "RCMO", months=None,
                                include_archive: bool = True) -> dict:
    """F2: forward the unified Error Corpus (runs + MPL archive) INTO the Signals
    Evidence index and attach per-iFlow corpus priors + priority.

    Records REAL archived samples (guid/sender/receiver/taxonomy preserved —
    nothing fabricated) as negative/positive evidence, and computes a `priors`
    block per iFlow (taxonomy frequency, total, recency, priority_score). Batched
    per system (one read+write each). Returns a summary dict.
    """
    from ..connectors.error_corpus import (
        iter_runs_records, iter_archive_records, default_store_root)
    from ..connectors.platform_detect import normalize_record, strip_dynamic
    from collections import defaultdict

    inv_index: dict = {}
    try:
        from ..generators.inventory_index import load_inventory_index
        inv_index = load_inventory_index(runs_root=runs_root)
    except Exception:
        inv_index = {}
    from ..design.cpiview_provider import package_name_map
    pkg_names = package_name_map()  # reliable iFlow -> package Name from CPIView

    records = list(iter_runs_records(runs_root))
    if include_archive:
        records += list(iter_archive_records(default_store_root(runs_root), months=months))

    per_system_samples: dict = defaultdict(list)
    priors_acc: dict = defaultdict(lambda: {"taxonomies": defaultdict(int),
                                            "total": 0, "last_seen": "", "sources": set()})
    for raw, platform, source in records:
        try:
            ev = normalize_record(raw, platform=platform)
        except Exception:
            continue
        if ev.incomplete or ev.source_platform == "UNKNOWN" or not ev.object_name:
            continue
        sysinfo = _scenario_system(ev.source_platform, customer)
        if sysinfo is None:
            continue
        system_id, _kind = sysinfo
        flow = (ev.integration_flow_name or raw.get("IntegrationFlowName", "")
                or ev.object_name)
        status = (raw.get("Status", raw.get("status", "")) or "").upper()
        # the error corpus is FAILED-centric: an empty status is an error record.
        if status in ("COMPLETED", "SUCCESS"):
            case = "positive"
        elif status in ("", "FAILED", "ERROR"):
            case = "negative"
        else:
            continue
        pkg = pkg_names.get(flow) or _corpus_package(inv_index, flow)
        ts = _clean_ts(raw.get("LogStart") or raw.get("log_start")
                       or raw.get("LogEnd") or raw.get("log_end") or "")
        sample = {
            "ts": ts,
            "message_guid": raw.get("MessageGuid") or raw.get("message_guid") or "",
            "sender": raw.get("Sender") or raw.get("sender") or "",
            "receiver": raw.get("Receiver") or raw.get("receiver") or "",
            "status": status or "FAILED",
            "source": source,
        }
        if case == "negative":
            sample["taxonomy"] = ev.taxonomy or "UNCLASSIFIED"
            sample["error"] = (ev.symptom or strip_dynamic(
                raw.get("ErrorText", raw.get("error_text", "")) or ""))[:500]
            pr = priors_acc[(system_id, pkg, flow)]
            pr["taxonomies"][ev.taxonomy or "UNCLASSIFIED"] += 1
            pr["total"] += 1
            pr["sources"].add(source)
            if ts > pr["last_seen"]:
                pr["last_seen"] = ts
        per_system_samples[system_id].append((pkg, flow, case, sample))

    priors_by_system: dict = defaultdict(list)
    for (system_id, pkg, flow), pr in priors_acc.items():
        priors_by_system[system_id].append((pkg, flow, {
            "taxonomies": dict(pr["taxonomies"]),
            "total_observed": pr["total"],
            "last_seen": pr["last_seen"],
            "sources": sorted(s for s in pr["sources"] if s),
            "priority_score": _priority_score(pr["total"], pr["last_seen"]),
        }))

    recorded = 0
    systems = set(per_system_samples) | set(priors_by_system)
    for system_id in systems:
        recorded += store.bulk_ingest_evidence(
            system_id, per_system_samples.get(system_id, []),
            priors_by_system.get(system_id, []))
    return {"records": len(records), "recorded": recorded,
            "iflows_prioritized": sum(len(v) for v in priors_by_system.values()),
            "systems": len(systems)}


def _xsd_resolver_from_env():
    """Best-effort XSD resolver (F3, decision: payloads from REAL CPIView XSDs).

    Looks for `<CPIVIEW_XSD_DIR>/<iflow>.xsd` (a CPIView schema export). Returns
    None when no directory is configured, so the engine falls back to a design
    template. Never raises.
    """
    import os
    root = (os.environ.get("CPIVIEW_XSD_DIR") or "").strip()
    if not root or not Path(root).is_dir():
        return None
    base = Path(root)

    def _resolve(flow: str):
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", flow or "").strip("_")
        for cand in (f"{flow}.xsd", f"{safe}.xsd"):
            p = base / cand
            if p.is_file():
                try:
                    return p.read_text(encoding="utf-8")
                except Exception:
                    return None
        return None
    return _resolve


def predict_for_system(store: ScenarioLabStore, system_id: str, *,
                       cpiview_db: str | None = None, customer: str = "RCMO",
                       iflows: list[str] | None = None,
                       min_negative: int = 5) -> dict:
    """F3: predict & persist the test matrix for a system's iFlows.

    iFlows default to those in the Signals Evidence index (prioritized by F2);
    design context per flow comes from CPIView (real adapters/mappings/routers/
    scripts + XSD when CPIVIEW_XSD_DIR is set); priors come from the evidence
    index. Governed-safe: produces material only; nothing is executed.
    """
    import re as _re
    from .predict import predict_cases

    provider = None
    try:
        if cpiview_db:
            from ..design.cpiview_provider import DesignContextProvider
            provider = DesignContextProvider(cpiview_db)
        else:
            from ..design.cpiview_provider import provider_from_env
            provider = provider_from_env()
    except Exception:
        provider = None
    xsd_resolver = _xsd_resolver_from_env()

    ev = store.evidence_index(system_id)
    targets: list[tuple] = []
    if iflows:
        for fl in iflows:
            targets.append((None, fl, None))
    else:
        for pkg, pnode in (ev.get("packages") or {}).items():
            for fl, fnode in (pnode.get("iflows") or {}).items():
                targets.append((pkg, fl, fnode.get("priors")))

    predicted = 0
    results: list[dict] = []
    for pkg, fl, priors in targets:
        dc: dict = {}
        if provider is not None:
            try:
                dc = provider.for_flow(fl).as_payload()
            except Exception:
                dc = {}
        if not dc.get("iflow_name"):
            dc["iflow_name"] = fl
        if pkg and not dc.get("package_id"):
            dc["package_id"] = pkg
        pred = predict_cases(dc, priors=priors, xsd_resolver=xsd_resolver,
                             min_negative=min_negative)
        store.save_prediction(system_id, fl, pred)
        predicted += 1
        results.append({
            "iflow": fl, "package": pred.get("package") or pkg or "UNKNOWN",
            "negative": pred["meta"]["negative_count"],
            "meets_min": pred["meta"]["meets_min_negative"],
            "payload_source": pred["meta"]["payload_source"],
        })
    design_ok = bool(provider is not None
                     and getattr(provider, "available", lambda: False)())
    return {"predicted": predicted, "results": results,
            "xsd_available": xsd_resolver is not None,
            "design_available": design_ok}


def _scenario_system(platform: str, customer: str) -> tuple[str, str] | None:
    base = _PLATFORM_BASE.get((platform or "").upper())
    if not base:
        return None
    return f"{base}-{customer}", base  # (system_id, system_kind)


def _exc_and_code(ev) -> tuple[str, int | None]:
    """Derive (exception_class, http_status_code) from a normalized event.

    Reads the taxonomy first (it encodes the HTTP code / exception class), then
    falls back to the object_name tail. Deterministic; no fabrication.
    """
    import re as _re
    tax = ev.taxonomy or ""
    m = _re.search(r"\b([1-5][0-9]{2})\b", tax)
    code = int(m.group(1)) if m else None
    exc = ""
    for tok in [t.strip() for t in tax.split("|")]:
        # skip the bare taxonomy labels ("EXCEPTION"/"ERROR"); keep the real
        # class token (e.g. HTTPRESPONSEEXCEPTION, SAXPARSEEXCEPTION).
        if (tok.endswith("EXCEPTION") and tok != "EXCEPTION") \
                or (tok.endswith("ERROR") and tok != "ERROR"):
            exc = tok
            break
    if not exc and code is None:
        obj = ev.object_name or ""
        exc = obj.split("_", 1)[1] if "_" in obj else obj
    return exc, code


def harvest_from_corpus(store: ScenarioLabStore, runs_root: str | Path,
                        customer: str = "RCMO", months: list[str] | None = None,
                        include_archive: bool = True,
                        triggered_by: str = "operator") -> dict:
    """Stream C: pipe the unified Error Corpus into Scenario Lab candidates.

    Reads the same runs + MPL-archive records the Monitoring corpus counts,
    turns each into a HarvestedError (interface + exception + phrase), and lets
    the store dedup them into atomic (system, signature) candidates. Then joins
    each candidate to its interface_inventory context and flags the ones already
    covered by an existing KEDB/RB — so the operator sees which patterns are
    genuinely new and worth generating.
    """
    from ..connectors.error_corpus import (
        iter_runs_records, iter_archive_records, default_store_root)
    from ..connectors.platform_detect import normalize_record, strip_dynamic
    from ..generators.inventory_index import load_inventory_index, context_for_flow
    from .store import HarvestedError, canonical_error_signature
    from .classify import classify_priority

    # foundational inventory (best-effort) + already-documented keys (best-effort)
    inv_index: dict = {}
    try:
        inv_index = load_inventory_index(runs_root=runs_root)
    except Exception:
        inv_index = {}
    documented_keys: set = set()
    try:
        from ..registry import open_repository
        from pathlib import Path as _P
        _root = _P(runs_root)
        _repo = open_repository(str(_root / "knowledge_registry.sqlite"))
        documented_keys = _repo.documented_interface_keys()
        _repo.close()
    except Exception:
        documented_keys = set()

    # gather corpus records (runs + selected/all archive months)
    records = list(iter_runs_records(runs_root))
    if include_archive:
        records += list(iter_archive_records(default_store_root(runs_root), months=months))

    # build HarvestedErrors per scenario system, remember per-signature meta
    from collections import defaultdict
    per_system: dict[tuple, list[HarvestedError]] = defaultdict(list)
    meta: dict[tuple, dict] = {}   # (system_id, signature) -> annotation fields
    for raw, platform, source in records:
        try:
            ev = normalize_record(raw, platform=platform)
        except Exception:
            continue
        if ev.incomplete or ev.source_platform == "UNKNOWN" or not ev.object_name:
            continue
        sysinfo = _scenario_system(ev.source_platform, customer)
        if sysinfo is None:
            continue
        system_id, kind = sysinfo
        flow = (ev.integration_flow_name or raw.get("IntegrationFlowName", "")
                or ev.object_name)
        exc, code = _exc_and_code(ev)
        phrase = ev.symptom or strip_dynamic(raw.get("ErrorText", raw.get("error_text", "")))
        ts = (raw.get("LogEnd") or raw.get("log_end")
              or raw.get("LogStart") or raw.get("log_start") or "")
        guid = (raw.get("MessageGuid") or raw.get("message_guid") or "")
        he = HarvestedError(
            interface_name=flow, error_phrase=phrase or ev.object_name,
            occurred_at=str(ts), exception_class=exc,
            http_status_code=code, message_guid=guid,
            raw_log_excerpt=(phrase or "")[:500],
            priority=classify_priority(phrase or "", exc),
        )
        per_system[(system_id, kind)].append(he)

        sig = canonical_error_signature(flow, exc, phrase or ev.object_name)
        m = meta.setdefault((system_id, sig), {
            "system_id": system_id, "error_signature": sig,
            "family": ev.object_name, "count": 0,
            "sources": [], "last_seen": "",
        })
        m["count"] += 1
        if source not in m["sources"]:
            m["sources"].append(source)
        if str(ts) > m["last_seen"]:
            m["last_seen"] = str(ts)
        # inventory join
        inv = context_for_flow(inv_index, flow) if inv_index else {}
        if inv:
            m["inventory_ref"] = inv.get("object_name") or inv.get("inv_doc", "")
            m["inventory_doc"] = inv.get("inv_doc", "")
            m["inventory_run"] = inv.get("inv_run_id", "")
            m["source_system"] = inv.get("source_system", "")
            m["target_system"] = inv.get("target_system", "")
        # already documented?
        token = (exc or (str(code) if code else "")).upper()
        m["already_documented"] = f"{flow.upper()}|{token}" in documented_keys

    # harvest each system -> seeds atomic candidates
    summaries = []
    for (system_id, kind), errors in per_system.items():
        summaries.append(store.harvest(
            system_id=system_id, system_kind=kind, mode="corpus",
            objects=[], errors=errors, triggered_by=triggered_by,
            mpl_source_mode="corpus"))

    # annotate the freshly-seeded candidates with corpus + inventory + dedup meta
    updated = store.annotate_candidates(list(meta.values()))

    candidates = store.candidate_pairs("new")
    already = sum(1 for c in candidates if c.get("already_documented"))
    return {
        "systems": len(summaries),
        "records": len(records),
        "new_errors": sum(s.get("new_errors", 0) for s in summaries),
        "candidates_total": len(candidates),
        "candidates_new_undocumented": len(candidates) - already,
        "already_documented": already,
        "annotated": updated,
        "runs": summaries,
    }


def generate_group(store: ScenarioLabStore, project_root: str | Path,
                   triggered_by: str = "operator") -> dict:
    """Queue ALL 'new' atomic candidates for generation as one group.

    Creates a RUN folder under runs/ recording the group, and marks each
    candidate 'queued_for_generation'. Governance: this does not itself write
    governed KB/RB documents — it hands the systemized group to Generation,
    which produces the pairs under approval.
    """
    import json
    from datetime import datetime, timezone

    candidates = store.candidate_pairs("new")
    run_id = f"RUN-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-SCNGRP"
    run_dir = Path(project_root) / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "run_id": run_id,
        "kind": "scenario_lab_group",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "triggered_by": triggered_by,
        "candidate_count": len(candidates),
        "candidates": candidates,
        "status": "queued_for_generation",
    }
    (run_dir / "scenario_group.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    for c in candidates:
        store.mark_candidate(c["system_id"], c["error_signature"],
                             "queued_for_generation")
    return {"run_id": run_id, "queued": len(candidates), "candidates": candidates}


def _harvest_cpiview(cpiview_db: str, kind: str, system_id: str
                     ) -> tuple[list[HarvestedObject], list[HarvestedError]]:
    """Read a CPIView SQLite store: objects (enriched iFlows) + validation errors."""
    from .cpiview_reader import CpiViewReader
    from .classify import derive_interface_name
    from .store import HarvestedObject, HarvestedError

    objects: list[HarvestedObject] = []
    errors: list[HarvestedError] = []
    try:
        reader = CpiViewReader(cpiview_db)
    except FileNotFoundError:
        return objects, errors

    # enriched design objects, one per iFlow
    for row in reader.list_iflows():
        iflow_id = row.get("Id", "")
        enr = reader.enrich_iflow(iflow_id)
        name = derive_interface_name(
            kind, raw_name=row.get("Name", ""), integration_flow_id=iflow_id,
            package_id=row.get("PackageId", ""))
        objects.append(HarvestedObject(
            object_name=name,
            category="design",
            integration_flow_id=iflow_id,
            package_id=row.get("PackageId", ""),
            technology="SAP CPI",
            payload=enr.as_payload(),
        ))

    # design-time validation findings surfaced as harvestable errors
    for v in reader.validation_findings():
        name = derive_interface_name(
            kind, raw_name=v.get("iflow_name", ""),
            integration_flow_id=v.get("iflowId", ""),
            package_id=v.get("packageId", ""))
        phrase = (v.get("message") or "").strip()
        errors.append(HarvestedError(
            interface_name=name,
            integration_flow_id=v.get("iflowId", ""),
            exception_class=f"CPIValidation/{v.get('severity', 'INFO')}",
            error_phrase=phrase,
            raw_log_excerpt=(v.get("sourceObject") or "")[:500],
            occurred_at=v.get("captured_at", "") or "",
        ))
    return objects, errors


def _default_local_source(kind: str) -> str | None:
    """Resolve a default local export for a system kind when none was given.

    Order: an env override (e.g. S4H_LOCAL_MPL) first, then the bundled seed
    under seed/. Returns None when nothing exists so the run stays an honest
    audited-empty rather than failing. CPI is never auto-seeded here (it uses
    CPIView/live MPL); APIM and AEM are emitted under CPI and now have their own
    bundled seeds (CPI_APIM_* / CPI_AEM_* object names).
    """
    import os

    env_var = {
        "S4": "S4H_LOCAL_MPL",
        "PIPO": "PIPO_LOCAL_MPL",
        "AEM": "AEM_LOCAL_MPL",
        "APIM": "APIM_LOCAL_MPL",
    }.get(kind)
    if env_var:
        override = (os.environ.get(env_var, "") or "").strip()
        if override and Path(override).exists():
            return override

    seed_rel = {
        "S4": "seed/s4h/s4h_rcmo_local.json",
        "PIPO": "seed/pipo/pipo_rcmo_local.json",
        "APIM": "seed/apim/apim_rcmo_local.json",
        "AEM": "seed/aem/aem_rcmo_local.json",
    }.get(kind)
    if not seed_rel:
        return None
    # resolve relative to the project root (parent of platform_a/)
    project_root = Path(__file__).resolve().parents[2]
    candidate = project_root / seed_rel
    return str(candidate) if candidate.exists() else None


def _harvest_platform_aware(local_source: str, kind: str
                            ) -> tuple[list[HarvestedObject], list[HarvestedError]]:
    """Harvest S4H / APIM / AEM exports without losing platform-specific fields.

    Reads the raw records (the same {"results": [...]} shape the monitoring scan
    reads) and runs each through the existing normalize_record. This keeps the
    rich object_name (e.g. S4H_IDOC_INBOUND_51, CPI_APIM_QUOTA, CPI_AEM_QUEUE_
    BACKLOG), the taxonomy, and the operator-facing source_metadata that the
    generic MPL reader would otherwise flatten. Staging-only; nothing governed
    is written here.
    """
    from orchestrator.handlers import _load_raw
    from platform_a.connectors.platform_detect import normalize_record
    from .classify import derive_interface_name

    objects: list[HarvestedObject] = []
    errors: list[HarvestedError] = []
    path = Path(local_source)
    if not path.exists():
        return objects, errors

    # Map the Scenario Lab system kind to the platform hint normalize_record uses.
    platform_hint = {"S4": "S4H", "APIM": "APIM", "AEM": "AEM"}.get(kind)

    seen_objects: set[str] = set()
    for rec in _load_raw(path):
        status = (rec.get("status", rec.get("Status", "")) or "").upper()
        if status and status != "FAILED":
            continue  # only failed records become harvestable errors
        try:
            ev = normalize_record(rec, platform=platform_hint)
        except Exception:
            continue
        if ev.incomplete or not ev.object_name:
            continue
        # Only keep events that belong to the requested platform family. APIM and
        # AEM normalize to those source_platforms even though they live under CPI.
        if platform_hint and ev.source_platform not in (platform_hint, "CPI"):
            continue

        flow = ev.integration_flow_name or ev.object_name
        name = derive_interface_name(kind, raw_name=flow, integration_flow_id=flow)
        phrase = ev.symptom or strip_or_empty(rec.get("error_text"))
        excerpt = strip_or_empty(rec.get("error_text")) or phrase

        # one staged object per distinct object_name (design view)
        if ev.object_name not in seen_objects:
            seen_objects.add(ev.object_name)
            objects.append(HarvestedObject(
                object_name=ev.object_name,
                category="runtime_mpl",
                integration_flow_id=flow,
                technology=ev.source_type,
                payload={"taxonomy": ev.taxonomy,
                         "source_metadata": ev.source_metadata},
            ))

        errors.append(HarvestedError(
            interface_name=name,
            integration_flow_id=flow,
            message_guid=rec.get("MessageGuid", rec.get("message_guid", "")),
            correlation_id=rec.get("CorrelationId", rec.get("correlation_id", "")),
            adapter_protocol=ev.source_type,
            exception_class=_exception_for(ev, rec),
            error_phrase=phrase,
            raw_log_excerpt=excerpt[:500],
            occurred_at=rec.get("LogStart", rec.get("log_start",
                        rec.get("LogEnd", rec.get("log_end", "")))),
        ))
    return objects, errors


def strip_or_empty(value) -> str:
    return (value or "").strip()


def _exception_for(ev, rec: dict) -> str:
    """Stable exception/class label for the canonical signature.

    Prefer the normalized object_name's discriminating tail (e.g. SYSFAIL, 51,
    QUOTA) so the dedup signature is platform-meaningful; fall back to the text
    classifier used by the generic harvester.
    """
    obj = ev.object_name or ""
    # use the last 1-2 segments after the platform prefix as the class label
    parts = obj.split("_")
    if len(parts) >= 2:
        tail = "_".join(parts[-2:]) if len(parts) >= 3 else parts[-1]
        if tail:
            return tail
    return _classify(rec.get("error_text", "") or ev.symptom)


def _harvest_local(local_source: str, kind: str) -> tuple[list[HarvestedObject], list[HarvestedError]]:
    """Harvest from a local MPL export using the platform's own connector."""
    from platform_a.connectors.local_mpl import LocalMPLSource
    from platform_a.connectors.base import MPLQuery
    from .classify import derive_interface_name

    objects: list[HarvestedObject] = []
    errors: list[HarvestedError] = []
    path = Path(local_source)
    if not path.exists():
        return objects, errors

    source = LocalMPLSource(str(path))
    for rec in source.fetch_mpl(MPLQuery(status="FAILED")):
        text = rec.error_text or ""
        name = derive_interface_name(
            kind, raw_name=rec.integration_flow_name or "",
            integration_flow_id=rec.integration_flow_name or "")
        errors.append(HarvestedError(
            interface_name=name,
            integration_flow_id=rec.integration_flow_name or "",
            message_guid=rec.message_guid or "",
            correlation_id=rec.correlation_id or "",
            adapter_protocol=rec.integration_artifact or "",
            exception_class=_classify(text),
            error_phrase=text,
            raw_log_excerpt=text[:500],
            occurred_at=rec.log_start or rec.log_end or "",
        ))
    return objects, errors


def _classify(error_text: str) -> str:
    """Best-effort exception/class label from the error text (first token-ish)."""
    t = (error_text or "").strip()
    if not t:
        return ""
    import re as _re
    m = _re.search(r"\b(\d{3})\b", t)
    if m:
        return f"HTTP{m.group(1)}"
    m = _re.search(r"([A-Z][A-Za-z]+(?:Exception|Error|Failure))", t)
    return m.group(1) if m else t.split(":")[0][:60]
