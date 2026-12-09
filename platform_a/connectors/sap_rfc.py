"""S/4HANA live monitoring via the classic RFC layer (pyrfc) — no OData/Gateway.

This is the transport-free alternative to the Z-OData service: instead of a
custom Gateway service, we call standard remote-enabled function modules over
RFC and read the monitor base tables directly, producing the SAME canonical S4H
evidence records the rest of the platform already consumes.

Monitors and their source tables (all read via RFC_READ_TABLE by default):
    idoc_inbound / idoc_outbound  EDIDC   (IDoc control, filter by STATUS)
    sm58                          ARFCSSTATE (tRFC call state)
    qrfc                          TRFCQOUT + TRFCQIN (qRFC out/in queues)
    slg1                          BALHDR  (application log headers)

Everything is read-only. `pyrfc` (SAP NetWeaver RFC SDK) is imported lazily so
the platform still runs when it is not installed — the connector then simply
reports itself unavailable and the S4H card falls back to the local export.

Connection parameters come from the environment (never literal secrets here):
    SAP_S4H_RFC_ASHOST / SAP_S4H_RFC_SYSNR         (direct application server)
      or SAP_S4H_RFC_MSHOST / _MSSERV / _GROUP     (load-balanced logon)
      or SAP_S4H_RFC_DEST                          (saprfc.ini destination)
    SAP_S4H_RFC_CLIENT / SAP_S4H_RFC_USER / SAP_S4H_RFC_PASSWD
    SAP_S4H_RFC_READ_TABLE_FM  (default RFC_READ_TABLE; some systems use
                                a released Z-variant / /BODS/RFC_READ_TABLE)
    per-monitor table overrides: SAP_S4H_RFC_TBL_IDOC / _TRFC / _QOUT / _QIN / _SLG1
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import Optional

from .base import MPLQuery


# IDoc error statuses (inbound >= 50 domain, outbound < 50 domain)
_IDOC_INBOUND_ERR = ("51", "56", "61", "63", "65", "68")
_IDOC_OUTBOUND_ERR = ("02", "04", "05", "25", "26", "29")
_IDOC_ERR_ALL = _IDOC_INBOUND_ERR + _IDOC_OUTBOUND_ERR

# tRFC / qRFC states that mean "not delivered"
_TRFC_ERR_STATES = ("SYSFAIL", "CPICERR", "SYSLOAD")
_QRFC_ERR_STATES = ("SYSFAIL", "CPICERR", "STOP", "RETRY", "WAITING", "NOSEND")


def _env(*names: str, default: str = "") -> str:
    for n in names:
        v = os.environ.get(n)
        if v is not None and v.strip() != "":
            return v.strip()
    return default


def _sap_date(dt: Optional[datetime]) -> str:
    return dt.strftime("%Y%m%d") if dt else ""


def _combine_dt(datum: str, uzeit: str) -> str:
    """SAP DATS+TIMS ('20260704'+'073800') -> 'dd-mm-YYYY HH:MM:SS' (best effort)."""
    datum = (datum or "").strip()
    uzeit = (uzeit or "").strip().rjust(6, "0")[:6]
    if len(datum) == 8 and datum.isdigit():
        d = f"{datum[6:8]}-{datum[4:6]}-{datum[0:4]}"
        t = f"{uzeit[0:2]}:{uzeit[2:4]}:{uzeit[4:6]}" if uzeit.isdigit() else "00:00:00"
        return f"{d} {t}"
    return datum


class S4HRfcSource:
    """Read-only S/4HANA monitoring over RFC (pyrfc). Never raises to the caller
    from fetch_s4h_records — a missing table/FM or a dead connection just yields
    no rows so the caller can fall back to the local export."""

    def __init__(self, config=None):
        self.config = config
        self._conn = None

    # ----- availability & connection -------------------------------------
    @staticmethod
    def available() -> bool:
        try:
            import pyrfc  # noqa: F401
            return True
        except Exception:
            return False

    def _client(self) -> str:
        if self.config is not None and getattr(self.config, "client", ""):
            return self.config.client
        return _env("SAP_S4H_RFC_CLIENT", "SAP_S4H_CLIENT", default="100")

    def _conn_params(self) -> dict:
        p: dict[str, str] = {}
        dest = _env("SAP_S4H_RFC_DEST")
        if dest:
            p["dest"] = dest
            return p
        mshost = _env("SAP_S4H_RFC_MSHOST")
        if mshost:
            p.update(mshost=mshost, msserv=_env("SAP_S4H_RFC_MSSERV"),
                     group=_env("SAP_S4H_RFC_GROUP", default="PUBLIC"),
                     sysid=_env("SAP_S4H_RFC_SYSID", "SAP_S4H_SID"))
        else:
            p.update(ashost=_env("SAP_S4H_RFC_ASHOST"),
                     sysnr=_env("SAP_S4H_RFC_SYSNR", default="00"))
        p.update(client=self._client(),
                 user=_env("SAP_S4H_RFC_USER", "SAP_S4H_USERNAME"),
                 passwd=_env("SAP_S4H_RFC_PASSWD", "SAP_S4H_PASSWORD"))
        return {k: v for k, v in p.items() if v}

    def connect(self):
        """Open (or reuse) a pyrfc Connection. Subclasses/tests may override."""
        if self._conn is not None:
            return self._conn
        import pyrfc  # lazy; raises if SDK/module missing
        self._conn = pyrfc.Connection(**self._conn_params())
        return self._conn

    def _call(self, fm: str, **kwargs) -> dict:
        return self.connect().call(fm, **kwargs)

    # ----- RFC_READ_TABLE -------------------------------------------------
    def _read_table(self, table: str, fields: list[str],
                    where: Optional[list[str]] = None, top: int = 200) -> list[dict]:
        """Read `table` restricted to `fields`, parsing the fixed-width rows.
        `where` is a list of raw SQL-ish predicates already ANDed together."""
        fm = _env("SAP_S4H_RFC_READ_TABLE_FM", default="RFC_READ_TABLE")
        options = self._where_options(where or [])
        res = self._call(
            fm, QUERY_TABLE=table, DELIMITER="",
            ROWCOUNT=int(top or 200),
            OPTIONS=options,
            FIELDS=[{"FIELDNAME": f} for f in fields],
        )
        meta = res.get("FIELDS", []) or []
        rows = []
        for entry in res.get("DATA", []) or []:
            wa = entry.get("WA", "") if isinstance(entry, dict) else str(entry)
            row = {}
            for fdef in meta:
                try:
                    off = int(fdef["OFFSET"])
                    ln = int(fdef["LENGTH"])
                except (KeyError, ValueError, TypeError):
                    continue
                row[fdef.get("FIELDNAME", "")] = wa[off:off + ln].strip()
            rows.append(row)
        return rows

    @staticmethod
    def _where_options(clauses: list[str]) -> list[dict]:
        """RFC_READ_TABLE OPTIONS: each line <= 72 chars; predicates already
        joined by AND. We chunk long predicates on whitespace, keeping AND/OR at
        line starts so the WHERE stays valid."""
        text = " AND ".join(c for c in clauses if c)
        if not text:
            return []
        lines, cur = [], ""
        for tok in text.split(" "):
            if len(cur) + len(tok) + 1 > 72:
                lines.append(cur)
                cur = tok
            else:
                cur = f"{cur} {tok}".strip()
        if cur:
            lines.append(cur)
        return [{"TEXT": ln} for ln in lines]

    @staticmethod
    def _in_list(field: str, values) -> str:
        quoted = " OR ".join(f"{field} = '{v}'" for v in values)
        return f"( {quoted} )"

    # ----- per-monitor reads ---------------------------------------------
    def _idoc_records(self, since: Optional[datetime], top: int) -> list[dict]:
        table = _env("SAP_S4H_RFC_TBL_IDOC", default="EDIDC")
        where = [self._in_list("STATUS", _IDOC_ERR_ALL)]
        if since:
            where.append(f"CREDAT GE '{_sap_date(since)}'")
        out = []
        for r in self._read_table(table, ["MANDT", "DOCNUM", "STATUS", "DIRECT",
                                          "MESTYP", "IDOCTP", "CREDAT", "CRETIM",
                                          "SNDPRN", "RCVPRN"], where, top):
            st = r.get("STATUS", "")
            out.append({
                "source_platform": "S4H", "status": "FAILED", "tcode": "WE02",
                "idoc_status": st, "message_type": r.get("MESTYP", ""),
                "basic_type": r.get("IDOCTP", ""), "idoc_number": r.get("DOCNUM", ""),
                "client": r.get("MANDT", "") or self._client(),
                "LogStart": _combine_dt(r.get("CREDAT", ""), r.get("CRETIM", "")),
                "error_text": f"IDoc {r.get('DOCNUM','')} status {st}"
                              f" ({r.get('MESTYP','')})".strip(),
            })
        return out

    def _trfc_records(self, since: Optional[datetime], top: int) -> list[dict]:
        table = _env("SAP_S4H_RFC_TBL_TRFC", default="ARFCSSTATE")
        where = [self._in_list("ARFCSTATE", _TRFC_ERR_STATES)]
        if since:
            where.append(f"ARFCDATUM GE '{_sap_date(since)}'")
        out = []
        for r in self._read_table(table, ["MANDT", "ARFCDEST", "ARFCSTATE",
                                          "ARFCDATUM", "ARFCUZEIT", "FUNCNAME"],
                                  where, top):
            out.append({
                "source_platform": "S4H", "status": "FAILED", "tcode": "SM58",
                "rfc_dest": r.get("ARFCDEST", ""),
                "client": r.get("MANDT", "") or self._client(),
                "LogStart": _combine_dt(r.get("ARFCDATUM", ""), r.get("ARFCUZEIT", "")),
                "error_text": f"tRFC {r.get('ARFCSTATE','')} to {r.get('ARFCDEST','')}"
                              f" ({r.get('FUNCNAME','')})".strip(),
            })
        return out

    def _qrfc_records(self, since: Optional[datetime], top: int) -> list[dict]:
        out = []
        plan = (("SMQ1", _env("SAP_S4H_RFC_TBL_QOUT", default="TRFCQOUT")),
                ("SMQ2", _env("SAP_S4H_RFC_TBL_QIN", default="TRFCQIN")))
        for tcode, table in plan:
            where = [self._in_list("QSTATE", _QRFC_ERR_STATES)]
            if since:
                where.append(f"ARFCDATUM GE '{_sap_date(since)}'")
            for r in self._read_table(table, ["MANDT", "QNAME", "QSTATE", "ARFCDEST",
                                              "ARFCDATUM", "ARFCUZEIT"], where, top):
                out.append({
                    "source_platform": "S4H", "status": "FAILED", "tcode": tcode,
                    "qrfc": True, "queue_type": r.get("QNAME", ""),
                    "rfc_dest": r.get("ARFCDEST", ""),
                    "client": r.get("MANDT", "") or self._client(),
                    "LogStart": _combine_dt(r.get("ARFCDATUM", ""), r.get("ARFCUZEIT", "")),
                    "error_text": f"qRFC queue {r.get('QNAME','')} {r.get('QSTATE','')}".strip(),
                })
        return out

    def _slg1_records(self, since: Optional[datetime], top: int) -> list[dict]:
        table = _env("SAP_S4H_RFC_TBL_SLG1", default="BALHDR")
        where = []
        if since:
            where.append(f"ALDATE GE '{_sap_date(since)}'")
        # only problem logs: message-type A(bort)/E(rror) counters > 0 when present
        out = []
        for r in self._read_table(table, ["MANDANT", "LOGNUMBER", "OBJECT",
                                          "SUBOBJECT", "ALDATE", "ALTIME",
                                          "MSGCNTA", "MSGCNTE"], where, top):
            aborts = (r.get("MSGCNTA", "") or "0").lstrip("0") or "0"
            errs = (r.get("MSGCNTE", "") or "0").lstrip("0") or "0"
            if aborts == "0" and errs == "0":
                continue  # informational log, not an error
            obj = r.get("OBJECT", "")
            sub = r.get("SUBOBJECT", "")
            pre = "/".join(p for p in (obj, sub) if p)
            out.append({
                "source_platform": "S4H", "status": "FAILED", "tcode": "SLG1",
                "client": r.get("MANDANT", "") or self._client(),
                "LogStart": _combine_dt(r.get("ALDATE", ""), r.get("ALTIME", "")),
                "error_text": (f"SLG1 {pre}: {errs} error(s), {aborts} abort(s)"
                               if pre else f"SLG1 {errs} error(s)").strip(),
            })
        return out

    # ----- public API -----------------------------------------------------
    def _monitors(self) -> list[str]:
        raw = _env("SAP_S4H_MONITORS",
                   default="idoc_inbound,idoc_outbound,sm58,qrfc,slg1")
        return [m.strip().lower() for m in raw.split(",") if m.strip()]

    def fetch_s4h_records(self, query: Optional[MPLQuery] = None) -> list[dict]:
        query = query or MPLQuery()
        since = query.since
        top = int(query.top or 200)
        mons = set(self._monitors())
        out: list[dict] = []
        # idoc_inbound and idoc_outbound share one EDIDC read (deduped)
        readers = []
        if mons & {"idoc_inbound", "idoc_outbound"}:
            readers.append(self._idoc_records)
        if "sm58" in mons:
            readers.append(self._trfc_records)
        if "qrfc" in mons:
            readers.append(self._qrfc_records)
        if "slg1" in mons:
            readers.append(self._slg1_records)
        for reader in readers:
            try:
                out.extend(reader(since, top))
            except Exception:
                continue  # a missing table / auth issue on one monitor is non-fatal
        return out

    def ping(self) -> bool:
        """Reachability check via a released ping FM."""
        try:
            self._call("RFC_PING")
            return True
        except Exception:
            return False

    def close(self):
        try:
            if self._conn is not None:
                self._conn.close()
        except Exception:
            pass
        self._conn = None
