"""Live read-only connectors for SAP PI/PO and SAP S/4HANA.

Both mirror the CPILiveSource contract (KnowledgeSource): read-only discovery,
secrets pulled from env, retries on 429/5xx, and a status_counts() used by the
monitoring tiles. Neither performs any mutation.

PI/PO  : HTTP Basic against the Adapter Engine / Message Monitoring endpoint.
S/4HANA: HTTP Basic against an OData monitoring service (ABAP dumps, tRFC/qRFC,
         IDoc status). The SID is carried in config.sap_sid.

When the live endpoint cannot be reached (network blocked, host down) the caller
is expected to fall back to a LocalMPLSource built from config.local_mpl_path.
These classes never fabricate counts: if a call fails they raise, and the
connection layer decides Live-vs-Local.
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Iterable, Optional

from .base import (
    InterfaceInventoryRecord, KnowledgeSource, MPLQuery, MPLRecord,
    PIPOConnectionConfig, S4HConnectionConfig,
)

try:
    import requests
except Exception:  # pragma: no cover
    requests = None  # type: ignore


class _BasicHttpSource(KnowledgeSource):
    """Shared HTTP Basic + retry plumbing for PI/PO and S/4HANA."""

    def __init__(self, config):
        if requests is None:
            raise RuntimeError("requests library is required for live SAP connectors")
        self.config = config

    def _auth(self):
        return (self.config.auth.username(), self.config.auth.password())

    def _get(self, path: str, params: Optional[dict] = None):
        base = self.config.api_base_url.rstrip("/")
        url = f"{base}/{path.lstrip('/')}" if path else base
        attempts = self.config.max_retries + 1
        last_exc = None
        for attempt in range(attempts):
            try:
                resp = requests.get(
                    url, auth=self._auth(), params=params,
                    headers={"Accept": "application/json"},
                    timeout=self.config.timeout_seconds, verify=self.config.verify_tls,
                )
            except Exception as exc:
                last_exc = exc
                if attempt + 1 < attempts:
                    self._sleep(attempt)
                    continue
                raise
            if resp.status_code in self.config.retry_statuses and attempt + 1 < attempts:
                self._sleep(attempt)
                continue
            resp.raise_for_status()
            return resp
        if last_exc:
            raise last_exc
        raise RuntimeError("request failed after retries")

    def _sleep(self, attempt: int) -> None:
        delay = self.config.backoff_seconds * (2 ** attempt)
        if delay > 0:
            import time as _t
            _t.sleep(delay)

    def ping(self) -> bool:
        """Read-only reachability check. Returns True if the base URL responds."""
        self._get("")
        return True


# Built-in getMessageList SOAP envelope (used when PIPO_MPL_LIST_TEMPLATE is
# absent). Placeholders are filled from the PIPO_MPL_FILTER_* / date env vars.
# AdapterFilter children are UNQUALIFIED (elementFormDefault=unqualified) and
# must appear in the schema's ALPHABETICAL order (archive, dateType, fromTime,
# nodeId, onlyFaultyMessages, retries, retryInterval, timesFailed, toTime,
# wasEdited) — the SAP deserializer validates the sequence strictly.
_DEFAULT_PIPO_LIST_TEMPLATE = (
    '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"'
    ' xmlns:urn="urn:AdapterMessageMonitoringVi">'
    '<soapenv:Header/><soapenv:Body><urn:getMessageList><urn:filter>'
    '<archive>{archive}</archive><dateType>{date_type}</dateType>'
    '<fromTime>{from_time}</fromTime><nodeId>{node_id}</nodeId>'
    '<onlyFaultyMessages>{only_faulty}</onlyFaultyMessages>'
    '<retries>{retries}</retries><retryInterval>{retry_interval}</retryInterval>'
    '<timesFailed>{times_failed}</timesFailed><toTime>{to_time}</toTime>'
    '<wasEdited>{was_edited}</wasEdited>'
    '</urn:filter><urn:maxMessages>{max_messages}</urn:maxMessages>'
    '</urn:getMessageList></soapenv:Body></soapenv:Envelope>'
)


class PIPOLiveSource(_BasicHttpSource):
    """Read-only SAP PI/PO Message Monitoring connector.

    PI/PO 7.50 AdapterMessageMonitoring is SOAP-first. When PIPO_MPL_ENDPOINT is
    configured (SAP_PIPO_MPL_MODE=soap / PIPO_MPL_SOURCE_MODE in {auto,live}) we
    POST a getMessageList SOAP envelope (template PIPO_MPL_LIST_TEMPLATE, else a
    built-in default) and parse the XML response. Otherwise we fall back to the
    legacy JSON/GET path. Either way the connection layer degrades to a local
    export if the call fails or returns nothing.
    """

    def __init__(self, config: PIPOConnectionConfig):
        super().__init__(config)

    @staticmethod
    def _rows_from_xml(text: str) -> list[dict]:
        """Extract message rows from a SOAP/XML getMessageList response.

        Tolerant by design: it scans for <...Status>/<...status> and the common
        message-id / interface elements regardless of namespace prefix.
        """
        import re as _re
        rows: list[dict] = []
        # PI/PO 7.50 getMessageListResponse wraps each message in an
        # <AdapterFrameworkData> element (ns urn:com.sap.aii.mdt.server.
        # adapterframework.ws). Older tenants use AdapterMessage /
        # MessageProcessingLog / messageList. We split on those boundaries and
        # read status / message key / interface regardless of ns prefix.
        blocks = _re.split(
            r"(?i)</?\w*:?(?:AdapterFrameworkData|AdapterMessage"
            r"|MessageProcessingLog|messageList)\b", text)
        for blk in blocks:
            # status may be a direct enum (<status>success</status>) or wrapped
            # in a typed value (<status><value>success</value></status>), as the
            # boolean AF fields (cancelable/editable) are.
            sm = (_re.search(r"(?i)<\w*:?status>\s*<\w*:?value>\s*([^<]+?)\s*</\w*:?value>", blk)
                  or _re.search(r"(?i)<\w*:?status>\s*([^<]+?)\s*</\w*:?status>", blk))
            mid = (_re.search(r"(?i)<\w*:?messageId>\s*([^<]+?)\s*</", blk) or
                   _re.search(r"(?i)<\w*:?messageGuid>\s*([^<]+?)\s*</", blk) or
                   _re.search(r"(?i)<\w*:?messageKey>\s*([^<]+?)\s*</", blk))
            # interface: the real SI name is wrapped (<receiverInterface><name>..),
            # fall back to receiverName / connectionName.
            itf = (_re.search(r"(?i)<\w*:?receiverInterface>\s*<\w*:?name>\s*([^<]+?)\s*</", blk) or
                   _re.search(r"(?i)<\w*:?senderInterface>\s*<\w*:?name>\s*([^<]+?)\s*</", blk) or
                   _re.search(r"(?i)<\w*:?receiverName>\s*([^<]+?)\s*</", blk) or
                   _re.search(r"(?i)<\w*:?interface\w*>\s*([^<]+?)\s*</", blk) or
                   _re.search(r"(?i)<\w*:?connectionName>\s*([^<]+?)\s*</", blk))
            ec = _re.search(r"(?i)<\w*:?errorCode>\s*([^<]+?)\s*</", blk)
            if not (sm or mid):
                continue
            rows.append({
                "status": sm.group(1).strip() if sm else "",
                "MessageGuid": mid.group(1).strip() if mid else "",
                "interface": itf.group(1).strip() if itf else "",
                "errorCode": ec.group(1).strip() if ec else "",
            })
        return rows

    def _project_root(self) -> str:
        import os
        return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    def _build_list_envelope(self, query: MPLQuery) -> str:
        """Fill the getMessageList template from PIPO_MPL_* env config."""
        import os
        from datetime import datetime, timezone, timedelta

        def _iso(dt: datetime) -> str:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")

        # Prefer the monitor's rolling window (e.g. last 24h) so the dashboard
        # reflects "last N hours"; fall back to the fixed PIPO_MPL_DATE_FROM/TO
        # only when the query carries no window.
        if query.since:
            from_time = _iso(query.since)
        else:
            from_time = (os.environ.get("PIPO_MPL_DATE_FROM", "").strip()
                         or _iso(datetime.now(timezone.utc) - timedelta(days=1)))
        if query.until:
            to_time = _iso(query.until)
        else:
            to_time = (os.environ.get("PIPO_MPL_DATE_TO", "").strip()
                       or _iso(datetime.now(timezone.utc)))
        subs = {
            "archive": os.environ.get("PIPO_MPL_FILTER_ARCHIVE", "false"),
            "date_type": os.environ.get("PIPO_MPL_FILTER_DATE_TYPE", "0"),
            "from_time": from_time, "to_time": to_time,
            "node_id": os.environ.get("PIPO_MPL_FILTER_NODE_ID", "0"),
            "only_faulty": os.environ.get("PIPO_MPL_FILTER_ONLY_FAULTY_MESSAGES", "false"),
            "retries": os.environ.get("PIPO_MPL_FILTER_RETRIES", "0"),
            "retry_interval": os.environ.get("PIPO_MPL_FILTER_RETRY_INTERVAL", "0"),
            "times_failed": os.environ.get("PIPO_MPL_FILTER_TIMES_FAILED", "0"),
            "was_edited": os.environ.get("PIPO_MPL_FILTER_WAS_EDITED", "false"),
            "max_messages": os.environ.get("PIPO_MPL_MAX_MESSAGES", "500"),
        }
        template = None
        tp = os.environ.get("PIPO_MPL_LIST_TEMPLATE", "").strip()
        if tp:
            rel = tp.lstrip("./").lstrip("/")
            for cand in (tp, os.path.join(self._project_root(), rel)):
                try:
                    if os.path.isfile(cand):
                        with open(cand, encoding="utf-8") as fh:
                            template = fh.read()
                        break
                except Exception:
                    pass
        if template is None:
            template = _DEFAULT_PIPO_LIST_TEMPLATE
        try:
            return template.format(**subs)
        except Exception:
            return _DEFAULT_PIPO_LIST_TEMPLATE.format(**subs)

    def _fetch_mpl_soap(self, query: MPLQuery) -> Iterable[MPLRecord]:
        """POST getMessageList and parse the XML response into MPLRecords."""
        import os
        endpoint = os.environ.get("PIPO_MPL_ENDPOINT", "").strip() or self.config.api_base_url
        action = os.environ.get("PIPO_MPL_LIST_SOAP_ACTION", "")
        envelope = self._build_list_envelope(query)
        headers = {"Content-Type": "text/xml; charset=utf-8",
                   "SOAPAction": f'"{action}"',
                   "Accept": "text/xml, application/soap+xml, */*",
                   "Accept-Encoding": "identity"}  # avoid gzip surprises
        resp = requests.post(endpoint, data=envelope.encode("utf-8"), auth=self._auth(),
                             headers=headers, timeout=self.config.timeout_seconds,
                             verify=self.config.verify_tls)
        # Read the whole body from bytes and decode explicitly (avoids any text
        # decoding / streaming surprise that could clip a large SOAP response).
        try:
            body = resp.content.decode("utf-8", errors="replace")
        except Exception:
            body = resp.text or ""
        parsed = self._rows_from_xml(body)
        if (os.environ.get("PIPO_MPL_DEBUG_DUMP", "").strip().lower()
                in ("1", "true", "yes", "on")):
            try:
                import re as _re
                dump = os.path.join(self._project_root(), "runs", "pipo_soap_debug.xml")
                os.makedirs(os.path.dirname(dump), exist_ok=True)

                def _snip(pattern: str) -> str:
                    m = _re.search(pattern, body, _re.I)
                    if not m:
                        return "(not found)"
                    i = m.start()
                    return body[max(0, i - 20):i + 220].replace("\n", " ")

                from collections import Counter as _Counter
                _dist = dict(_Counter(r.get("status", "") for r in parsed))
                _nerr = sum(1 for r in parsed if r.get("errorCode"))
                # Focused diagnostics FIRST so they survive an upload size clip.
                diag = (
                    f"HTTP {resp.status_code} | len(content)={len(resp.content)}\n"
                    f"PARSED_ROWS={len(parsed)}\n"
                    f"STATUS_DIST={_dist}\n"
                    f"WITH_ERRORCODE={_nerr}\n"
                    f"SAMPLE_ROWS={parsed[:3]}\n"
                )
                with open(dump, "w", encoding="utf-8") as fh:
                    fh.write(f"{diag}\n---\nREQUEST:\n{envelope}\n\nRESPONSE:\n{body}")
            except Exception:
                pass
        resp.raise_for_status()
        for row in parsed:
            yield MPLRecord(
                message_guid=row.get("MessageGuid", ""),
                integration_flow_name=row.get("interface", ""),
                status=row.get("status", ""),
                error_text=row.get("errorCode", ""),
                source_platform="PIPO",
                source_type="adapter",
            )

    def _read_rows(self, resp) -> list[dict]:
        # JSON first
        try:
            data = resp.json()
            if isinstance(data, dict):
                return data.get("messages", data.get("d", {}).get("results", [])) or []
            if isinstance(data, list):
                return data
        except Exception:
            pass
        # SOAP/XML fallback
        try:
            return self._rows_from_xml(resp.text or "")
        except Exception:
            return []

    def fetch_mpl(self, query: MPLQuery) -> Iterable[MPLRecord]:
        import os
        mode = (os.environ.get("SAP_PIPO_MPL_MODE", "")
                or os.environ.get("PIPO_MPL_SOURCE_MODE", "")).strip().lower()
        endpoint = os.environ.get("PIPO_MPL_ENDPOINT", "").strip()
        if endpoint and mode != "local" and ("soap" in mode or mode in ("auto", "live", "")):
            yield from self._fetch_mpl_soap(query)
            return
        # ---- legacy JSON/GET path (kept for non-SOAP tenants) ----
        params = {"format": "json", "max": str(query.top)}
        if query.status:
            params["status"] = query.status
        rows = self._read_rows(self._get("", params))
        for row in rows:
            yield MPLRecord(
                message_guid=row.get("messageId", row.get("MessageGuid", "")),
                integration_flow_name=row.get("interface", row.get("interface_name", "")),
                status=row.get("status", row.get("Status", "")),
                log_start=row.get("startTime", row.get("LogStart", "")),
                log_end=row.get("endTime", row.get("LogEnd", "")),
                sender=row.get("sender", ""),
                receiver=row.get("receiver", ""),
                error_text=row.get("errorText", row.get("error_text", "")),
                source_platform="PIPO",
                source_type="adapter",
            )

    def fetch_error_text(self, message_guid: str) -> str:
        try:
            return self._get(f"messages/{message_guid}/error").text.strip()
        except Exception:
            return ""

    def fetch_inventory(self) -> Iterable[InterfaceInventoryRecord]:
        # PI/PO exposes ESR interfaces/iFlows through a JSON inventory endpoint
        # when configured; otherwise nothing is discoverable (returns empty).
        import os
        ep = os.environ.get("SAP_PIPO_IFLOWS_ENDPOINT", "").strip()
        if not ep:
            return
        try:
            data = self._get(ep, {"$format": "json"}).json()
        except Exception:
            return
        rows = []
        if isinstance(data, dict):
            rows = data.get("d", {}).get("results", []) if "d" in data else data.get("results", data.get("iflows", []))
        for row in rows or []:
            name = row.get("Name") or row.get("name") or row.get("Id") or row.get("id") or ""
            yield InterfaceInventoryRecord(
                object_name=str(name).upper(),
                integration_flow_id=str(row.get("Id", row.get("id", name))),
                package_name=str(row.get("Package", row.get("package", "ESR"))),
                resolved_version=str(row.get("Version", row.get("version", "Active"))),
            )

    # PI/PO AdapterFramework message status vocabulary.
    _AF_SUCCESS = {"SUCCESS", "DELIVERED", "PROCESSED"}
    _AF_FAILED = {"SYSTEM_ERROR", "ERROR", "FAILED", "CANCELED", "CANCELLED",
                  "MESSAGE_EXPIRED", "MSG_EXPIRED"}
    # in-progress states; a real errorCode/timesFailed turns them into failures
    _AF_INPROGRESS = {"WAITING", "HOLDING", "DELIVERING", "TO_BE_DELIVERED",
                      "SCHEDULED", "NOT_DELIVERED"}

    @classmethod
    def _classify(cls, status: str) -> str:
        """Map an AF status to COMPLETED / FAILED / WAITING (or '' = ignore).

        WAITING (in-progress: waiting/scheduled/holding/…) is a distinct bucket —
        messages scheduled and awaiting transmission — not a failure, even when a
        retry errorCode is present. FAILED = hard errors only.
        """
        s = (status or "").upper()
        if s in cls._AF_SUCCESS:
            return "COMPLETED"
        if s in cls._AF_INPROGRESS:
            return "WAITING"
        if s in cls._AF_FAILED or "ERROR" in s or "FAIL" in s:
            return "FAILED"
        return ""

    def status_counts(self, query: MPLQuery) -> dict[str, int]:
        counts = {"COMPLETED": 0, "FAILED": 0, "WAITING": 0}
        for rec in self.fetch_mpl(MPLQuery(since=query.since, until=query.until, top=query.top)):
            b = self._classify(rec.status)
            if b:
                counts[b] += 1
        return counts

    def status_breakdown(self, query: MPLQuery) -> dict:
        """One live fetch → raw per-status distribution + classified counts +
        distinct interfaces. Feeds the "Last 24h MPL status breakdown" table, the
        tile counts (Success/Failed/Waiting) and the "Deployed Interfaces" card.
        """
        by_status: dict[str, int] = {}
        classified = {"COMPLETED": 0, "FAILED": 0, "WAITING": 0}
        ifaces: set[str] = set()
        total = 0
        for rec in self.fetch_mpl(MPLQuery(since=query.since, until=query.until, top=query.top)):
            total += 1
            s = (rec.status or "").upper() or "UNKNOWN"
            by_status[s] = by_status.get(s, 0) + 1
            b = self._classify(rec.status)
            if b:
                classified[b] += 1
            if rec.integration_flow_name:
                ifaces.add(rec.integration_flow_name)
        breakdown = sorted(
            [{"status": k, "count": v} for k, v in by_status.items()],
            key=lambda r: r["count"], reverse=True)
        return {"breakdown": breakdown, "distinct_interfaces": len(ifaces),
                "total": total, "completed": classified["COMPLETED"],
                "failed": classified["FAILED"], "waiting": classified["WAITING"]}


# --- S/4HANA Z-OData monitor mapping -------------------------------------------
#
# Standard S/4HANA does NOT expose IDoc-error / SM58 / qRFC / SLG1 / ST22 via
# public OData, so a small custom Z-OData service (ZQDKEP_S4H_MONITOR_SRV, see
# docs/S4H_LIVE_ODATA_CONTRACT.md) exposes one entity set per monitor. Each row
# is mapped to the SAME canonical S4H evidence dict the local export uses, so the
# existing normalizer + granular-metric tally classify live and local identically.

def _pick(row: dict, *keys, default: str = "") -> str:
    for k in keys:
        v = row.get(k)
        if v not in (None, ""):
            return str(v)
    return default


def _now_iso() -> str:
    """UTC ISO-8601 timestamp (used for per-set 'fetched_at')."""
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def _fmt_s4h_error(exc) -> str:
    """Human error label that surfaces the real HTTP status when present
    (e.g. 'HTTP 400 Bad Request'), else the exception type. Mirrors the AEM
    _fmt_http_error helper so the S/4HANA tile can show the real reason."""
    resp = getattr(exc, "response", None)
    code = getattr(resp, "status_code", None)
    if code:
        reason = (getattr(resp, "reason", "") or "").strip()
        return f"HTTP {code} {reason}".strip()
    return f"{type(exc).__name__}: {exc}"[:160]


def _http_status(exc) -> Optional[int]:
    resp = getattr(exc, "response", None)
    return getattr(resp, "status_code", None)


def _parse_odata_dt(val: str):
    """Best-effort parse of an OData v2 date into an aware datetime.

    Accepts '/Date(1690000000000)/' (epoch ms, optional +offset) and ISO-8601
    strings. Returns None when unparsable so the caller keeps the row rather than
    dropping evidence on a formatting quirk.
    """
    from datetime import datetime, timezone
    import re as _re
    if not val:
        return None
    s = str(val)
    m = _re.search(r"/Date\((-?\d+)", s)
    if m:
        try:
            return datetime.fromtimestamp(int(m.group(1)) / 1000.0, tz=timezone.utc)
        except Exception:
            return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _map_idoc(row: dict, client: str) -> dict:
    st = _pick(row, "Status", "IDocStatus", "STATUS")
    return {"source_platform": "S4H", "status": "FAILED", "tcode": "WE02",
            "idoc_status": st,
            "message_type": _pick(row, "MessageType", "MesType", "MESTYP"),
            "basic_type": _pick(row, "BasicType", "IDocType", "IDOCTP"),
            "idoc_number": _pick(row, "DocNum", "IDocNumber", "DOCNUM"),
            "client": client or _pick(row, "Client", "MANDT"),
            "LogStart": _pick(row, "CreatedAt", "Timestamp", "LogStart"),
            "error_text": _pick(row, "StatusText", "ErrorText", "Message") or f"IDoc status {st}"}


def _map_trfc(row: dict, client: str) -> dict:
    return {"source_platform": "S4H", "status": "FAILED", "tcode": "SM58",
            "rfc_dest": _pick(row, "Destination", "RfcDest", "ARFCDEST"),
            "client": client or _pick(row, "Client", "MANDT"),
            "LogStart": _pick(row, "CreatedAt", "Timestamp", "LogStart"),
            "error_text": _pick(row, "StatusText", "ErrorText", "Message",
                                default="tRFC entry failed")}


def _map_qrfc(row: dict, client: str) -> dict:
    direction = _pick(row, "Direction", "QueueDirection").lower()
    tcode = "SMQ2" if direction.startswith("in") else "SMQ1"
    return {"source_platform": "S4H", "status": "FAILED", "tcode": tcode, "qrfc": True,
            "queue_type": _pick(row, "QueueName", "Queue", "QNAME"),
            "client": client or _pick(row, "Client", "MANDT"),
            "LogStart": _pick(row, "CreatedAt", "Timestamp", "LogStart"),
            "error_text": _pick(row, "ErrorText", "StatusText", "Message",
                                default="qRFC queue stuck")}


def _map_slg1(row: dict, client: str) -> dict:
    obj = _pick(row, "Object", "OBJECT")
    sub = _pick(row, "SubObject", "SUBOBJECT")
    msg = _pick(row, "Message", "MessageText", "ErrorText")
    prefix = "/".join(p for p in (obj, sub) if p)
    return {"source_platform": "S4H", "status": "FAILED", "tcode": "SLG1",
            "client": client or _pick(row, "Client", "MANDT"),
            "LogStart": _pick(row, "CreatedAt", "Timestamp", "LogStart"),
            "error_text": (f"SLG1 {prefix}: {msg}" if prefix else f"SLG1 {msg}").strip()}


def _map_dump(row: dict, client: str) -> dict:
    return {"source_platform": "S4H", "status": "FAILED", "tcode": "ST22",
            "dump_id": _pick(row, "DumpId", "ID", "SNAPID"),
            "abap_program": _pick(row, "AbapProgram", "Program", "ABAPPROG"),
            "client": client or _pick(row, "Client", "MANDT"),
            "LogStart": _pick(row, "CreatedAt", "Timestamp", "LogStart"),
            "error_text": _pick(row, "ShortText", "ErrorText", "Message",
                                default="ABAP short dump")}


def _map_upd(row: dict, client: str) -> dict:
    return {"source_platform": "S4H", "status": "FAILED", "tcode": "SM13",
            "client": client or _pick(row, "Client", "MANDT"),
            "LogStart": _pick(row, "CreatedAt", "Timestamp", "LogStart"),
            "error_text": _pick(row, "ErrorText", "Message", default="update task terminated")}


# monitor key -> (entity-set env override, default entity set, mapper)
_S4H_ENTITY_PLAN = {
    "idoc_inbound":  ("SAP_S4H_ES_IDOC", "IDocErrorSet", _map_idoc),
    "idoc_outbound": ("SAP_S4H_ES_IDOC", "IDocErrorSet", _map_idoc),
    "sm58":          ("SAP_S4H_ES_TRFC", "TRFCErrorSet", _map_trfc),
    "qrfc":          ("SAP_S4H_ES_QRFC", "QRFCErrorSet", _map_qrfc),
    "slg1":          ("SAP_S4H_ES_SLG1", "AppLogErrorSet", _map_slg1),
    "st22":          ("SAP_S4H_ES_DUMP", "ShortDumpSet", _map_dump),
    "sm13":          ("SAP_S4H_ES_UPD",  "UpdateTerminationSet", _map_upd),
}


class S4HLiveSource(_BasicHttpSource):
    """Read-only SAP S/4HANA monitoring connector via a Z-OData service.

    Queries one entity set per configured monitor (SAP_S4H_MONITORS) and maps
    each row to the canonical S4H evidence dict. Read-only; never raises to the
    caller (a missing/unreachable monitor simply contributes no rows).
    """

    def __init__(self, config: S4HConnectionConfig):
        super().__init__(config)
        # Per-entity-set diagnostics from the most recent fetch_s4h_records() call.
        # A single failing monitor records its status here (and contributes no
        # rows) instead of poisoning the global tile — the dashboard reads this to
        # show a soft per-card 'degraded' signal. Never raised to the caller.
        self.set_status: list[dict] = []
        self.last_fetch_at: Optional[str] = None
        # Real HTTP reason from the last fetch_inventory() call (read by the
        # inventory exporter to show an honest badge instead of a generic
        # "system unavailable"). None = last call did not error.
        self.inventory_error: Optional[str] = None

    def _params(self, extra: Optional[dict] = None) -> dict:
        params = {"$format": "json"}
        if self.config.client:
            params["sap-client"] = self.config.client
        if extra:
            params.update(extra)
        return params

    def _odata_service(self) -> str:
        return (os.environ.get("SAP_S4H_ODATA_SERVICE", "").strip()
                or "/sap/opu/odata/sap/ZQDKEP_S4H_MONITOR_SRV")

    def _monitors(self) -> list[str]:
        raw = os.environ.get("SAP_S4H_MONITORS",
                             "idoc_inbound,idoc_outbound,sm58,qrfc,slg1")
        return [m.strip().lower() for m in raw.split(",") if m.strip()]

    def fetch_s4h_records(self, query: Optional[MPLQuery] = None) -> list[dict]:
        """Read each configured monitor's entity set and return canonical S4H
        evidence dicts (same shape as the local export).

        Design notes (why this shape):
        * The Z-OData entity sets are ``sap:pageable="false"`` and the ABAP DPC
          does NOT implement server-side ``$filter``/``$top``. Sending those
          options makes the Gateway reject the request (intermittent HTTP 400/501
          — the "HTTPError" badge). So we request ONLY ``$format=json`` (+
          ``sap-client``). Any windowing is applied CLIENT-SIDE and stays OFF by
          default so the displayed counts are unchanged.
        * Per-set isolation: each monitor is fetched independently. A failing set
          records its status in ``self.set_status`` and contributes no rows, but
          never raises and never blanks the other sets. Successful sets record
          count/latency/fetched_at for the soft per-card 'degraded' UI signal.
        """
        import time as _t
        query = query or MPLQuery()
        svc = self._odata_service().rstrip("/")
        self.set_status = []
        self.last_fetch_at = _now_iso()
        # Safety ceiling per set (the DPC returns the full result set because it is
        # non-pageable). Generous by default so real volumes (e.g. 359 IDocs) are
        # unaffected; guards only against a pathological table.
        try:
            ceiling = int(os.environ.get("SAP_S4H_MAX_ROWS", "5000") or 5000)
        except Exception:
            ceiling = 5000
        # Optional client-side lookback (default OFF to preserve current counts,
        # since the DPC itself applies no date bound). Turn on with
        # SAP_S4H_CLIENT_LOOKBACK=1 once the ABAP methods carry a date window.
        client_lookback = (os.environ.get("SAP_S4H_CLIENT_LOOKBACK", "").strip().lower()
                           in ("1", "true", "yes", "on"))
        # distinct entity sets for the configured monitors (idoc_in/out share one)
        plan, seen = [], set()
        for key in self._monitors():
            spec = _S4H_ENTITY_PLAN.get(key)
            if not spec:
                continue
            es = os.environ.get(spec[0], "").strip() or spec[1]
            if es in seen:
                continue
            seen.add(es)
            plan.append((key, es, spec[2]))
        out: list[dict] = []
        for key, es, mapper in plan:
            t0 = _t.monotonic()
            # No $top / $filter — the DPC is non-pageable and ignores/rejects them.
            try:
                data = self._get(f"{svc}/{es}", self._params()).json()
            except Exception as exc:
                self.set_status.append({
                    "monitor": key, "entity_set": es, "status": "ERROR",
                    "http": _http_status(exc), "error": _fmt_s4h_error(exc),
                    "count": 0, "ms": int((_t.monotonic() - t0) * 1000),
                    "fetched_at": None})
                continue  # isolate: this set fails alone, others keep going
            if isinstance(data, dict):
                rows = data.get("d", {}).get("results", []) or data.get("results", []) or []
            elif isinstance(data, list):
                rows = data
            else:
                rows = []
            mapped = 0
            for row in rows:
                if client_lookback and query.since is not None:
                    ts = _parse_odata_dt(_pick(row, "CreatedAt", "Timestamp", "LogStart"))
                    if ts is not None:
                        if ts < query.since:
                            continue
                        if query.until is not None and ts > query.until:
                            continue
                try:
                    rec = mapper(row, self.config.client or "")
                except Exception:
                    continue
                if rec:
                    out.append(rec)
                    mapped += 1
                    if mapped >= ceiling:
                        break
            self.set_status.append({
                "monitor": key, "entity_set": es, "status": "OK", "http": 200,
                "error": None, "count": mapped,
                "ms": int((_t.monotonic() - t0) * 1000),
                "fetched_at": self.last_fetch_at})
        return out

    def fetch_mpl(self, query: MPLQuery) -> Iterable[MPLRecord]:
        for rec in self.fetch_s4h_records(query):
            yield MPLRecord(
                message_guid=rec.get("idoc_number") or rec.get("dump_id") or "",
                integration_flow_name=rec.get("tcode", ""),
                status=rec.get("status", "FAILED"),
                log_start=rec.get("LogStart", ""),
                error_text=rec.get("error_text", ""),
                source_platform="S4H",
                source_type="transaction",
            )

    def fetch_error_text(self, message_guid: str) -> str:
        return ""

    def _inventory_endpoint(self) -> str:
        """Where to read the environment inventory from.

        Default = the STANDARD SAP Gateway service catalog, which lists every
        activated OData service on the system (a real "what services exist here"
        inventory) and needs no custom Z development. Override with
        SAP_S4H_INVENTORY_ENDPOINT (full path) or SAP_S4H_CATALOG_PATH.
        """
        ep = os.environ.get("SAP_S4H_INVENTORY_ENDPOINT", "").strip()
        if ep:
            return ep
        return (os.environ.get("SAP_S4H_CATALOG_PATH", "").strip()
                or "/sap/opu/odata/IWFND/CATALOGSERVICE;v=2/ServiceCollection")

    def fetch_inventory(self) -> Iterable[InterfaceInventoryRecord]:
        """Read the system's environment inventory (default: Gateway catalog).

        On failure the real HTTP reason is stored in ``self.inventory_error``
        (read by the exporter for an honest badge) and nothing is yielded — never
        raises to the caller. Parses the Gateway catalog ``ServiceCollection``
        shape (TechnicalServiceName/…) first, then a generic Name/Id shape so a
        custom SAP_S4H_INVENTORY_ENDPOINT still works.
        """
        self.inventory_error = None
        ep = self._inventory_endpoint()
        try:
            data = self._get(ep, self._params()).json()
        except Exception as exc:
            self.inventory_error = _fmt_s4h_error(exc)
            return
        rows = []
        if isinstance(data, dict):
            rows = (data.get("d", {}).get("results", []) if "d" in data
                    else data.get("results", data.get("objects", []))) or []
        elif isinstance(data, list):
            rows = data
        for row in rows:
            if not isinstance(row, dict):
                continue
            # Gateway catalog fields first, then a generic fallback chain.
            name = (row.get("TechnicalServiceName") or row.get("Name") or row.get("name")
                    or row.get("ID") or row.get("Id") or row.get("id") or "")
            svc_id = (row.get("ID") or row.get("Id") or row.get("id")
                      or row.get("TechnicalServiceName") or name)
            version = (row.get("TechnicalServiceVersion") or row.get("Version")
                       or row.get("version") or "Active")
            pkg = (row.get("Type") or row.get("type") or row.get("Author")
                   or "S4H_SERVICE")
            yield InterfaceInventoryRecord(
                object_name=str(name).upper(),
                integration_flow_id=str(svc_id),
                package_name=str(pkg),
                resolved_version=str(version),
            )

    def status_counts(self, query: MPLQuery) -> dict[str, int]:
        counts = {"COMPLETED": 0, "FAILED": 0}
        for rec in self.fetch_mpl(MPLQuery(since=query.since, until=query.until, top=query.top)):
            s = (rec.status or "").upper()
            if s in ("ERROR", "FAILED"):
                counts["FAILED"] += 1
            else:
                counts["COMPLETED"] += 1
        return counts
