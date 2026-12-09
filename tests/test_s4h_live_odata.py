"""S4H live Z-OData monitoring source.

Verifies that S4HLiveSource reads one entity set per configured monitor,
maps each OData row to a canonical S4H evidence dict, and that those records
classify into the five operator tiles (IDoc inbound/outbound, SM58, qRFC, SLG1).

No network: `_get` is overridden to return canned per-entity-set OData rows.
"""
import os

import pytest

from platform_a.connectors.base import (
    MPLQuery, S4HConnectionConfig, BasicAuthCredentials,
)
from platform_a.connectors.sap_live import S4HLiveSource
from platform_a.connectors.connections import _tally_s4h_records


# canned OData payloads keyed by entity set (as returned by the Z-OData service)
_ODATA = {
    "IDocErrorSet": {"d": {"results": [
        {"Status": "51", "DocNum": "451001", "MessageType": "ORDERS",
         "BasicType": "ORDERS05", "StatusText": "inbound application error",
         "CreatedAt": "/Date(1782981255089)/"},
        {"Status": "02", "DocNum": "402009", "MessageType": "INVOIC",
         "BasicType": "INVOIC02", "StatusText": "outbound port error",
         "CreatedAt": "/Date(1782981255089)/"},
    ]}},
    "TRFCErrorSet": {"d": {"results": [
        {"Destination": "RCV_SYS", "StatusText": "SYSFAIL",
         "CreatedAt": "/Date(1783150680820)/"},
    ]}},
    "QRFCErrorSet": {"d": {"results": [
        {"QueueName": "ORDERS_Q", "Direction": "outbound",
         "ErrorText": "queue stopped", "CreatedAt": "/Date(1783150680820)/"},
    ]}},
    "AppLogErrorSet": {"d": {"results": [
        {"Object": "BD", "SubObject": "IDOC", "Message": "application log error",
         "CreatedAt": "/Date(1783150680820)/"},
    ]}},
}


class _FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _MockS4H(S4HLiveSource):
    """S4HLiveSource with the HTTP layer replaced by canned OData rows."""

    def _get(self, path, params=None):
        es = path.rstrip("/").rsplit("/", 1)[-1]
        return _FakeResp(_ODATA.get(es, {"d": {"results": []}}))


@pytest.fixture
def src():
    cfg = S4HConnectionConfig(
        system_id="S4H-RCMO", customer_id="RCMO", sap_sid="S4D",
        api_base_url="https://s4h.example",
        auth=BasicAuthCredentials(username_env="SAP_S4H_USERNAME",
                                  password_env="SAP_S4H_PASSWORD"),
        client="100",
    )
    return _MockS4H(cfg)


def test_fetch_maps_every_monitor_to_canonical(src, monkeypatch):
    monkeypatch.setenv("SAP_S4H_MONITORS",
                       "idoc_inbound,idoc_outbound,sm58,qrfc,slg1")
    records = src.fetch_s4h_records(MPLQuery(top=50))
    # 2 IDoc + 1 SM58 + 1 qRFC + 1 SLG1 = 5 (idoc in/out share one entity set,
    # deduped, so IDocErrorSet is read once and yields both rows)
    assert len(records) == 5
    assert all(r["source_platform"] == "S4H" for r in records)
    assert all(r["status"] == "FAILED" for r in records)
    tcodes = sorted(r["tcode"] for r in records)
    assert tcodes == ["SLG1", "SM58", "SMQ1", "WE02", "WE02"]


def test_records_classify_into_five_tiles(src, monkeypatch):
    monkeypatch.setenv("SAP_S4H_MONITORS",
                       "idoc_inbound,idoc_outbound,sm58,qrfc,slg1")
    records = src.fetch_s4h_records(MPLQuery(top=50))
    tiles = _tally_s4h_records(records)
    assert tiles["idoc_inbound_err"] == 1
    assert tiles["idoc_outbound_err"] == 1
    assert tiles["sm58_failed"] == 1
    assert tiles["qrfc_stuck"] == 1
    assert tiles["slg1_errors"] == 1
    assert tiles["evidence_total"] == 5


def test_unreachable_entity_set_contributes_nothing(src, monkeypatch):
    monkeypatch.setenv("SAP_S4H_MONITORS", "idoc_inbound,sm58")

    def _boom(path, params=None):
        raise RuntimeError("network down")

    monkeypatch.setattr(src, "_get", _boom)
    # never raises to the caller; a dead service simply yields no rows
    assert src.fetch_s4h_records(MPLQuery(top=50)) == []


def test_slg1_not_misclassified_as_idoc(src, monkeypatch):
    """SLG1 log text may contain 'IDOC' (subobject); it must still tile as SLG1."""
    monkeypatch.setenv("SAP_S4H_MONITORS", "slg1")
    records = src.fetch_s4h_records(MPLQuery(top=50))
    assert len(records) == 1
    assert "IDOC" in records[0]["error_text"].upper()
    tiles = _tally_s4h_records(records)
    assert tiles["slg1_errors"] == 1
    assert tiles["idoc_inbound_err"] == 0
    assert tiles["idoc_outbound_err"] == 0
