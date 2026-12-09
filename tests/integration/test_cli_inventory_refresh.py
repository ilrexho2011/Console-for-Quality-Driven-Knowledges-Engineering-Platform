"""Integration tests — `qdkep inventory-refresh` CLI (scheduled INV rebuild).

The subcommand rebuilds the foundational inventory into inventory_runs/INV-NNN
independent of any RUN, so it can be driven by cron/systemd. Here the actual
generation is stubbed so the test asserts the CLI wiring (parse + dispatch +
inv-root resolution + exit code) without needing CPIView/MPL.
"""

from pathlib import Path

from orchestrator import cli
from orchestrator.run_state import ExitCode


def test_parser_has_inventory_refresh():
    args = cli.build_parser().parse_args(
        ["--runs-root", "runs", "inventory-refresh", "--sap-sid", "CPI",
         "--benchmark", "--ai-enrich"])
    assert args.command == "inventory-refresh"
    assert args.sap_sid == "CPI" and args.benchmark and args.ai_enrich
    assert args.duplicate == "block" and args.threshold == 80


def test_cmd_inventory_refresh_dispatches(monkeypatch, tmp_path, capsys):
    captured = {}

    def fake_generate(inv_root, **kw):
        captured["inv_root"] = inv_root
        captured["kw"] = kw
        return {"inv_run_id": "INV-001-20260715", "documents_created": 2,
                "mpl_source": "design_only", "ai_enrichment": {"active": False}}

    import platform_a.generators.inventory_run as inv_mod
    monkeypatch.setattr(inv_mod, "generate_inventory_run", fake_generate)

    args = cli.build_parser().parse_args(
        ["--runs-root", str(tmp_path / "runs"), "inventory-refresh", "--sap-sid", "CPI"])
    rc = cli.cmd_inventory_refresh(args)
    assert rc == ExitCode.OK
    # inv-root defaults to a sibling of runs-root
    assert captured["inv_root"].endswith("inventory_runs")
    assert captured["kw"]["sap_sid"] == "CPI"
    assert captured["kw"]["ai_enrich"] is False
    out = capsys.readouterr().out
    assert "INV-001-20260715" in out and "2 doc(s)" in out
