"""Sync live FAILED MPL into the persistent monthly archive (Stream A ingestion).

This is the write-half of the unified Error Corpus: it pulls FAILED Message
Processing Logs from the live tenant(s) and persists only the first-seen ones
into mpl_<MM>_<YYYY>.json under the archive store. Once written, the existing
error_corpus reader folds them into the signature-keyed corpus automatically, so
the "Error patterns" tile and the MPL Archive selector reflect live + history.

Security / governance discipline:
- Read-only-first: the only mutation is the local monthly store write.
- Live MPL extraction is a *controlled* action, triggered explicitly (button or
  scheduled task), never as a side effect of rendering the dashboard.
- Credentials come from .env (never inline). Missing/placeholder config -> the
  system is skipped, not failed.
- Never raises: every system is wrapped so one bad source cannot abort the sync.
"""

from __future__ import annotations

from .base import MPLQuery
from .env_loader import load_env
from .error_corpus import default_store_root, list_archive_months
from .mpl_sync import sync_failed_mpl


def sync_live_mpl_to_store(
    runs_root: str,
    customer: str = "RCMO",
    hours: int = 24,
    include_pipo: bool = True,
) -> dict:
    """Pull FAILED MPL from the live tenant(s) into the monthly archive store.

    Returns a summary::

        {
          "store_root": "...",
          "results": {"CPI": {new_failed, scanned, monthly_file, ...}, "PIPO": {...}},
          "total_new_failed": 12,
          "months": [ {file, month, year, records}, ... ]   # after the write
        }

    Never raises; per-system errors are captured under results[<sys>]["error"].
    """
    load_env()
    store_root = str(default_store_root(runs_root))
    results: dict[str, dict] = {}

    # --- CPI (primary MPL tenant) ---
    try:
        from .connections import build_cpi_config
        cfg = build_cpi_config(customer)
        if cfg is None:
            results["CPI"] = {"skipped": "no CPI config in .env"}
        else:
            from .cpi_live import CPILiveSource
            src = CPILiveSource(cfg)
            q = MPLQuery.last_hours(hours, status="FAILED")
            results["CPI"] = sync_failed_mpl(src, store_root, query=q)
    except Exception as exc:  # never let one source abort the whole sync
        results["CPI"] = {"error": f"{type(exc).__name__}: {exc}"}

    # --- PI/PO (best-effort; only if its live source exposes fetch_mpl) ---
    if include_pipo:
        try:
            from .connections import build_pipo_config
            pcfg = build_pipo_config(customer)
            if pcfg is None:
                results["PIPO"] = {"skipped": "no PIPO config in .env"}
            else:
                from .sap_live import PIPOLiveSource
                psrc = PIPOLiveSource(pcfg)
                if not hasattr(psrc, "fetch_mpl"):
                    results["PIPO"] = {"skipped": "PIPO source has no fetch_mpl"}
                else:
                    q = MPLQuery.last_hours(hours, status="FAILED")
                    results["PIPO"] = sync_failed_mpl(psrc, store_root, query=q)
        except Exception as exc:
            results["PIPO"] = {"error": f"{type(exc).__name__}: {exc}"}

    total_new = sum(int(r.get("new_failed", 0)) for r in results.values()
                    if isinstance(r, dict))
    return {
        "store_root": store_root,
        "results": results,
        "total_new_failed": total_new,
        "months": list_archive_months(store_root),
    }
