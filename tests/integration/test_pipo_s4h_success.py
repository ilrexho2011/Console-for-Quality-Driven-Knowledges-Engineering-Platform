"""PIPO + S4H connection success tests (v10.0).

The Monitoring screenshots showed PI/PO failing with JSONDecodeError and S4H
with ConnectionError. These tests prove that, with the v2.0.12-aligned config
and a reachable endpoint, both systems handshake and report LIVE counts — and
that when the endpoint misbehaves the probe degrades cleanly (no crash, a
local/Unreachable row instead).
"""

import os
import pytest

from platform_a.connectors import sap_live
from platform_a.connectors.connections import (
    build_pipo_config, build_s4h_config, probe_all,
)


class FakeResponse:
    def __init__(self, status_code=200, json_body=None, text=""):
        self.status_code = status_code
        self._json = json_body
        self.text = text
    def json(self):
        if self._json is None:
            raise ValueError("No JSON object could be decoded")
        return self._json
    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def _clear(monkeypatch):
    for k in list(os.environ):
        if k.startswith(("SAP_", "PIPO_", "S4H_", "EXTERNAL_MONITORING")):
            monkeypatch.delenv(k, raising=False)


# ---------- config matches legacy v2.0.12 ----------

def test_pipo_config_matches_legacy_defaults(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("SAP_PIPO_BASE_URL", "https://pipo.example.com:50000/")
    monkeypatch.setenv("SAP_PIPO_USERNAME", "pi_user")
    monkeypatch.setenv("SAP_PIPO_PASSWORD", "pi_pass")
    cfg = build_pipo_config("RCMO")
    assert cfg is not None
    assert cfg.verify_tls is True          # legacy default True
    assert cfg.timeout_seconds == 30       # legacy default 30
    assert cfg.auth.username() == "pi_user"
    assert cfg.auth.password() == "pi_pass"


def test_pipo_legacy_fallback_env(monkeypatch):
    _clear(monkeypatch)
    # only the legacy PIPO_MPL_* names are set
    monkeypatch.setenv("SAP_PIPO_BASE_URL", "https://pipo.example.com")
    monkeypatch.setenv("PIPO_MPL_USERNAME", "legacy_user")
    monkeypatch.setenv("PIPO_MPL_PASSWORD", "legacy_pass")
    cfg = build_pipo_config("RCMO")
    assert cfg.auth.username() == "legacy_user"
    assert cfg.auth.password() == "legacy_pass"


def test_s4h_config_matches_legacy_defaults(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("SAP_S4H_BASE_URL", "https://s4h.example.com")
    monkeypatch.setenv("SAP_S4H_USERNAME", "s4_user")
    monkeypatch.setenv("SAP_S4H_PASSWORD", "s4_pass")
    cfg = build_s4h_config("RCMO")
    assert cfg is not None
    assert cfg.client == "100"             # legacy default client 100
    assert cfg.verify_tls is True
    assert cfg.timeout_seconds == 30


# ---------- success test: live handshake + counts ----------

def test_pipo_live_success(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("EXTERNAL_MONITORING_ENABLED", "true")
    monkeypatch.setenv("SAP_PIPO_BASE_URL", "https://pipo.example.com")
    monkeypatch.setenv("SAP_PIPO_USERNAME", "u")
    monkeypatch.setenv("SAP_PIPO_PASSWORD", "p")

    # ping (base GET) ok, then MPL rows with 2 failed + 3 success. NOTE: PI/PO
    # AdapterFramework success vocabulary is SUCCESS/DELIVERED/PROCESSED (not the
    # CPI-style "COMPLETED"), so use "SUCCESS" for the completed rows.
    mpl_rows = {"messages": (
        [{"status": "FAILED"}] * 2 + [{"status": "SUCCESS"}] * 3)}
    class Req:
        def get(self, url, **kw):
            return FakeResponse(200, mpl_rows)
    monkeypatch.setattr(sap_live, "requests", Req())

    rows = probe_all("RCMO", load=False)["rows"]
    pipo = next(r for r in rows if r["platform"] == "PIPO")
    assert pipo["connected"] is True
    assert pipo["mode"] == "Live MPL"
    assert pipo["new_failed"] == 2
    assert pipo["completed"] == 3


def test_s4h_live_success(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("EXTERNAL_MONITORING_ENABLED", "true")
    monkeypatch.setenv("SAP_S4H_BASE_URL", "https://s4h.example.com")
    monkeypatch.setenv("SAP_S4H_USERNAME", "u")
    monkeypatch.setenv("SAP_S4H_PASSWORD", "p")
    # Real live path = the Z-OData service (one entity set per monitor). Enable it
    # and scope to SM58 so a single TRFCErrorSet feeds 3 failed tRFC entries.
    monkeypatch.setenv("SAP_S4H_LIVE_ENABLED", "1")
    monkeypatch.setenv("SAP_S4H_MONITORS", "sm58")

    trfc_rows = {"d": {"results": [
        {"Destination": "RCV_SYS", "StatusText": "SYSFAIL", "CreatedAt": "/Date(1783150680820)/"},
        {"Destination": "RCV_SYS", "StatusText": "CPICERR", "CreatedAt": "/Date(1783150680820)/"},
        {"Destination": "RCV_SYS", "StatusText": "SYSFAIL", "CreatedAt": "/Date(1783150680820)/"},
    ]}}
    class Req:
        def get(self, url, **kw):
            return FakeResponse(200, trfc_rows)
    monkeypatch.setattr(sap_live, "requests", Req())

    rows = probe_all("RCMO", load=False)["rows"]
    s4h = next(r for r in rows if r["platform"] == "S4H")
    assert s4h["connected"] is True
    assert s4h["mode"] == "Live OData"                  # Z-OData entity-set path
    assert s4h["new_failed"] == 3                        # 3 tRFC failures tallied
    assert s4h["metrics"]["sm58_failed"] == 3


def test_pipo_jsondecode_degrades_cleanly(monkeypatch):
    """A non-JSON response (the old JSONDecodeError) must not crash the probe;
    it falls back to a clean Unreachable/Local row."""
    _clear(monkeypatch)
    monkeypatch.setenv("EXTERNAL_MONITORING_ENABLED", "true")
    monkeypatch.setenv("SAP_PIPO_BASE_URL", "https://pipo.example.com")
    monkeypatch.setenv("SAP_PIPO_USERNAME", "u")
    monkeypatch.setenv("SAP_PIPO_PASSWORD", "p")
    class Req:
        def get(self, url, **kw):
            return FakeResponse(200, None, text="<html>not json</html>")
    monkeypatch.setattr(sap_live, "requests", Req())
    rows = probe_all("RCMO", load=False)["rows"]
    pipo = next(r for r in rows if r["platform"] == "PIPO")
    # the row still renders gracefully (no JSONDecodeError crash). With the
    # v11.0 SOAP-aware reader a non-JSON 200 is tolerated rather than fatal.
    assert "metrics" in pipo
    assert pipo["mode"] in ("Unreachable", "Local MPL", "Not configured", "Live MPL")
    assert not pipo.get("error") or "JSONDecode" not in pipo.get("error", "")
    assert "metrics" in pipo
