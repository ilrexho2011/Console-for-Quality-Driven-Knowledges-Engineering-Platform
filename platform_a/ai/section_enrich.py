"""Disciplined AI section enrichment for atomic KB/RB generation (v15.4).

Scope is deliberately NARROW and governance-safe:

- AI may enrich ONLY the diagnostic prose of a document:
    * Runbook: Known Root Causes, Diagnosis Steps, Recovery Steps
    * KEDB:    Root Cause, Resolution
- Everything else (metadata, IDs, title, filename, error signature, the
  preserved MPL evidence, canonical terms, cross-links) stays 100%
  deterministic and is never sent for rewriting.
- Generation is NEVER blocked by AI: when no provider is configured, the key is
  missing, or a call fails, the deterministic template bullets are returned
  unchanged. The default is OFF.
- The model receives ONLY real evidence; it must not invent MessageGuid values,
  endpoints, adapters, credentials, or numbers. Any field the model omits is
  backfilled from the deterministic bullets.

Secrets (API keys) come from environment variables via the existing env_loader;
they are never read from source, logged, or written to disk. The per-document
trace records provider/model/source only — never a key.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Optional

from .assistant import (
    DEFAULT_MODELS,
    AIAssistant,
    NoopAssistant,
    Provider,
    make_assistant,
)

# Cap how much the model may return per field, mirroring the v2.0.12 discipline.
MAX_BULLETS_PER_FIELD = 6
MIN_BULLET_CHARS = 4

_SYSTEM_PROMPT = (
    "You are an SAP integration operations engineer authoring ONE knowledge "
    "artifact for a BM25 keyword-retrieval corpus. Strict rules:\n"
    "1. Use ONLY the evidence provided. Never invent MessageGuid values, "
    "endpoints, adapter names, credentials, configuration paths, or numbers.\n"
    "2. Preserve exact technical strings from the evidence (error text, HTTP "
    "status codes, exception class names, adapter and interface names).\n"
    "3. Write short, action-led bullets. Diagnosis bullets confirm the issue; "
    "recovery bullets resolve it; do not mix the two.\n"
    "4. Prefer one canonical term consistently over synonyms.\n"
    "5. If the evidence is insufficient for a field, return fewer bullets "
    "rather than guessing.\n"
    "Return ONLY a JSON object, no prose, no markdown fences."
)


@dataclass
class EnrichmentEvidence:
    """Factual evidence handed to the model. Never invented."""

    signature: str
    object_name: str
    error_text: str
    status: str
    integration_flow_name: str
    system_code: str
    priority: str
    error_pattern: str = ""
    sample_errors: list[str] = field(default_factory=list)


@dataclass
class EnrichedSections:
    """Result of enrichment with full traceability of provenance."""

    fields: dict[str, list[str]]
    enriched: bool
    provider: str
    model: str
    source: str  # "ai" | "template_fallback"
    note: str = ""

    def trace(self) -> dict:
        return {
            "enriched": self.enriched,
            "provider": self.provider,
            "model": self.model,
            "source": self.source,
            "enriched_fields": sorted(self.fields.keys()) if self.enriched else [],
            "note": self.note,
        }


def _sanitize_env_value(value: str) -> str:
    """Strip stray quotes and an inline '# comment' from a .env-derived value.

    The lightweight env_loader keeps inline comments; for the small set of AI
    config values we read here a trailing ``# ...`` is never part of a real
    provider name or model id, so it is safe to drop. Quotes are also trimmed.
    """
    v = (value or "").strip().strip('"').strip("'")
    # drop an inline comment that is separated by whitespace from the value
    m = re.match(r"^([^#]*?)\s+#", v)
    if m:
        v = m.group(1)
    return v.strip().strip('"').strip("'").strip()


def resolve_config_from_env() -> tuple[Provider, str]:
    """Read AI_PROVIDER / AI_MODEL from the environment (loaded from .env).

    AI_MODEL may be a single value or a per-provider map like
    "anthropic=claude-3-5-haiku-latest, openai=gpt-4o-mini, gemini=...".
    Returns (provider, model). provider is NONE when unset/unsupported.
    """
    import os

    raw_provider = _sanitize_env_value(os.environ.get("AI_PROVIDER", "")).lower()
    # "anthropic" in the .env maps to our CLAUDE provider enum value.
    alias = {"anthropic": "claude"}
    raw_provider = alias.get(raw_provider, raw_provider)
    try:
        provider = Provider(raw_provider)
    except ValueError:
        provider = Provider.NONE

    model = _model_for_provider(_sanitize_env_value(os.environ.get("AI_MODEL", "")), provider)
    return provider, model


def _model_for_provider(raw_model: str, provider: Provider) -> str:
    raw_model = (raw_model or "").strip()
    if not raw_model or provider == Provider.NONE:
        return ""
    if "=" not in raw_model:
        return raw_model  # single global model override
    # parse "prov=model, prov2=model2"
    wanted = {"claude": "anthropic"}.get(provider.value, provider.value)
    for part in raw_model.split(","):
        if "=" not in part:
            continue
        key, val = part.split("=", 1)
        if key.strip().lower() in (provider.value, wanted):
            return val.strip()
    return ""


class SectionEnricher:
    """Optionally enrich diagnostic sections with the configured AI provider.

    Construct with `from_env()` to honour AI_PROVIDER/AI_MODEL, or pass an
    explicit assistant (e.g. NoopAssistant in tests). `enabled()` is True only
    when a real provider is configured AND its key is present.
    """

    def __init__(self, assistant: Optional[AIAssistant] = None,
                 provider: Provider = Provider.NONE, model: str = "") -> None:
        self.assistant: AIAssistant = assistant or NoopAssistant()
        self.provider = provider
        self.model = model or (DEFAULT_MODELS.get(provider, "") if provider != Provider.NONE else "")

    @classmethod
    def from_env(cls) -> "SectionEnricher":
        provider, model = resolve_config_from_env()
        if provider == Provider.NONE:
            return cls(NoopAssistant(), Provider.NONE, "")
        return cls(make_assistant(provider, model), provider, model)

    @classmethod
    def disabled(cls) -> "SectionEnricher":
        return cls(NoopAssistant(), Provider.NONE, "")

    def enabled(self) -> bool:
        return self.provider != Provider.NONE and self.assistant.available()

    # -- public enrichment entry points ------------------------------------

    def enrich_runbook(
        self, evidence: EnrichmentEvidence, fallback: dict[str, list[str]]
    ) -> EnrichedSections:
        """fallback keys: root_causes, diagnosis, recovery."""
        return self._enrich(
            evidence, fallback,
            keys=("root_causes", "diagnosis", "recovery"),
            prompt=self._runbook_prompt(evidence),
        )

    def enrich_kedb(
        self, evidence: EnrichmentEvidence, fallback: dict[str, list[str]]
    ) -> EnrichedSections:
        """fallback keys: root_cause, resolution."""
        return self._enrich(
            evidence, fallback,
            keys=("root_cause", "resolution"),
            prompt=self._kedb_prompt(evidence),
        )

    def enrich_inventory(
        self, evidence: EnrichmentEvidence, fallback: dict[str, list[str]]
    ) -> EnrichedSections:
        """Enrich ONLY the interpretive operational analysis of an inventory doc.

        fallback key: operational_analysis. The design objects (Section 4) and the
        literal MPL evidence (Section 5) are NEVER sent for rewriting and stay
        deterministic; this produces a short, evidence-grounded interpretation of
        the interface's current operational state. Falls back to the deterministic
        bullets when no provider is configured or the call fails.
        """
        return self._enrich(
            evidence, fallback,
            keys=("operational_analysis",),
            prompt=self._inventory_prompt(evidence),
        )

    # -- internals ----------------------------------------------------------

    def _enrich(self, evidence: EnrichmentEvidence, fallback: dict[str, list[str]],
                keys: tuple[str, ...], prompt: str) -> EnrichedSections:
        if not self.enabled():
            return self._fallback(fallback, "ai disabled")
        try:
            raw = self.assistant.enrich(self._system_and_prompt(prompt), "")
        except Exception as exc:  # pragma: no cover - network/SDK failures
            return self._fallback(fallback, f"call failed: {exc}")
        parsed = self._parse(raw, keys)
        if parsed is None:
            return self._fallback(fallback, "unparseable response")
        # Backfill any omitted/empty field with the deterministic bullets.
        merged = {k: self._clean(parsed.get(k)) or fallback.get(k, []) for k in fallback}
        return EnrichedSections(
            fields=merged, enriched=True,
            provider=self.provider.value, model=self.model, source="ai",
        )

    def _fallback(self, fallback: dict[str, list[str]], note: str) -> EnrichedSections:
        return EnrichedSections(
            fields=dict(fallback), enriched=False,
            provider=self.provider.value, model=self.model,
            source="template_fallback", note=note,
        )

    def _system_and_prompt(self, prompt: str) -> str:
        # The v15.1 assistant takes a single (prompt, text) pair; we fold the
        # strict system rules into the prompt so all providers honour them.
        return f"{_SYSTEM_PROMPT}\n\n{prompt}"

    def _clean(self, value) -> list[str]:
        if not isinstance(value, list):
            return []
        out = []
        for item in value:
            s = str(item).strip().lstrip("-*").strip()
            if len(s) >= MIN_BULLET_CHARS:
                out.append(s)
            if len(out) >= MAX_BULLETS_PER_FIELD:
                break
        return out

    def _parse(self, raw: str, keys: tuple[str, ...]) -> Optional[dict]:
        if not raw or not raw.strip():
            return None
        text = raw.strip()
        # tolerate accidental markdown fences
        text = re.sub(r"^```(?:json)?", "", text).strip()
        text = re.sub(r"```$", "", text).strip()
        # extract the first JSON object if the model added stray prose
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            text = m.group(0)
        try:
            obj = json.loads(text)
        except Exception:
            return None
        if not isinstance(obj, dict):
            return None
        if not any(k in obj for k in keys):
            return None
        return obj

    def _evidence_block(self, evidence: EnrichmentEvidence) -> str:
        samples = "\n".join(f"  - {s}" for s in evidence.sample_errors[:3]) or "  - (none)"
        return (
            f"system: {evidence.system_code}\n"
            f"interface/integration_flow: {evidence.integration_flow_name}\n"
            f"priority: {evidence.priority}\n"
            f"object_name (canonical): {evidence.object_name}\n"
            f"error_pattern: {evidence.error_pattern}\n"
            f"error_signature: {evidence.signature}\n"
            f"last_status: {evidence.status}\n"
            f"error_text: {evidence.error_text}\n"
            f"sample_error_texts:\n{samples}\n"
        )

    def _runbook_prompt(self, evidence: EnrichmentEvidence) -> str:
        return (
            "Produce the diagnostic knowledge sections for ONE SAP integration "
            "runbook from this evidence.\n\n"
            f"EVIDENCE:\n{self._evidence_block(evidence)}\n"
            "Return JSON with exactly these keys, each a list of short bullet "
            "strings (no leading '*' or '-'):\n"
            '{ "root_causes": [...], "diagnosis": [...], "recovery": [...] }\n'
            "root_causes: the most likely technical causes for THIS error "
            "signature (1-4 bullets).\n"
            "diagnosis: steps that CONFIRM the issue using the evidence.\n"
            "recovery: steps that RESOLVE the issue, smallest safe change first."
        )

    def _kedb_prompt(self, evidence: EnrichmentEvidence) -> str:
        return (
            "Produce the diagnostic knowledge sections for ONE SAP integration "
            "KEDB entry from this evidence.\n\n"
            f"EVIDENCE:\n{self._evidence_block(evidence)}\n"
            "Return JSON with exactly these keys, each a list of short bullet "
            "strings (no leading '*' or '-'):\n"
            '{ "root_cause": [...], "resolution": [...] }\n'
            "root_cause: the most likely technical cause(s) for THIS error "
            "signature (1-4 bullets).\n"
            "resolution: steps that RESOLVE it, smallest safe change first."
        )

    def _inventory_prompt(self, evidence: EnrichmentEvidence) -> str:
        return (
            "Produce a short OPERATIONAL ANALYSIS for ONE SAP integration "
            "interface_inventory document from this evidence. Do NOT restate the "
            "design objects or invent any design/runtime facts.\n\n"
            f"EVIDENCE:\n{self._evidence_block(evidence)}\n"
            "Return JSON with exactly this key, a list of short bullet strings "
            "(no leading '*' or '-'):\n"
            '{ "operational_analysis": [...] }\n'
            "operational_analysis: 1-4 bullets interpreting the interface's "
            "current operational state — cluster the observed failures, name the "
            "most likely pressure point using ONLY the preserved error strings/"
            "status codes, and note what an operator should watch. Never invent "
            "MessageGuid values, endpoints, adapters, or numbers."
        )
