"""Heal the user's own Chromium/Chrome (remote-debugging port) with plain DevTools commands, standard library only.

* wake_chrome: a browser that answers "Browser context management is not supported" usually accepts the very next
  `Target.createBrowserContext`, after which attaching works again. We send that one command (and remove the context again).
* reset_contexts: dispose every browser context left behind by an earlier crashed or killed run ("browser contamination"), so the next run
  starts from a clean browser. Only contexts the agent created (never the browser's own default window) are touched.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import struct
import urllib.request
from urllib.parse import urlsplit

log = logging.getLogger(__name__)


def _frame(payload: bytes) -> bytes:
    mask = os.urandom(4)
    n = len(payload)
    head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n))
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


async def _read_frame(r: asyncio.StreamReader) -> bytes:
    b1, b2 = await r.readexactly(2)
    n = b2 & 0x7F
    if n == 126:
        n = struct.unpack(">H", await r.readexactly(2))[0]
    elif n == 127:
        n = struct.unpack(">Q", await r.readexactly(8))[0]
    data = await r.readexactly(n)
    if b1 & 0x0F == 0x8:  # close
        raise ConnectionError("closed by Chrome")
    return data


async def wake_chrome(target: str, timeout: float = 10.0) -> bool:
    """`target` is http://<ip>:<port>. Returns True if the browser accepted a create+dispose of a throw-away browser context."""
    return await _best_effort(target, timeout, _wake_ops)


async def reset_contexts(target: str, timeout: float = 15.0) -> int:
    """Dispose all non-default browser contexts. Returns how many were removed (-1 if the browser could not be reached)."""
    out = await _best_effort(target, timeout, _reset_ops)
    return out if isinstance(out, int) and not isinstance(out, bool) else -1


async def _best_effort(target: str, timeout: float, ops):  # noqa: ANN001, ANN202
    try:
        return await asyncio.wait_for(_with_session(target, ops), timeout)
    except Exception as e:  # noqa: BLE001 - best effort: the caller retries the normal attach anyway
        log.warning("could not talk to the browser at %s: %s: %s", target, type(e).__name__, e)
        return False if ops is _wake_ops else None


async def _wake_ops(call) -> bool:  # noqa: ANN001
    made = await call("Target.createBrowserContext")
    ctx = (made.get("result") or {}).get("browserContextId")
    if not ctx:
        return False
    await call("Target.disposeBrowserContext", browserContextId=ctx)
    return True


async def _reset_ops(call) -> int:  # noqa: ANN001
    got = await call("Target.getBrowserContexts")
    ids = [c for c in (got.get("result") or {}).get("browserContextIds", []) if c]  # the default context is not in this list
    for c in ids:
        await call("Target.disposeBrowserContext", browserContextId=c)
    return len(ids)


async def _with_session(target: str, ops):  # noqa: ANN001, ANN202
    u = urlsplit(target)
    host, port = u.hostname or "127.0.0.1", u.port or 9222

    def version() -> str:
        req = urllib.request.Request(f"http://{host}:{port}/json/version", headers={"Host": f"{host}:{port}"})
        with urllib.request.urlopen(req, timeout=5) as resp:  # noqa: S310 - http to the user's own browser
            return json.load(resp)["webSocketDebuggerUrl"]

    ws = await asyncio.to_thread(version)
    path = "/" + ws.split("/", 3)[3]
    r, w = await asyncio.open_connection(host, port)
    try:
        key = base64.b64encode(os.urandom(16)).decode()
        w.write(f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        await w.drain()
        head = await r.readuntil(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n", 1)[0] + b" ":
            raise ConnectionError(head.split(b"\r\n", 1)[0].decode("latin1"))
        n = 0

        async def call(method: str, **params: object) -> dict:
            nonlocal n
            n += 1
            w.write(_frame(json.dumps({"id": n, "method": method, "params": params}).encode()))
            await w.drain()
            while True:
                msg = json.loads(await _read_frame(r))
                if msg.get("id") == n:
                    return msg

        return await ops(call)
    finally:
        with contextlib.suppress(Exception):
            w.close()
            await w.wait_closed()
