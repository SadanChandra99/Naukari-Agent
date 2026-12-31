"""Attaching to the user's Chrome retries a transient refusal and explains a persistent one."""
from __future__ import annotations

import asyncio

import pytest

from app.naukri import browser


class _Chromium:
    def __init__(self, fail_times: int) -> None:
        self.calls, self.fail_times = 0, fail_times

    async def connect_over_cdp(self, target: str, timeout: int = 0):  # noqa: ANN201
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError("Browser context management is not supported.")
        return "browser"


class _PW:
    def __init__(self, fail_times: int) -> None:
        self.chromium = _Chromium(fail_times)


@pytest.fixture(autouse=True)
def _fast(monkeypatch) -> None:
    async def no_wake(_t: str) -> bool:
        return True
    monkeypatch.setattr(browser, "wake_chrome", no_wake)
    async def nap(_s: float) -> None:
        return None
    monkeypatch.setattr(browser.asyncio, "sleep", nap)


def test_transient_refusal_is_retried() -> None:
    pw = _PW(fail_times=2)
    assert asyncio.run(browser._connect_cdp(pw, "http://127.0.0.1:9222")) == "browser"
    assert pw.chromium.calls == 3


def test_persistent_refusal_gives_the_start_instructions() -> None:
    pw = _PW(fail_times=99)
    with pytest.raises(browser.BrowserUnavailable, match="remote-debugging-port=9222"):
        asyncio.run(browser._connect_cdp(pw, "http://127.0.0.1:9222"))
    assert pw.chromium.calls == 3


def test_the_context_management_error_wakes_chrome_before_the_retry(monkeypatch) -> None:
    woken: list[str] = []

    async def wake(t: str) -> bool:
        woken.append(t)
        return True

    monkeypatch.setattr(browser, "wake_chrome", wake)
    pw = _PW(fail_times=1)
    assert asyncio.run(browser._connect_cdp(pw, "http://127.0.0.1:9222")) == "browser"
    assert woken == ["http://127.0.0.1:9222"]


def test_other_errors_do_not_trigger_the_wake_up(monkeypatch) -> None:
    woken: list[str] = []

    async def wake(t: str) -> bool:
        woken.append(t)
        return True

    class Other(_Chromium):
        async def connect_over_cdp(self, target: str, timeout: int = 0):  # noqa: ANN201
            raise RuntimeError("connect ECONNREFUSED 127.0.0.1:9222")

    monkeypatch.setattr(browser, "wake_chrome", wake)
    pw = _PW(0)
    pw.chromium = Other(0)
    with pytest.raises(browser.BrowserUnavailable):
        asyncio.run(browser._connect_cdp(pw, "http://127.0.0.1:9222"))
    assert woken == []


def test_wake_chrome_speaks_the_devtools_websocket_protocol() -> None:
    """A tiny fake Chrome: HTTP /json/version, a WebSocket upgrade, then JSON commands."""
    import base64
    import hashlib
    import json
    import struct

    from app.naukri.cdp_wake import wake_chrome

    seen: list[str] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode()
        port = writer.get_extra_info("sockname")[1]
        if head.startswith("GET /json/version"):
            body = json.dumps({"webSocketDebuggerUrl": f"ws://127.0.0.1:{port}/devtools/browser/abc"}).encode()
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
        else:
            key = next(line.split(": ")[1] for line in head.split("\r\n") if line.lower().startswith("sec-websocket-key"))
            accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            writer.write(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n".encode())
            for _ in range(2):
                b1, b2 = await reader.readexactly(2)
                n = b2 & 0x7F
                if n == 126:
                    n = struct.unpack(">H", await reader.readexactly(2))[0]
                mask = await reader.readexactly(4)
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(await reader.readexactly(n)))
                msg = json.loads(data)
                seen.append(msg["method"])
                reply = json.dumps({"id": msg["id"], "result": {"browserContextId": "CTX"} if msg["method"].startswith("Target.create") else {}}).encode()
                writer.write(bytes([0x81, len(reply)]) + reply)
                await writer.drain()
        await writer.drain()
        writer.close()

    async def go() -> bool:
        srv = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        try:
            return await wake_chrome(f"http://127.0.0.1:{port}", timeout=5)
        finally:
            srv.close()

    assert asyncio.run(go()) is True
    assert seen == ["Target.createBrowserContext", "Target.disposeBrowserContext"]
