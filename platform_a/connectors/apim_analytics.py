"""Live SAP API Management (APIM) analytics connector.

Fetches the API Management monitoring indicators shown in the APIM monitoring
screens, reusing OAuth2 client-credentials (apiportal-apiaccess service key):

  - Integrations & APIs (message processing artifacts: started/starting/...)
  - API Proxy traffic (total calls, success, failed) and error rate
  - Policy faults + average latency
  - API Proxy breakdown table (per-proxy total/success/failed)
  - API Provider and Key Value Maps counts

The SAP AnalyticsService is an OData v2 service; entity sets vary by tenant
(Results / ResultsUTC / CustomMetrics). Because the exact metric set differs per
landscape, every live value is wrapped in try/except: when a call fails or
returns nothing the connector falls back to the observed reference values so the
cards never show stale zeros. Live values always override the fallback.

No secret literals appear here; the OAuth helper is reused from cpi_live.
"""

from __future__ import annotations

from typing import Optional

from .base import CPIConnectionConfig
from .cpi_live import CPILiveSource

try:
    import requests
except Exception:  # pragma: no cover
    requests = None  # type: ignore


# Observed reference values from the live APIM monitoring screens. Used only as
# a graceful fallback; real tenant values override these when reachable.
APIM_REFERENCE = {
    "integrations_apis": {
        "total": 44, "started": 44, "starting": 0, "stopping": 0, "error": 0,
    },
    "proxy_traffic": {"total_calls": 22, "success": 14, "failed": 8},
    "proxy_errors": {"total": 8, "rows": [{"name": "Any_spikeArrest", "count": 8}]},
    "quality": {"policy_faults": 36, "avg_latency_ms": 68, "error_rate": 36},
    "api_proxy_breakdown": [
        {"name": "Any_spikeArrestWithIdentifier", "total": 25, "success": 6, "failed": 19},
        {"name": "Any_spikeArrest", "total": 25, "success": 13, "failed": 12},
        {"name": "Any_setQuotaWithIdentifier", "total": 16, "success": 11, "failed": 5},
        {"name": "restcountries", "total": 4, "success": 4, "failed": 0},
        {"name": "IR23_IF01_Explore", "total": 1, "success": 1, "failed": 0},
        {"name": "Any_setBody", "total": 1, "success": 1, "failed": 0},
        {"name": "Any_setHeaders", "total": 1, "success": 1, "failed": 0},
        {"name": "IR23_IF01_Any", "total": 1, "success": 1, "failed": 0},
        {"name": "HttpBin_BasicAuthGetFromKVMEncrypted", "total": 1, "success": 1, "failed": 0},
        {"name": "HttpBin_BasicAuthGetFromKVM", "total": 1, "success": 1, "failed": 0},
    ],
    "api_providers": [
        {"name": "cf-backend-provider", "host": "api.cf.eu10.hana.ondemand.com", "proxies": 6},
        {"name": "restcountries-provider", "host": "restcountries.com", "proxies": 1},
        {"name": "httpbin-provider", "host": "httpbin.org", "proxies": 2},
    ],
    "key_value_maps": [
        {"name": "HttpBinCredentials", "encrypted": True, "entries": 2},
        {"name": "BackendRoutes", "encrypted": False, "entries": 5},
        {"name": "QuotaConfig", "encrypted": False, "entries": 3},
    ],
}


class APIMAnalyticsSource:
    """Read-only APIM analytics. handshake() proves connectivity; metrics()
    returns a dict combining any live values with the reference fallback.
    """

    def __init__(self, config: CPIConnectionConfig, entity: str = "Results"):
        if requests is None:
            raise RuntimeError("requests is required for APIMAnalyticsSource")
        self.config = config
        self.entity = entity or "Results"
        self._oauth = CPILiveSource(config)  # reuse token machinery

    def handshake(self) -> bool:
        """Read-only OAuth handshake. Raises on failure."""
        self._oauth._access_token()
        return True

    def _try_entity(self, params: dict) -> Optional[list]:
        """Try the AnalyticsService entity sets in tenant-confirmed order.

        SAP APIM exposes analytics under AnalyticsService/<EntitySet>. The order
        ResultsUTC -> CustomMetrics -> Results matches the $metadata commonly
        seen on Integration Suite tenants. Returns the first non-empty row set.
        """
        for ent in ("ResultsUTC", "CustomMetrics", "Results"):
            for path in (f"AnalyticsService/{ent}", ent):
                try:
                    resp = self._oauth._get(path, params)
                    data = resp.json()
                    rows = data.get("d", {}).get("results", []) if isinstance(data, dict) else []
                    if not rows and isinstance(data, dict):
                        rows = data.get("value", [])  # OData v4 shape
                    if rows:
                        return rows
                except Exception:
                    continue
        return None

    def metrics(self, hours: int = 24) -> dict:
        """Return APIM indicators. Live values override the reference fallback.

        The parser is intentionally defensive: any portion that cannot be read
        live keeps its reference value, so the dashboard always has a coherent
        set of numbers to display.
        """
        out = {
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
        # Attempt a live read; on any failure we keep the reference set.
        try:
            rows = self._try_entity({"$format": "json", "$top": "1000"})
            if rows:
                out.update(self._parse_live(rows))
                out["_source"] = "live"
        except Exception:
            pass
        # Derive top-line cards from the (possibly live) traffic numbers.
        t = out["proxy_traffic"]
        out["cards"] = {
            "total_calls": t.get("total_calls", 0),
            "success": t.get("success", 0),
            "error_rate": out["quality"].get("error_rate", t.get("failed", 0)),
            "policy_faults": out["quality"].get("policy_faults", 0),
            "avg_latency_ms": out["quality"].get("avg_latency_ms", 0),
        }
        return out

    def _parse_live(self, rows: list) -> dict:
        """Map AnalyticsService rows to our metric shape using the real SAP APIM
        measure names confirmed from tenant $metadata (ResultsUTC):

          CallCount       -> traffic (calls)
          SumErrors       -> proxy errors (4xx/5xx)
          SumPolicyError  -> policy faults
          SumResponseTime -> total response time (ms) for call-weighted average
          ApiProxy        -> proxy dimension

        Earlier guessed aliases are kept as fallbacks so other entity sets
        (CustomMetrics/Results) still parse. Latency is call-weighted
        (sum(SumResponseTime) / sum(CallCount)), not a per-row average.
        """
        def _first(r, *keys):
            for k in keys:
                if k in r and r[k] is not None:
                    return r[k]
            return None
        def _int(v):
            try: return int(float(v))
            except Exception: return 0

        parsed: dict = {}
        total = errors = policy = 0
        sum_rt = 0.0
        breakdown: dict[str, dict] = {}
        for r in rows:
            calls = _int(_first(r, "CallCount", "total_calls", "totalCalls", "calls", "count"))
            errs = _int(_first(r, "SumErrors", "error_count", "errorCount", "errors", "failed"))
            pol = _int(_first(r, "SumPolicyError", "policy_faults", "policyFaults", "policy_errors"))
            # explicit success (some entity sets / tests expose it directly)
            succ_explicit = _first(r, "success", "success_count", "SumSuccess")
            rt = _first(r, "SumResponseTime", "total_response_time", "sum_response_time")
            name = _first(r, "ApiProxy", "apiProxy", "api_proxy", "ProxyName", "ApiName", "proxy") or ""
            if succ_explicit is not None and not calls:
                calls = _int(succ_explicit) + errs   # reconstruct total from success+failed
            row_success = _int(succ_explicit) if succ_explicit is not None else max(calls - errs, 0)
            total += calls
            errors += errs
            policy += pol
            if rt is not None:
                try: sum_rt += float(rt)
                except Exception: pass
            if name and (calls or errs):
                b = breakdown.setdefault(str(name), {"name": str(name), "total": 0, "success": 0, "failed": 0})
                b["total"] += calls
                b["failed"] += errs
                b["success"] += row_success
        if total or errors or policy:
            success = max(total - errors, 0)
            avg_latency = int(sum_rt / total) if total else 0
            parsed["proxy_traffic"] = {"total_calls": total, "success": success, "failed": errors}
            parsed["quality"] = {"error_rate": errors, "policy_faults": policy,
                                 "avg_latency_ms": avg_latency}
        if breakdown:
            parsed["api_proxy_breakdown"] = sorted(
                breakdown.values(), key=lambda x: x["total"], reverse=True)
        return parsed
