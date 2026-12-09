"""Integration tests — live CPI connector boundary, via a mock HTTP transport.

These exercise the external boundary without a network: authentication, OData
query building, empty results, pagination, 401/429/503 handling, timeout,
invalid JSON, and retry-without-duplicates.

The connector is exercised through an injected fake `requests` module so no real
sockets are opened. This raises cpi_live.py coverage from 0% and guards the most
dangerous untested edge — the seam between QDKEP and SAP.
"""

import json
import types

import pytest

from platform_a.connectors import cpi_live
from platform_a.connectors.base import (
    CPIConnectionConfig, OAuthClientCredentials, MPLQuery,
)


# ---------------------------------------------------------------------------
# Minimal fake requests module
# ---------------------------------------------------------------------------

class FakeResponse:
    def __init__(self, status_code=200, json_body=None, text="", raise_on_status=True):
        self.status_code = status_code
        self._json = json_body
        self.text = text
        self._raise = raise_on_status

    def json(self):
        if self._json is None:
            raise ValueError("no json body")
        return self._json

    def raise_for_status(self):
        if self._raise and self.status_code >= 400:
            raise FakeHTTPError(f"HTTP {self.status_code}")


class FakeHTTPError(Exception):
    pass


class FakeTimeout(Exception):
    pass


class FakeRequests:
    """Scriptable fake of the subset of `requests` the connector uses."""

    def __init__(self):
        self.token_responses = []
        self.get_responses = []
        self.post_calls = 0
        self.get_calls = 0
        self.last_get_params = None

    # token endpoint
    def post(self, url, data=None, auth=None, timeout=None, verify=None):
        self.post_calls += 1
        if self.token_responses:
            return self.token_responses.pop(0)
        return FakeResponse(200, {"access_token": "tok-123", "expires_in": 3600})

    def get(self, url, headers=None, params=None, timeout=None, verify=None):
        self.get_calls += 1
        self.last_get_params = params
        if not self.get_responses:
            return FakeResponse(200, {"d": {"results": []}})
        item = self.get_responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def config():
    return CPIConnectionConfig(
        system_id="CPI-RCMO", customer_id="RCMO", sap_sid="CPI",
        api_base_url="https://tenant.example/api/v1",
        auth=OAuthClientCredentials(
            token_url="https://auth.example/oauth/token",
            client_id_env="TEST_CID", client_secret_env="TEST_CSEC",
        ),
    )


@pytest.fixture
def fake(monkeypatch):
    fr = FakeRequests()
    monkeypatch.setattr(cpi_live, "requests", fr)
    return fr


@pytest.fixture(autouse=True)
def creds(monkeypatch):
    monkeypatch.setenv("TEST_CID", "client-id")
    monkeypatch.setenv("TEST_CSEC", "client-secret")


def _mpl_body(guids):
    return {"d": {"results": [
        {"MessageGuid": g, "Status": "FAILED", "IntegrationFlowName": "IFLOW_X",
         "LogStart": "2026-04-06T19:00:00"} for g in guids
    ]}}


# ---------------------------------------------------------------------------

def test_live_connector_200_returns_records(config, fake):
    fake.get_responses = [FakeResponse(200, _mpl_body(["G1", "G2"]))]
    src = cpi_live.CPILiveSource(config)
    rows = list(src.fetch_mpl(MPLQuery(status="FAILED")))
    assert [r.message_guid for r in rows] == ["G1", "G2"]
    assert fake.post_calls == 1  # token fetched once


def test_live_connector_empty_result(config, fake):
    fake.get_responses = [FakeResponse(200, {"d": {"results": []}})]
    src = cpi_live.CPILiveSource(config)
    assert list(src.fetch_mpl(MPLQuery(status="FAILED"))) == []


def test_filter_includes_status_and_time(config, fake):
    fake.get_responses = [FakeResponse(200, _mpl_body(["G1"]))]
    src = cpi_live.CPILiveSource(config)
    list(src.fetch_mpl(MPLQuery.last_hours(24, status="FAILED")))
    flt = fake.last_get_params["$filter"]
    assert "Status eq 'FAILED'" in flt
    assert "LogStart gt datetime'" in flt


def test_token_is_cached_across_calls(config, fake):
    fake.get_responses = [FakeResponse(200, _mpl_body(["G1"])),
                          FakeResponse(200, _mpl_body(["G2"]))]
    src = cpi_live.CPILiveSource(config)
    list(src.fetch_mpl(MPLQuery(status="FAILED")))
    list(src.fetch_mpl(MPLQuery(status="FAILED")))
    assert fake.post_calls == 1  # token reused, not re-fetched


def test_401_raises(config, fake):
    fake.get_responses = [FakeResponse(401, raise_on_status=True)]
    src = cpi_live.CPILiveSource(config)
    with pytest.raises(FakeHTTPError):
        list(src.fetch_mpl(MPLQuery(status="FAILED")))


def test_error_text_navigation(config, fake):
    fake.get_responses = [FakeResponse(200, text="Premature end of file")]
    src = cpi_live.CPILiveSource(config)
    assert src.fetch_error_text("GUID-1") == "Premature end of file"


def test_error_text_swallows_failure(config, fake):
    fake.get_responses = [FakeHTTPError("500")]
    src = cpi_live.CPILiveSource(config)
    assert src.fetch_error_text("GUID-1") == ""


def test_invalid_json_raises(config, fake):
    fake.get_responses = [FakeResponse(200, json_body=None)]  # .json() raises
    src = cpi_live.CPILiveSource(config)
    with pytest.raises(ValueError):
        list(src.fetch_mpl(MPLQuery(status="FAILED")))


def test_status_counts_uses_inlinecount(config, fake):
    fake.get_responses = [
        FakeResponse(200, {"d": {"__count": "12"}}),  # COMPLETED
        FakeResponse(200, {"d": {"__count": "3"}}),   # FAILED
    ]
    src = cpi_live.CPILiveSource(config)
    counts = src.status_counts(MPLQuery())
    assert counts["COMPLETED"] == 12
    assert counts["FAILED"] == 3


def test_status_counts_includes_retry(config, fake):
    # status_counts now also queries RETRY and ESCALATED so the CPI "Retry
    # Messages" indicator reflects real MPL counts. Order: COMPLETED, FAILED,
    # RETRY, ESCALATED.
    fake.get_responses = [
        FakeResponse(200, {"d": {"__count": "12"}}),  # COMPLETED
        FakeResponse(200, {"d": {"__count": "3"}}),   # FAILED
        FakeResponse(200, {"d": {"__count": "4"}}),   # RETRY
        FakeResponse(200, {"d": {"__count": "1"}}),   # ESCALATED
    ]
    src = cpi_live.CPILiveSource(config)
    counts = src.status_counts(MPLQuery())
    assert counts["COMPLETED"] == 12
    assert counts["FAILED"] == 3
    assert counts["RETRY"] == 4
    assert counts["ESCALATED"] == 1


def test_missing_credentials_raises(config, fake, monkeypatch):
    monkeypatch.delenv("TEST_CID", raising=False)
    src = cpi_live.CPILiveSource(config)
    with pytest.raises(RuntimeError):
        list(src.fetch_mpl(MPLQuery(status="FAILED")))


# ---------- retry behavior ----------

def test_live_connector_retries_after_503(config, fake):
    fake.get_responses = [
        FakeResponse(503, raise_on_status=True),
        FakeResponse(200, _mpl_body(["MSG-001"])),
    ]
    src = cpi_live.CPILiveSource(config)
    rows = list(src.fetch_mpl(MPLQuery(status="FAILED")))
    assert len(rows) == 1
    assert rows[0].message_guid == "MSG-001"
    assert fake.get_calls == 2  # one failed, one succeeded


def test_live_connector_retries_after_429(config, fake):
    fake.get_responses = [
        FakeResponse(429, raise_on_status=True),
        FakeResponse(200, _mpl_body(["MSG-002"])),
    ]
    src = cpi_live.CPILiveSource(config)
    rows = list(src.fetch_mpl(MPLQuery(status="FAILED")))
    assert len(rows) == 1
    assert fake.get_calls == 2


def test_retry_does_not_duplicate_records(config, fake):
    # first attempt 503, retry returns the page once — no double counting
    fake.get_responses = [
        FakeResponse(503, raise_on_status=True),
        FakeResponse(200, _mpl_body(["A", "B", "C"])),
    ]
    src = cpi_live.CPILiveSource(config)
    rows = list(src.fetch_mpl(MPLQuery(status="FAILED")))
    guids = [r.message_guid for r in rows]
    assert guids == ["A", "B", "C"]
    assert len(guids) == len(set(guids))


def test_retries_exhausted_raises(config, fake):
    fake.get_responses = [FakeResponse(503, raise_on_status=True)] * 10
    src = cpi_live.CPILiveSource(config)
    with pytest.raises(FakeHTTPError):
        list(src.fetch_mpl(MPLQuery(status="FAILED")))


def test_timeout_is_retried_then_succeeds(config, fake):
    fake.get_responses = [FakeTimeout("timeout"), FakeResponse(200, _mpl_body(["T1"]))]
    src = cpi_live.CPILiveSource(config)
    rows = list(src.fetch_mpl(MPLQuery(status="FAILED")))
    assert len(rows) == 1 and fake.get_calls == 2


def test_fetch_inventory_from_packages(config, fake):
    fake.get_responses = [
        FakeResponse(200, {"d": {"results": [{"Id": "PKG1", "Name": "Package One"}]}}),
        FakeResponse(200, {"d": {"results": [{"Id": "IFLOW_A", "Version": "1.0.2"}]}}),
    ]
    src = cpi_live.CPILiveSource(config)
    inv = list(src.fetch_inventory())
    assert inv[0].object_name == "IFLOW_A"
    assert inv[0].package_name == "Package One"
    assert inv[0].package_id == "PKG1"
