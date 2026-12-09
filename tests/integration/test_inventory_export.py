"""Integration tests — per-system inventory export to ./inventory/<system>/.

Covers:
- "system unavailable" when a system is not configured in .env
- the live (ok) path for CPI / APIM / PIPO / S4H with a mocked HTTP transport
- JSON-only output (no raw bytes), manifest written, and the ./inventory layout
"""

import json
import os
from pathlib import Path

import pytest

from platform_a.connectors import inventory_export as ie
from platform_a.connectors import cpi_live, sap_live, apim_analytics


# ---------- shared fakes ----------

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
    """Maps URL substrings to canned JSON responses."""
    def __init__(self, routes):
        self.routes = routes
        self.calls = []
    def _match(self, url):
        for frag, resp in self.routes.items():
            if frag in url:
                return resp
        return FakeResponse(200, {"d": {"results": []}})
    def get(self, url, **kw):
        self.calls.append(url)
        return self._match(url)
    def post(self, url, **kw):
        self.calls.append(url)
        return FakeResponse(200, {"access_token": "tok", "expires_in": 3600})


# ---------- unavailable paths ----------

def test_all_systems_unavailable_without_env(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("SAP_", "APIM_", "AEM_", "PIPO_")):
            monkeypatch.delenv(k, raising=False)
    for s in ie.SYSTEMS:
        r = ie.export_inventory(s, inventory_root=str(tmp_path))
        assert r["status"] == "unavailable"
        assert r["message"] == "system unavailable"
        # nothing written
        assert not (tmp_path / s).exists() or not any((tmp_path / s).iterdir())


def test_unknown_system(tmp_path):
    r = ie.export_inventory("zzz", inventory_root=str(tmp_path))
    assert r["status"] == "unavailable"
    assert "unknown system" in r["reason"]


# ---------- CPI live path ----------

def _cpi_env(monkeypatch):
    monkeypatch.setenv("SAP_CPI_BASE_URL", "https://cpi.example.com")
    monkeypatch.setenv("SAP_CPI_TOKEN_URL", "https://cpi.example.com/oauth/token")
    monkeypatch.setenv("SAP_CPI_CLIENT_ID", "cid")
    monkeypatch.setenv("SAP_CPI_CLIENT_SECRET", "secret")


def test_cpi_inventory_live(tmp_path, monkeypatch):
    _cpi_env(monkeypatch)
    routes = {
        "IntegrationPackages('PKG1')/IntegrationDesigntimeArtifacts":
            FakeResponse(200, {"d": {"results": [
                {"Id": "IF_A", "Name": "Flow A", "Version": "1.0.0"}]}}),
        "Configurations": FakeResponse(200, {"d": {"results": [
            {"ParameterKey": "endpoint", "ParameterValue": "/api"}]}}),
        "IntegrationPackages": FakeResponse(200, {"d": {"results": [
            {"Id": "PKG1", "Name": "Package One"}]}}),
    }
    monkeypatch.setattr(cpi_live, "requests", FakeRequests(routes))
    r = ie.export_inventory("cpi", inventory_root=str(tmp_path))
    assert r["status"] == "ok"
    assert r["counts"]["packages"] == 1
    assert r["counts"]["iflows"] == 1
    # files exist under ./inventory/cpi/
    cpi_dir = tmp_path / "cpi"
    assert (cpi_dir / "integration_packages.json").exists()
    assert (cpi_dir / "integration_designtime_artifacts.json").exists()
    assert (cpi_dir / "manifest.json").exists()
    manifest = json.loads((cpi_dir / "manifest.json").read_text())
    assert manifest["system"] == "cpi"
    assert "credentials" in manifest["secret_handling"]


def test_cpi_unreachable_is_unavailable(tmp_path, monkeypatch):
    _cpi_env(monkeypatch)
    class Boom(FakeRequests):
        def get(self, url, **kw):
            raise ConnectionError("down")
    monkeypatch.setattr(cpi_live, "requests", Boom({}))
    r = ie.export_inventory("cpi", inventory_root=str(tmp_path))
    assert r["status"] == "unavailable"


# ---------- APIM live path ----------

def test_apim_inventory_live(tmp_path, monkeypatch):
    _cpi_env(monkeypatch)  # APIM reuses CPI base
    monkeypatch.setattr(cpi_live, "requests",
                        FakeRequests({"token": FakeResponse(200, {"access_token": "t"})}))
    # make APIMAnalyticsSource report a live metrics payload
    def fake_handshake(self): return True
    def fake_metrics(self, hours=24):
        return {"_source": "live",
                "api_proxy_breakdown": [{"name": "Any_spikeArrest", "total": 25}],
                "api_providers": [{"name": "httpbin-provider", "host": "httpbin.org"}],
                "key_value_maps": [{"name": "Creds", "encrypted": True, "entries": 2}]}
    monkeypatch.setattr(apim_analytics.APIMAnalyticsSource, "handshake", fake_handshake)
    monkeypatch.setattr(apim_analytics.APIMAnalyticsSource, "metrics", fake_metrics)
    r = ie.export_inventory("apim", inventory_root=str(tmp_path))
    assert r["status"] == "ok"
    assert r["counts"]["api_proxies"] == 1
    assert (tmp_path / "apim" / "api_proxies.json").exists()
    assert (tmp_path / "apim" / "key_value_maps.json").exists()


def test_apim_reference_only_is_unavailable(tmp_path, monkeypatch):
    _cpi_env(monkeypatch)
    monkeypatch.setattr(apim_analytics.APIMAnalyticsSource, "handshake", lambda self: True)
    monkeypatch.setattr(apim_analytics.APIMAnalyticsSource, "metrics",
                        lambda self, hours=24: {"_source": "reference"})
    r = ie.export_inventory("apim", inventory_root=str(tmp_path))
    assert r["status"] == "unavailable"   # no live endpoint -> not exported


# ---------- PIPO live path ----------

def test_pipo_inventory_live(tmp_path, monkeypatch):
    monkeypatch.setenv("SAP_PIPO_BASE_URL", "https://pipo.example.com")
    monkeypatch.setenv("SAP_PIPO_USERNAME", "u")
    monkeypatch.setenv("SAP_PIPO_PASSWORD", "p")
    monkeypatch.setenv("SAP_PIPO_IFLOWS_ENDPOINT", "iflows")
    routes = {
        "iflows": FakeResponse(200, {"results": [
            {"Id": "ICO_1", "Name": "Order_to_Cash", "Package": "ESR_Sales"}]}),
        "": FakeResponse(200, {}),  # ping
    }
    monkeypatch.setattr(sap_live, "requests", FakeRequests(routes))
    r = ie.export_inventory("pipo", inventory_root=str(tmp_path))
    assert r["status"] == "ok"
    assert r["counts"]["interfaces"] == 1
    data = json.loads((tmp_path / "pipo" / "esr_interfaces.json").read_text())
    assert data[0]["object_name"] == "ORDER_TO_CASH"


def test_pipo_not_configured(tmp_path, monkeypatch):
    for k in ("SAP_PIPO_BASE_URL", "PIPO_MPL_LOCAL_ROOT", "PIPO_DEMO_MPL_INPUT"):
        monkeypatch.delenv(k, raising=False)
    r = ie.export_inventory("pipo", inventory_root=str(tmp_path))
    assert r["status"] == "unavailable"


# ---------- S4H live path ----------

def test_s4h_inventory_live(tmp_path, monkeypatch):
    monkeypatch.setenv("SAP_S4H_BASE_URL", "https://s4h.example.com")
    monkeypatch.setenv("SAP_S4H_USERNAME", "u")
    monkeypatch.setenv("SAP_S4H_PASSWORD", "p")
    monkeypatch.setenv("SAP_S4H_INVENTORY_ENDPOINT", "catalogue")
    routes = {
        "catalogue": FakeResponse(200, {"results": [
            {"Id": "IDOC_ORDERS05", "Name": "ORDERS05", "Type": "IDoc"}]}),
        "": FakeResponse(200, {}),  # ping
    }
    monkeypatch.setattr(sap_live, "requests", FakeRequests(routes))
    r = ie.export_inventory("s4h", inventory_root=str(tmp_path))
    assert r["status"] == "ok"
    assert r["counts"]["objects"] == 1
    data = json.loads((tmp_path / "s4h" / "s4h_objects.json").read_text())
    assert data[0]["object_name"] == "ORDERS05"


# ---------- no raw bytes are ever written ----------

def test_inventory_is_json_only(tmp_path, monkeypatch):
    _cpi_env(monkeypatch)
    routes = {
        "IntegrationPackages('PKG1')/IntegrationDesigntimeArtifacts":
            FakeResponse(200, {"d": {"results": [{"Id": "IF_A", "Name": "A"}]}}),
        "IntegrationPackages": FakeResponse(200, {"d": {"results": [{"Id": "PKG1", "Name": "P"}]}}),
    }
    monkeypatch.setattr(cpi_live, "requests", FakeRequests(routes))
    ie.export_inventory("cpi", inventory_root=str(tmp_path))
    for f in (tmp_path / "cpi").iterdir():
        assert f.suffix == ".json"   # JSON only, no .zip / binary


# ---------- AEM live path + extra branches ----------

def test_aem_inventory_live(tmp_path, monkeypatch):
    monkeypatch.setenv("AEM_SEMP_URL", "https://aem.example.com/SEMP/v2")
    monkeypatch.setenv("AEM_SEMP_USER", "admin")
    monkeypatch.setenv("AEM_SEMP_PASS", "pw")
    import platform_a.connectors.inventory_export as iemod

    class AemFake:
        def get(self, url, **kw):
            if "queues" in url:
                return FakeResponse(200, {"data": [{"queueName": "Q1"}, {"queueName": "Q2"}]})
            if "topicEndpoints" in url:
                return FakeResponse(200, {"data": [{"topicEndpointName": "T1"}]})
            return FakeResponse(200, {"data": []})
    # the AEM exporter imports `requests` inside the function; patch the module global
    import sys
    monkeypatch.setitem(sys.modules, "requests", type("M", (), {
        "get": staticmethod(lambda url, **kw: AemFake().get(url, **kw))})())
    r = ie.export_inventory("aem", inventory_root=str(tmp_path))
    assert r["status"] == "ok"
    assert r["counts"]["queues"] == 2
    assert r["counts"]["topic_endpoints"] == 1
    assert (tmp_path / "aem" / "queues.json").exists()


def test_aem_not_configured(tmp_path, monkeypatch):
    # export_aem reads AEM_SEMP_BASE_URL (with AEM_SEMP_URL as a legacy fallback).
    # Clear BOTH so an ambient .env value doesn't make this "configured".
    for k in ("AEM_SEMP_BASE_URL", "AEM_SEMP_URL"):
        monkeypatch.delenv(k, raising=False)
    r = ie.export_inventory("aem", inventory_root=str(tmp_path))
    assert r["status"] == "unavailable"


def test_aem_unreachable(tmp_path, monkeypatch):
    monkeypatch.setenv("AEM_SEMP_URL", "https://aem.example.com/SEMP/v2")
    import sys
    def boom(url, **kw):
        raise ConnectionError("down")
    monkeypatch.setitem(sys.modules, "requests", type("M", (), {"get": staticmethod(boom)})())
    r = ie.export_inventory("aem", inventory_root=str(tmp_path))
    assert r["status"] == "unavailable"


def test_pipo_unreachable(tmp_path, monkeypatch):
    monkeypatch.setenv("SAP_PIPO_BASE_URL", "https://pipo.example.com")
    monkeypatch.setenv("SAP_PIPO_USERNAME", "u")
    monkeypatch.setenv("SAP_PIPO_PASSWORD", "p")
    class Down(FakeRequests):
        def get(self, url, **kw):
            raise ConnectionError("ping failed")
    monkeypatch.setattr(sap_live, "requests", Down({}))
    r = ie.export_inventory("pipo", inventory_root=str(tmp_path))
    assert r["status"] == "unavailable"


def test_s4h_not_configured(tmp_path, monkeypatch):
    for k in ("SAP_S4H_BASE_URL", "SAP_S4H_LOCAL_ROOT"):
        monkeypatch.delenv(k, raising=False)
    r = ie.export_inventory("s4h", inventory_root=str(tmp_path))
    assert r["status"] == "unavailable"
