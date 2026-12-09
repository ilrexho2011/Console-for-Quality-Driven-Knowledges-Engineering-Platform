"""Regenerate the golden runbook fixtures after an intentional format change.

The golden files (tests/golden/*.golden.md) are exact-match snapshots of the
generated runbooks for the PIPO/APIM/AEM fixtures. Faza 4/5 changed the document
format (INTEGRATION DESIGN CONTEXT section — gated to CPI iFlows only — and the
contrastive 2 FAILED + 1 SUCCESS evidence block), so these snapshots must be
regenerated intentionally.

Run once after reviewing the diff:

    python -m scripts.regenerate_golden          # writes the .golden.md files
    python -m scripts.regenerate_golden --check   # only prints what would change

Then re-run: pytest tests/integration/test_platform_metadata.py -q
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from platform_a.connectors.platform_detect import normalize_record
from platform_a.generators.eligibility import evaluate_candidate
from platform_a.generators.event_bridge import event_to_error_record, _evidence_from_raw
from platform_a.generators.error_artifacts import generate_pair

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures"
GOLDEN = ROOT / "tests" / "golden"

# (golden runbook filename, fixture rel path, platform, pair number)
CASES = [
    ("RB_PIPO_ADAPTER_ERROR.golden.md", "pipo/adapter_error.json", "pipo", 71),
    ("RB_APIM_HTTP_502.golden.md", "apim/backend_502.json", "apim", 72),
    ("RB_AEM_DELIVERY_TRANSIENT.golden.md", "aem/delivery_failure.json", "aem", 73),
    ("RB_S4H_IDOC_INBOUND_51.golden.md", "s4h/idoc/status_51.json", "s4h", 74),
    ("KB_S4H_IDOC_INBOUND_51.golden.md", "s4h/idoc/status_51.json", "s4h", 74),
]


def _render(rel: str, plat: str, num: int, kind: str) -> str:
    raw = json.loads((FIX / rel).read_text(encoding="utf-8"))["results"][0]
    ev = normalize_record(raw, platform=plat)
    cand = evaluate_candidate(ev, evidence=_evidence_from_raw(raw), raw=raw)
    rec = event_to_error_record(ev, cand, "RCMO", plat.upper() + "-RCMO", plat.upper(), raw)
    kb, rb = generate_pair(rec, number=num)
    return (kb if kind == "KB" else rb).render()


def main() -> None:
    check = "--check" in sys.argv
    changed = 0
    for name, rel, plat, num in CASES:
        path = GOLDEN / name
        if not (FIX / rel).is_file() or not path.is_file():
            continue
        kind = "KB" if name.startswith("KB") else "RB"
        new = _render(rel, plat, num, kind)
        old = path.read_text(encoding="utf-8") if path.is_file() else ""
        if new == old:
            print(f"  unchanged: {name}")
            continue
        changed += 1
        if check:
            print(f"  WOULD UPDATE: {name}")
        else:
            path.write_text(new, encoding="utf-8")
            print(f"  updated: {name}")
    print(f"{'(check) ' if check else ''}{changed} golden file(s) "
          f"{'would change' if check else 'updated'}.")


if __name__ == "__main__":
    main()
