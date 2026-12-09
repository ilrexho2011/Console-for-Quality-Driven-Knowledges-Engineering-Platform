"""Integration tests — the HTTP Handler adapter and the live server lifecycle.

The Handler is exercised with a fake socket so the request/response glue
(do_GET, do_POST, _emit, _json_body) is covered without binding a port. The
serve() lifecycle is smoke-tested over a real ephemeral socket.
"""

import io
import json
import os
import socket
import threading
import time
import urllib.request as U

from orchestrator.server import Handler, serve

FIX = os.path.join(os.path.dirname(__file__), "..", "fixtures")
CPI = os.path.join(FIX, "cpi", "mpl_sample.json")


class _FakeSocket:
    """Minimal socket stand-in so BaseHTTPRequestHandler can be driven directly."""
    def __init__(self, raw: bytes):
        self._rfile = io.BytesIO(raw)
        self.wfile = io.BytesIO()

    def makefile(self, mode, *a, **k):
        return self.wfile if "w" in mode else self._rfile

    def sendall(self, data):  # some Python versions write via sendall
        self.wfile.write(data)


def _drive(method: str, path: str, runs_root: str, body: bytes = b"") -> bytes:
    headers = f"{method} {path} HTTP/1.1\r\nHost: x\r\n"
    if body:
        headers += f"Content-Length: {len(body)}\r\n"
    raw = (headers + "\r\n").encode() + body
    Handler.runs_root = runs_root
    sock = _FakeSocket(raw)
    # construct without running __init__'s handle loop side effects we don't want
    h = Handler.__new__(Handler)
    h.rfile = sock.makefile("rb")
    h.wfile = sock.makefile("wb")
    h.client_address = ("127.0.0.1", 0)
    h.requestline = ""
    h.request_version = "HTTP/1.1"
    h.command = method
    # parse the request line/headers the way BaseHTTPRequestHandler expects
    h.raw_requestline = h.rfile.readline()
    h.parse_request()
    if method == "GET":
        h.do_GET()
    else:
        h.do_POST()
    return sock.wfile.getvalue()


def test_handler_do_get_index(tmp_path):
    out = _drive("GET", "/api/platforms", str(tmp_path))
    assert b"200" in out.split(b"\r\n", 1)[0]
    assert b"platforms" in out


def test_handler_do_post_pipeline(tmp_path):
    body = json.dumps({"platform": "cpi", "source": CPI, "promote": True}).encode()
    out = _drive("POST", "/api/pipeline", str(tmp_path), body)
    assert b"200" in out.split(b"\r\n", 1)[0]
    assert b"full_state" in out


def test_handler_emits_binary_zip(tmp_path):
    body = json.dumps({"platform": "cpi", "source": CPI, "promote": True}).encode()
    _drive("POST", "/api/pipeline", str(tmp_path), body)
    runs = [p for p in os.listdir(tmp_path) if p.startswith("RUN")]
    out = _drive("GET", f"/api/runs/{runs[0]}/download", str(tmp_path))
    assert b"application/zip" in out
    assert b"Content-Disposition" in out


def test_handler_empty_body(tmp_path):
    # POST with no body -> _json_body returns {} -> unknown route 404 path works
    out = _drive("POST", "/api/nope", str(tmp_path))
    assert b"404" in out.split(b"\r\n", 1)[0]


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_serve_lifecycle_real_socket(tmp_path):
    port = _free_port()
    t = threading.Thread(target=lambda: serve(str(tmp_path), port, open_browser=False),
                         daemon=True)
    t.start()
    time.sleep(0.7)
    data = json.loads(U.urlopen(f"http://127.0.0.1:{port}/api/platforms").read())
    assert "platforms" in data


def test_main_invokes_serve(monkeypatch, tmp_path):
    called = {}
    import orchestrator.server as srv
    monkeypatch.setattr(srv, "serve",
                        lambda runs_root, port, open_browser: called.update(
                            runs_root=runs_root, port=port, open_browser=open_browser))
    rc = srv.main(["--runs-root", str(tmp_path), "--port", "0", "--no-browser"])
    assert rc == 0
    assert called["runs_root"] == str(tmp_path)
    assert called["open_browser"] is False


def test_full_state_error_branch(monkeypatch, tmp_path):
    # force build_full_dashboard to raise so the /api/full-state 500 path runs
    import orchestrator.server as srv
    def boom(_): raise RuntimeError("kaboom")
    monkeypatch.setattr(srv, "build_full_dashboard", boom)
    # full-state has no try/except, but the pipeline POST wraps it -> 500
    body = {"platform": "cpi",
            "source": os.path.join(FIX, "cpi", "mpl_sample.json"), "promote": True}
    resp = srv.route_post("/api/pipeline", body, str(tmp_path))
    assert resp.code == 500
    assert "error" in json.loads(resp.body.decode())
