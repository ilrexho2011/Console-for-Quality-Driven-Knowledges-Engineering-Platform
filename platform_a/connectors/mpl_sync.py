"""Sync FAILED MPL from a KnowledgeSource into the persistent monthly store.

Pulls FAILED records (optionally enriching error text), persists only the
first-seen ones into mpl_<MM>_<YYYY>.json, and returns a run summary.

This is the bridge between the connectors (Live/Local) and local persistence.
The downloaded monthly files can then feed the generator via LocalMPLSource.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from .base import KnowledgeSource, MPLQuery
from .mpl_store import MPLStore


def sync_failed_mpl(
    source: KnowledgeSource,
    store_root: str,
    query: Optional[MPLQuery] = None,
    enrich_error_text: bool = True,
    when: Optional[datetime] = None,
) -> dict:
    """Fetch FAILED MPL from source and persist first-seen records.

    - query defaults to FAILED-only; if a query is given, status is forced to
      FAILED so only failed messages are captured.
    - enrich_error_text pulls ErrorInformation for records missing error text.
    """
    q = query or MPLQuery(status="FAILED")
    q.status = "FAILED"

    store = MPLStore(store_root)

    def _iter():
        for rec in source.fetch_mpl(q):
            if enrich_error_text and not rec.error_text and rec.message_guid:
                try:
                    rec.error_text = source.fetch_error_text(rec.message_guid)
                except Exception:
                    pass
            yield rec

    return store.persist_new_failed(_iter(), when=when)
