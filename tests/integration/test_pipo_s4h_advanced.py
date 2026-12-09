"""Advanced PI/PO + S4H connection verification (v11.0).

These go beyond the v10.0 config-default checks. They prove the live readers
handle the real-world transports of each system:
- PI/PO 7.50 AdapterMessageMonitoring is SOAP-first -> a SOAP/XML response must
  parse into MPL counts, never raise JSONDecodeError.
- PI/PO may also return JSON on newer stacks -> still parses.
- S4H is often unreachable from the platform host -> a ConnectionError must
  degrade to a clean row (no crash), using local evidence when present.
"""

import os
import pytest

from platform_a.connectors import sap_live
from platform_a.connectors.connections import probe_all, build_pipo_config, build_s4h_config


class XmlResponse:
    status_code = 200
    def __init__(self, text):
        self.text = text
    def json(self):
        raise ValueError("No JSON object could be decoded")
    def raise_for_status(self):
        pass


class JsonResponse:
    status_code = 200
    def __init__(self, body):
        self._b = body
    def json(self):
        return self._b
    def raise_for_status(self):
        pass


def _clear(monkeypatch):
    for k in list(os.environ):
        if k.startswith(("SAP_", "PIPO_", "S4H_", "EXTERNAL_MONITORING")):
            monkeypatch.delenv(k, raising=False)


def _pipo_env(monkeypatch):
    monkeypatch.setenv("EXTERNAL_MONITORING_ENABLED", "true")
    monkeypatch.setenv("SAP_PIPO_BASE_URL", "https://pipo.example.com")
    monkeypatch.setenv("SAP_PIPO_USERNAME", "u")
    monkeypatch.setenv("SAP_PIPO_PASSWORD", "p")


def _s4h_env(monkeypatch):
    monkeypatch.setenv("EXTERNAL_MONITORING_ENABLED", "true")
    monkeypatch.setenv("SAP_S4H_BASE_URL", "https://s4h.example.com")
    monkeypatch.setenv("SAP_S4H_USERNAME", "u")
    monkeypatch.setenv("SAP_S4H_PASSWORD", "p")


# ---------- PI/PO SOAP-first (the JSONDecodeError fix) ----------

SOAP_BODY = """<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
 <soap:Body><ns:getMessageListResponse xmlns:ns="urn:AdapterMessageMonitoringVi">
  <ns:MessageProcessingLog><ns:messageGuid>g1</ns:messageGuid><ns:status>FAILED</ns:status><ns:interface>IF_A</ns:interface></ns:MessageProcessingLog>
  <ns:MessageProcessingLog><ns:messageGuid>g2</ns:messageGuid><ns:status>SUCCESS</ns:status><ns:interface>IF_B</ns:interface></ns:MessageProcessingLog>
  <ns:MessageProcessingLog><ns:messageGuid>g3</ns:messageGuid><ns:status>SUCCESS</ns:status><ns:interface>IF_B</ns:interface></ns:MessageProcessingLog>
 </ns:getMessageListResponse></soap:Body></soap:Envelope>"""


def test_pipo_soap_response_parses_no_jsondecode(monkeypatch):
    _clear(monkeypatch); _pipo_env(monkeypatch)
    class Req:
        def get(self, url, **kw): return XmlResponse(SOAP_BODY)
    monkeypatch.setattr(sap_live, "requests", Req())
    rows = probe_all("RCMO", load=False)["rows"]
    pipo = next(r for r in rows if r["platform"] == "PIPO")
    assert pipo["connected"] is True
    assert pipo["mode"] == "Live MPL"
    assert pipo["new_failed"] == 1
    assert pipo["completed"] == 2
    assert not pipo.get("error")          # no JSONDecodeError surfaced


def test_pipo_xml_row_parser_unit():
    rows = sap_live.PIPOLiveSource._rows_from_xml(SOAP_BODY)
    assert len(rows) == 3
    assert rows[0]["status"] == "FAILED"
    assert rows[0]["MessageGuid"] == "g1"


def test_pipo_json_response_still_parses(monkeypatch):
    _clear(monkeypatch); _pipo_env(monkeypatch)
    body = {"messages": [{"status": "FAILED"}, {"status": "SUCCESS"}]}
    class Req:
        def get(self, url, **kw): return JsonResponse(body)
    monkeypatch.setattr(sap_live, "requests", Req())
    rows = probe_all("RCMO", load=False)["rows"]
    pipo = next(r for r in rows if r["platform"] == "PIPO")
    assert pipo["mode"] == "Live MPL"
    assert pipo["new_failed"] == 1
    assert pipo["completed"] == 1


def test_pipo_garbage_response_degrades(monkeypatch):
    _clear(monkeypatch); _pipo_env(monkeypatch)
    class Req:
        def get(self, url, **kw): return XmlResponse("<html>login page</html>")
    monkeypatch.setattr(sap_live, "requests", Req())
    rows = probe_all("RCMO", load=False)["rows"]
    pipo = next(r for r in rows if r["platform"] == "PIPO")
    # no rows -> live handshake yields zero, falls through cleanly (no crash)
    assert "metrics" in pipo
    assert pipo["mode"] in ("Live MPL", "Local MPL", "Unreachable", "Not configured")


# ---------- S4H connection-error degradation ----------

def test_s4h_connection_error_degrades_cleanly(monkeypatch):
    _clear(monkeypatch); _s4h_env(monkeypatch)
    class Req:
        def get(self, url, **kw):
            raise ConnectionError("host unreachable from platform")
    monkeypatch.setattr(sap_live, "requests", Req())
    rows = probe_all("RCMO", load=False)["rows"]
    s4h = next(r for r in rows if r["platform"] == "S4H")
    # graceful: a row still renders, not a crash
    assert "metrics" in s4h
    assert s4h["mode"] in ("Local MPL", "Unreachable", "Not configured")


def test_s4h_live_success_json(monkeypatch):
    _clear(monkeypatch); _s4h_env(monkeypatch)
    # Real live path = Z-OData entity sets. Enable it + scope to SM58 so a JSON
    # TRFCErrorSet response feeds 2 failed tRFC entries that tally as SM58.
    monkeypatch.setenv("SAP_S4H_LIVE_ENABLED", "1")
    monkeypatch.setenv("SAP_S4H_MONITORS", "sm58")
    body = {"d": {"results": [
        {"Destination": "RCV_SYS", "StatusText": "SYSFAIL", "CreatedAt": "/Date(1783150680820)/"},
        {"Destination": "RCV_SYS", "StatusText": "CPICERR", "CreatedAt": "/Date(1783150680820)/"},
    ]}}
    class Req:
        def get(self, url, **kw): return JsonResponse(body)
    monkeypatch.setattr(sap_live, "requests", Req())
    rows = probe_all("RCMO", load=False)["rows"]
    s4h = next(r for r in rows if r["platform"] == "S4H")
    assert s4h["connected"] is True
    assert s4h["mode"] == "Live OData"
    assert s4h["new_failed"] == 2
    assert s4h["metrics"]["sm58_failed"] == 2


# ---------- config still aligned to v2.0.12 ----------

def test_pipo_s4h_config_defaults(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("SAP_PIPO_BASE_URL", "https://p")
    monkeypatch.setenv("SAP_PIPO_USERNAME", "u")
    monkeypatch.setenv("SAP_PIPO_PASSWORD", "p")
    monkeypatch.setenv("SAP_S4H_BASE_URL", "https://s")
    pcfg = build_pipo_config("RCMO")
    scfg = build_s4h_config("RCMO")
    assert pcfg.verify_tls is True
    assert scfg.client == "100"
