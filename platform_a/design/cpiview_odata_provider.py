"""OData configurations overlay for Section 4 (CORE EXPLANATION).

CPIView downloads each iFlow's externalized configuration via the CPI OData API to
`<CPIVIEW_INPUT_DIR>/<tenant>/odata/configurations.json` (shape
{"d":{"results":[{ParameterKey,ParameterValue,DataType,Description,IflowId,PackageId}]}}).

These are the *configurable* endpoint / query / credential values that the BPMN
design objects (channels/mappings/...) do not fully carry, so they enrich the
design context as an overlay — keyed by the iFlow **Id** (matches
DesignContext.iflow_id from the SQLite/XLSX sources). Never raises.
"""
from __future__ import annotations

import glob
import json
import os
from pathlib import Path
from typing import Optional


def _clean(v) -> str:
    s = "" if v is None else str(v).strip()
    return "" if s.lower() in ("none", "null") else s


class ConfigurationsIndex:
    """Per-iFlow externalized configuration parameters, indexed by iFlow Id."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._by_id: Optional[dict[str, list[dict]]] = None

    def available(self) -> bool:
        return self.path.is_file()

    def _load(self) -> None:
        if self._by_id is not None:
            return
        self._by_id = {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        results = []
        if isinstance(data, dict):
            d = data.get("d")
            if isinstance(d, dict) and isinstance(d.get("results"), list):
                results = d["results"]
            elif isinstance(data.get("results"), list):
                results = data["results"]
        elif isinstance(data, list):
            results = data
        for r in results:
            if not isinstance(r, dict):
                continue
            iid = _clean(r.get("IflowId") or r.get("iflowId"))
            key = _clean(r.get("ParameterKey"))
            if not iid or not key:
                continue
            self._by_id.setdefault(iid, []).append({
                "key": key,
                "value": _clean(r.get("ParameterValue")),
                "dataType": _clean(r.get("DataType")),
                "description": _clean(r.get("Description")),
            })

    def for_iflow_id(self, iflow_id: str) -> list[dict]:
        self._load()
        return list((self._by_id or {}).get((iflow_id or "").strip(), []))


def _resolve_configs_path() -> str:
    """Find odata/configurations.json under CPIVIEW_INPUT_DIR (any tenant)."""
    root = os.environ.get("CPIVIEW_INPUT_DIR", "").strip()
    if not root:
        return ""
    exact = Path(root) / "odata" / "configurations.json"
    if exact.is_file():
        return str(exact)
    hits = glob.glob(str(Path(root) / "*" / "odata" / "configurations.json"))
    return hits[0] if hits else ""


def configs_index_from_env() -> Optional[ConfigurationsIndex]:
    p = _resolve_configs_path()
    if not p:
        return None
    idx = ConfigurationsIndex(p)
    return idx if idx.available() else None
