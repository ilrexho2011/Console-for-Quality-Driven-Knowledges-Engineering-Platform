"""Integration tests — OData configurations overlay for Section 4.

CPIView odata/configurations.json externalized parameters (endpoint/query/
credential values) attach to the design context by iFlow Id, complementing the
SQLite/XLSX design objects. Keyed by IflowId == DesignContext.iflow_id.
"""

import json

import pytest

from platform_a.design.cpiview_odata_provider import ConfigurationsIndex
from platform_a.design.cpiview_xlsx_provider import CombinedDesignProvider
from platform_a.design.cpiview_provider import DesignContext


def _write_configs(path):
    payload = {"d": {"results": [
        {"IflowId": "IF1", "PackageId": "PKG", "ParameterKey": "endpoint",
         "ParameterValue": "/odata/v2/Customers", "DataType": "xsd:string", "Description": "None"},
        {"IflowId": "IF1", "PackageId": "PKG", "ParameterKey": "Workday_Tenant",
         "ParameterValue": "xxxxx", "DataType": "xsd:string", "Description": "None"},
        {"IflowId": "IF2", "PackageId": "PKG", "ParameterKey": "top",
         "ParameterValue": "3", "DataType": "xsd:string", "Description": "None"},
    ]}}
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_configurations_index_by_iflow_id(tmp_path):
    cfg = tmp_path / "configurations.json"
    _write_configs(cfg)
    idx = ConfigurationsIndex(cfg)
    assert idx.available()
    params = idx.for_iflow_id("IF1")
    assert {p["key"] for p in params} == {"endpoint", "Workday_Tenant"}
    assert next(p for p in params if p["key"] == "endpoint")["value"] == "/odata/v2/Customers"
    assert idx.for_iflow_id("NOPE") == []


class _Sqlite:
    def __init__(self, iflow_id):
        self._id = iflow_id

    def for_flow(self, f):
        return DesignContext(iflow_name=f, iflow_id=self._id, found=True,
                             senders=[{"system": "S", "adapter": "HTTPS"}])


def test_overlay_attaches_configs_by_iflow_id(tmp_path):
    cfg = tmp_path / "configurations.json"
    _write_configs(cfg)
    idx = ConfigurationsIndex(cfg)
    comb = CombinedDesignProvider(_Sqlite("IF1"), None, idx)
    dc = comb.for_flow("Any_Flow_Name")
    keys = {c["key"] for c in dc.configurations}
    assert keys == {"endpoint", "Workday_Tenant"}


def test_overlay_absent_when_no_configs(tmp_path):
    cfg = tmp_path / "configurations.json"
    _write_configs(cfg)
    comb = CombinedDesignProvider(_Sqlite("IF_NONE"), None, ConfigurationsIndex(cfg))
    dc = comb.for_flow("Any")
    assert dc.configurations == []
