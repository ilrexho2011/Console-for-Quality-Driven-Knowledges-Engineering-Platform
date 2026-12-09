"""Integration tests — XLSX-backed CPIView design provider + SQLite-first combine.

Section 4 (CORE EXPLANATION) prefers the CPIView SQLite; when it has no row for
an iFlow it falls back to the XLSX export (CPIVIEW_OUTPUT_DIR). This builds tiny
workbooks with the real RealCore column prefixes and checks the mapping.
"""

import pytest

openpyxl = pytest.importorskip("openpyxl")

from platform_a.design.cpiview_xlsx_provider import (
    XlsxDesignProvider, CombinedDesignProvider,
)
from platform_a.design.cpiview_provider import DesignContext


def _wb(path, header, rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(header)
    for r in rows:
        ws.append(r)
    wb.save(path)


@pytest.fixture
def out_dir(tmp_path):
    _wb(tmp_path / "t_iflow.xlsx",
        ["ifw_id", "ifw_name", "ifw_package_id", "ifw_description"],
        [["IF1", "IR04_IF01_Calc", "Soap", "calc flow"]])
    _wb(tmp_path / "t_iflow_channel.xlsx",
        ["chn_iflow_name", "chn_participant_name", "chn_name", "chn_type",
         "chn_component_type", "chn_transport_protocol", "chn_authentication_method",
         "chn_credential_name", "chn_address", "chn_system"],
        [["IR04_IF01_Calc", "Sender", "HTTPS", "EndpointSender", "HTTPS", "HTTPS",
          "RoleBased", "ESBMessaging.send", "/calc", "Sender"],
         ["IR04_IF01_Calc", "Receiver", "SOAP", "EndpointReceiver", "SOAP", "HTTP",
          "None", "None", "http://dneonline.com/calc.asmx", "Receiver"]])
    _wb(tmp_path / "t_iflow_step_for_message_mapping.xlsx",
        ["mmp_iflow_name", "mmp_name", "mmp_mapping_name", "mmp_mapping_type", "mmp_mapping_uri"],
        [["IR04_IF01_Calc", "Message Mapping 1", "MM_Multiply_Req", "MessageMapping", "dir://mm.mmap"]])
    _wb(tmp_path / "t_iflow_step.xlsx",
        ["act_iflow_name", "act_id", "act_name", "act_activity_type"],
        [["IR04_IF01_Calc", "GW1", "RouteByStatus", "ExclusiveGateway"],
         ["IR04_IF01_Calc", "CM1", "Set Headers", "Enricher"]])
    _wb(tmp_path / "t_iflow_participant.xlsx",
        ["par_iflow_name", "par_name", "par_type"],
        [["IR04_IF01_Calc", "Integration Process", "IntegrationProcess"]])
    return tmp_path


def test_xlsx_provider_maps_design(out_dir):
    p = XlsxDesignProvider(out_dir)
    assert p.available()
    dc = p.for_flow("IR04_IF01_Calc")
    assert dc.found and dc.package_id == "Soap"
    senders = {s["system"]: s for s in dc.senders}
    receivers = {s["system"]: s for s in dc.receivers}
    assert senders["Sender"]["adapter"] == "HTTPS"          # component_type is the adapter
    assert senders["Sender"]["auth"] == "RoleBased"
    assert receivers["Receiver"]["adapter"] == "SOAP"
    # the internal Integration Process participant is NOT a receiver
    assert "Integration Process" not in receivers
    assert [m["name"] for m in dc.mappings] == ["MM_Multiply_Req"]
    assert [r["name"] for r in dc.routers] == ["RouteByStatus"]
    assert [c["name"] for c in dc.content_modifiers] == ["Set Headers"]


def test_unknown_flow_not_found(out_dir):
    dc = XlsxDesignProvider(out_dir).for_flow("NOT_THERE")
    assert dc.found is False


class _SqliteWithDesign:
    def for_flow(self, f):
        return DesignContext(iflow_name=f, found=True,
                             senders=[{"system": "SQLITE_SENDER", "adapter": "HTTPS"}])


class _SqliteEmpty:
    def for_flow(self, f):
        return DesignContext(iflow_name=f, found=False)


def test_combined_prefers_sqlite_when_it_has_design(out_dir):
    dc = CombinedDesignProvider(_SqliteWithDesign(), XlsxDesignProvider(out_dir)).for_flow("IR04_IF01_Calc")
    assert dc.senders[0]["system"] == "SQLITE_SENDER"


def test_combined_falls_back_to_xlsx(out_dir):
    dc = CombinedDesignProvider(_SqliteEmpty(), XlsxDesignProvider(out_dir)).for_flow("IR04_IF01_Calc")
    assert dc.found and [m["name"] for m in dc.mappings] == ["MM_Multiply_Req"]
