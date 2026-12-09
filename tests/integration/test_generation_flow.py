"""Integration tests — the live generation flow that the dashboard drives.

Covers the v6.0 wiring through the server's PURE routing functions
(route_get / route_post), so every branch is exercised in-process:
- GLOBAL incremental pair numbers continuing across runs (scans runs/)
- selectable document version flowing into filenames and IDs
- automatic promotion when the benchmark clears the threshold
- /api/pipeline reads version + duplicate_block from the body
- /api/runs/<id>/download (zip) and /api/runs/<id>/doc (content + traversal guard)
"""

import json
import os
import re
import glob

from orchestrator.full_pipeline import run_full_pipeline, PipelineOptions
from orchestrator.dashboard_state import build_full_dashboard
from orchestrator.server import route_get, route_post
from platform_a.generators.pair_builder import highest_pair_number

FIX = os.path.join(os.path.dirname(__file__), "..", "fixtures")
CPI = os.path.join(FIX, "cpi", "mpl_sample.json")


def _nums(runs_root):
    out = set()
    for f in glob.glob(os.path.join(runs_root, "*", "knowledge", "*", "*.md")):
        for m in re.findall(r"P[1-4]-(\d{4})", open(f).read()):
            out.add(int(m))
    return sorted(out)


def _post(path, body, root):
    return json.loads(route_post(path, body, str(root)).body.decode())


def _get(path, root, query=None):
    resp = route_get(path, query or {}, str(root))
    return resp


# ---- incremental global IDs ----

def test_pair_numbers_are_global_and_incremental(tmp_path):
    root = str(tmp_path)
    run_full_pipeline(PipelineOptions(platform="cpi", source=CPI, promote=True),
                      root, run_id="RUN-1")
    first = _nums(root)
    assert first == list(range(1, len(first) + 1))   # single sequence from 1

    run_full_pipeline(PipelineOptions(platform="cpi", source=CPI, promote=True),
                      root, run_id="RUN-2")
    allnums = _nums(root)
    assert allnums == list(range(1, len(allnums) + 1))  # continues, no restart
    assert max(allnums) > max(first)
    assert highest_pair_number(root) == max(allnums)


def test_kb_and_rb_share_the_same_number(tmp_path):
    root = str(tmp_path)
    run_full_pipeline(PipelineOptions(platform="cpi", source=CPI, promote=True),
                      root, run_id="RUN-PAIR")
    gen = json.load(open(os.path.join(root, "RUN-PAIR", "generation.json")))
    for p in gen["pairs_detail"]:
        assert p["kedb_id"].split("-")[-1] == p["runbook_id"].split("-")[-1]


def test_eligibility_by_platform_is_emitted_and_flows_to_dashboard(tmp_path):
    # Per-system KB+RB candidate / duplicate-in-batch breakdown (CPI/APIM/AEM/
    # PIPO/S4H). The CPI fixture -> a CPI bucket; the field must reach the
    # dashboard state so the UI can render per-system chips.
    root = str(tmp_path)
    run_full_pipeline(PipelineOptions(platform="cpi", source=CPI, promote=False),
                      root, run_id="RUN-ELIG")
    gen = json.load(open(os.path.join(root, "RUN-ELIG", "generation.json")))
    ebp = gen.get("eligibility_by_platform") or {}
    assert "CPI" in ebp
    assert ebp["CPI"]["eligible"] >= 1
    assert set(ebp["CPI"]) >= {"eligible", "ineligible", "duplicate"}
    from orchestrator.dashboard_state import build_full_dashboard
    fs = build_full_dashboard(root)
    assert fs["generation"]["eligibility_by_platform"]["CPI"]["eligible"] >= 1


def test_selectable_version_flows_into_filenames(tmp_path):
    root = str(tmp_path)
    run_full_pipeline(PipelineOptions(platform="cpi", source=CPI, version="v3",
                                      promote=True), root, run_id="RUN-V3")
    files = glob.glob(os.path.join(root, "RUN-V3", "knowledge", "*", "*.md"))
    assert files and all(f.endswith("_v3.md") for f in files)


def test_auto_promote_when_benchmark_passes(tmp_path):
    root = str(tmp_path)
    run_full_pipeline(PipelineOptions(platform="cpi", source=CPI, promote=True),
                      root, run_id="RUN-PROMO")
    fs = build_full_dashboard(root)
    assert fs["benchmark"]["overall"] >= 80
    assert fs["feedback"]["decision"] == "promote"


def test_full_state_documents_carry_version_and_score(tmp_path):
    root = str(tmp_path)
    run_full_pipeline(PipelineOptions(platform="cpi", source=CPI, version="v2",
                                      promote=True), root, run_id="RUN-FS")
    fs = build_full_dashboard(root)
    assert fs["packages"]
    for d in fs["packages"]:
        assert d["version"] == "v2"
        assert d["overall"] > 0
        assert d["file"].endswith("_v2.md")


# ---- server routing (pure functions, fully covered) ----

def test_pipeline_route_reads_version_and_dup(tmp_path):
    res = _post("/api/pipeline",
                {"platform": "cpi", "source": CPI, "version": "v4",
                 "duplicate_block": True, "promote": True}, tmp_path)
    assert res["exit_code"] == 0
    fs = res["full_state"]
    assert fs["packages"] and all(d["version"] == "v4" for d in fs["packages"])


def test_pipeline_route_always_new_run(tmp_path):
    # two clicks with no run_id -> two distinct runs
    _post("/api/pipeline", {"platform": "cpi", "source": CPI, "promote": True}, tmp_path)
    _post("/api/pipeline", {"platform": "cpi", "source": CPI, "promote": True}, tmp_path)
    runs = [p for p in os.listdir(tmp_path) if p.startswith("RUN")]
    assert len(runs) == 2


def test_download_zip_route(tmp_path):
    res = _post("/api/pipeline", {"platform": "cpi", "source": CPI, "promote": True}, tmp_path)
    rid = res["full_state"]["run_id"]
    resp = _get(f"/api/runs/{rid}/download", tmp_path)
    assert resp.code == 200
    assert resp.ctype == "application/zip"
    assert resp.body[:2] == b"PK"
    assert "Content-Disposition" in (resp.headers or {})


def test_download_zip_missing_run(tmp_path):
    resp = _get("/api/runs/NOPE/download", tmp_path)
    assert resp.code == 404


def test_doc_view_route(tmp_path):
    res = _post("/api/pipeline", {"platform": "cpi", "source": CPI, "promote": True}, tmp_path)
    fs = res["full_state"]
    rid, f0 = fs["run_id"], fs["packages"][0]["file"]
    resp = _get(f"/api/runs/{rid}/doc", tmp_path, {"file": [f0]})
    assert resp.code == 200
    doc = json.loads(resp.body.decode())
    assert doc["file"] == f0 and len(doc["content"]) > 50
    assert doc["subdir"] in ("KB", "RB", "DOC")


def test_doc_view_rejects_traversal(tmp_path):
    res = _post("/api/pipeline", {"platform": "cpi", "source": CPI, "promote": True}, tmp_path)
    rid = res["full_state"]["run_id"]
    resp = _get(f"/api/runs/{rid}/doc", tmp_path, {"file": ["../../etc/passwd"]})
    assert resp.code == 404  # basename-only -> not found, never escapes


def test_scan_route_requires_source(tmp_path):
    resp = _get("/api/scan", tmp_path, {})
    assert resp.code == 400


def test_platforms_route(tmp_path):
    resp = _get("/api/platforms", tmp_path)
    assert resp.code == 200
    assert "platforms" in json.loads(resp.body.decode())


def test_unknown_route_404(tmp_path):
    assert _get("/api/nope", tmp_path).code == 404
    assert route_post("/api/nope", {}, str(tmp_path)).code == 404
