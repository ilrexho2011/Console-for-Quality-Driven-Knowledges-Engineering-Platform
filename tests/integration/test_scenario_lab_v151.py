"""Scenario Lab v15.1 — new feature tests.

Covers the CPIView enrichment integration, preliminary priority classification,
interface naming (no UNKNOWN), source ordering + sap_sid=CPI for sub-sources,
and the Generate Group / group harvest operations.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from platform_a.scenario_lab.classify import classify_priority, derive_interface_name
from platform_a.scenario_lab.service import (
    DEFAULT_SOURCES,
    default_store,
    generate_group,
    harvest_group,
    harvest_system,
)


# ---- classification ----------------------------------------------------
def test_priority_classification_buckets():
    assert classify_priority("HTTP operation failed with status 503") == "P1"
    assert classify_priority("connection timed out") == "P1"
    assert classify_priority("status 401 Unauthorized") == "P2"
    assert classify_priority("org.xml.sax.SAXParseException") == "P2"
    assert classify_priority("status 404 Not Found") == "P2"


def test_interface_name_never_unknown():
    # raw name wins
    assert derive_interface_name("CPI", raw_name="IFLOW_X") == "IFLOW_X"
    # a real interface_id is used directly (preferred over a composed name)
    assert derive_interface_name("PIPO", package_id="SalesPkg", interface_id="ORDER01") == "ORDER01"
    # with no usable name/id, a prefixed name is composed — never UNKNOWN
    composed = derive_interface_name("PIPO", package_id="SalesPkg")
    assert "UNKNOWN" not in composed and composed.startswith("ICO")
    # explicit UNKNOWN is rejected in favor of the next usable identifier
    n2 = derive_interface_name("APIM", raw_name="UNKNOWN", interface_id="PROXY9")
    assert n2 == "PROXY9"


# ---- source ordering + sub-source attribution --------------------------
def test_sources_order_and_sap_sid_for_subsources():
    kinds = [s["system_kind"] for s in DEFAULT_SOURCES]
    assert kinds.index("APIM") > kinds.index("CPI")
    assert kinds.index("AEM") > kinds.index("CPI")
    assert kinds.index("PIPO") > kinds.index("APIM")
    for s in DEFAULT_SOURCES:
        if s["system_kind"] in ("APIM", "AEM"):
            assert s["sap_sid"] == "CPI", "sub-source documents attribute to CPI"


# ---- CPIView integration ----------------------------------------------
def _make_cpiview_db(path: Path) -> None:
    c = sqlite3.connect(path)
    c.executescript("""
    CREATE TABLE iflow (Id TEXT, Name TEXT, PackageId TEXT, Sender TEXT,
      Receiver TEXT, Description TEXT);
    CREATE TABLE bpmn_channel (iflowId TEXT, name TEXT, type TEXT, componentType TEXT,
      messageProtocol TEXT, transportProtocol TEXT, system TEXT, address TEXT,
      authenticationMethod TEXT);
    CREATE TABLE bpmn_groovy_script (iflowId TEXT, name TEXT, scriptFunction TEXT,
      scriptBundleId TEXT);
    CREATE TABLE bpmn_message_mapping (iflowId TEXT, name TEXT, mappingname TEXT,
      mappingType TEXT, mappingReference TEXT);
    CREATE TABLE iflow_validation (iflowId TEXT, packageId TEXT, severity TEXT,
      message TEXT, sourceObject TEXT, sourceElementType TEXT, sourceProperty TEXT,
      captured_at TEXT, validationResult TEXT);
    """)
    c.execute("INSERT INTO iflow VALUES (?,?,?,?,?,?)",
              ("Flow1", "IFLOW_CUSTOMER_SYNC", "SalesPkg", "CRM", "S4", "desc"))
    c.execute("INSERT INTO bpmn_channel VALUES (?,?,?,?,?,?,?,?,?)",
              ("Flow1", "HTTP_Rcv", "Receiver", "HTTP", "OData", "HTTPS", "S4", "/od", "OAuth2"))
    c.execute("INSERT INTO bpmn_groovy_script VALUES (?,?,?,?)",
              ("Flow1", "mapPayload", "process", "b1"))
    c.execute("INSERT INTO bpmn_message_mapping VALUES (?,?,?,?,?)",
              ("Flow1", "CustMap", "CustMap", "MessageMapping", "ref1"))
    c.execute("INSERT INTO iflow_validation VALUES (?,?,?,?,?,?,?,?,?)",
              ("Flow1", "SalesPkg", "ERROR", "Unresolved parameter {{endpoint}}",
               "HTTP_Rcv", "channel", "address", "2026-04-06T10:00:00", "FAILED"))
    c.commit()
    c.close()


def test_cpiview_enrichment_and_validation_harvest(tmp_path):
    db = tmp_path / "cpiview.sqlite"
    _make_cpiview_db(db)
    store = default_store(tmp_path / "proj")
    summary = harvest_system(store, "CPI-RCMO", "full", cpiview_db=str(db))

    assert summary["mpl_source_mode"] == "cpiview"
    assert summary["objects"] == 1
    assert summary["errors"] == 1

    # enriched object carries channel/script/mapping context
    obj = store.objects("CPI-RCMO")[0]
    assert obj["object_name"] == "IFLOW_CUSTOMER_SYNC"
    assert obj["payload"]["channel_count"] == 1
    assert obj["payload"]["script_count"] == 1
    assert obj["payload"]["mapping_count"] == 1

    # validation finding became a first-seen error -> one atomic candidate
    errs = store.first_seen_errors("CPI-RCMO")
    assert len(errs) == 1
    assert errs[0]["interface_name"] == "IFLOW_CUSTOMER_SYNC"
    assert errs[0]["exception_class"].startswith("CPIValidation/")
    cands = store.candidate_pairs("new")
    assert len(cands) == 1
    assert cands[0]["priority"] in ("P1", "P2", "P3", "P4")


def test_cpiview_missing_db_is_tolerated(tmp_path):
    store = default_store(tmp_path / "proj")
    summary = harvest_system(store, "CPI-RCMO", "full",
                             cpiview_db=str(tmp_path / "nope.sqlite"))
    assert summary["objects"] == 0 and summary["errors"] == 0


# ---- group operations --------------------------------------------------
def test_generate_group_queues_all_and_writes_run(tmp_path):
    db = tmp_path / "cpiview.sqlite"
    _make_cpiview_db(db)
    proj = tmp_path / "proj"
    (proj / "runs").mkdir(parents=True)
    store = default_store(proj)
    harvest_system(store, "CPI-RCMO", "full", cpiview_db=str(db))

    assert len(store.candidate_pairs("new")) >= 1
    result = generate_group(store, proj, triggered_by="tester")
    assert result["queued"] >= 1
    # a RUN folder with the group manifest exists
    run_dir = proj / "runs" / result["run_id"]
    assert (run_dir / "scenario_group.json").exists()
    # all candidates moved out of 'new'
    assert store.candidate_pairs("new") == []
    assert len(store.candidate_pairs("queued_for_generation")) >= 1
