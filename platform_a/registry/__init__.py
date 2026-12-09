"""Knowledge Registry — durable store of documented errors (QDKEP Faza 2).

Registers the fundamental error information for every error that has been turned
into an atomic KB-RB pair (backfilled from runs/) and, going forward, every new
error the pipeline documents. The source JSON is preserved alongside the
structured columns (raw_payload / design_payload); unrecoverable fields stay
empty. Never fabricates.

Default backend is a zero-setup local SQLite file; a Postgres/MSSQL backend
(schemas under db/knowledge_registry/) can be targeted via REGISTRY_DB_URL.
"""
from .repository import DocumentedError, DocumentedErrorRepository, open_repository

__all__ = ["DocumentedError", "DocumentedErrorRepository", "open_repository"]
