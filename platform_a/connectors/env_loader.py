"""Tiny .env loader (standard library only).

Reads KEY=VALUE lines from a .env file into os.environ WITHOUT overwriting
variables that are already set in the real environment. This keeps secrets out
of source while letting the platform pick up credentials from platform_a/.env.

No external dependency (python-dotenv) is required.
"""

from __future__ import annotations

import os
from pathlib import Path


def _default_env_path() -> Path:
    # platform_a/.env relative to this file (connectors/ -> platform_a/)
    return Path(__file__).resolve().parent.parent / ".env"


def load_env(path: str | Path | None = None, override: bool = False) -> dict[str, str]:
    """Load KEY=VALUE pairs from a .env file into os.environ.

    - Lines starting with '#' or blank lines are ignored.
    - Surrounding single/double quotes are stripped from the value.
    - Existing environment variables are preserved unless override=True.
    Returns the dict of values that were applied.
    """
    env_path = Path(path) if path else _default_env_path()
    applied: dict[str, str] = {}
    if not env_path.exists():
        return applied
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if not key:
            continue
        if override or key not in os.environ:
            os.environ[key] = value
        applied[key] = value
    return applied
