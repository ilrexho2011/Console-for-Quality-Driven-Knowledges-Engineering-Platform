"""Integration tests — live monitoring indicators for all five systems.

Confirms that when a system IS reachable (mocked HTTP), the dashboard cards
carry LIVE values, and when it is not, the probe degrades gracefully to the
reference/local fallback (never zeros, never a crash). This is the contract the
Monitoring tab relies on for CPI / APIM / AEM / PIPO / S4H.
"""

import json
import os
import pytest

from platform_a.connectors import cpi_live, sap_live, apim_analytics
from platform_a.connectors.connections import probe_all


class FakeResponse:
    def __init__(self, status_code=200, json_body=None, text=""):
        self.status_code = status_code
        self._json = json_body
        self.text = text
    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json
    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeRequests:
    def __init__(self, routes, token=True):
        self.routes = routes
        self.token = token
    def post(self, url, **kw):
        return FakeResponse(200, {"access_token": "tok", "expires_in": 3600})
    def get(self, url, **kw):
        for frag, resp in self.routes.items():
            if frag in url:
                return resp
        return FakeResponse(200, {"d": {"results": []}})


def _clear(monkeypatch):
    for k in list(os.environ):
        if k.startswith(("SAP_", "APIM_", "AEM_", "PIPO_", "EXTERNAL_MONITORING")):
            monkeypatch.delenv(k, raising=False)


def _set(monkeypatch, **kw):
    for k, v in kw.items():
        monkeypatch.setenv(k, v)


def test_cpi_live_indicators_use_live_counts(monkeypatch):
    _clear(monkeypatch)
    _set(monkeypatch,
         EXTERNAL_MONITORING_ENABLED="true",
         SAP_CPI_BASE_URL="https://cpi.example.com",
         SAP_CPI_TOKEN_URL="https://cpi.example.com/oauth/token",
         SAP_CPI_CLIENT_ID="id", SAP_CPI_CLIENT_SECRET="sec")
    # status_counts issues two $inlinecount queries (COMPLETED then FAILED);
    # it reads d.__count. Return 5 then 3.
    seq = [FakeResponse(200, {"d": {"__count": "5"}}),
           FakeResponse(200, {"d": {"__count": "3"}})]
    class SeqRequests(FakeRequests):
        def __init__(self):
            super().__init__({})
            self._seq = list(seq)
        def get(self, url, **kw):
            return self._seq.pop(0) if self._seq else FakeResponse(200, {"d": {"__count": "0"}})
    monkeypatch.setattr(cpi_live, "requests", SeqRequests())
    rows = probe_all("RCMO", load=False)["rows"]
    cpi = next(r for r in rows if r["platform"] == "CPI")
    assert cpi["connected"] is True
    assert cpi["mode"] == "Live MPL"
    # LIVE values override the reference fallback
    assert cpi["metrics"]["failed"] == 3
    assert cpi["metrics"]["success"] == 5
    assert cpi["metrics"]["total"] == 8


def test_cpi_unreachable_falls_back_to_reference(monkeypatch):
    _clear(monkeypatch)
    _set(monkeypatch,
         EXTERNAL_MONITORING_ENABLED="true",
         SAP_CPI_BASE_URL="https://cpi.example.com",
         SAP_CPI_TOKEN_URL="https://cpi.example.com/oauth/token",
         SAP_CPI_CLIENT_ID="id", SAP_CPI_CLIENT_SECRET="sec")
    class Down(FakeRequests):
        def post(self, url, **kw):
            raise ConnectionError("token refused")
    monkeypatch.setattr(cpi_live, "requests", Down({}))
    rows = probe_all("RCMO", load=False)["rows"]
    cpi = next(r for r in rows if r["platform"] == "CPI")
    # graceful: reference numbers, never zeros, still a usable row
    assert cpi["metrics"]["success"] == 271
    assert cpi["metrics"]["failed"] == 7


def test_all_five_systems_present_and_safe(monkeypatch, tmp_path):
    _clear(monkeypatch)
    # minimal config so each system produces a row (live or fallback)
    _set(monkeypatch,
         EXTERNAL_MONITORING_ENABLED="true",
         SAP_CPI_BASE_URL="https://cpi.example.com",
         SAP_CPI_TOKEN_URL="https://cpi.example.com/oauth/token",
         SAP_CPI_CLIENT_ID="id", SAP_CPI_CLIENT_SECRET="sec",
         APIM_ANALYTICS_BASE_URL="https://apim.example.com/api/1.0",
         SAP_PIPO_BASE_URL="https://pipo.example.com",
         SAP_S4H_BASE_URL="https://s4h.example.com")
    res = probe_all("RCMO", load=False)
    platforms = {r["platform"] for r in res["rows"]}
    assert {"CPI", "APIM", "AEM", "PIPO", "S4H"} <= platforms
    # every row renders without crashing and carries a metrics dict
    for r in res["rows"]:
        assert isinstance(r.get("metrics", {}), dict)
        assert "mode" in r


# ---------- APIM live parser uses real SAP measure names (v9.0) ----------

def test_apim_live_parses_real_sap_measures(monkeypatch):
    """ResultsUTC rows with confirmed SAP measure names must produce LIVE
    numbers (not the static reference), including call-weighted latency."""
    from platform_a.connectors import apim_analytics as aa
    from platform_a.connectors.base import CPIConnectionConfig, OAuthClientCredentials
    cfg = CPIConnectionConfig(
        system_id="APIM-RCMO", customer_id="RCMO", sap_sid="CPI",
        api_base_url="https://apim/api/1.0",
        auth=OAuthClientCredentials(token_url="https://t/tok",
                                    client_id_env="X_ID", client_secret_env="X_SECRET"))
    src = aa.APIMAnalyticsSource(cfg)
    monkeypatch.setattr(src, "handshake", lambda: True)
    # real ResultsUTC-style rows
    monkeypatch.setattr(src, "_try_entity", lambda params: [
        {"ApiProxy": "Any_spikeArrest", "CallCount": 100, "SumErrors": 20,
         "SumPolicyError": 5, "SumResponseTime": 12000},
        {"ApiProxy": "restcountries", "CallCount": 50, "SumErrors": 0,
         "SumPolicyError": 0, "SumResponseTime": 4000},
    ])
    m = src.metrics(24)
    assert m["_source"] == "live"
    # totals are LIVE, not the reference (22/14/36/36/68)
    assert m["proxy_traffic"]["total_calls"] == 150
    assert m["proxy_traffic"]["failed"] == 20
    assert m["proxy_traffic"]["success"] == 130
    assert m["quality"]["policy_faults"] == 5
    # call-weighted latency = (12000+4000)/150 = 106 ms
    assert m["quality"]["avg_latency_ms"] == 106
    assert m["cards"]["total_calls"] == 150
    # breakdown sorted by traffic
    assert m["api_proxy_breakdown"][0]["name"] == "Any_spikeArrest"
    assert m["api_proxy_breakdown"][0]["failed"] == 20


def test_apim_analytics_service_path_tried(monkeypatch):
    """The upgraded source must query AnalyticsService/<entity> paths."""
    from platform_a.connectors import apim_analytics as aa
    from platform_a.connectors.base import CPIConnectionConfig, OAuthClientCredentials
    cfg = CPIConnectionConfig(
        system_id="APIM-RCMO", customer_id="RCMO", sap_sid="CPI",
        api_base_url="https://apim/api/1.0",
        auth=OAuthClientCredentials(token_url="https://t/tok",
                                    client_id_env="X_ID", client_secret_env="X_SECRET"))
    src = aa.APIMAnalyticsSource(cfg)
    tried = []
    class FakeOAuth:
        def _access_token(self): return "tok"
        def _get(self, path, params):
            tried.append(path)
            class R:
                def json(self_):
                    if path == "AnalyticsService/ResultsUTC":
                        return {"d": {"results": [{"ApiProxy": "P", "CallCount": 10, "SumErrors": 1}]}}
                    return {"d": {"results": []}}
            return R()
    src._oauth = FakeOAuth()
    rows = src._try_entity({"$format": "json"})
    assert rows and tried[0] == "AnalyticsService/ResultsUTC"
