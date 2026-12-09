"""Integration tests — live PI/PO and S/4HANA connectors via a mock transport.

Mirrors the CPI live-connector tests: authentication, query building, empty
results, error-text fetch, status counts, retry on 429/5xx, timeout, and the
read-only ping — all without opening a socket, by injecting a fake `requests`.
"""

import os
import pytest

from platform_a.connectors import sap_live
from platform_a.connectors.base import (
    BasicAuthCredentials, PIPOConnectionConfig, S4HConnectionConfig, MPLQuery,
)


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
    def __init__(self, script):
        self._script = list(script)
        self.calls = []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        item = self._script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("SAP_USER", "u")
    monkeypatch.setenv("SAP_PASS", "p")
    # Force the legacy JSON/GET path deterministically: the SOAP path activates
    # only when PIPO_MPL_ENDPOINT is present (which a prior load_env() in the
    # same process could leak into os.environ).
    for _k in ("PIPO_MPL_ENDPOINT", "SAP_PIPO_MPL_MODE", "PIPO_MPL_SOURCE_MODE"):
        monkeypatch.delenv(_k, raising=False)
    return BasicAuthCredentials(username_env="SAP_USER", password_env="SAP_PASS")


def _pipo(env, **kw):
    return PIPOConnectionConfig(system_id="PIPO-RCMO", customer_id="RCMO",
                               sap_sid="PIPO", api_base_url="https://pipo/mm",
                               auth=env, backoff_seconds=0.0, **kw)


def _s4h(env, **kw):
    return S4HConnectionConfig(system_id="S4H-RCMO", customer_id="RCMO",
                              sap_sid="S4D", api_base_url="https://s4h/odata",
                              auth=env, client="100", backoff_seconds=0.0, **kw)


def test_requires_requests(monkeypatch, env):
    monkeypatch.setattr(sap_live, "requests", None)
    with pytest.raises(RuntimeError):
        sap_live.PIPOLiveSource(_pipo(env))


def test_pipo_fetch_mpl_and_status(monkeypatch, env):
    body = {"messages": [
        {"messageId": "M1", "interface": "IF_A", "status": "FAILED",
         "errorText": "boom"},
        {"messageId": "M2", "interface": "IF_B", "status": "SUCCESS"},
    ]}
    fake = FakeRequests([FakeResponse(200, body), FakeResponse(200, body)])
    monkeypatch.setattr(sap_live, "requests", fake)
    src = sap_live.PIPOLiveSource(_pipo(env))
    recs = list(src.fetch_mpl(MPLQuery(top=10, status="FAILED")))
    assert recs[0].message_guid == "M1"
    assert recs[0].source_platform == "PIPO"
    counts = src.status_counts(MPLQuery(top=10))
    assert counts["FAILED"] == 1 and counts["COMPLETED"] == 1


def test_pipo_error_text_and_ping(monkeypatch, env):
    fake = FakeRequests([FakeResponse(200, text="detail"), FakeResponse(200, {})])
    monkeypatch.setattr(sap_live, "requests", fake)
    src = sap_live.PIPOLiveSource(_pipo(env))
    assert src.fetch_error_text("M1") == "detail"
    assert src.ping() is True
    assert list(src.fetch_inventory()) == []


def test_pipo_error_text_swallows_failure(monkeypatch, env):
    fake = FakeRequests([FakeResponse(500)])
    monkeypatch.setattr(sap_live, "requests", fake)
    src = sap_live.PIPOLiveSource(_pipo(env, max_retries=0))
    assert src.fetch_error_text("M1") == ""   # error -> empty, never raises


def test_s4h_fetch_mpl_and_counts(monkeypatch, env):
    # Z-OData model: one entity set per configured monitor. Scope to SM58
    # (TRFCErrorSet) so a single GET returns tRFC rows mapped to canonical S4H.
    monkeypatch.setenv("SAP_S4H_MONITORS", "sm58")
    body = {"d": {"results": [
        {"Destination": "RCV_SYS", "StatusText": "SYSFAIL",
         "CreatedAt": "/Date(1783150680820)/"},
    ]}}
    fake = FakeRequests([FakeResponse(200, body), FakeResponse(200, body)])
    monkeypatch.setattr(sap_live, "requests", fake)
    src = sap_live.S4HLiveSource(_s4h(env))
    recs = list(src.fetch_mpl(MPLQuery(top=5)))
    assert recs[0].source_platform == "S4H"
    assert recs[0].integration_flow_name == "SM58"   # tRFC row -> tcode SM58
    counts = src.status_counts(MPLQuery(top=5))
    # S4H monitor rows are all failures (no COMPLETED concept in the entity sets)
    assert counts["FAILED"] == 1 and counts["COMPLETED"] == 0
    # sap-client param is carried on the entity-set GET
    assert fake.calls[0][1]["params"]["sap-client"] == "100"
    # no $top / $filter sent (entity sets are non-pageable; DPC has no filter)
    assert "$top" not in fake.calls[0][1]["params"]
    assert "$filter" not in fake.calls[0][1]["params"]


def test_s4h_error_text(monkeypatch, env):
    fake = FakeRequests([FakeResponse(200, text="dump text")])
    monkeypatch.setattr(sap_live, "requests", fake)
    src = sap_live.S4HLiveSource(_s4h(env))
    # S4H has no per-message error endpoint — error text is inline in each entity
    # row, so fetch_error_text is a no-op that returns "" (and makes no request).
    assert src.fetch_error_text("E1") == ""
    # fetch_inventory hits the Gateway catalog; a non-JSON body yields nothing.
    assert list(src.fetch_inventory()) == []


def test_retry_then_success(monkeypatch, env):
    # first call 503 -> retried -> 200
    fake = FakeRequests([FakeResponse(503), FakeResponse(200, {"messages": []})])
    monkeypatch.setattr(sap_live, "requests", fake)
    src = sap_live.PIPOLiveSource(_pipo(env, max_retries=2))
    assert list(src.fetch_mpl(MPLQuery(top=1))) == []
    assert len(fake.calls) == 2   # retried once


def test_retry_exhausted_raises(monkeypatch, env):
    fake = FakeRequests([FakeResponse(500), FakeResponse(500)])
    monkeypatch.setattr(sap_live, "requests", fake)
    src = sap_live.PIPOLiveSource(_pipo(env, max_retries=1))
    with pytest.raises(RuntimeError):
        list(src.fetch_mpl(MPLQuery(top=1)))


def test_transport_exception_retried_then_raised(monkeypatch, env):
    fake = FakeRequests([TimeoutError("t1"), TimeoutError("t2")])
    monkeypatch.setattr(sap_live, "requests", fake)
    src = sap_live.PIPOLiveSource(_pipo(env, max_retries=1))
    with pytest.raises(TimeoutError):
        src.ping()
    assert len(fake.calls) == 2
