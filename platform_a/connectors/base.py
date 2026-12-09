"""Connector contracts for Component 1 (real data pull from CPI / PI-PO).

Security discipline:
- Secrets are never hardcoded. They are read from environment variables or a
  secret store. Config objects carry only references, never literal secrets in
  source.
- Discovery (read) is separated from any mutation. These connectors are
  read-only.
- Live MPL extraction is a controlled action; the caller selects Live vs Local.
"""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Iterable, Optional


class SourceMode(str, Enum):
    LIVE_MPL = "live_mpl"
    LOCAL_MPL = "local_mpl"


class SystemType(str, Enum):
    CPI = "cpi"
    PIPO = "pipo"
    S4 = "s4"


@dataclass
class OAuthClientCredentials:
    """OAuth2 client-credentials reference. Secret comes from env, not source."""

    token_url: str
    client_id_env: str            # name of env var holding client id
    client_secret_env: str        # name of env var holding client secret
    scope: Optional[str] = None

    def client_id(self) -> str:
        value = os.environ.get(self.client_id_env, "")
        if not value:
            raise RuntimeError(f"missing env var {self.client_id_env} for OAuth client id")
        return value

    def client_secret(self) -> str:
        value = os.environ.get(self.client_secret_env, "")
        if not value:
            raise RuntimeError(f"missing env var {self.client_secret_env} for OAuth client secret")
        return value


@dataclass
class CPIConnectionConfig:
    """Connection config for one CPI tenant. No literal secrets here."""

    system_id: str                # e.g. CPI-RCMO
    customer_id: str              # e.g. RCMO
    sap_sid: str                  # e.g. CPI
    api_base_url: str             # e.g. https://tenant.it-cpi001.cfapps.eu10.hana.ondemand.com/api/v1
    auth: OAuthClientCredentials
    environment: str = "demo"
    verify_tls: bool = True
    timeout_seconds: int = 60
    max_retries: int = 3
    retry_statuses: tuple = (429, 500, 502, 503, 504)
    backoff_seconds: float = 0.0  # 0 in tests; set >0 in production


@dataclass
class BasicAuthCredentials:
    """HTTP Basic auth reference. Secret comes from env, not source."""

    username_env: str
    password_env: str

    def username(self) -> str:
        value = os.environ.get(self.username_env, "")
        if not value:
            raise RuntimeError(f"missing env var {self.username_env} for Basic auth username")
        return value

    def password(self) -> str:
        value = os.environ.get(self.password_env, "")
        if not value:
            raise RuntimeError(f"missing env var {self.password_env} for Basic auth password")
        return value


@dataclass
class PIPOConnectionConfig:
    """Connection config for one SAP PI/PO system. No literal secrets here."""

    system_id: str                # e.g. PIPO-RCMO
    customer_id: str              # e.g. RCMO
    sap_sid: str                  # e.g. PIPO
    api_base_url: str             # Adapter Engine / Message Monitoring base URL
    auth: BasicAuthCredentials
    environment: str = "demo"
    verify_tls: bool = True
    timeout_seconds: int = 60
    max_retries: int = 3
    retry_statuses: tuple = (429, 500, 502, 503, 504)
    backoff_seconds: float = 0.0
    local_mpl_path: str = ""      # offline fallback export


@dataclass
class S4HConnectionConfig:
    """Connection config for one SAP S/4HANA system. No literal secrets here."""

    system_id: str                # e.g. S4H-RCMO
    customer_id: str              # e.g. RCMO
    sap_sid: str                  # the real SID, e.g. S4D / S4P
    api_base_url: str             # OData monitoring service base URL
    auth: BasicAuthCredentials
    client: str = ""              # SAP client (mandant), e.g. 100
    environment: str = "demo"
    verify_tls: bool = True
    timeout_seconds: int = 60
    max_retries: int = 3
    retry_statuses: tuple = (429, 500, 502, 503, 504)
    backoff_seconds: float = 0.0
    local_mpl_path: str = ""      # offline fallback export


@dataclass
class MPLRecord:
    """One Message Processing Log entry, mapped from the CPI OData response.

    Field names mirror the CPI MessageProcessingLogs entity so nothing is
    fabricated; error_text comes from the ErrorInformation navigation.
    """

    message_guid: str
    correlation_id: str = ""
    integration_flow_name: str = ""
    status: str = ""              # COMPLETED | FAILED | RETRY | ...
    log_start: str = ""
    log_end: str = ""
    sender: str = ""
    receiver: str = ""
    application_message_id: str = ""
    integration_artifact: str = ""
    log_level: str = ""
    custom_status: str = ""
    transaction_id: str = ""
    error_text: str = ""
    source_platform: str = "CPI"   # CPI | PIPO | APIM | AEM
    source_type: str = "iflow"     # iflow | adapter | api_proxy | event_broker

    def evidence_line(self) -> str:
        """Render a single verbatim evidence line for KEDB/Runbook generators."""
        parts = [self.log_end or self.log_start or "n/a", f"MessageGuid {self.message_guid}"]
        if self.integration_flow_name:
            parts.append(f"Interface {self.integration_flow_name}")
        if self.error_text:
            parts.append(f"Error: {self.error_text}")
        return " | ".join(parts)


@dataclass
class InterfaceInventoryRecord:
    """Design-time inventory entry from CPI packages/artifacts (read-only)."""

    object_name: str
    integration_flow_id: str
    package_name: str
    package_id: str = ""
    deployment_state: str = "UNKNOWN"
    resolved_version: str = "Active"


@dataclass
class MPLQuery:
    """Read-only MPL query parameters."""

    status: Optional[str] = None              # FAILED | COMPLETED | None=all
    integration_flow_name: Optional[str] = None
    since: Optional[datetime] = None
    until: Optional[datetime] = None
    top: int = 200
    select_fields: list[str] = field(default_factory=lambda: [
        "MessageGuid", "CorrelationId", "IntegrationFlowName", "Status",
        "LogStart", "LogEnd", "Sender", "Receiver", "ApplicationMessageId",
        "IntegrationArtifact", "LogLevel", "CustomStatus", "TransactionId",
    ])

    @staticmethod
    def last_hours(hours: int, status: Optional[str] = None) -> "MPLQuery":
        now = datetime.now(timezone.utc)
        return MPLQuery(status=status, since=now - timedelta(hours=hours), until=now)


class KnowledgeSource(ABC):
    """Abstract read-only source of MPL and inventory data."""

    @abstractmethod
    def fetch_mpl(self, query: MPLQuery) -> Iterable[MPLRecord]:
        ...

    @abstractmethod
    def fetch_error_text(self, message_guid: str) -> str:
        ...

    @abstractmethod
    def fetch_inventory(self) -> Iterable[InterfaceInventoryRecord]:
        ...

    @abstractmethod
    def status_counts(self, query: MPLQuery) -> dict[str, int]:
        """Return {'COMPLETED': n, 'FAILED': m, ...} for the monitoring window."""
        ...
