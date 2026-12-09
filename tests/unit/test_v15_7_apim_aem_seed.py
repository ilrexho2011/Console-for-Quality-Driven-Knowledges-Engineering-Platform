"""Unit tests — v15.7 APIM/AEM seeds + default source resolution (Proposal 4, step 3).

APIM and AEM are sub-sources of CPI; their seeded errors harvest into
CPI_APIM_* / CPI_AEM_* object names via the existing normalizer. This completes
the multi-source material harvest.
"""

import json
from pathlib import Path

from platform_a.scenario_lab.service import (
    _default_local_source,
    _harvest_platform_aware,
    default_store,
    harvest_system,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
APIM_SEED = PROJECT_ROOT / "seed" / "apim" / "apim_rcmo_local.json"
AEM_SEED = PROJECT_ROOT / "seed" / "aem" / "aem_rcmo_local.json"

EXPECTED_APIM = {
    "CPI_APIM_QUOTA",
    "CPI_APIM_POLICY_FAILURE",
    "CPI_APIM_FAULT",          # SSL handshake collapses to FAULT (no SSL branch)
    "CPI_APIM_HTTP_503",       # backend 5xx
    "CPI_APIM_HTTP_401",       # auth
}
EXPECTED_AEM = {
    "CPI_AEM_QUEUE_BACKLOG",
    "CPI_AEM_CONSUMER_DISCONNECT",
    "CPI_AEM_DELIVERY_PERMANENT",
    "CPI_AEM_DELIVERY_TRANSIENT",
}


def test_apim_seed_is_valid_json():
    d = json.loads(APIM_SEED.read_text())
    failed = [r for r in d["results"] if r.get("status") == "FAILED"]
    assert len(failed) >= 5


def test_aem_seed_is_valid_json():
    d = json.loads(AEM_SEED.read_text())
    failed = [r for r in d["results"] if r.get("status") == "FAILED"]
    assert len(failed) >= 4


def test_apim_seed_covers_supported_families():
    objs, _errs = _harvest_platform_aware(str(APIM_SEED), "APIM")
    names = {o.object_name for o in objs}
    assert EXPECTED_APIM <= names, EXPECTED_APIM - names


def test_aem_seed_covers_supported_families():
    objs, _errs = _harvest_platform_aware(str(AEM_SEED), "AEM")
    names = {o.object_name for o in objs}
    assert EXPECTED_AEM <= names, EXPECTED_AEM - names


def test_apim_errors_emitted_under_cpi_prefix():
    objs, _errs = _harvest_platform_aware(str(APIM_SEED), "APIM")
    assert all(o.object_name.startswith("CPI_APIM_") for o in objs)


def test_aem_errors_emitted_under_cpi_prefix():
    objs, _errs = _harvest_platform_aware(str(AEM_SEED), "AEM")
    assert all(o.object_name.startswith("CPI_AEM_") for o in objs)


def test_apim_signatures_unique():
    _objs, errs = _harvest_platform_aware(str(APIM_SEED), "APIM")
    sigs = [e.signature() for e in errs]
    assert len(set(sigs)) == len(sigs)


def test_default_source_resolves_apim_and_aem_seeds(monkeypatch):
    # Exercise the DEFAULT (bundled seed) resolution — clear any *_LOCAL_MPL
    # override that may be present in the ambient environment / .env (e.g.
    # AEM_LOCAL_MPL=./seed/aem), otherwise the override short-circuits the default.
    for k in ("APIM_LOCAL_MPL", "AEM_LOCAL_MPL"):
        monkeypatch.delenv(k, raising=False)
    assert (_default_local_source("APIM") or "").endswith("apim_rcmo_local.json")
    assert (_default_local_source("AEM") or "").endswith("aem_rcmo_local.json")


def test_apim_env_override_precedence(monkeypatch, tmp_path):
    override = tmp_path / "custom_apim.json"
    override.write_text(json.dumps({"results": [
        {"source_platform": "APIM", "status": "FAILED", "proxy_name": "X_API",
         "error_text": "quota exceeded"},
    ]}))
    monkeypatch.setenv("APIM_LOCAL_MPL", str(override))
    assert _default_local_source("APIM") == str(override)


def test_harvest_apim_with_no_source_uses_seed(tmp_path):
    store = default_store(str(tmp_path))
    summary = harvest_system(store, "APIM-RCMO", "full")
    assert summary["errors"] >= 5
    assert summary["new_errors"] >= 5


def test_harvest_aem_with_no_source_uses_seed(tmp_path):
    store = default_store(str(tmp_path))
    summary = harvest_system(store, "AEM-RCMO", "full")
    assert summary["errors"] >= 4
