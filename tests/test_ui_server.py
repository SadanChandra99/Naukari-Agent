"""The UI can run on the user's computer while the backend runs in a container: static UI + /api proxy + shared token."""
from __future__ import annotations

import http.client
import http.server
import importlib.util
import json
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ui_server", ROOT / "scripts" / "ui_server.py")
ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui)


class FakeBackend(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a) -> None:  # noqa: ANN002
        pass

    def _send(self, code: int, obj: dict) -> None:
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/api/v1/events"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for i in range(2):
                self.wfile.write(f"data: {i}\n\n".encode())
                self.wfile.flush()
            return
        self._send(200, {"path": self.path, "auth": self.headers.get("Authorization", "")})

    def do_POST(self) -> None:  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        self._send(201, {"len": n, "body": self.rfile.read(n).decode("latin1")[:20], "ctype": self.headers.get("Content-Type", "")})


@pytest.fixture()
def stack(tmp_path):
    back = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeBackend)
    threading.Thread(target=back.serve_forever, daemon=True).start()
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>APP</html>")
    (dist / "assets" / "a.js").write_text("console.log(1)")
    front = ui.make_server(f"http://127.0.0.1:{back.server_port}", "127.0.0.1", 0, dist)
    threading.Thread(target=front.serve_forever, daemon=True).start()
    yield front.server_port, back.server_port
    front.shutdown(); back.shutdown(); front.server_close(); back.server_close()


def call(port: int, method: str, path: str, body: bytes | None = None, headers: dict | None = None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request(method, path, body, headers or {})
    r = c.getresponse()
    return r.status, r.read(), r


def test_serves_the_ui_and_falls_back_to_the_app_for_routes(stack) -> None:
    front, _ = stack
    assert b"APP" in call(front, "GET", "/")[1]
    assert b"console.log" in call(front, "GET", "/assets/a.js")[1]
    assert b"APP" in call(front, "GET", "/users/jane/edit")[1]  # client-side route
    assert call(front, "GET", "/assets/missing.js")[0] == 404


def test_api_is_forwarded_with_the_token_and_uploads_survive(stack) -> None:
    front, _ = stack
    st, body, _r = call(front, "GET", "/api/v1/profiles?x=1", headers={"Authorization": "Bearer tok123"})
    assert st == 200 and json.loads(body) == {"path": "/api/v1/profiles?x=1", "auth": "Bearer tok123"}
    blob = b"%PDF" + b"\x00\xff" * 50000  # binary CV upload
    st, body, _r = call(front, "POST", "/api/v1/cv/preview", blob, {"Content-Type": "multipart/form-data; boundary=x"})
    assert st == 201 and json.loads(body)["len"] == len(blob) and json.loads(body)["ctype"].startswith("multipart/")


def test_event_stream_is_streamed_through(stack) -> None:
    front, _ = stack
    st, body, r = call(front, "GET", "/api/v1/events?token=t")
    assert st == 200 and r.getheader("Content-Type") == "text/event-stream" and body == b"data: 0\n\ndata: 1\n\n"


def test_backend_down_is_a_clear_502_not_a_crash(tmp_path) -> None:
    dist = tmp_path / "d"; dist.mkdir(); (dist / "index.html").write_text("x")
    front = ui.make_server("http://127.0.0.1:9", "127.0.0.1", 0, dist)  # nothing listens on port 9
    threading.Thread(target=front.serve_forever, daemon=True).start()
    try:
        st, body, _r = call(front.server_port, "GET", "/api/v1/profiles")
        assert st == 502 and "not reachable" in json.loads(body)["detail"]
    finally:
        front.shutdown(); front.server_close()


def test_token_is_created_once_in_env_and_reused(tmp_path, monkeypatch) -> None:
    (tmp_path / ".env.example").write_text("# API_TOKEN=\nAPP_ENV=local\nAPI_TOKEN=\n")
    monkeypatch.setattr(ui, "ROOT", tmp_path)
    monkeypatch.delenv("API_TOKEN", raising=False)  # other tests load the repo's .env into the process environment
    t1 = ui.ensure_token()
    assert len(t1) >= 24 and ui.ensure_token() == t1  # the container and the UI read the same value
    assert (tmp_path / ".env").read_text().count("API_TOKEN=") >= 1 and "APP_ENV=local" in (tmp_path / ".env").read_text()
    assert ui.find_token("") == t1 and ui.find_token("explicit") == "explicit"


def test_wrappers_exist_and_pass_the_mode() -> None:
    for name, mode in (("start-ui", "ui"), ("start-container", "container")):
        assert f"-Mode {mode}" in (ROOT / f"{name}.bat").read_text()
        assert f"start.sh {mode}" in (ROOT / f"{name}.sh").read_text() and (ROOT / f"{name}.sh").stat().st_mode & 0o111
        assert (ROOT / f"{name}.command").stat().st_mode & 0o111
    assert "--container" in (ROOT / "start.sh").read_text() and "$Mode" in (ROOT / "scripts" / "bootstrap.ps1").read_text()


def test_browser_server_uses_the_exact_playwright_version_the_container_installs() -> None:
    import re

    pinned = re.search(r"^playwright==([\w.]+)", (ROOT / "requirements.txt").read_text(), re.M).group(1)
    assert ui.playwright_version() == pinned  # client (container) and server (this computer) must match
    src = (ROOT / "scripts" / "ui_server.py").read_text()
    assert "--container-browser" in src and "host.docker.internal" in src and "BROWSER_WORKER_TOKEN" in src
    assert "NA_BROWSER__REMOTE_URL" in (ROOT / "docker-compose.yml").read_text()


def test_every_branch_is_published_and_can_be_run() -> None:
    import yaml

    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "docker-publish.yml").read_text())
    trig = wf.get(True) or wf["on"]  # YAML parses a bare `on` as True
    assert trig["push"]["branches"] == ["**"] and "v*" in trig["push"]["tags"]
    meta = next(s for s in wf["jobs"]["image"]["steps"] if s.get("id") == "meta")["with"]["tags"]
    assert "type=ref,event=branch" in meta and "latest" in meta and "is_default_branch" in meta  # latest stays the default branch only
    assert "--image" in (ROOT / "scripts" / "ui_server.py").read_text() and "AGENT_IMAGE" in (ROOT / "docker-compose.yml").read_text()
