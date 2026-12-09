"""Live CPI connector against the MessageProcessingLogs OData v2 API.

Builds the same query shape documented by SAP:
  GET {base}/MessageProcessingLogs?$filter=Status eq 'FAILED' and
      LogStart gt datetime'YYYY-MM-DDThh:mm:ss'&$select=...&$top=N
  GET {base}/MessageProcessingLogs('<guid>')/ErrorInformation/$value
  GET {base}/IntegrationPackages  (inventory)

Network calls use `requests`. OAuth2 client-credentials token is fetched lazily
and cached until expiry. No secret literals appear in this file.
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Iterable, Optional

from .base import (
    CPIConnectionConfig, InterfaceInventoryRecord, KnowledgeSource,
    MPLQuery, MPLRecord,
)

try:
    import requests
except Exception:  # pragma: no cover - requests may be absent in some envs
    requests = None  # type: ignore


def _odata_datetime(dt: datetime) -> str:
    # CPI expects datetime'YYYY-MM-DDThh:mm:ss' with no timezone suffix
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def _build_filter(query: MPLQuery) -> Optional[str]:
    clauses: list[str] = []
    if query.status:
        clauses.append(f"Status eq '{query.status}'")
    if query.integration_flow_name:
        clauses.append(f"IntegrationFlowName eq '{query.integration_flow_name}'")
    if query.since:
        clauses.append(f"LogStart gt datetime'{_odata_datetime(query.since)}'")
    if query.until:
        clauses.append(f"LogEnd lt datetime'{_odata_datetime(query.until)}'")
    return " and ".join(clauses) if clauses else None


class CPILiveSource(KnowledgeSource):
    def __init__(self, config: CPIConnectionConfig):
        if requests is None:
            raise RuntimeError("requests library is required for CPILiveSource")
        self.config = config
        self._token: Optional[str] = None
        self._token_expiry: float = 0.0

    def _access_token(self) -> str:
        now = time.time()
        if self._token and now < self._token_expiry - 30:
            return self._token
        auth = self.config.auth
        data = {"grant_type": "client_credentials"}
        if auth.scope:
            data["scope"] = auth.scope
        resp = requests.post(
            auth.token_url,
            data=data,
            auth=(auth.client_id(), auth.client_secret()),
            timeout=self.config.timeout_seconds,
            verify=self.config.verify_tls,
        )
        resp.raise_for_status()
        payload = resp.json()
        self._token = payload["access_token"]
        self._token_expiry = now + int(payload.get("expires_in", 3600))
        return self._token

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._access_token()}", "Accept": "application/json"}

    def _get(self, path: str, params: Optional[dict] = None):
        url = f"{self.config.api_base_url.rstrip('/')}/{path.lstrip('/')}"
        attempts = self.config.max_retries + 1
        last_exc = None
        for attempt in range(attempts):
            try:
                resp = requests.get(
                    url, headers=self._headers(), params=params,
                    timeout=self.config.timeout_seconds, verify=self.config.verify_tls,
                )
            except Exception as exc:  # network/timeout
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

    def fetch_mpl(self, query: MPLQuery) -> Iterable[MPLRecord]:
        params = {
            "$select": ",".join(query.select_fields),
            "$top": str(query.top),
            "$format": "json",
        }
        flt = _build_filter(query)
        if flt:
            params["$filter"] = flt
        data = self._get("MessageProcessingLogs", params).json()
        rows = data.get("d", {}).get("results", []) if isinstance(data, dict) else []
        for row in rows:
            yield MPLRecord(
                message_guid=row.get("MessageGuid", ""),
                correlation_id=row.get("CorrelationId", ""),
                integration_flow_name=row.get("IntegrationFlowName", ""),
                status=row.get("Status", ""),
                log_start=row.get("LogStart", ""),
                log_end=row.get("LogEnd", ""),
                sender=row.get("Sender", ""),
                receiver=row.get("Receiver", ""),
                application_message_id=row.get("ApplicationMessageId", ""),
                integration_artifact=row.get("IntegrationArtifact", ""),
                log_level=row.get("LogLevel", ""),
                custom_status=row.get("CustomStatus", ""),
                transaction_id=row.get("TransactionId", ""),
            )

    def fetch_error_text(self, message_guid: str) -> str:
        path = f"MessageProcessingLogs('{message_guid}')/ErrorInformation/$value"
        try:
            return self._get(path).text.strip()
        except Exception:
            return ""

    def fetch_inventory(self) -> Iterable[InterfaceInventoryRecord]:
        data = self._get("IntegrationPackages", {"$format": "json"}).json()
        packages = data.get("d", {}).get("results", []) if isinstance(data, dict) else []
        for pkg in packages:
            pkg_id = pkg.get("Id", "")
            pkg_name = pkg.get("Name", pkg_id)
            artifacts = self._get(
                f"IntegrationPackages('{pkg_id}')/IntegrationDesigntimeArtifacts",
                {"$format": "json"},
            ).json()
            for art in artifacts.get("d", {}).get("results", []):
                yield InterfaceInventoryRecord(
                    object_name=art.get("Id", "").upper(),
                    integration_flow_id=art.get("Id", ""),
                    package_name=pkg_name,
                    package_id=pkg_id,
                    resolved_version=art.get("Version", "Active"),
                )

    def deployed_iflow_count(self) -> Optional[int]:
        """Real count of DEPLOYED integration runtime artifacts.

        Mirrors the CPI cockpit "Manage Integration Content" total (All). Uses
        $inlinecount so one lightweight call returns the exact number; falls back
        to counting Ids. Returns None on failure so the caller keeps its default.
        """
        try:
            data = self._get("IntegrationRuntimeArtifacts",
                             {"$format": "json", "$inlinecount": "allpages",
                              "$top": "0"}).json()
            d = data.get("d", {}) if isinstance(data, dict) else {}
            if d.get("__count") is not None:
                return int(d["__count"])
        except Exception:
            pass
        try:
            data = self._get("IntegrationRuntimeArtifacts",
                             {"$format": "json", "$select": "Id", "$top": "1000"}).json()
            d = data.get("d", {}) if isinstance(data, dict) else {}
            return len(d.get("results", []))
        except Exception:
            return None

    def status_counts(self, query: MPLQuery) -> dict[str, int]:
        counts: dict[str, int] = {}
        # RETRY / ESCALATED added so the CPI "Retry Messages" indicator reflects
        # real MPL counts (previously only COMPLETED/FAILED were queried).
        for status in ("COMPLETED", "FAILED", "RETRY", "ESCALATED"):
            q = MPLQuery(
                status=status, integration_flow_name=query.integration_flow_name,
                since=query.since, until=query.until, top=1,
            )
            params = {"$format": "json", "$inlinecount": "allpages", "$top": "1"}
            flt = _build_filter(q)
            if flt:
                params["$filter"] = flt
            data = self._get("MessageProcessingLogs", params).json()
            count = data.get("d", {}).get("__count", "0") if isinstance(data, dict) else "0"
            counts[status] = int(count)
        return counts
