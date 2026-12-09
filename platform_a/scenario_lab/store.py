"""Scenario Lab — preliminary material harvesting (QDKEP v15.0).

A pre-stage workspace that lives between Monitoring (01) and Generation (02).
It harvests preliminary material per connected source system into a governed
file-store, surfaces first-seen errors, and proposes ATOMIC KB-RB candidates
(one error -> one pair) for the Generation tab to act on under user approval.

Architecture: matches the rest of the platform — pure standard library, a
JSON file-store under <runs_root>/../scenario_lab (sibling of runs/), and the
same first-seen / dedup discipline as MPLStore. No external DB or web
framework is required for the live platform. An optional SQL Server backend
(see 01_database/) can mirror this store for enterprises that want it.

Governance boundary: this module NEVER writes governed KB/RB documents and
NEVER indexes into a vector store. It only stages raw material and proposes
candidates. Generation produces the governed pair, under approval.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, asdict, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

# dynamic fragments stripped before hashing so the same error pattern collapses
_VOLATILE = re.compile(
    r"\b([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b"  # uuids
    r"|\bGUID[-_][0-9A-Za-z\-]+\b"                                          # guid-like ids
    r"|\b[0-9a-f]{16,}\b"                                                   # long hex ids
    r"|\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}\S*"                           # timestamps
    r"|\b\d{10,}\b",                                                        # long numeric ids
    re.IGNORECASE,
)

SYSTEM_KINDS = ("CPI", "PIPO", "S4", "APIM", "AEM")
HARVEST_MODES = ("design", "config", "runtime_mpl", "parameters", "full")


def canonical_error_signature(interface_name: str, exception_class: str,
                              error_phrase: str) -> str:
    """Stable signature: one error pattern -> one atomic pair.

    Normalizes case and whitespace and strips volatile fragments (guids,
    timestamps, long ids) so repeated occurrences collapse to one signature.
    """
    phrase = _VOLATILE.sub("", error_phrase or "")
    key = "\u241f".join([
        (interface_name or "").strip().upper(),
        (exception_class or "").strip(),
        " ".join(phrase.split()),
    ])
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


@dataclass
class HarvestedObject:
    object_name: str
    category: str = "design"
    interface_id: str = ""
    integration_flow_id: str = ""
    package_id: str = ""
    object_version: str = "v1"
    technology: str = ""
    priority: str = ""
    payload: dict = field(default_factory=dict)


@dataclass
class HarvestedError:
    interface_name: str
    error_phrase: str
    occurred_at: str
    interface_id: str = ""
    integration_flow_id: str = ""
    message_guid: str = ""
    correlation_id: str = ""
    adapter_protocol: str = ""
    http_status_code: int | None = None
    exception_class: str = ""
    raw_log_excerpt: str = ""
    priority: str = ""

    def signature(self) -> str:
        return canonical_error_signature(
            self.interface_name, self.exception_class, self.error_phrase
        )


class ScenarioLabStore:
    """File-store for staged material + atomic candidates.

    Layout under the store root (default: <project>/scenario_lab):
        sources.json                    registry of source systems
        <SYSTEM_ID>/objects.json        harvested objects (per system "table")
        <SYSTEM_ID>/errors.json         error events (first-seen tracked)
        candidates.json                 atomic KB-RB candidates (one per signature)
        runs.json                       harvest run audit trail
    """

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    # -- low-level json helpers -----------------------------------------
    def _read(self, name: str, default):
        path = self.root / name
        if not path.exists():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default

    def _write(self, name: str, obj) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8")

    # -- sources ---------------------------------------------------------
    def list_sources(self) -> list[dict]:
        return self._read("sources.json", {"sources": []})["sources"]

    def seed_sources(self, sources: list[dict]) -> None:
        """Idempotently register source systems (no duplicates by system_id)."""
        existing = {s["system_id"]: s for s in self.list_sources()}
        for s in sources:
            existing[s["system_id"]] = {**existing.get(s["system_id"], {}), **s}
        self._write("sources.json", {"sources": list(existing.values())})

    # -- harvest ---------------------------------------------------------
    def harvest(self, system_id: str, system_kind: str, mode: str,
                objects: Iterable[HarvestedObject],
                errors: Iterable[HarvestedError],
                triggered_by: str = "operator",
                mpl_source_mode: str = "local") -> dict:
        """Persist harvested objects + errors, dedup, seed atomic candidates.

        Returns a run summary {objects, errors, new_errors, run_id}.
        """
        objects = list(objects)
        errors = list(errors)
        now = datetime.now(timezone.utc).isoformat()
        run_id = f"SCN-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"

        # objects: upsert by (object_name, object_version)
        obj_store = self._read(f"{system_id}/objects.json", {"objects": []})
        obj_index = {(o["object_name"], o.get("object_version", "v1")): o
                     for o in obj_store["objects"]}
        for o in objects:
            d = asdict(o)
            d["system_kind"] = system_kind
            d["last_harvested_at"] = now
            obj_index[(o.object_name, o.object_version)] = d
        obj_store["objects"] = list(obj_index.values())
        self._write(f"{system_id}/objects.json", obj_store)

        # errors: dedup by (signature, occurred_at); track first-seen
        err_store = self._read(f"{system_id}/errors.json",
                               {"events": [], "first_seen": {}})
        seen_occurrence = {(e["error_signature"], e["occurred_at"])
                           for e in err_store["events"]}
        first_seen = err_store.get("first_seen", {})
        new_errors = 0
        for e in errors:
            sig = e.signature()
            if (sig, e.occurred_at) in seen_occurrence:
                continue  # exact occurrence dedup
            row = asdict(e)
            row["system_kind"] = system_kind
            row["error_signature"] = sig
            err_store["events"].append(row)
            seen_occurrence.add((sig, e.occurred_at))
            # first-seen detection per signature
            if sig not in first_seen:
                from .classify import classify_priority
                first_seen[sig] = {
                    "interface_name": e.interface_name,
                    "interface_id": e.interface_id,
                    "exception_class": e.exception_class,
                    "error_phrase": e.error_phrase,
                    "http_status_code": e.http_status_code,
                    "priority": e.priority or classify_priority(e.error_phrase, e.exception_class),
                    "first_seen_at": e.occurred_at,
                    "error_signature": sig,
                }
                new_errors += 1
                self._seed_candidate(system_id, e, sig)
            else:
                # keep the earliest occurrence as first_seen_at
                if e.occurred_at < first_seen[sig]["first_seen_at"]:
                    first_seen[sig]["first_seen_at"] = e.occurred_at
        err_store["first_seen"] = first_seen
        self._write(f"{system_id}/errors.json", err_store)

        # run audit
        runs = self._read("runs.json", {"runs": []})
        summary = {
            "run_id": run_id, "system_id": system_id, "mode": mode,
            "mpl_source_mode": mpl_source_mode, "triggered_by": triggered_by,
            "objects": len(objects), "errors": len(errors),
            "new_errors": new_errors, "finished_at": now,
        }
        runs["runs"].insert(0, summary)
        self._write("runs.json", runs)
        return summary

    def _seed_candidate(self, system_id: str, error: HarvestedError, sig: str) -> None:
        """Create exactly one atomic candidate per (system, signature)."""
        from .classify import classify_priority
        store = self._read("candidates.json", {"candidates": []})
        for c in store["candidates"]:
            if c["system_id"] == system_id and c["error_signature"] == sig:
                return  # atomicity preserved — never duplicate
        # preliminary, reviewable priority (re-classified at generation time)
        priority = error.priority or classify_priority(error.error_phrase,
                                                        error.exception_class)
        store["candidates"].append({
            "system_id": system_id,
            "error_signature": sig,
            "interface_name": error.interface_name,
            "interface_id": error.interface_id,
            "exception_class": error.exception_class,
            "priority": priority,
            "status": "new",
            "kb_document_id": "",
            "rb_document_id": "",
            "created_at": datetime.now(timezone.utc).isoformat(),
        })
        self._write("candidates.json", store)

    # -- reads for the dashboard ----------------------------------------
    def first_seen_errors(self, system_id: str) -> list[dict]:
        store = self._read(f"{system_id}/errors.json", {"first_seen": {}})
        rows = list(store.get("first_seen", {}).values())
        rows.sort(key=lambda r: r.get("first_seen_at", ""), reverse=True)
        return rows

    def candidate_pairs(self, status: str | None = "new") -> list[dict]:
        store = self._read("candidates.json", {"candidates": []})
        rows = store["candidates"]
        if status:
            rows = [c for c in rows if c.get("status") == status]
        rows.sort(key=lambda c: (c.get("priority", "P9"), c.get("created_at", "")))
        return rows

    def objects(self, system_id: str) -> list[dict]:
        return self._read(f"{system_id}/objects.json", {"objects": []})["objects"]

    def annotate_candidates(self, annotations: list[dict]) -> int:
        """Merge extra fields onto candidates by (system_id, error_signature).

        Used by the corpus harvest to attach interface_inventory reference,
        occurrence stats, family, and the already_documented flag without
        touching the atomic (system, signature) identity. Returns the count of
        candidates updated.
        """
        store = self._read("candidates.json", {"candidates": []})
        index = {(c["system_id"], c["error_signature"]): c
                 for c in store["candidates"]}
        updated = 0
        for a in annotations:
            key = (a.get("system_id"), a.get("error_signature"))
            c = index.get(key)
            if not c:
                continue
            for k, v in a.items():
                if k in ("system_id", "error_signature"):
                    continue
                c[k] = v
            updated += 1
        if updated:
            self._write("candidates.json", store)
        return updated

    def mark_candidate(self, system_id: str, signature: str, status: str,
                       kb_id: str = "", rb_id: str = "") -> bool:
        store = self._read("candidates.json", {"candidates": []})
        hit = False
        for c in store["candidates"]:
            if c["system_id"] == system_id and c["error_signature"] == signature:
                c["status"] = status
                if kb_id:
                    c["kb_document_id"] = kb_id
                if rb_id:
                    c["rb_document_id"] = rb_id
                hit = True
        if hit:
            self._write("candidates.json", store)
        return hit

    # -- Signals Evidence index (F1) ------------------------------------
    # Hierarchical evidence: System > Package > iFlow > {negative | positive}.
    # Additive to the errors/candidates flow; a governed-safe read model that
    # guarantees each iFlow can prove >=2 FAILED and >=1 SUCCESS before a KB-RB
    # pair is generated. Nothing is fabricated.
    _EVIDENCE_SAMPLE_CAP = 50

    @staticmethod
    def _empty_case() -> dict:
        return {"count": 0, "by_category": {}, "samples": [],
                "first_seen": "", "last_seen": ""}

    def _iflow_node(self, ev: dict, package_id: str, iflow_id: str) -> dict:
        pkg = ev.setdefault("packages", {}).setdefault(
            package_id or "UNKNOWN", {"iflows": {}})
        return pkg["iflows"].setdefault(iflow_id or "UNKNOWN_IFLOW", {
            "negative": self._empty_case(), "positive": self._empty_case(),
            "readiness": {}})

    def _apply_evidence(self, ev: dict, package_id: str, iflow_id: str,
                        case: str, sample: dict) -> bool:
        """Mutate the in-memory evidence doc with ONE sample. Returns True when a
        new sample was added. Shared by record_evidence (single) and
        bulk_ingest_evidence (batched) so both stay consistent."""
        if case not in ("negative", "positive"):
            return False
        fl = self._iflow_node(ev, package_id, iflow_id)
        bucket = fl[case]
        key = (sample.get("message_guid", ""), sample.get("ts", ""))
        if any((s.get("message_guid", ""), s.get("ts", "")) == key
               for s in bucket["samples"]):
            return False  # exact occurrence already recorded (recent window)
        bucket["samples"].append(sample)
        bucket["samples"] = bucket["samples"][-self._EVIDENCE_SAMPLE_CAP:]
        bucket["count"] += 1
        ts = sample.get("ts", "")
        if case == "negative":
            tax = sample.get("taxonomy") or "UNCLASSIFIED"
            bucket["by_category"][tax] = bucket["by_category"].get(tax, 0) + 1
        if ts:
            if not bucket["first_seen"] or ts < bucket["first_seen"]:
                bucket["first_seen"] = ts
            if ts > bucket["last_seen"]:
                bucket["last_seen"] = ts
        neg, pos = fl["negative"]["count"], fl["positive"]["count"]
        fl["readiness"] = {"failed_ge_2": neg >= 2, "success_ge_1": pos >= 1,
                           "generation_ready": neg >= 2 and pos >= 1}
        return True

    def record_evidence(self, system_id: str, package_id: str, iflow_id: str,
                        case: str, sample: dict) -> bool:
        """Record ONE evidence sample under System > Package > iFlow > case.

        `case` is "negative" (FAILED) or "positive" (COMPLETED). Idempotent by
        (message_guid, ts). Recomputes readiness (>=2 negative & >=1 positive =>
        generation_ready). Returns True when a new sample was stored.
        """
        ev = self._read(f"evidence/{system_id}.json",
                        {"system_id": system_id, "packages": {}})
        if self._apply_evidence(ev, package_id, iflow_id, case, sample):
            self._write(f"evidence/{system_id}.json", ev)
            return True
        return False

    def bulk_ingest_evidence(self, system_id: str, samples, priors=None) -> int:
        """F2: ingest many samples + per-iFlow corpus priors in ONE read+write.

        `samples`  : iterable of (package_id, iflow_id, case, sample).
        `priors`   : iterable of (package_id, iflow_id, priors_dict) attached as
                     the iFlow's `priors` block (corpus prevalence/priority).
        Returns the number of new samples added.
        """
        ev = self._read(f"evidence/{system_id}.json",
                        {"system_id": system_id, "packages": {}})
        added = 0
        for package_id, iflow_id, case, sample in samples:
            if self._apply_evidence(ev, package_id, iflow_id, case, sample):
                added += 1
        for package_id, iflow_id, pr in (priors or []):
            self._iflow_node(ev, package_id, iflow_id)["priors"] = pr
        self._write(f"evidence/{system_id}.json", ev)
        return added

    def evidence_index(self, system_id: str) -> dict:
        """Raw evidence document for one system (packages > iflows > cases)."""
        return self._read(f"evidence/{system_id}.json",
                          {"system_id": system_id, "packages": {}})

    def evidence_tree(self, system_id: str | None = None) -> dict:
        """Evidence for the Signals Evidence drill-down: one system or all.

        Returns {system_id: {system_id, packages:{...}}} for systems that have
        recorded evidence, so the UI can render System > Package > iFlow > Cases.
        """
        sids = ([system_id] if system_id
                else [s["system_id"] for s in self.list_sources()])
        out: dict = {}
        for sid in sids:
            ev = self._read(f"evidence/{sid}.json", None)
            if ev and ev.get("packages"):
                out[sid] = ev
        return out

    # -- Case Prediction / Test Matrix (F3) -----------------------------
    @staticmethod
    def _safe_name(name: str) -> str:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", (name or "iflow")).strip("_")
        return safe or "iflow"

    def save_prediction(self, system_id: str, iflow_id: str, prediction: dict) -> None:
        """Persist one iFlow's predicted test matrix under
        predictions/<SYSTEM_ID>/<iflow>.json."""
        self._write(f"predictions/{system_id}/{self._safe_name(iflow_id)}.json",
                    prediction)

    def get_prediction(self, system_id: str, iflow_id: str) -> dict | None:
        return self._read(
            f"predictions/{system_id}/{self._safe_name(iflow_id)}.json", None)

    def list_predictions(self, system_id: str) -> list[dict]:
        """All predicted test matrices for a system (for the UI + export)."""
        d = self.root / "predictions" / system_id
        if not d.is_dir():
            return []
        out: list[dict] = []
        for p in sorted(d.glob("*.json")):
            try:
                out.append(json.loads(p.read_text(encoding="utf-8")))
            except Exception:
                continue
        return out
