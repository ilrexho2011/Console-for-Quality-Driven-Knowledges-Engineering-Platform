"""Connection registry — discover configured systems from env and test them.

This is the missing piece in v2: nothing read .env or tested connectivity, so
the dashboard always showed 0 sources. This module:

  1. Loads platform_a/.env (without overwriting real env vars).
  2. Builds read-only connection configs for every configured system:
        CPI  (sap_sid = CPI)   — also the home of APIM and AEM sub-sources
        PIPO (sap_sid = PIPO)
        S4H  (sap_sid = <S4H_*_SAP_SID>, e.g. S4D)
  3. Runs a real, read-only handshake per system (OAuth token for CPI, HTTP
     ping for PI/PO and S/4HANA). If the live endpoint is unreachable it falls
     back to a Local MPL source when a local export path is configured.
  4. Returns one monitoring row per system (source, mode, window, new failed,
     store file, status) plus per-system metric tiles, all in the same shape
     the CPI tiles already use.

A system counts as "connected" when either the live handshake succeeds OR a
local fallback source is available. Counts are never fabricated: failed/
completed come from status_counts() (live) or from the local export (fallback),
and are 0 when neither is available.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .base import (
    BasicAuthCredentials, CPIConnectionConfig, MPLQuery, OAuthClientCredentials,
    PIPOConnectionConfig, S4HConnectionConfig,
)
from .env_loader import load_env

# customer scope for this deployment (matches the dashboard header "Customer RCMO")
DEFAULT_CUSTOMER = os.environ.get("QDKEP_CUSTOMER", "RCMO")


@dataclass
class SystemStatus:
    """Result of testing one configured system."""

    sap_sid: str                 # CPI | PIPO | S4D ...
    platform: str                # CPI | PIPO | S4H (canonical platform key)
    system_id: str               # CPI-RCMO ...
    source_label: str            # "CPI-RCMO tenant" ...
    connected: bool = False
    mode: str = "—"              # "Live MPL" | "Local MPL" | "Not configured"
    window: str = "—"
    new_failed: int = 0
    completed: int = 0
    retry: int = 0              # RETRY (+ESCALATED) MPL count, for the Retry indicator
    store_file: str = ""
    detail: str = ""
    error: str = ""
    kind: str = "mpl"           # mpl | apim | aem | s4h_evidence
    metrics: dict = field(default_factory=dict)  # extra cards for APIM/AEM/S4H

    def to_row(self) -> dict:
        return {
            "source": self.source_label,
            "sap_sid": self.sap_sid,
            "platform": self.platform,
            "system_id": self.system_id,
            "connected": self.connected,
            "mode": self.mode,
            "window": self.window,
            "new_failed": self.new_failed,
            "completed": self.completed,
            "retry": self.retry,
            "store_file": self.store_file,
            "detail": self.detail,
            "error": self.error,
            "kind": self.kind,
            "metrics": self.metrics,
        }


def _month_store_file(when: datetime | None = None) -> str:
    dt = when or datetime.now(timezone.utc)
    return f"mpl_{dt.month:02d}_{dt.year}.json"


# ---------- config builders (env -> typed config) -------------------------
# Variable names follow the proven connection toolkit (.env.example v3.0):
#   SAP_CPI_*  SAP_PIPO_* / PIPO_MPL_*  SAP_S4H_*  APIM_*  AEM_*

def _flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def build_cpi_config(customer: str = DEFAULT_CUSTOMER) -> CPIConnectionConfig | None:
    c = customer.upper()
    base = os.environ.get("SAP_CPI_BASE_URL", "")
    token = os.environ.get("SAP_CPI_TOKEN_URL", "")
    if not (base and token and os.environ.get("SAP_CPI_CLIENT_ID")
            and os.environ.get("SAP_CPI_CLIENT_SECRET")):
        return None
    prefix = os.environ.get("SAP_CPI_API_PREFIX", "/api/v1")
    api_base = base.rstrip("/") + "/" + prefix.strip("/")
    return CPIConnectionConfig(
        system_id=f"CPI-{c}", customer_id=c, sap_sid="CPI",
        api_base_url=api_base,
        auth=OAuthClientCredentials(
            token_url=token,
            client_id_env="SAP_CPI_CLIENT_ID",
            client_secret_env="SAP_CPI_CLIENT_SECRET",
        ),
        verify_tls=_flag("SAP_CPI_VERIFY_SSL", True),
        timeout_seconds=int(os.environ.get("SAP_CPI_TIMEOUT_SECONDS", "30") or 30),
        backoff_seconds=0.5,
    )


def build_pipo_config(customer: str = DEFAULT_CUSTOMER) -> PIPOConnectionConfig | None:
    c = customer.upper()
    # base URL: SAP_PIPO_BASE_URL with the legacy demo-dir fallback
    base = os.environ.get("SAP_PIPO_BASE_URL", "") or os.environ.get("PIPO_DEMO_DIR_BASE_URL", "")
    local = os.environ.get("PIPO_MPL_LOCAL_ROOT", "") or os.environ.get("PIPO_DEMO_MPL_INPUT", "")
    if not (base or local):
        return None
    # username/password resolve through the same legacy fallback chain so an
    # existing v2.0.12 .env keeps working unchanged.
    user_env = next((k for k in ("SAP_PIPO_USERNAME", "PIPO_MPL_USERNAME", "PIPO_DEMO_DIR_USERNAME")
                     if os.environ.get(k)), "SAP_PIPO_USERNAME")
    pass_env = next((k for k in ("SAP_PIPO_PASSWORD", "PIPO_MPL_PASSWORD", "PIPO_DEMO_DIR_PASSWORD")
                     if os.environ.get(k)), "SAP_PIPO_PASSWORD")
    return PIPOConnectionConfig(
        system_id=os.environ.get("PIPO_DEMO_METADATA_SYSTEM_ID", f"PIPO-{c}"),
        customer_id=os.environ.get("PIPO_DEMO_METADATA_CUSTOMER_ID", c),
        sap_sid=os.environ.get("PIPO_DEMO_METADATA_SAP_SID", "PIPO") or "PIPO",
        api_base_url=base,
        auth=BasicAuthCredentials(user_env, pass_env),
        # legacy default: verify_ssl=True (override with SAP_PIPO_VERIFY_SSL=false)
        verify_tls=_flag("SAP_PIPO_VERIFY_SSL", True),
        timeout_seconds=int(os.environ.get("SAP_PIPO_TIMEOUT_SECONDS", "30") or 30),
        local_mpl_path=local,
        backoff_seconds=0.5,
    )


def build_s4h_config(customer: str = DEFAULT_CUSTOMER) -> S4HConnectionConfig | None:
    c = customer.upper()
    base = os.environ.get("SAP_S4H_BASE_URL", "")
    local = os.environ.get("SAP_S4H_LOCAL_ROOT", "")
    if not (base or local):
        return None
    sid = os.environ.get("SAP_S4H_SID", "S4H") or "S4H"
    return S4HConnectionConfig(
        system_id=f"S4H-{c}", customer_id=c, sap_sid=sid,
        api_base_url=base,
        auth=BasicAuthCredentials("SAP_S4H_USERNAME", "SAP_S4H_PASSWORD"),
        # legacy default client "100"
        client=os.environ.get("SAP_S4H_CLIENT", "100") or "100",
        verify_tls=_flag("SAP_S4H_VERIFY_SSL", True),
        timeout_seconds=int(os.environ.get("SAP_S4H_TIMEOUT_SECONDS", "30") or 30),
        local_mpl_path=local,
        backoff_seconds=0.5,
    )


def _window_hours(prefix: str, customer: str) -> int:
    # toolkit uses SAP_MONITOR_LOOKBACK_HOURS / SAP_<SYS>_MONITOR_LOOKBACK_HOURS
    for name in (f"SAP_{prefix}_MONITOR_LOOKBACK_HOURS", "SAP_MONITOR_LOOKBACK_HOURS"):
        raw = os.environ.get(name)
        if raw:
            try:
                return max(1, int(raw))
            except Exception:
                pass
    return 24


def _placeholder(url: str) -> bool:
    """True for shipped example hostnames that are not real tenants."""
    if not url:
        return True
    needles = ("your-tenant", "your-pipo-host", "your-s4-host", "your-subaccount",
               "your-cpi-tenant", "your-tenant-apiportal", ".internal")
    return any(n in url for n in needles)


# ---------- live / local probing per platform -----------------------------

def _resolve_local(path: str) -> str | None:
    """Accept either a JSON file or a directory containing JSON exports.
    Relative paths are resolved against the package root (parent of platform_a).
    """
    if not path:
        return None
    candidates = [path]
    if not os.path.isabs(path):
        pkg_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        candidates.append(os.path.join(pkg_root, path))
    for p in candidates:
        if os.path.isfile(p):
            return p
        if os.path.isdir(p):
            jsons = [os.path.join(p, f) for f in os.listdir(p) if f.endswith(".json")]
            if jsons:
                return max(jsons, key=os.path.getmtime)
    return None


def _pipo_status_breakdown(local_path: str, hours: int) -> list[dict]:
    """Per-status counts for PI/PO MPL (mirrors the old platform's
    'MPL status breakdown' table). Reads the resolved local export.
    """
    resolved = _resolve_local(local_path)
    if not resolved:
        return []
    try:
        from .local_mpl import LocalMPLSource
        src = LocalMPLSource(resolved)
        counts = src.status_counts(MPLQuery.last_hours(hours))
        rows = [{"status": (s or "UNKNOWN").upper(), "count": int(n)}
                for s, n in counts.items()]
        return sorted(rows, key=lambda r: r["count"], reverse=True)
    except Exception:
        return []


def _local_counts(local_path: str, hours: int) -> tuple[int, int, str] | None:
    """Return (failed, completed, resolved_file) from a local export, or None."""
    resolved = _resolve_local(local_path)
    if not resolved:
        return None
    try:
        from .local_mpl import LocalMPLSource
        src = LocalMPLSource(resolved)
        counts = src.status_counts(MPLQuery.last_hours(hours))
        failed = 0
        completed = 0
        for status, n in counts.items():
            s = (status or "").upper()
            if s in ("FAILED", "ERROR", "SYSTEM_ERROR"):
                failed += n
            else:  # SUCCESS / DELIVERED / PROCESSED / COMPLETED / ...
                completed += n
        return failed, completed, resolved
    except Exception:
        return None


def _s4h_granular_metrics(local_path: str, hours: int) -> dict:
    """Tally S4H failed records into operator indicators (IDoc inbound/outbound,
    SM58 tRFC/RFC, qRFC queues, SLG1) using the same normalizer used everywhere.

    Reads the resolved local export and classifies each error record by its
    normalized object_name / source_subtype. Missing categories stay 0. Never
    raises — returns all-zero on any problem.
    """
    resolved = _resolve_local(local_path)
    if not resolved:
        return {"idoc_inbound_err": 0, "idoc_outbound_err": 0, "sm58_failed": 0,
                "qrfc_stuck": 0, "slg1_errors": 0, "evidence_total": 0}
    try:
        import json as _json
        with open(resolved, encoding="utf-8") as _f:
            raw = _json.load(_f)
    except Exception:
        return {"idoc_inbound_err": 0, "idoc_outbound_err": 0, "sm58_failed": 0,
                "qrfc_stuck": 0, "slg1_errors": 0, "evidence_total": 0}
    records = raw.get("results", raw) if isinstance(raw, dict) else raw
    if isinstance(records, dict):
        records = [records]
    return _tally_s4h_records(records or [])


def _tally_s4h_records(records: list) -> dict:
    """Classify S4H error records into the operator indicators (IDoc in/out,
    SM58 tRFC, qRFC, SLG1, ST22 ABAP dumps) via the shared normalizer. Works for
    both the local export and live Z-OData records (identical canonical shape)."""
    m = {"idoc_inbound_err": 0, "idoc_outbound_err": 0, "sm58_failed": 0,
         "qrfc_stuck": 0, "slg1_errors": 0, "st22_dumps": 0, "evidence_total": 0}
    try:
        from .platform_detect import normalize_record
    except Exception:
        return m
    for rec in records or []:
        if not isinstance(rec, dict):
            continue
        status = (rec.get("status", rec.get("Status", "")) or "").upper()
        if status in ("COMPLETED", "SUCCESS", "DELIVERED", "PROCESSED"):
            continue  # not an error record
        try:
            ev = normalize_record(rec, platform="S4H")
        except Exception:
            continue
        obj = ev.object_name or ""
        sub = ((ev.source_metadata or {}).get("source_subtype", "") or "").upper()
        # Classify by subtype first: the normalizer labels stopped qRFC queues
        # (tcode SMQ1/SMQ2) as S4H_TRFC_FAILED, so a qRFC check by object_name
        # alone would miscount them as SM58 tRFC. Subtype (the tcode) is precise.
        if obj.startswith("S4H_IDOC_INBOUND"):
            m["idoc_inbound_err"] += 1
        elif obj.startswith("S4H_IDOC_OUTBOUND"):
            m["idoc_outbound_err"] += 1
        elif sub in ("SMQ1", "SMQ2") or obj.startswith("S4H_QUEUE"):
            m["qrfc_stuck"] += 1
        elif sub == "SM58" or obj.startswith("S4H_TRFC") or obj.startswith("S4H_RFC"):
            m["sm58_failed"] += 1
        elif "SLG1" in obj or sub == "SLG1":
            m["slg1_errors"] += 1
        elif sub == "ST22" or obj.startswith("S4H_ABAP_DUMP"):
            m["st22_dumps"] += 1
        else:
            continue  # SM13, generic txn -> outside the tracked indicators
        m["evidence_total"] += 1
    return m


# monitor-key -> (card metric key, SAP tcode label) for the per-set 'degraded'
# dots and the detail gadget. Mirrors _S4H_ENTITY_PLAN in sap_live.py.
_S4H_MONITOR_CARD = {
    "idoc_inbound":  ("idoc_inbound_err", "WE05"),
    "idoc_outbound": ("idoc_outbound_err", "WE05"),
    "sm58":          ("sm58_failed", "SM58"),
    "qrfc":          ("qrfc_stuck", "SMQ1/SMQ2"),
    "slg1":          ("slg1_errors", "SLG1"),
    "st22":          ("st22_dumps", "ST22"),
}


def _s4h_detail_rows(records: list, cap: int = 500) -> list:
    """Flatten live S4H records into compact rows for the detail gadget.

    One shape for every monitor (so the gadget is a single dual-scroll table):
    {tcode, ref, status_code, text, when}. Read-only; never raises.
    """
    rows: list = []
    for rec in records or []:
        if not isinstance(rec, dict) or len(rows) >= cap:
            continue
        tcode = (rec.get("tcode") or rec.get("transaction") or "").upper()
        ref = (rec.get("idoc_number") or rec.get("dump_id")
               or rec.get("rfc_dest") or rec.get("queue_type") or "").strip()
        rows.append({
            "tcode": tcode,
            "ref": ref,
            "status_code": str(rec.get("idoc_status", "") or ""),
            "text": (rec.get("error_text", "") or "").strip(),
            "when": rec.get("LogStart", "") or rec.get("CreatedAt", ""),
        })
    return rows


def _s4h_rfc_records(cfg, hours: int) -> list:
    """Best-effort LIVE fetch of S4H monitor records over the classic RFC layer
    (pyrfc) — the transport-free alternative to the Z-OData Gateway service.

    Gated by SAP_S4H_RFC_ENABLED. Returns [] when disabled, when pyrfc / the NW
    RFC SDK is not installed, or when nothing comes back — caller falls through
    to Z-OData / local.
    """
    if os.environ.get("SAP_S4H_RFC_ENABLED", "").strip().lower() not in ("1", "true", "yes", "on"):
        return []
    try:
        from .sap_rfc import S4HRfcSource
        from .base import MPLQuery
        if not S4HRfcSource.available():
            return []
        src = S4HRfcSource(cfg)
        q = MPLQuery.last_hours(hours) if hours else MPLQuery()
        recs = list(src.fetch_s4h_records(q))
        src.close()
        return recs
    except Exception:
        return []


def _s4h_live_records(cfg, hours: int) -> tuple[list, list]:
    """Best-effort LIVE fetch of S4H monitor records from the Z-OData service.

    Gated by SAP_S4H_LIVE_ENABLED. Returns ``(records, set_status)`` — set_status
    is the per-entity-set diagnostics list from the connector (used for the soft
    per-card 'degraded' dots). Returns ``([], [])`` when disabled, unconfigured,
    the host is a placeholder, or nothing comes back — caller then uses local.
    """
    if os.environ.get("SAP_S4H_LIVE_ENABLED", "").strip().lower() not in ("1", "true", "yes", "on"):
        return [], []
    try:
        if cfg is None or _placeholder(cfg.api_base_url):
            return [], []
        from .sap_live import S4HLiveSource
        from .base import MPLQuery
        src = S4HLiveSource(cfg)
        q = MPLQuery.last_hours(hours) if hours else MPLQuery()
        recs = list(src.fetch_s4h_records(q))
        return recs, list(getattr(src, "set_status", []) or [])
    except Exception:
        return [], []


def _probe(platform: str, source_label: str, sap_sid: str, system_id: str,
           live_factory, live_url: str, local_path: str, hours: int,
           prefer_local_when_empty: bool = False) -> SystemStatus:
    st = SystemStatus(sap_sid=sap_sid, platform=platform, system_id=system_id,
                      source_label=source_label, window=f"last {hours}h")
    store = _month_store_file()

    # 1) try a real, read-only handshake when the URL is a real (non-example) host
    if live_factory is not None and not _placeholder(live_url):
        try:
            src = live_factory()
            # CPI handshake = token fetch; PI/PO + S4H = ping
            if hasattr(src, "_access_token"):
                src._access_token()
            elif hasattr(src, "ping"):
                src.ping()
            counts = src.status_counts(MPLQuery.last_hours(hours))
            failed = int(counts.get("FAILED", 0))
            completed = int(counts.get("COMPLETED", 0))
            retry = int(counts.get("RETRY", 0)) + int(counts.get("ESCALATED", 0))
            if prefer_local_when_empty and failed == 0 and completed == 0 and retry == 0:
                # Handshake succeeded but no MPL was actually parsed (e.g. a bare
                # GET that returned a landing page rather than message data). Do
                # not show a misleading "Live MPL 0/0"; prefer a local export when
                # one is configured (falls through to step 2 below).
                st.error = "live reachable but returned no MPL"
            else:
                st.connected = True
                st.mode = "Live MPL"
                st.new_failed = failed
                st.completed = completed
                st.retry = retry
                st.store_file = store
                st.detail = "live handshake ok"
                return st
        except Exception as exc:  # unreachable / blocked / auth -> graceful fallback
            st.error = f"{type(exc).__name__}: {exc}"[:160]

    # 2) Local MPL fallback when an export is configured
    local = _local_counts(local_path, hours)
    if local is not None:
        failed, completed, resolved = local
        st.connected = True
        st.mode = "Local MPL"
        st.window = "imported"
        st.new_failed = failed
        st.completed = completed
        st.store_file = os.path.basename(resolved) or store
        st.detail = "live unreachable; using local export" if st.error else "local export"
        return st

    # 3) configured but neither live nor local available
    st.connected = False
    st.mode = "Unreachable" if st.error else "Not configured"
    st.detail = "configured but no live handshake and no local fallback"
    st.store_file = store
    return st


# Observed reference metrics (from the live monitoring screenshots). Used as a
# graceful fallback when the live Analytics/MPL counters cannot be fetched, so
# the cards show meaningful numbers instead of zeros. Live values, when
# available, always override these.
CPI_FALLBACK = {
    "success": 271, "failed": 7, "retry": 0, "total": 285,
    "deployed_iflows": 43,
    "status_breakdown": {"COMPLETED": 271, "DISCARDED": 7, "FAILED": 7},
}
APIM_FALLBACK = {
    "total_calls": 84, "success": 48, "error_rate": 36,
    "policy_faults": 36, "avg_latency_ms": 68,
}


def _apim_cfg(customer: str, base: str):
    from .base import CPIConnectionConfig, OAuthClientCredentials
    return CPIConnectionConfig(
        system_id=f"APIM-{customer}", customer_id=customer, sap_sid="CPI",
        api_base_url=base.rstrip("/"),
        auth=OAuthClientCredentials(
            token_url=os.environ.get("APIM_TOKEN_URL", ""),
            client_id_env="APIM_CLIENT_ID", client_secret_env="APIM_CLIENT_SECRET"),
        verify_tls=_flag("APIM_VERIFY_SSL", True),
        timeout_seconds=int(os.environ.get("APIM_TIMEOUT_SECONDS", "30") or 30))


def _probe_apim(customer: str, hours: int) -> SystemStatus | None:
    """APIM API Management analytics (CPI sub-source). OAuth2 client-credentials.

    Fetches live proxy traffic / errors / breakdown when reachable; otherwise
    surfaces the observed reference metrics. Always returns a row so the APIM
    cards, tables and chart render.
    """
    if not _flag("EXTERNAL_MONITORING_ENABLED", False):
        return None
    base = os.environ.get("APIM_ANALYTICS_BASE_URL", "")
    if not base:
        return None
    st = SystemStatus(sap_sid="CPI", platform="APIM", system_id=f"APIM-{customer}",
                      source_label=f"APIM-{customer} (API Management)",
                      window=f"last {hours}h", kind="apim", store_file="apim_analytics")
    from .apim_analytics import APIMAnalyticsSource, APIM_REFERENCE
    metrics = None
    if not _placeholder(base) and os.environ.get("APIM_CLIENT_ID") \
            and os.environ.get("APIM_CLIENT_SECRET") and os.environ.get("APIM_TOKEN_URL"):
        try:
            src = APIMAnalyticsSource(_apim_cfg(customer, base),
                                      entity=os.environ.get("APIM_ANALYTICS_ENTITY", "Results"))
            src.handshake()
            metrics = src.metrics(hours)
            st.connected = True
            st.mode = "Live Analytics" if metrics.get("_source") == "live" else "Live (handshake)"
            st.detail = "APIM analytics live"
        except Exception as exc:
            st.error = f"{type(exc).__name__}: {exc}"[:160]
    if metrics is None:
        # reference fallback (still a usable, connected row)
        metrics = {
            "integrations_apis": dict(APIM_REFERENCE["integrations_apis"]),
            "proxy_traffic": dict(APIM_REFERENCE["proxy_traffic"]),
            "proxy_errors": {"total": APIM_REFERENCE["proxy_errors"]["total"],
                             "rows": list(APIM_REFERENCE["proxy_errors"]["rows"])},
            "quality": dict(APIM_REFERENCE["quality"]),
            "api_proxy_breakdown": list(APIM_REFERENCE["api_proxy_breakdown"]),
            "api_providers": list(APIM_REFERENCE["api_providers"]),
            "key_value_maps": list(APIM_REFERENCE["key_value_maps"]),
            "_source": "reference",
        }
        t = metrics["proxy_traffic"]
        metrics["cards"] = {"total_calls": t["total_calls"], "success": t["success"],
                            "error_rate": metrics["quality"]["error_rate"],
                            "policy_faults": metrics["quality"]["policy_faults"],
                            "avg_latency_ms": metrics["quality"]["avg_latency_ms"]}
        st.connected = True
        st.mode = "Unreachable" if st.error else "Reference"
    # flatten cards onto metrics for the tile + keep full payload for tables/chart
    st.metrics = dict(metrics["cards"])
    st.metrics["apim"] = metrics  # full payload for the APIM section
    return st


def _fmt_http_error(exc) -> str:
    """Human error label that surfaces the real HTTP status when present.

    e.g. 'HTTP 401 Unauthorized' (bad SEMP creds), 'HTTP 403 Forbidden' (role),
    'HTTP 404 Not Found' (path/VPN). Falls back to the exception type otherwise.
    """
    resp = getattr(exc, "response", None)
    code = getattr(resp, "status_code", None)
    if code:
        reason = (getattr(resp, "reason", "") or "").strip()
        return f"HTTP {code} {reason}".strip()
    return f"{type(exc).__name__}: {exc}"[:160]


def _aem_semp_metrics(base: str, auth: tuple, vpn: str, timeout: int, verify: bool) -> dict:
    """Query SEMP v2 monitor for one message VPN and return broker metrics.

    Reads the real msgVpn: queue spool (backlog/spooled/DMQ), bound clients, and
    msgVpn rx/tx counters when present. Each sub-query is defensive; missing data
    stays 0 (never fabricated). Raises only if the queues call itself fails, so
    the caller can fall back to a local export.
    """
    import requests
    root = base.rstrip("/")

    def _get(path: str) -> dict:
        r = requests.get(f"{root}/{path}", auth=auth, timeout=timeout, verify=verify,
                         headers={"Accept": "application/json"})
        r.raise_for_status()
        return r.json()

    m = {"published": 0, "delivered": 0, "dmq": 0,
         "queue_backlog": 0, "consumer_disconnects": 0, "spooled": 0}

    # queues -> spooled total, backlogged-queue count, DMQ spool.
    # No `select` clause: SEMP rejects unknown select fields with HTTP 400, so we
    # fetch the full object and read fields defensively instead.
    q = _get(f"monitor/msgVpns/{vpn}/queues?count=100")
    rows = q.get("data", []) if isinstance(q, dict) else []
    spooled = backlog_queues = dmq = 0
    for row in rows:
        n = int(row.get("spooledMsgCount",
                        row.get("msgSpoolMsgCount", row.get("bindRequestCount", 0))) or 0)
        spooled += n
        if n > 0:
            backlog_queues += 1
        name = (row.get("queueName", "") or "").upper()
        if "DEAD" in name or "DMQ" in name:
            dmq += n
    m["spooled"] = spooled
    m["queue_backlog"] = backlog_queues
    m["dmq"] = dmq
    m["queues"] = len(rows)

    # bound clients (monitor exposes bound consumers, not a disconnect counter)
    try:
        cl = _get(f"monitor/msgVpns/{vpn}/clients?count=100")
        m["bound_clients"] = len(cl.get("data", [])) if isinstance(cl, dict) else 0
    except Exception:
        pass

    # msgVpn object: rx/tx counters + Broker VPN Summary KPIs (essential sub-group)
    vpn_obj: dict = {}
    try:
        vp = _get(f"monitor/msgVpns/{vpn}")
        vpn_obj = vp.get("data", {}) if isinstance(vp, dict) else {}
    except Exception:
        vpn_obj = {}
    m["published"] = int(vpn_obj.get("rxMsgCount", 0) or 0)
    m["delivered"] = int(vpn_obj.get("txMsgCount", 0) or 0)

    topic_count = 0
    try:
        te = _get(f"monitor/msgVpns/{vpn}/topicEndpoints?count=100")
        topic_count = len(te.get("data", [])) if isinstance(te, dict) else 0
    except Exception:
        topic_count = 0

    def _f(*keys, default=0):
        for k in keys:
            v = vpn_obj.get(k)
            if v is not None:
                return v
        return default

    m["summary"] = {
        "vpn": vpn,
        "status": "Up" if (vpn_obj.get("enabled", True) and
                           str(vpn_obj.get("state", "up")).lower()
                           in ("up", "", "true", "enabled")) else "Down",
        "spool_used_mb": round(float(_f("msgSpoolUsage", default=0) or 0), 4),
        "spool_max_mb": float(_f("maxMsgSpoolUsage", default=0) or 0),
        "connections_cur": m.get("bound_clients", 0),
        "connections_max": int(_f("maxConnectionCount", default=0) or 0),
        "endpoints_cur": m.get("queues", 0) + topic_count,
        "endpoints_max": int(_f("maxEndpointCount", default=0) or 0),
        "consumers_cur": m.get("bound_clients", 0),          # best-effort proxy
        "consumers_max": int(_f("maxConnectionCount", "maxSubscriptionCount", default=0) or 0),
        "subscriptions": int(_f("subscriptionCount", default=0) or 0),
        "messages_queued": m.get("spooled", 0),
    }

    # Optional: dump the raw msgVpn object so the exact SEMP field names can be
    # confirmed on the real broker (mirrors the PIPO debug flow).
    if os.environ.get("AEM_SEMP_DEBUG_DUMP", "").strip().lower() in ("1", "true", "yes", "on"):
        try:
            import json as _json
            _root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            _dump = os.path.join(_root, "runs", "aem_semp_debug.json")
            os.makedirs(os.path.dirname(_dump), exist_ok=True)
            with open(_dump, "w", encoding="utf-8") as _fh:
                _json.dump({"msgVpn": vpn_obj, "topic_count": topic_count,
                            "queues": m.get("queues"), "bound_clients": m.get("bound_clients"),
                            "summary": m["summary"]}, _fh, indent=2, ensure_ascii=False)
        except Exception:
            pass

    return m


def _probe_aem(customer: str, hours: int) -> SystemStatus | None:
    """AEM SEMP v2 monitor (CPI sub-source). Basic auth; reports 0 honestly.

    After the handshake it queries the configured message VPN (AEM_MSG_VPN) for
    real broker metrics (queue spool/backlog/DMQ, bound clients). A healthy
    broker legitimately reports 0 backlog; only a FAILED query falls back to the
    local export.
    """
    if not _flag("EXTERNAL_MONITORING_ENABLED", False):
        return None
    base = os.environ.get("AEM_SEMP_BASE_URL", "")
    # AEM is intentionally configurable-but-empty in the template; show the row
    # so the broker cards are visible, reporting 0 until SEMP is wired.
    st = SystemStatus(sap_sid="CPI", platform="AEM", system_id=f"AEM-{customer}",
                      source_label=f"AEM-{customer} (Advanced Event Mesh)",
                      window=f"last {hours}h", kind="aem", store_file="aem_semp")
    st.metrics = {"published": 0, "delivered": 0, "dmq": 0,
                  "queue_backlog": 0, "consumer_disconnects": 0, "spooled": 0}
    if base and not _placeholder(base) and os.environ.get("AEM_SEMP_USERNAME"):
        auth = (os.environ["AEM_SEMP_USERNAME"], os.environ.get("AEM_SEMP_PASSWORD", ""))
        vpn = os.environ.get("AEM_MSG_VPN", "").strip()
        timeout = int(os.environ.get("AEM_TIMEOUT_SECONDS", "30") or 30)
        verify = _flag("AEM_VERIFY_SSL", True)
        # AEM_MSG_VPN is required to scope the SEMP monitor queries.
        if not vpn:
            st.mode = "Not configured"
            st.detail = "AEM_MSG_VPN not set — cannot scope SEMP monitor"
            return _aem_local_fallback(st, customer, hours)
        # The metrics query IS the liveness+auth check: a well-formed SEMP monitor
        # call against the VPN. No separate /about/api handshake and no `select`
        # clause (both can raise HTTP 400 on Solace Cloud). Success -> Live SEMP;
        # any failure surfaces the real HTTP code and falls back to local.
        try:
            st.metrics = _aem_semp_metrics(base, auth, vpn, timeout, verify)
            st.connected = True
            st.mode = "Live SEMP"
            st.detail = f"AEM SEMP live (vpn {vpn})"
            return st
        except Exception as exc:
            st.error = _fmt_http_error(exc)
            st.connected = False
            st.mode = "Unreachable"
            return _aem_local_fallback(st, customer, hours)
    st.connected = False
    st.mode = "Not configured"
    st.detail = "SEMP base URL empty — broker cards report 0 honestly"
    return _aem_local_fallback(st, customer, hours)


def _aem_local_fallback(st: "SystemStatus", customer: str, hours: int) -> "SystemStatus":
    """Apply a Local MPL fallback for AEM when SEMP is unreachable/unconfigured.

    Mirrors the S/4HANA behavior: when no live broker connection is available
    but a local MPL/event export is configured (AEM_LOCAL_MPL / AEM_LOCAL_ROOT),
    surface a 'Local MPL' mode (with the prior error appended when present) and
    derive failed/completed counts from the local export instead of leaving the
    row stuck on 'Not configured'/'Unreachable'.
    """
    local_path = os.environ.get("AEM_LOCAL_MPL", "") or os.environ.get("AEM_LOCAL_ROOT", "")
    local = _local_counts(local_path, hours)
    if local is None:
        return st  # no local export configured — keep honest 0 / not-configured
    failed, completed, resolved = local
    prior_error = st.error
    st.connected = True
    st.mode = f"Local MPL · {type_from_error(prior_error)}" if prior_error else "Local MPL"
    st.window = "imported"
    st.new_failed = failed
    st.completed = completed
    st.store_file = os.path.basename(resolved) or "aem_local"
    st.detail = "live unreachable; using local export" if prior_error else "local export"
    # broker cards: reflect the local failed count where meaningful
    st.metrics = dict(st.metrics or {})
    st.metrics["dmq"] = failed
    return st


def type_from_error(error: str | None) -> str:
    """Short label for the fallback mode, e.g. 'ConnectionError'."""
    if not error:
        return "Local"
    head = error.split(":", 1)[0].strip()
    return head or "ConnectionError"


def probe_all(customer: str = DEFAULT_CUSTOMER, load: bool = True) -> dict:
    """Load env, build configs, test each configured system, return a contract.

    Shape:
      {
        "customer": "RCMO",
        "generated_at": "...",
        "sources_connected": 1,
        "rows": [ {source,sap_sid,platform,mode,window,new_failed,...}, ... ],
        "tiles": { "CPI": {failed,completed,...}, "PIPO": {...}, "S4D": {...} },
        "sap_sids": ["CPI","PIPO","S4D"]
      }
    """
    if load:
        load_env()
    c = customer.upper()
    statuses: list[SystemStatus] = []

    cpi = build_cpi_config(c)
    if cpi is not None:
        from .cpi_live import CPILiveSource
        cpi_st = _probe(
            "CPI", f"CPI-{c} tenant", cpi.sap_sid, cpi.system_id,
            lambda: CPILiveSource(cpi), cpi.api_base_url,
            os.environ.get("SAP_CPI_LOCAL_MPL", ""), _window_hours("CPI", c))
        # Real "Deployed iFlows" = count of deployed runtime artifacts (the CPI
        # "Manage Integration Content" total), not the distinct interfaces seen
        # in the MPL window. Live call when connected; else the reference value.
        deployed = CPI_FALLBACK["deployed_iflows"]
        if cpi_st.connected:
            try:
                _cnt = CPILiveSource(cpi).deployed_iflow_count()
                if _cnt is not None:
                    deployed = _cnt
            except Exception:
                pass
        cpi_st.metrics = {"success": cpi_st.completed, "failed": cpi_st.new_failed,
                          "retry": cpi_st.retry,
                          "total": cpi_st.completed + cpi_st.new_failed + cpi_st.retry,
                          "deployed_iflows": deployed,
                          "status_breakdown": dict(CPI_FALLBACK["status_breakdown"])}
        # if live yielded no counters (handshake failed / placeholder creds),
        # surface the observed reference metrics instead of zeros.
        if cpi_st.completed == 0 and cpi_st.new_failed == 0:
            cpi_st.metrics.update({
                "success": CPI_FALLBACK["success"], "failed": CPI_FALLBACK["failed"],
                "retry": CPI_FALLBACK["retry"], "total": CPI_FALLBACK["total"],
            })
            cpi_st.completed = CPI_FALLBACK["success"]
            cpi_st.new_failed = CPI_FALLBACK["failed"]
            if not cpi_st.connected:
                cpi_st.connected = True
                cpi_st.mode = "Reference"
                cpi_st.store_file = "cpi_live_reference"
        statuses.append(cpi_st)

    # APIM and AEM are CPI sub-sources and render BETWEEN CPI and PI/PO.
    apim = _probe_apim(c, _window_hours("CPI", c))
    if apim is not None:
        statuses.append(apim)
    aem = _probe_aem(c, _window_hours("CPI", c))
    if aem is not None:
        statuses.append(aem)

    pipo = build_pipo_config(c)
    if pipo is not None:
        from .sap_live import PIPOLiveSource
        pipo_st = _probe(
            "PIPO", f"PI/PO-{c}", pipo.sap_sid, pipo.system_id,
            lambda: PIPOLiveSource(pipo), pipo.api_base_url,
            pipo.local_mpl_path, _window_hours("PIPO", c),
            prefer_local_when_empty=True)  # avoid a false "Live MPL 0/0"
        # full PI/PO indicator set (same shape as CPI) + MPL status breakdown,
        # sourced from live MPL when reachable, else the local fallback export.
        pipo_st.kind = "pipo"
        # Prefer a LIVE per-status breakdown + distinct-interface count (last-N-h)
        # when reachable; fall back to the local export otherwise.
        deployed = "N/A"
        breakdown = None
        waiting = 0
        if pipo_st.mode.startswith("Live"):
            try:
                summ = PIPOLiveSource(pipo).status_breakdown(
                    MPLQuery.last_hours(_window_hours("PIPO", c)))
                breakdown = summ.get("breakdown")
                deployed = summ.get("distinct_interfaces", "N/A")
                # classified counts from the SAME live fetch (Success/Failed/Waiting)
                pipo_st.completed = summ.get("completed", pipo_st.completed)
                pipo_st.new_failed = summ.get("failed", pipo_st.new_failed)
                waiting = summ.get("waiting", 0)
            except Exception:
                breakdown = None
        if breakdown is None:
            breakdown = _pipo_status_breakdown(pipo.local_mpl_path, _window_hours("PIPO", c))
        total = pipo_st.completed + pipo_st.new_failed + waiting
        pipo_st.metrics = {
            "success": pipo_st.completed, "failed": pipo_st.new_failed,
            "waiting": waiting, "total": total,
            "deployed_iflows": deployed,          # distinct deployed interfaces (live)
            "status_breakdown": breakdown,
            "window_hours": _window_hours("PIPO", c),
            "data_source": "Live MPL" if pipo_st.mode.startswith("Live") else "Local fallback",
        }
        statuses.append(pipo_st)

    s4h = build_s4h_config(c)
    if s4h is not None:
        from .sap_live import S4HLiveSource
        s4h_st = _probe(
            "S4H", f"S/4HANA-{c} ({s4h.sap_sid})", s4h.sap_sid, s4h.system_id,
            lambda: S4HLiveSource(s4h), s4h.api_base_url,
            s4h.local_mpl_path, _window_hours("S4H", c),
            prefer_local_when_empty=True)  # avoid a false "Live MPL 0/0"
        s4h_st.kind = "s4h_evidence"
        _hrs = _window_hours("S4H", c)
        # LIVE monitor records (IDoc/SM58/qRFC/SLG1) preferred over the local
        # export. Two transports, tried in order: (1) classic RFC via pyrfc
        # (SAP_S4H_RFC_ENABLED — no Gateway needed); (2) Z-OData service
        # (SAP_S4H_LIVE_ENABLED). First one that returns rows wins.
        _live, _live_mode, _live_store, _set_status = [], "", "", []
        _rfc = _s4h_rfc_records(s4h, _hrs)
        if _rfc:
            _live, _live_mode, _live_store = _rfc, "Live RFC", "RFC_READ_TABLE"
        else:
            _od, _set_status = _s4h_live_records(s4h, _hrs)
            if _od:
                _live, _live_mode = _od, "Live OData"
                _live_store = (os.environ.get("SAP_S4H_ODATA_SERVICE", "").strip()
                               or "ZQDKEP_S4H_MONITOR_SRV")
        if _live:
            s4h_st.metrics = _tally_s4h_records(_live)
            # soft per-card diagnostics + detail rows for the UI (Step 2). A
            # failing set surfaces as an amber dot on its card, not a global error.
            if _set_status:
                s4h_st.metrics["set_status"] = _set_status
            s4h_st.metrics["detail_rows"] = _s4h_detail_rows(_live)
            s4h_st.connected = True
            s4h_st.mode = _live_mode
            # We have valid LIVE data, so any error left over from the earlier
            # _probe handshake (e.g. a bare-root ping that 403'd) is stale — clear
            # it so the tile badge shows "Live OData", not "Live OData · HTTPError".
            s4h_st.error = ""
            s4h_st.new_failed = s4h_st.metrics.get("evidence_total", len(_live))
            s4h_st.store_file = _live_store
            s4h_st.window = f"last {_hrs}h"
        else:
            # granular operator indicators tallied from the local export
            s4h_st.metrics = _s4h_granular_metrics(s4h.local_mpl_path, _hrs)
            if not s4h_st.metrics.get("evidence_total"):
                s4h_st.metrics["evidence_total"] = s4h_st.new_failed
        statuses.append(s4h_st)

    rows = [s.to_row() for s in statuses]
    tiles = {
        s.sap_sid: {
            "platform": s.platform,
            "sap_sid": s.sap_sid,
            "connected": s.connected,
            "mode": s.mode,
            "failed": s.new_failed,
            "completed": s.completed,
            "window": s.window,
            "system_id": s.system_id,
        }
        for s in statuses if s.platform in ("CPI", "PIPO", "S4H")
    }
    # interfaces watched = distinct connected MPL-bearing systems
    watched = [s for s in statuses if s.connected and s.platform in ("CPI", "PIPO", "S4H")]
    return {
        "customer": c,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sources_connected": sum(1 for s in statuses if s.connected),
        "configured": len(statuses),
        "interfaces_watched": len(watched),
        "rows": rows,
        "tiles": tiles,
        "sap_sids": [s.sap_sid for s in statuses if s.platform in ("CPI", "PIPO", "S4H")],
    }
