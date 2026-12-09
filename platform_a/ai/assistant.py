"""Optional AI assistance layer for generation/enrichment.

Design guarantees from the orchestration brief:
- AI assistance is OPTIONAL and selectable among OpenAI, Claude, Gemini.
- Generation must NEVER be blocked by missing AI: if no provider is configured
  or a call fails, the layer returns the deterministic input unchanged.
- The AI may only enrich text; it must not rename headings, change IDs, drop
  metadata, or alter canonical terms. The caller passes constraints and the
  result is re-validated by the contract validator before use.

Secrets (API keys) come from environment variables, never from source.
"""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Optional


class Provider(str, Enum):
    NONE = "none"
    CLAUDE = "claude"
    OPENAI = "openai"
    GEMINI = "gemini"


@dataclass
class AIConfig:
    provider: Provider = Provider.NONE
    model: str = ""
    api_key_env: str = ""
    max_tokens: int = 1024
    timeout_seconds: int = 60

    def api_key(self) -> Optional[str]:
        if not self.api_key_env:
            return None
        return os.environ.get(self.api_key_env) or None


DEFAULT_MODELS = {
    Provider.CLAUDE: "claude-sonnet-4-6",
    Provider.OPENAI: "gpt-4o",
    Provider.GEMINI: "gemini-1.5-pro",
}

DEFAULT_KEY_ENVS = {
    Provider.CLAUDE: "ANTHROPIC_API_KEY",
    Provider.OPENAI: "OPENAI_API_KEY",
    Provider.GEMINI: "GEMINI_API_KEY",
}


class AIAssistant(ABC):
    @abstractmethod
    def available(self) -> bool:
        ...

    @abstractmethod
    def enrich(self, prompt: str, text: str) -> str:
        """Return enriched text, or the original text unchanged on any failure."""
        ...


class NoopAssistant(AIAssistant):
    """Deterministic fallback: returns input unchanged. Never blocks."""

    def available(self) -> bool:
        return False

    def enrich(self, prompt: str, text: str) -> str:
        return text


class ClaudeAssistant(AIAssistant):
    def __init__(self, config: AIConfig):
        self.config = config

    def available(self) -> bool:
        return bool(self.config.api_key())

    def enrich(self, prompt: str, text: str) -> str:
        key = self.config.api_key()
        if not key:
            return text
        try:
            import requests
            resp = requests.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": self.config.model or DEFAULT_MODELS[Provider.CLAUDE],
                    "max_tokens": self.config.max_tokens,
                    "messages": [{"role": "user", "content": f"{prompt}\n\n---\n{text}"}],
                },
                timeout=self.config.timeout_seconds,
            )
            resp.raise_for_status()
            blocks = resp.json().get("content", [])
            out = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
            return out.strip() or text
        except Exception:
            return text


class OpenAIAssistant(AIAssistant):
    def __init__(self, config: AIConfig):
        self.config = config

    def available(self) -> bool:
        return bool(self.config.api_key())

    def enrich(self, prompt: str, text: str) -> str:
        key = self.config.api_key()
        if not key:
            return text
        try:
            import requests
            resp = requests.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={
                    "model": self.config.model or DEFAULT_MODELS[Provider.OPENAI],
                    "max_tokens": self.config.max_tokens,
                    "messages": [{"role": "user", "content": f"{prompt}\n\n---\n{text}"}],
                },
                timeout=self.config.timeout_seconds,
            )
            resp.raise_for_status()
            choices = resp.json().get("choices", [])
            out = choices[0]["message"]["content"] if choices else ""
            return out.strip() or text
        except Exception:
            return text


class GeminiAssistant(AIAssistant):
    def __init__(self, config: AIConfig):
        self.config = config

    def available(self) -> bool:
        return bool(self.config.api_key())

    def enrich(self, prompt: str, text: str) -> str:
        key = self.config.api_key()
        if not key:
            return text
        try:
            import requests
            model = self.config.model or DEFAULT_MODELS[Provider.GEMINI]
            resp = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}",
                headers={"Content-Type": "application/json"},
                json={"contents": [{"parts": [{"text": f"{prompt}\n\n---\n{text}"}]}]},
                timeout=self.config.timeout_seconds,
            )
            resp.raise_for_status()
            cands = resp.json().get("candidates", [])
            if cands:
                parts = cands[0].get("content", {}).get("parts", [])
                out = "".join(p.get("text", "") for p in parts)
                return out.strip() or text
            return text
        except Exception:
            return text


def make_assistant(provider: Provider | str = Provider.NONE, model: str = "") -> AIAssistant:
    """Factory. Returns NoopAssistant for NONE or unknown providers.

    Never raises on missing keys; availability is checked separately.
    """
    if isinstance(provider, str):
        try:
            provider = Provider(provider.lower())
        except ValueError:
            provider = Provider.NONE
    if provider == Provider.NONE:
        return NoopAssistant()
    config = AIConfig(
        provider=provider,
        model=model or DEFAULT_MODELS.get(provider, ""),
        api_key_env=DEFAULT_KEY_ENVS.get(provider, ""),
    )
    return {
        Provider.CLAUDE: ClaudeAssistant,
        Provider.OPENAI: OpenAIAssistant,
        Provider.GEMINI: GeminiAssistant,
    }[provider](config)
