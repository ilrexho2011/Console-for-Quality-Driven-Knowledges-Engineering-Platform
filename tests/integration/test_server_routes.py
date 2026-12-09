"""Integration tests — exhaustive coverage of the server's pure routing.

Every route_get / route_post branch is exercised in-process (no socket), so the
routing logic is fully covered and regression-protected.
"""

import json
import os

from orchestrator.server import route_get, route_post, _render_page, _zip_knowledge, _doc_content
from orchestrator.full_pipeline import run_full_pipeline, PipelineOptions

FIX = os.path.join(os.path.dirname(__file__), "..", "fixtures")
CPI = os.path.join(FIX, "cpi", "mpl_sample.json")


def _run(root):
    res = route_post("/api/pipeline",
                     {"platform": "cpi", "source": CPI, "promote": True}, str(root))
    return json.loads(res.body.decode())["full_state"]["run_id"]


def test_get_index_serves_html(tmp_path):
    resp = route_get("/", {}, str(tmp_path))
    assert resp.code == 200 and resp.ctype == "text/html"
    assert b"Integration monitoring" in resp.body


def test_get_index_html_alias(tmp_path):
    assert route_get("/index.html", {}, str(tmp_path)).code == 200


def test_get_state(tmp_path):
    _run(tmp_path)
    resp = route_get("/api/state", {}, str(tmp_path))
    assert resp.code == 200
    assert "run_count" in json.loads(resp.body.decode())


def test_get_monitoring(tmp_path):
    _run(tmp_path)
    resp = route_get("/api/monitoring", {}, str(tmp_path))
    assert resp.code == 200
    assert "totals" in json.loads(resp.body.decode())


def test_get_full_state(tmp_path):
    _run(tmp_path)
    resp = route_get("/api/full-state", {}, str(tmp_path))
    body = json.loads(resp.body.decode())
    assert resp.code == 200
    assert {"monitoring", "benchmark", "feedback", "packages"} <= set(body)


def test_get_connections(tmp_path):
    # connections probe should not raise even with no .env (Local-MPL fallback)
    resp = route_get("/api/connections", {}, str(tmp_path))
    assert resp.code in (200, 500)  # 200 normally; 500 only if probe import fails


def test_get_scan_ok(tmp_path):
    resp = route_get("/api/scan", {"source": [os.path.join(FIX, "s4h")]}, str(tmp_path))
    assert resp.code == 200
    assert json.loads(resp.body.decode())["records"] > 0


def test_get_scan_missing_source(tmp_path):
    assert route_get("/api/scan", {}, str(tmp_path)).code == 400


def test_get_scan_bad_source(tmp_path):
    resp = route_get("/api/scan", {"source": ["/no/such/path"]}, str(tmp_path))
    assert resp.code in (200, 500)  # empty scan or handled error, never crash


def test_get_platforms(tmp_path):
    resp = route_get("/api/platforms", {}, str(tmp_path))
    assert "platforms" in json.loads(resp.body.decode())


def test_get_run_card(tmp_path):
    rid = _run(tmp_path)
    resp = route_get(f"/api/runs/{rid}", {}, str(tmp_path))
    assert resp.code == 200


def test_get_run_card_missing(tmp_path):
    assert route_get("/api/runs/NOPE", {}, str(tmp_path)).code == 404


def test_get_download_missing(tmp_path):
    assert route_get("/api/runs/NOPE/download", {}, str(tmp_path)).code == 404


def test_get_doc_missing_run(tmp_path):
    resp = route_get("/api/runs/NOPE/doc", {"file": ["x.md"]}, str(tmp_path))
    assert resp.code == 404


def test_get_unknown(tmp_path):
    assert route_get("/api/whatever", {}, str(tmp_path)).code == 404


def test_post_resume(tmp_path):
    rid = _run(tmp_path)
    resp = route_post(f"/api/runs/{rid}/resume", {"promote": True}, str(tmp_path))
    assert resp.code == 200


def test_post_resume_missing(tmp_path):
    resp = route_post("/api/runs/NOPE/resume", {}, str(tmp_path))
    assert resp.code == 404


def test_post_pipeline_error_surface(tmp_path):
    # a non-existent source makes monitor fail -> pipeline returns non-OK exit,
    # but the route still responds 200 with the exit_code embedded
    resp = route_post("/api/pipeline",
                      {"platform": "cpi", "source": "/no/such.json"}, str(tmp_path))
    assert resp.code == 200
    assert json.loads(resp.body.decode())["exit_code"] != 0


def test_post_unknown(tmp_path):
    assert route_post("/api/nope", {}, str(tmp_path)).code == 404


def test_helpers_directly(tmp_path):
    rid = _run(tmp_path)
    z = _zip_knowledge(rid, str(tmp_path))
    assert z and z[:2] == b"PK"
    assert _zip_knowledge("NOPE", str(tmp_path)) is None
    # doc helper
    fs = json.loads(route_get("/api/full-state", {}, str(tmp_path)).body.decode())
    f0 = fs["packages"][0]["file"]
    doc = _doc_content(rid, f0, str(tmp_path))
    assert doc["file"] == f0
    assert _doc_content("NOPE", f0, str(tmp_path)) is None
    assert _doc_content(rid, "missing.md", str(tmp_path)) is None


# ---------- inventory routes (v8.0) ----------

def test_inventory_export_unavailable(tmp_path, monkeypatch):
    # no .env -> system unavailable, 409
    for k in list(__import__("os").environ):
        if k.startswith(("SAP_", "APIM_", "AEM_", "PIPO_")):
            monkeypatch.delenv(k, raising=False)
    resp = route_post("/api/inventory/cpi/export", {}, str(tmp_path))
    assert resp.code == 409
    body = json.loads(resp.body.decode())
    assert body["status"] == "unavailable"
    assert body["message"] == "system unavailable"


def test_inventory_export_unknown_system(tmp_path):
    resp = route_post("/api/inventory/zzz/export", {}, str(tmp_path))
    assert resp.code == 404


def test_inventory_download_unknown_system(tmp_path):
    resp = route_get("/api/inventory/zzz/download", {}, str(tmp_path))
    assert resp.code == 404


def test_inventory_download_empty(tmp_path, monkeypatch):
    # nothing exported yet -> 404 with "system unavailable" message
    monkeypatch.chdir(tmp_path)
    resp = route_get("/api/inventory/cpi/download", {}, str(tmp_path))
    assert resp.code == 404
    body = json.loads(resp.body.decode())
    assert body["error"] == "system unavailable"


def test_inventory_download_after_export(tmp_path, monkeypatch):
    # seed a fake exported inventory and confirm the zip downloads
    monkeypatch.chdir(tmp_path)
    inv = tmp_path / "inventory" / "cpi"
    inv.mkdir(parents=True)
    (inv / "integration_packages.json").write_text('[{"Id":"PKG1"}]')
    (inv / "manifest.json").write_text('{"system":"cpi"}')
    resp = route_get("/api/inventory/cpi/download", {}, str(tmp_path))
    assert resp.code == 200
    assert resp.ctype == "application/zip"
    assert resp.body[:2] == b"PK"
    assert "Content-Disposition" in (resp.headers or {})


# ---------- benchmark RUN selector (v9.0) ----------

def _gen_run(tmp_path, run_id):
    from orchestrator.full_pipeline import run_full_pipeline, PipelineOptions
    import os
    cpi = os.path.join(os.path.dirname(__file__), "..", "fixtures", "cpi", "mpl_sample.json")
    run_full_pipeline(PipelineOptions(platform="cpi", source=cpi, promote=False),
                      str(tmp_path), run_id=run_id)


def test_runs_list_only_runs_with_docs(tmp_path):
    _gen_run(tmp_path, "RUN-20260101-001")
    # an empty run dir should not appear
    (tmp_path / "RUN-EMPTY").mkdir()
    resp = route_get("/api/runs", {}, str(tmp_path))
    assert resp.code == 200
    runs = json.loads(resp.body.decode())["runs"]
    ids = [r["run_id"] for r in runs]
    assert "RUN-20260101-001" in ids
    assert "RUN-EMPTY" not in ids
    r0 = next(r for r in runs if r["run_id"] == "RUN-20260101-001")
    assert r0["documents"] == 8


def test_benchmark_on_existing_run_chains_promote(tmp_path):
    _gen_run(tmp_path, "RUN-20260101-002")
    resp = route_post("/api/runs/RUN-20260101-002/benchmark", {}, str(tmp_path))
    assert resp.code == 200
    body = json.loads(resp.body.decode())
    assert body["benchmark_status"] == "PASSED"
    fs = body["full_state"]
    assert fs["benchmark"]["overall"] >= 80
    assert fs["feedback"]["decision"] == "promote"
    assert len(fs["packages"]) == 8


def test_benchmark_on_missing_run(tmp_path):
    resp = route_post("/api/runs/RUN-NOPE/benchmark", {}, str(tmp_path))
    assert resp.code == 404


def test_full_state_focus_param(tmp_path):
    _gen_run(tmp_path, "RUN-20260101-003")
    # focus on a specific run returns its packages
    resp = route_get("/api/full-state", {"focus": ["RUN-20260101-003"]}, str(tmp_path))
    assert resp.code == 200
    fs = json.loads(resp.body.decode())
    assert len(fs["packages"]) == 8
