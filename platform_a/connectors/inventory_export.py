"""Inventory export — download design-time objects and configurations per system.

For each connected SAP system this captures a read-only, JSON-only inventory
(metadata + configurations, never raw artifact bytes, never secrets) and writes
it under ./inventory/<system>/ with a manifest. The result feeds the
`interface_inventory` knowledge artifacts downstream.

Design:
- One exporter function per system (cpi, apim, aem, pipo, s4h).
- Each tries the real live source first (OAuth2/Basic from .env, retry, paging),
  exactly the clients the monitoring probes use.
- When the system is NOT live / not configured, the exporter returns
  status="unavailable" and writes nothing — the UI surfaces "system unavailable".
- Output layout:  ./inventory/<system>/<object>.json  +  manifest.json

No credentials are ever written to disk; only the discovered objects.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

DEFAULT_CUSTOMER = "RCMO"
SYSTEMS = ("cpi", "apim", "aem", "pipo", "s4h")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_json(path: Path, payload: Any) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return str(path)


def _unavailable(system: str, reason: str) -> dict[str, Any]:
    return {"status": "unavailable", "system": system, "reason": reason,
            "message": "system unavailable", "files": []}


def _manifest(system: str, root: Path, files: list[str], counts: dict[str, int]) -> str:
    manifest = {
        "system": system,
        "generated_at": _now(),
        "target_dir": str(root),
        "counts": counts,
        "files": files,
        "secret_handling": "credentials read from .env only; never written to inventory files",
        "content": "metadata + configurations only (no raw artifact bytes)",
    }
    return _write_json(root / "manifest.json", manifest)


# --------------------------------------------------------------------------
# CPI — IntegrationPackages + IntegrationDesigntimeArtifacts + child configs
# --------------------------------------------------------------------------

def export_cpi(root: Path, customer: str = DEFAULT_CUSTOMER) -> dict[str, Any]:
    from .connections import build_cpi_config, _placeholder
    cfg = build_cpi_config(customer)
    if cfg is None or _placeholder(cfg.api_base_url):
        return _unavailable("cpi", "CPI not configured in .env")
    try:
        from .cpi_live import CPILiveSource
        src = CPILiveSource(cfg)
    except Exception as exc:
        return _unavailable("cpi", f"live source error: {exc}")

    try:
        pkg_data = src._get("IntegrationPackages", {"$format": "json"}).json()
    except Exception as exc:
        return _unavailable("cpi", f"unreachable: {exc}")

    packages = (pkg_data.get("d", {}) or {}).get("results", []) if isinstance(pkg_data, dict) else []
    files: list[str] = []
    files.append(_write_json(root / "integration_packages.json", packages))

    iflows: list[dict[str, Any]] = []
    configs: dict[str, Any] = {}
    for pkg in packages:
        pkg_id = pkg.get("Id", "")
        try:
            arts = src._get(f"IntegrationPackages('{pkg_id}')/IntegrationDesigntimeArtifacts",
                            {"$format": "json"}).json()
        except Exception:
            continue
        for art in (arts.get("d", {}) or {}).get("results", []):
            art_id = art.get("Id", "")
            iflows.append({"package_id": pkg_id, "id": art_id,
                           "name": art.get("Name", art_id),
                           "version": art.get("Version", "Active")})
            # configurations are metadata (parameter keys/values), not bytes
            try:
                cfgs = src._get(
                    f"IntegrationDesigntimeArtifacts(Id='{art_id}',Version='Active')/Configurations",
                    {"$format": "json"}).json()
                rows = (cfgs.get("d", {}) or {}).get("results", [])
                if rows:
                    configs[art_id] = rows
            except Exception:
                pass

    files.append(_write_json(root / "integration_designtime_artifacts.json", iflows))
    if configs:
        files.append(_write_json(root / "artifact_configurations.json", configs))

    counts = {"packages": len(packages), "iflows": len(iflows),
              "configured_artifacts": len(configs)}
    _manifest("cpi", root, files, counts)
    return {"status": "ok", "system": "cpi", "counts": counts,
            "files": files + [str(root / "manifest.json")]}


# --------------------------------------------------------------------------
# APIM — api proxies + providers + key value maps (metadata)
# --------------------------------------------------------------------------

def export_apim(root: Path, customer: str = DEFAULT_CUSTOMER) -> dict[str, Any]:
    from .connections import build_cpi_config, _placeholder, _apim_cfg
    base = ""
    cfg = build_cpi_config(customer)
    # APIM reuses the CPI tenant base unless an explicit APIM base is set
    import os
    base = os.environ.get("APIM_BASE_URL", "") or (cfg.api_base_url if cfg else "")
    if not base or _placeholder(base):
        return _unavailable("apim", "APIM not configured in .env")
    try:
        from .apim_analytics import APIMAnalyticsSource
        src = APIMAnalyticsSource(_apim_cfg(customer, base))
        if not src.handshake():
            return _unavailable("apim", "APIM handshake failed")
        m = src.metrics(24)
    except Exception as exc:
        return _unavailable("apim", f"unreachable: {exc}")

    if m.get("_source") != "live":
        return _unavailable("apim", "no live APIM analytics endpoint")

    files = [
        _write_json(root / "api_proxies.json", m.get("api_proxy_breakdown", [])),
        _write_json(root / "api_providers.json", m.get("api_providers", [])),
        _write_json(root / "key_value_maps.json", m.get("key_value_maps", [])),
    ]
    counts = {"api_proxies": len(m.get("api_proxy_breakdown", [])),
              "api_providers": len(m.get("api_providers", [])),
              "key_value_maps": len(m.get("key_value_maps", []))}
    _manifest("apim", root, files, counts)
    return {"status": "ok", "system": "apim", "counts": counts,
            "files": files + [str(root / "manifest.json")]}


# --------------------------------------------------------------------------
# AEM — queues + topics + subscriptions (SEMP)
# --------------------------------------------------------------------------

def export_aem(root: Path, customer: str = DEFAULT_CUSTOMER) -> dict[str, Any]:
    import os
    # Env names unified with the monitoring probe (were AEM_SEMP_URL/USER/PASS,
    # which do not exist in .env). The message VPN is honored (was hardcoded
    # 'default'), with a 'default' fallback only when AEM_MSG_VPN is unset.
    base = os.environ.get("AEM_SEMP_BASE_URL", "") or os.environ.get("AEM_SEMP_URL", "")
    from .connections import _placeholder
    if not base or _placeholder(base):
        return _unavailable("aem", "AEM SEMP not configured in .env")
    try:
        import requests  # type: ignore
    except Exception:
        return _unavailable("aem", "requests library unavailable")
    user = os.environ.get("AEM_SEMP_USERNAME", "") or os.environ.get("AEM_SEMP_USER", "")
    pwd = os.environ.get("AEM_SEMP_PASSWORD", "") or os.environ.get("AEM_SEMP_PASS", "")
    vpn = os.environ.get("AEM_MSG_VPN", "").strip() or "default"
    auth = (user, pwd) if user else None
    try:
        def _get(path):
            r = requests.get(f"{base.rstrip('/')}/{path}", auth=auth, timeout=20,
                             headers={"Accept": "application/json"})
            r.raise_for_status()
            return r.json()
        queues = (_get(f"monitor/msgVpns/{vpn}/queues") or {}).get("data", [])
        topics = (_get(f"monitor/msgVpns/{vpn}/topicEndpoints") or {}).get("data", [])
    except Exception as exc:
        return _unavailable("aem", f"unreachable: {exc}")

    files = [
        _write_json(root / "queues.json", queues),
        _write_json(root / "topic_endpoints.json", topics),
    ]
    counts = {"queues": len(queues), "topic_endpoints": len(topics)}
    _manifest("aem", root, files, counts)
    return {"status": "ok", "system": "aem", "counts": counts,
            "files": files + [str(root / "manifest.json")]}


# --------------------------------------------------------------------------
# PIPO — ESR interfaces/mappings + ICO integrated configurations + channels
# --------------------------------------------------------------------------

def export_pipo(root: Path, customer: str = DEFAULT_CUSTOMER) -> dict[str, Any]:
    from .connections import build_pipo_config, _placeholder
    cfg = build_pipo_config(customer)
    if cfg is None or _placeholder(cfg.api_base_url):
        return _unavailable("pipo", "PI/PO not configured in .env")
    try:
        from .sap_live import PIPOLiveSource
        src = PIPOLiveSource(cfg)
        if not src.ping():
            return _unavailable("pipo", "PI/PO ping failed")
        inv = list(src.fetch_inventory())
    except Exception as exc:
        return _unavailable("pipo", f"unreachable: {exc}")

    interfaces = [{"object_name": getattr(r, "object_name", ""),
                   "interface": getattr(r, "integration_flow_id", ""),
                   "package": getattr(r, "package_name", ""),
                   "version": getattr(r, "resolved_version", "Active")} for r in inv]
    files = [_write_json(root / "esr_interfaces.json", interfaces)]
    counts = {"interfaces": len(interfaces)}
    _manifest("pipo", root, files, counts)
    return {"status": "ok", "system": "pipo", "counts": counts,
            "files": files + [str(root / "manifest.json")]}


# --------------------------------------------------------------------------
# S4H — IDoc types + RFC destinations + queue config (metadata)
# --------------------------------------------------------------------------

def export_s4h(root: Path, customer: str = DEFAULT_CUSTOMER) -> dict[str, Any]:
    from .connections import build_s4h_config, _placeholder
    cfg = build_s4h_config(customer)
    if cfg is None or _placeholder(cfg.api_base_url):
        return _unavailable("s4h", "S/4HANA not configured in .env")
    try:
        from .sap_live import S4HLiveSource
        src = S4HLiveSource(cfg)
        # No bare-root ping: the host root can 403/404 even when the service
        # paths are reachable (that false-fail was the "system unavailable" bug).
        # The inventory fetch IS the reachability check and records the real HTTP
        # reason in src.inventory_error.
        inv = list(src.fetch_inventory())
    except Exception as exc:
        return _unavailable("s4h", f"unreachable: {exc}")

    err = getattr(src, "inventory_error", None)
    if err:
        return _unavailable("s4h", f"inventory endpoint error: {err}")

    objects = [{"object_name": getattr(r, "object_name", ""),
                "id": getattr(r, "integration_flow_id", ""),
                "type": getattr(r, "package_name", "")} for r in inv]
    if not objects:
        return _unavailable(
            "s4h", "catalog reachable but returned no services — check the "
            "Cloud Connector path /sap/opu/odata/IWFND/CATALOGSERVICE;v=2 is exposed")
    files = [_write_json(root / "s4h_objects.json", objects)]
    counts = {"objects": len(objects)}
    _manifest("s4h", root, files, counts)
    return {"status": "ok", "system": "s4h", "counts": counts,
            "files": files + [str(root / "manifest.json")]}


_EXPORTERS: dict[str, Callable[[Path, str], dict[str, Any]]] = {
    "cpi": export_cpi, "apim": export_apim, "aem": export_aem,
    "pipo": export_pipo, "s4h": export_s4h,
}


def export_inventory(system: str, inventory_root: str = "inventory",
                     customer: str = DEFAULT_CUSTOMER) -> dict[str, Any]:
    """Export one system's inventory into ./inventory/<system>/.

    Returns {status: ok|unavailable, system, counts?, files?, reason?}. The UI
    shows "system unavailable" when status != ok.
    """
    sys = system.lower().strip()
    if sys not in _EXPORTERS:
        return _unavailable(sys, f"unknown system '{system}'")
    root = Path(inventory_root) / sys
    return _EXPORTERS[sys](root, customer)
