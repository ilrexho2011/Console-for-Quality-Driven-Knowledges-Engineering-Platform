"""AEM Local MPL fallback tests (QDKEP v15.1).

When AEM SEMP is not configured or unreachable but a local MPL/event export is
configured (AEM_LOCAL_MPL), the AEM row must fall back to a 'Local MPL' mode
with counts from the export, mirroring the S/4HANA behavior — instead of being
stuck on 'Not configured'.
"""
from __future__ import annotations

import os

import pytest

from platform_a.connectors import connections as conn

FIXTURE = os.path.join(
    os.path.dirname(os.path.dirname(__file__)), "fixtures", "cpi", "mpl_sample.json"
)


def test_type_from_error_label():
    assert conn.type_from_error("ConnectionError: refused") == "ConnectionError"
    assert conn.type_from_error("") == "Local"
    assert conn.type_from_error(None) == "Local"


def test_aem_local_fallback_uses_export(monkeypatch):
    monkeypatch.setenv("AEM_LOCAL_MPL", FIXTURE)
    # build a not-configured AEM status, then apply the fallback
    st = conn.SystemStatus(sap_sid="CPI", platform="AEM", system_id="AEM-RCMO",
                           source_label="AEM-RCMO (Advanced Event Mesh)",
                           window="last 24h", kind="aem", store_file="aem_semp")
    st.metrics = {"published": 0, "delivered": 0, "dmq": 0,
                  "queue_backlog": 0, "consumer_disconnects": 0, "spooled": 0}
    st.mode = "Not configured"
    out = conn._aem_local_fallback(st, "RCMO", 100000)
    assert out.connected is True
    assert out.mode == "Local MPL"          # no prior error -> plain Local MPL
    assert out.new_failed > 0               # the fixture has FAILED records
    assert out.store_file.endswith(".json")


def test_aem_local_fallback_keeps_error_label(monkeypatch):
    monkeypatch.setenv("AEM_LOCAL_MPL", FIXTURE)
    st = conn.SystemStatus(sap_sid="CPI", platform="AEM", system_id="AEM-RCMO",
                           source_label="AEM", window="last 24h", kind="aem")
    st.error = "ConnectionError: broker unreachable"
    st.mode = "Unreachable"
    out = conn._aem_local_fallback(st, "RCMO", 100000)
    assert out.connected is True
    assert out.mode.startswith("Local MPL · ")
    assert "ConnectionError" in out.mode


def test_aem_without_export_stays_not_configured(monkeypatch):
    monkeypatch.delenv("AEM_LOCAL_MPL", raising=False)
    monkeypatch.delenv("AEM_LOCAL_ROOT", raising=False)
    st = conn.SystemStatus(sap_sid="CPI", platform="AEM", system_id="AEM-RCMO",
                           source_label="AEM", window="last 24h", kind="aem")
    st.mode = "Not configured"
    out = conn._aem_local_fallback(st, "RCMO", 24)
    # no export -> unchanged honest state
    assert out.mode == "Not configured"
    assert out.connected is False
