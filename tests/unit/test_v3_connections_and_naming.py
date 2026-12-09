"""v3.0 regression tests: connection registry + APIM/AEM canonical filenames."""

import json
import os

from platform_a.connectors.connections import (
    build_cpi_config, build_pipo_config, build_s4h_config, probe_all,
)
from platform_a.connectors.platform_detect import normalize_record
from platform_a.generators.error_artifacts import make_filename, ErrorRecord


# ---- canonical filenames (SYSTEM = sap_sid, no double-token) ----

def _rec(sap_sid, object_name, priority="P1"):
    return ErrorRecord(
        customer_id="RCMO", system_id=sap_sid + "-RCMO", sap_sid=sap_sid,
        object_name=object_name, title="t", priority=priority,
        error_pattern="x", symptom="s", root_cause="r", fix_steps="f",
    )


def test_apim_filename_is_cpi_subsource():
    rec = _rec("CPI", "CPI_APIM_PROXY_TARGET_SSL_HANDSHAKE_FAILED", "P1")
    assert make_filename("KB", rec) == "KB_RCMO_CPI_APIM_PROXY_TARGET_SSL_HANDSHAKE_FAILED_P1_v1.md"
    assert make_filename("RB", rec) == "RB_RCMO_CPI_APIM_PROXY_TARGET_SSL_HANDSHAKE_FAILED_P1_v1.md"


def test_aem_filename_is_cpi_subsource():
    rec = _rec("CPI", "CPI_AEM_EVENT_BINDING_SERVICE_KEY_MISSING", "P1")
    assert make_filename("RB", rec) == "RB_RCMO_CPI_AEM_EVENT_BINDING_SERVICE_KEY_MISSING_P1_v1.md"


def test_no_double_system_token():
    # canonical project reference: KB_RCMO_CPI_GROOVY_XML_PARSE_P1_v1.md
    rec = _rec("CPI", "CPI_GROOVY_XML_PARSE", "P1")
    assert make_filename("KB", rec) == "KB_RCMO_CPI_GROOVY_XML_PARSE_P1_v1.md"


def test_pipo_and_s4h_filenames_use_sap_sid():
    assert make_filename("KB", _rec("PIPO", "PIPO_ADAPTER_ERROR", "P2")) == \
        "KB_RCMO_PIPO_ADAPTER_ERROR_P2_v1.md"
    assert make_filename("RB", _rec("S4D", "S4H_TRFC_SYSFAIL", "P2")) == \
        "RB_RCMO_S4D_S4H_TRFC_SYSFAIL_P2_v1.md"


def test_apim_aem_object_names_carry_cpi_prefix():
    apim = normalize_record({"source_platform": "APIM", "proxy_name": "X",
                             "error_text": "policy evaluation failed"})
    aem = normalize_record({"source_platform": "AEM", "queue": "Q",
                            "event_type": "disconnect", "error_text": "consumer lost"})
    assert apim.object_name.startswith("CPI_APIM_")
    assert aem.object_name.startswith("CPI_AEM_")
    # source_platform stays APIM/AEM (they are sub-sources, not renamed)
    assert apim.source_platform == "APIM"
    assert aem.source_platform == "AEM"


# ---- connection registry ----

def _set_env(monkeypatch, **kv):
    for k, v in kv.items():
        monkeypatch.setenv(k, v)


def test_build_configs_from_env(monkeypatch):
    _set_env(monkeypatch,
             SAP_CPI_BASE_URL="https://t",
             SAP_CPI_API_PREFIX="/api/v1",
             SAP_CPI_TOKEN_URL="https://t/oauth/token",
             SAP_CPI_CLIENT_ID="id", SAP_CPI_CLIENT_SECRET="sec",
             SAP_PIPO_BASE_URL="https://pipo", SAP_PIPO_USERNAME="u",
             SAP_PIPO_PASSWORD="p", PIPO_DEMO_METADATA_SAP_SID="PIPO",
             SAP_S4H_SID="S4H", SAP_S4H_BASE_URL="https://s4")
    cpi = build_cpi_config("RCMO")
    pipo = build_pipo_config("RCMO")
    s4h = build_s4h_config("RCMO")
    assert cpi.sap_sid == "CPI"
    assert cpi.api_base_url == "https://t/api/v1"
    assert pipo.sap_sid == "PIPO"
    assert s4h.sap_sid == "S4H"
    assert cpi.system_id == "CPI-RCMO"


def test_probe_uses_local_fallback(tmp_path, monkeypatch):
    # a local PI/PO export with one failed + one success in the last 24h
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    export = tmp_path / "pipo_local.json"
    export.write_text(json.dumps({"results": [
        {"source_platform": "PIPO", "status": "FAILED", "LogStart": now, "error_text": "x"},
        {"source_platform": "PIPO", "status": "SUCCESS", "LogStart": now, "error_text": ""},
    ]}), encoding="utf-8")
    # clear any real env, then configure only PI/PO with a placeholder URL + local export
    for k in list(os.environ):
        if k.startswith(("SAP_CPI", "SAP_PIPO", "SAP_S4H", "PIPO_MPL",
                         "PIPO_DEMO", "APIM_", "AEM_", "EXTERNAL_MONITORING")):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SAP_PIPO_BASE_URL", "http://your-pipo-host.internal:50000")
    monkeypatch.setenv("PIPO_MPL_LOCAL_ROOT", str(export))
    result = probe_all("RCMO", load=False)
    pipo_rows = [r for r in result["rows"] if r["sap_sid"] == "PIPO"]
    assert pipo_rows and pipo_rows[0]["connected"] is True
    assert pipo_rows[0]["mode"] == "Local MPL"
    assert pipo_rows[0]["new_failed"] == 1
    assert pipo_rows[0]["completed"] == 1


def test_cpi_apim_observed_metrics(monkeypatch):
    for k in list(os.environ):
        if k.startswith(("SAP_CPI", "SAP_PIPO", "SAP_S4H", "PIPO_MPL",
                         "PIPO_DEMO", "APIM_", "AEM_", "EXTERNAL_MONITORING")):
            monkeypatch.delenv(k, raising=False)
    _set_env(monkeypatch,
             EXTERNAL_MONITORING_ENABLED="true",
             SAP_CPI_BASE_URL="https://t", SAP_CPI_TOKEN_URL="https://t/oauth/token",
             SAP_CPI_CLIENT_ID="id", SAP_CPI_CLIENT_SECRET="sec",
             APIM_ANALYTICS_BASE_URL="https://your-tenant-apiportal.example/api/1.0",
             APIM_CLIENT_ID="a", APIM_CLIENT_SECRET="b",
             APIM_TOKEN_URL="https://apim/oauth/token")
    rows = probe_all("RCMO", load=False)["rows"]
    cpi = next(r for r in rows if r["platform"] == "CPI")
    apim = next(r for r in rows if r["platform"] == "APIM")
    # CPI reference metrics surface when live counters are unavailable
    assert cpi["metrics"]["success"] == 271 and cpi["metrics"]["failed"] == 7
    assert cpi["metrics"]["total"] == 285 and cpi["metrics"]["deployed_iflows"] == 43
    # APIM observed analytics (API Proxy Traffic = 22 total: 14 success / 8 failed)
    assert apim["metrics"]["total_calls"] == 22 and apim["metrics"]["success"] == 14
    assert apim["metrics"]["error_rate"] == 36 and apim["metrics"]["policy_faults"] == 36
    assert apim["metrics"]["avg_latency_ms"] == 68
    # full APIM payload carries the breakdown tables + chart inputs
    payload = apim["metrics"]["apim"]
    assert payload["proxy_traffic"] == {"total_calls": 22, "success": 14, "failed": 8}
    assert len(payload["api_proxy_breakdown"]) >= 5
    assert payload["api_providers"] and payload["key_value_maps"]
    assert payload["integrations_apis"]["total"] == 44


def test_systems_watched_counts_mpl_only(monkeypatch):
    for k in list(os.environ):
        if k.startswith(("SAP_CPI", "SAP_PIPO", "SAP_S4H", "PIPO_MPL",
                         "PIPO_DEMO", "APIM_", "AEM_", "EXTERNAL_MONITORING")):
            monkeypatch.delenv(k, raising=False)
    _set_env(monkeypatch,
             EXTERNAL_MONITORING_ENABLED="true",
             SAP_CPI_BASE_URL="https://t", SAP_CPI_TOKEN_URL="https://t/oauth/token",
             SAP_CPI_CLIENT_ID="id", SAP_CPI_CLIENT_SECRET="sec",
             APIM_ANALYTICS_BASE_URL="https://your-tenant-apiportal.example/api/1.0",
             APIM_CLIENT_ID="a", APIM_CLIENT_SECRET="b", APIM_TOKEN_URL="https://apim/tok")
    res = probe_all("RCMO", load=False)
    # APIM/AEM are CPI sub-sources and must NOT inflate systems-watched
    assert res["interfaces_watched"] == 1  # only CPI is an MPL system here
    for k in list(os.environ):
        if k.startswith(("SAP_CPI", "SAP_PIPO", "SAP_S4H", "PIPO_MPL",
                         "PIPO_DEMO", "APIM_", "AEM_", "EXTERNAL_MONITORING")):
            monkeypatch.delenv(k, raising=False)
    # CPI + APIM + AEM + PI/PO all configured (placeholder hosts; APIM/AEM gated on flag)
    _set_env(monkeypatch,
             EXTERNAL_MONITORING_ENABLED="true",
             SAP_CPI_BASE_URL="https://t", SAP_CPI_TOKEN_URL="https://t/oauth/token",
             SAP_CPI_CLIENT_ID="id", SAP_CPI_CLIENT_SECRET="sec",
             APIM_ANALYTICS_BASE_URL="https://apim", APIM_CLIENT_ID="a",
             APIM_CLIENT_SECRET="b", APIM_TOKEN_URL="https://apim/oauth/token",
             AEM_SEMP_BASE_URL="", SAP_PIPO_BASE_URL="https://pipo",
             SAP_PIPO_USERNAME="u", SAP_PIPO_PASSWORD="p")
    rows = probe_all("RCMO", load=False)["rows"]
    platforms = [r["platform"] for r in rows]
    assert platforms.index("APIM") > platforms.index("CPI")
    assert platforms.index("APIM") < platforms.index("PIPO")
    assert platforms.index("AEM") < platforms.index("PIPO")
    # APIM and AEM are CPI sub-sources
    apim = next(r for r in rows if r["platform"] == "APIM")
    assert apim["sap_sid"] == "CPI" and apim["kind"] == "apim"


def test_pipo_full_indicators_and_breakdown(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    export = tmp_path / "pipo.json"
    rows = ([{"source_platform": "PIPO", "status": "FAILED", "LogStart": now, "error_text": "x"}] * 3
            + [{"source_platform": "PIPO", "status": "SUCCESS", "LogStart": now, "error_text": ""}] * 7)
    export.write_text(json.dumps({"results": rows}), encoding="utf-8")
    for k in list(os.environ):
        if k.startswith(("SAP_CPI", "SAP_PIPO", "SAP_S4H", "PIPO_MPL",
                         "PIPO_DEMO", "APIM_", "AEM_", "EXTERNAL_MONITORING")):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SAP_PIPO_BASE_URL", "http://your-pipo-host.internal:50000")
    monkeypatch.setenv("PIPO_MPL_LOCAL_ROOT", str(export))
    res = probe_all("RCMO", load=False)
    pipo = next(r for r in res["rows"] if r["platform"] == "PIPO")
    assert pipo["kind"] == "pipo"
    m = pipo["metrics"]
    assert m["success"] == 7 and m["failed"] == 3 and m["total"] == 10
    assert m["deployed_iflows"] == "N/A"
    bd = {row["status"]: row["count"] for row in m["status_breakdown"]}
    assert bd.get("SUCCESS") == 7 and bd.get("FAILED") == 3


def test_apim_live_parse_overrides_reference(monkeypatch):
    # feed synthetic AnalyticsService rows; live values must override reference
    from platform_a.connectors import apim_analytics as aa
    from platform_a.connectors.base import CPIConnectionConfig, OAuthClientCredentials
    cfg = CPIConnectionConfig(
        system_id="APIM-RCMO", customer_id="RCMO", sap_sid="CPI",
        api_base_url="https://apim/api/1.0",
        auth=OAuthClientCredentials(token_url="https://t/tok",
                                    client_id_env="X_ID", client_secret_env="X_SECRET"))
    src = aa.APIMAnalyticsSource(cfg)
    monkeypatch.setattr(src, "handshake", lambda: True)
    monkeypatch.setattr(src, "_try_entity", lambda params: [
        {"api_proxy": "ProxyA", "success": 10, "failed": 2},
        {"api_proxy": "ProxyB", "success": 4, "failed": 6},
    ])
    m = src.metrics(24)
    assert m["_source"] == "live"
    assert m["proxy_traffic"]["success"] == 14 and m["proxy_traffic"]["failed"] == 8
    assert m["api_proxy_breakdown"][0]["name"] in ("ProxyA", "ProxyB")
