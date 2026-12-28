"""The backend (in a container) drives Chromium on the user's own computer through a Playwright browser server - no VNC.
Real browser, real server process; only the website is a tiny local page."""
from __future__ import annotations

import asyncio
import http.server
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time

import pytest
from playwright.async_api import async_playwright

from app.config import ProfileCfg, load_settings
from app.naukri.browser import NaukriSession, launch_browser

PAGE = b"""<html><body><input id=f type=file>
<script>f.onchange=async()=>{const x=f.files[0];document.title='got '+x.name+' '+(await x.text()).length}</script></body></html>"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Site(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a) -> None:  # noqa: ANN002
        pass

    def do_GET(self) -> None:  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE)


@pytest.fixture()
def worker():
    port, secret = free_port(), "s3cret-path-token-123456"
    p = subprocess.Popen([sys.executable, "-m", "playwright", "run-server", "--host", "127.0.0.1", "--port", str(port), "--path", f"/{secret}"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    yield f"ws://127.0.0.1:{port}/{secret}", port, secret
    os.killpg(os.getpgid(p.pid), signal.SIGTERM)  # the server's node child too, not only python
    p.wait(10)


@pytest.fixture()
def site():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/"
    srv.shutdown(); srv.server_close()


def test_remote_browser_runs_pages_and_receives_uploaded_files(worker, site, tmp_path) -> None:
    asyncio.run(_test_remote_browser_runs_pages_and_receives_uploaded_files(worker, site, tmp_path))


async def _test_remote_browser_runs_pages_and_receives_uploaded_files(worker, site, tmp_path) -> None:
    ws, _, _ = worker
    cv = tmp_path / "resume.txt"
    cv.write_text("x" * 4321)  # lives on the CLIENT (the container); Playwright must stream it to the browser
    async with async_playwright() as pw:
        browser = await launch_browser(pw, headless=True, args=["--no-sandbox"], remote_url=ws)
        ctx = await browser.new_context()
        page = await ctx.new_page()
        await page.goto(site)
        await page.set_input_files("#f", str(cv))
        await page.wait_for_function("document.title.startsWith('got')")
        assert await page.title() == "got resume.txt 4321"
        async with page.expect_file_chooser() as fc:  # the "Autofill with resume" flow
            await page.evaluate("f.click()")
        await (await fc.value).set_files(str(cv))
        await browser.close()


def test_wrong_secret_cannot_drive_the_browser(worker) -> None:
    asyncio.run(_test_wrong_secret_cannot_drive_the_browser(worker))


async def _test_wrong_secret_cannot_drive_the_browser(worker) -> None:
    _, port, _ = worker
    async with async_playwright() as pw:
        with pytest.raises(Exception):  # noqa: B017, PT011
            await launch_browser(pw, headless=True, args=[], remote_url=f"ws://127.0.0.1:{port}/wrong-path-token-000000")


def test_naukri_session_uses_the_remote_browser_when_configured(worker, site, tmp_path, monkeypatch) -> None:
    asyncio.run(_test_naukri_session_uses_the_remote_browser_when_configured(worker, site, tmp_path, monkeypatch))


async def _test_naukri_session_uses_the_remote_browser_when_configured(worker, site, tmp_path, monkeypatch) -> None:
    ws, _, _ = worker
    cfg = tmp_path / "c.yaml"
    cfg.write_text(json.dumps({"storage": {"data_dir": str(tmp_path / "d")}, "browser": {"remote_url": ws, "headless": True}, "app_env": "cloud"}))
    s = load_settings(cfg, env={})
    assert s.browser.remote_url == ws and s.browser.headless is True
    monkeypatch.setenv("CONTAINER", "1")  # inside the container --no-sandbox is added; it must NOT be sent to the host's Chrome
    async with NaukriSession(s, ProfileCfg(name="u")) as sess:
        await sess.page.goto(site)
        assert await sess.page.locator("#f").count() == 1


def test_headless_is_not_forced_when_the_browser_is_remote(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("VNC", raising=False)
    local = tmp_path / "a.yaml"
    local.write_text(json.dumps({"app_env": "cloud", "browser": {"headless": False}}))
    assert load_settings(local, env={}).browser.headless is True  # a server without a screen
    remote = tmp_path / "b.yaml"
    remote.write_text(json.dumps({"app_env": "cloud", "browser": {"headless": False, "remote_url": "ws://h:1/x"}}))
    assert load_settings(remote, env={}).browser.headless is False  # the window opens on the user's desktop
