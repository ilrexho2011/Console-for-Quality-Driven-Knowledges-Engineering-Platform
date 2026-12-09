"""S4H live monitoring over the classic RFC layer (pyrfc).

Verifies that S4HRfcSource reads the monitor tables via RFC_READ_TABLE, parses
the fixed-width rows, maps them to canonical S4H evidence dicts, and that those
records classify into the five operator tiles.

No SAP / no pyrfc needed: a FakeConnection returns canned RFC_READ_TABLE
payloads (FIELDS metadata + fixed-width DATA rows) per queried table.
"""
import pytest

from platform_a.connectors.base import MPLQuery
from platform_a.connectors.sap_rfc import S4HRfcSource
from platform_a.connectors.connections import _tally_s4h_records


def _fields(*specs):
    """specs = (name, length); build FIELDS meta with computed offsets."""
    out, off = [], 0
    for name, ln in specs:
        out.append({"FIELDNAME": name, "OFFSET": str(off), "LENGTH": str(ln)})
        off += ln
    return out


def _row(specs, values):
    """Build one fixed-width WA string from (name,length) specs + value dict."""
    wa = ""
    for name, ln in specs:
        wa += str(values.get(name, "")).ljust(ln)[:ln]
    return {"WA": wa}


# --- table layouts (name, width) the source asks for ------------------------
_EDIDC = [("MANDT", 3), ("DOCNUM", 16), ("STATUS", 2), ("DIRECT", 1),
          ("MESTYP", 30), ("IDOCTP", 30), ("CREDAT", 8), ("CRETIM", 6),
          ("SNDPRN", 10), ("RCVPRN", 10)]
_ARFC = [("MANDT", 3), ("ARFCDEST", 32), ("ARFCSTATE", 12), ("ARFCDATUM", 8),
         ("ARFCUZEIT", 6), ("FUNCNAME", 30)]
_QOUT = [("MANDT", 3), ("QNAME", 24), ("QSTATE", 12), ("ARFCDEST", 32),
         ("ARFCDATUM", 8), ("ARFCUZEIT", 6)]
_BALHDR = [("MANDANT", 3), ("LOGNUMBER", 20), ("OBJECT", 20), ("SUBOBJECT", 20),
           ("ALDATE", 8), ("ALTIME", 6), ("MSGCNTA", 6), ("MSGCNTE", 6)]

_TABLES = {
    "EDIDC": (_EDIDC, [
        {"MANDT": "100", "DOCNUM": "451001", "STATUS": "51", "DIRECT": "2",
         "MESTYP": "ORDERS", "IDOCTP": "ORDERS05", "CREDAT": "20260712", "CRETIM": "083415"},
        {"MANDT": "100", "DOCNUM": "402009", "STATUS": "02", "DIRECT": "1",
         "MESTYP": "INVOIC", "IDOCTP": "INVOIC02", "CREDAT": "20260712", "CRETIM": "090000"},
    ]),
    "ARFCSSTATE": (_ARFC, [
        {"MANDT": "100", "ARFCDEST": "RCV_SYS", "ARFCSTATE": "SYSFAIL",
         "ARFCDATUM": "20260712", "ARFCUZEIT": "101500", "FUNCNAME": "IDOC_INBOUND_ASYNC"},
    ]),
    "TRFCQOUT": (_QOUT, [
        {"MANDT": "100", "QNAME": "ORDERS_Q", "QSTATE": "SYSFAIL",
         "ARFCDEST": "RCV_SYS", "ARFCDATUM": "20260712", "ARFCUZEIT": "102000"},
    ]),
    "TRFCQIN": (_QOUT, []),  # no inbound queue errors
    "BALHDR": (_BALHDR, [
        {"MANDANT": "100", "LOGNUMBER": "0001", "OBJECT": "BD", "SUBOBJECT": "IDOC",
         "ALDATE": "20260712", "ALTIME": "103000", "MSGCNTA": "000000", "MSGCNTE": "000002"},
        {"MANDANT": "100", "LOGNUMBER": "0002", "OBJECT": "WORKFLOW", "SUBOBJECT": "",
         "ALDATE": "20260712", "ALTIME": "104000", "MSGCNTA": "000000", "MSGCNTE": "000000"},  # info only
    ]),
}


class _FakeConnection:
    def call(self, fm, **kw):
        if fm == "RFC_PING":
            return {}
        assert fm == "RFC_READ_TABLE"
        table = kw["QUERY_TABLE"]
        specs, rows = _TABLES.get(table, ([], []))
        want = [f["FIELDNAME"] for f in kw.get("FIELDS", [])]
        # emulate the server: only return the requested fields, in table order
        use = [(n, ln) for (n, ln) in specs if n in want]
        return {"FIELDS": _fields(*use), "DATA": [_row(use, r) for r in rows]}

    def close(self):
        pass


class _RfcMock(S4HRfcSource):
    def connect(self):
        if self._conn is None:
            self._conn = _FakeConnection()
        return self._conn

    @staticmethod
    def available():
        return True


@pytest.fixture
def src(monkeypatch):
    monkeypatch.setenv("SAP_S4H_MONITORS", "idoc_inbound,idoc_outbound,sm58,qrfc,slg1")
    return _RfcMock()


def test_reads_every_monitor_to_canonical(src):
    recs = src.fetch_s4h_records(MPLQuery(top=50))
    # 2 IDoc + 1 tRFC + 1 qRFC(out) + 1 SLG1(error) = 5 (the info-only SLG1 row dropped)
    assert len(recs) == 5
    assert all(r["source_platform"] == "S4H" and r["status"] == "FAILED" for r in recs)
    assert sorted(r["tcode"] for r in recs) == ["SLG1", "SM58", "SMQ1", "WE02", "WE02"]


def test_timestamp_formatted(src):
    recs = src.fetch_s4h_records(MPLQuery(top=50))
    idoc = next(r for r in recs if r["tcode"] == "WE02")
    assert idoc["LogStart"] == "12-07-2026 08:34:15"


def test_records_classify_into_five_tiles(src):
    recs = src.fetch_s4h_records(MPLQuery(top=50))
    tiles = _tally_s4h_records(recs)
    assert tiles["idoc_inbound_err"] == 1
    assert tiles["idoc_outbound_err"] == 1
    assert tiles["sm58_failed"] == 1
    assert tiles["qrfc_stuck"] == 1
    assert tiles["slg1_errors"] == 1
    assert tiles["evidence_total"] == 5


def test_informational_slg1_dropped(src):
    recs = src.fetch_s4h_records(MPLQuery(top=50))
    slg1 = [r for r in recs if r["tcode"] == "SLG1"]
    assert len(slg1) == 1  # only the MSGCNTE>0 header, the info-only one is skipped
    assert "error(s)" in slg1[0]["error_text"]


def test_read_table_failure_is_non_fatal(monkeypatch):
    class _Boom(_RfcMock):
        def _read_table(self, *a, **k):
            raise RuntimeError("S_TABU_DIS missing")
    monkeypatch.setenv("SAP_S4H_MONITORS", "idoc_inbound,sm58")
    assert _Boom().fetch_s4h_records(MPLQuery(top=50)) == []


def test_where_options_chunks_to_72_chars():
    long_clause = S4HRfcSource._in_list("STATUS",
                                        ["51", "56", "61", "63", "65", "68",
                                         "02", "04", "05", "25", "26", "29"])
    opts = S4HRfcSource._where_options([long_clause, "CREDAT GE '20260712'"])
    assert all(len(o["TEXT"]) <= 72 for o in opts)
    joined = " ".join(o["TEXT"] for o in opts)
    assert "STATUS = '51'" in joined and "CREDAT GE '20260712'" in joined
