"""Unit tests — v15.4 AI section enrichment (Proposal 3).

Guarantees pinned here:
- Disabled enricher returns the deterministic fallback unchanged (no-op).
- generate_pair without/with a disabled enricher is byte-identical to before.
- A mock-enabled enricher rewrites ONLY the diagnostic sections; metadata, IDs,
  title, filename and evidence are untouched.
- Omitted fields are backfilled from the deterministic bullets.
- Unparseable/garbage AI output falls back to template bullets.
- Provider/model resolution tolerates inline comments and quotes in .env.
- generate_handler records an ai_enrichment summary and never blocks.
"""

import json

import pytest

from platform_a.ai.assistant import AIAssistant, Provider
from platform_a.ai.section_enrich import (
    EnrichmentEvidence,
    SectionEnricher,
    _sanitize_env_value,
    resolve_config_from_env,
)
from platform_a.generators.error_artifacts import ErrorRecord, generate_pair


# ---- mock assistants -------------------------------------------------------

class _Enabled(AIAssistant):
    def __init__(self, payload: str):
        self._payload = payload

    def available(self) -> bool:
        return True

    def enrich(self, prompt: str, text: str) -> str:
        return self._payload


def _ev() -> EnrichmentEvidence:
    return EnrichmentEvidence(
        signature="sig", object_name="CPI_HTTP_404", error_text="HTTP 404",
        status="FAILED", integration_flow_name="IFLOW_X", system_code="CPI",
        priority="P2", error_pattern="HTTP|CLIENT|NOT_FOUND|404",
        sample_errors=["HTTP operation failed with status 404"],
    )


def _rec() -> ErrorRecord:
    return ErrorRecord(
        customer_id="RCMO", system_id="CPI-RCMO", sap_sid="CPI",
        object_name="CPI_HTTP_404", title="HTTP 404 Not Found", priority="P2",
        error_pattern="HTTP|CLIENT|NOT_FOUND|404", symptom="receiver returns 404",
        root_cause="wrong path", fix_steps="fix endpoint path",
        evidence=["HTTP operation failed with status 404 Not Found on receiver OData call"],
    )


# ---- enricher unit behaviour ----------------------------------------------

def test_disabled_enricher_returns_fallback_unchanged():
    e = SectionEnricher.disabled()
    assert e.enabled() is False
    fb = {"root_causes": ["a"], "diagnosis": ["b"], "recovery": ["c"]}
    res = e.enrich_runbook(_ev(), fb)
    assert res.enriched is False
    assert res.source == "template_fallback"
    assert res.fields == fb


def test_enabled_enricher_rewrites_diagnostic_fields():
    payload = '{"root_causes":["AI cause"],"diagnosis":["AI diag"],"recovery":["AI rec"]}'
    e = SectionEnricher(_Enabled(payload), Provider.CLAUDE, "claude-3-5-haiku-latest")
    assert e.enabled() is True
    fb = {"root_causes": ["det"], "diagnosis": ["det"], "recovery": ["det"]}
    res = e.enrich_runbook(_ev(), fb)
    assert res.enriched is True
    assert res.source == "ai"
    assert res.fields["root_causes"] == ["AI cause"]
    assert res.trace()["provider"] == "claude"


def test_omitted_field_is_backfilled():
    payload = '{"root_cause":["only cause"]}'  # resolution missing
    e = SectionEnricher(_Enabled(payload), Provider.CLAUDE)
    fb = {"root_cause": ["det rc"], "resolution": ["det res"]}
    res = e.enrich_kedb(_ev(), fb)
    assert res.fields["root_cause"] == ["only cause"]
    assert res.fields["resolution"] == ["det res"]  # backfilled


def test_unparseable_output_falls_back():
    e = SectionEnricher(_Enabled("sorry, no JSON here"), Provider.CLAUDE)
    fb = {"root_causes": ["det"], "diagnosis": ["det"], "recovery": ["det"]}
    res = e.enrich_runbook(_ev(), fb)
    assert res.enriched is False
    assert res.fields == fb


def test_markdown_fenced_json_is_parsed():
    payload = '```json\n{"root_causes":["cause text"],"diagnosis":["diag text"],"recovery":["recovery text"]}\n```'
    e = SectionEnricher(_Enabled(payload), Provider.CLAUDE)
    fb = {"root_causes": ["det"], "diagnosis": ["det"], "recovery": ["det"]}
    res = e.enrich_runbook(_ev(), fb)
    assert res.fields["diagnosis"] == ["diag text"]


def test_bullet_count_is_capped():
    items = ", ".join(f'"cause number {i}"' for i in range(20))
    e = SectionEnricher(_Enabled(f'{{"root_cause":[{items}],"resolution":["resolution text"]}}'), Provider.CLAUDE)
    res = e.enrich_kedb(_ev(), {"root_cause": ["d"], "resolution": ["d"]})
    assert len(res.fields["root_cause"]) <= 6


# ---- env resolution --------------------------------------------------------

def test_sanitize_strips_inline_comment_and_quotes():
    assert _sanitize_env_value('anthropic"  # none | openai') == "anthropic"
    assert _sanitize_env_value("'gemini'") == "gemini"
    assert _sanitize_env_value("openai") == "openai"


def test_resolve_config_maps_anthropic_to_claude(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", 'anthropic"  # comment')
    monkeypatch.setenv("AI_MODEL", "anthropic=claude-3-5-haiku-latest, openai=gpt-4o-mini")
    provider, model = resolve_config_from_env()
    assert provider == Provider.CLAUDE
    assert model == "claude-3-5-haiku-latest"


def test_resolve_config_none_when_unset(monkeypatch):
    monkeypatch.delenv("AI_PROVIDER", raising=False)
    provider, model = resolve_config_from_env()
    assert provider == Provider.NONE


# ---- generation integration ------------------------------------------------

def test_generate_pair_deterministic_default_has_no_trace():
    kb, rb = generate_pair(_rec(), number=42)
    assert kb.enrichment_trace is None
    assert rb.enrichment_trace is None


def test_disabled_enricher_is_byte_identical():
    kb0, rb0 = generate_pair(_rec(), number=42)
    kb1, rb1 = generate_pair(_rec(), number=42, enricher=SectionEnricher.disabled())
    assert kb1.render() == kb0.render()
    assert rb1.render() == rb0.render()


def test_enabled_enricher_changes_only_diagnostic_sections():
    payload_rb = '{"root_causes":["AI ONLY CAUSE"],"diagnosis":["AI ONLY DIAG"],"recovery":["AI ONLY REC"]}'
    enr = SectionEnricher(_Enabled(payload_rb), Provider.CLAUDE, "claude-3-5-haiku-latest")
    kb_det, rb_det = generate_pair(_rec(), number=42)
    kb_ai, rb_ai = generate_pair(_rec(), number=42, enricher=enr)
    # identifiers / metadata / filename unchanged
    assert kb_ai.id_value == kb_det.id_value
    assert rb_ai.filename == rb_det.filename
    assert kb_ai.title == kb_det.title
    # diagnostic content changed in the runbook
    assert "AI ONLY CAUSE" in rb_ai.render()
    # evidence line (deterministic) is still present and unchanged
    assert "receiver OData call" in rb_ai.render()
    # trace recorded
    assert rb_ai.enrichment_trace["source"] == "ai"


def test_generate_handler_records_ai_summary_off(tmp_path):
    from orchestrator.handlers import generate_handler
    from orchestrator.run_state import PipelineRun
    run = PipelineRun.create("RUN-GEN-OFF", str(tmp_path))
    monitor = {"events": [{"raw": {
        "MessageGuid": "G1", "Status": "FAILED",
        "IntegrationFlowName": "IFLOW_CUSTOMER_SYNC",
        "ErrorText": "HTTP operation failed with status 404 Not Found on receiver OData call",
    }}]}
    (run.run_dir / "monitor.json").write_text(json.dumps(monitor))
    res = generate_handler(run, version="v1", ai_enrich=False, runs_root=str(tmp_path))
    summary = json.loads((run.run_dir / "generation.json").read_text())
    assert summary["ai_enrichment"]["requested"] is False
    assert summary["ai_enrichment"]["active"] is False
    assert summary["ai_enrichment"]["documents_enriched"] == 0


def test_generate_handler_ai_on_uses_enricher(tmp_path, monkeypatch):
    """AI requested + an enabled enricher: the handler records active=True and
    counts enriched documents, without any real network call."""
    import platform_a.ai.section_enrich as se
    from orchestrator.handlers import generate_handler
    from orchestrator.run_state import PipelineRun

    payload = '{"root_causes":["AI cause text"],"diagnosis":["AI diag text"],' \
              '"recovery":["AI rec text"],"root_cause":["AI cause text"],' \
              '"resolution":["AI resolution text"]}'

    class _MockEnabled(se.AIAssistant):
        def available(self): return True
        def enrich(self, prompt, text): return payload

    def _fake_from_env():
        return se.SectionEnricher(_MockEnabled(), se.Provider.CLAUDE, "claude-3-5-haiku-latest")

    monkeypatch.setattr(se.SectionEnricher, "from_env", staticmethod(_fake_from_env))

    run = PipelineRun.create("RUN-GEN-ON", str(tmp_path))
    monitor = {"events": [{"raw": {
        "MessageGuid": "G1", "Status": "FAILED",
        "IntegrationFlowName": "IFLOW_CUSTOMER_SYNC",
        "ErrorText": "HTTP operation failed with status 404 Not Found on receiver OData call",
    }}]}
    (run.run_dir / "monitor.json").write_text(json.dumps(monitor))
    res = generate_handler(run, version="v1", ai_enrich=True, runs_root=str(tmp_path))
    summary = json.loads((run.run_dir / "generation.json").read_text())
    assert summary["ai_enrichment"]["requested"] is True
    assert summary["ai_enrichment"]["active"] is True
    assert summary["ai_enrichment"]["provider"] == "claude"
    assert summary["ai_enrichment"]["documents_enriched"] >= 1
