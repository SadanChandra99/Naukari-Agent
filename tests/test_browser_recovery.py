"""A browser problem stops every run, cleans the browser and starts the interrupted runs again: the user does nothing."""
from __future__ import annotations

import asyncio
import time

import pytest
from playwright.async_api import Error as PlaywrightError

from app.agent import RunOutcome
from app.errors import BrowserUnavailable
from app.naukri import browser
from app.runtime import manager as mgr_mod
from tests.test_api_v1 import H, add_user, env, wait_for  # noqa: F401


def start(env, *names: str) -> None:
    assert env.c.post("/api/v1/runs", json={"profiles": list(names), "kind": "cycle"}, headers=H).status_code == 202


@pytest.fixture()
def world(env, monkeypatch):  # noqa: F811
    st = {"healed": False, "heal_calls": 0, "heal_ok": True, "starts": [], "events": []}
    env.bus.hooks.append(lambda ev: st["events"].append(ev))

    async def run(kind: str, profile: str) -> RunOutcome:
        st["starts"].append(profile)
        if profile.startswith("broken") and not st["healed"]:
            return RunOutcome(False, "browser: cannot reach the browser on your computer")
        if profile.startswith("hold"):
            await asyncio.Event().wait()
        return RunOutcome(True, "ok")

    async def heal(url: str, wait_seconds: float = 90.0):  # noqa: ANN202
        st["heal_calls"] += 1
        st["healed"] = st["heal_ok"]
        return (st["heal_ok"], "" if st["heal_ok"] else "no answer")

    monkeypatch.setattr(env.agent, "run", run)
    monkeypatch.setattr(mgr_mod, "heal_browser", heal)
    return st


def runs_of(env, name: str) -> list[dict]:
    return [r for r in env.c.get("/api/v1/runs", headers=H).json() if r["profile"] == name]


def test_a_browser_failure_stops_everything_cleans_and_restarts_the_runs(env, world) -> None:  # noqa: F811
    add_user(env, "brokena")
    add_user(env, "holdb")
    start(env, "holdb")
    assert wait_for(lambda: runs_of(env, "holdb") and runs_of(env, "holdb")[0]["status"] == "running")
    start(env, "brokena")  # its run dies with "browser: ..."
    assert wait_for(lambda: world["heal_calls"] == 1), "the browser was never cleaned"
    assert wait_for(lambda: world["starts"].count("holdb") == 2 and world["starts"].count("brokena") == 2), world["starts"]  # both started again
    old = [r for r in runs_of(env, "holdb") if r["status"] == "stopped"]
    assert old and "browser problem" in old[0]["detail"]  # the unrelated run was stopped on purpose, and says why
    assert any(r["status"] == "done" for r in runs_of(env, "brokena"))  # the restarted run succeeded
    msgs = " | ".join(e["message"] for e in world["events"])
    assert "stopping all runs" in msgs and "healthy again: restarted 2 run(s)" in msgs


def test_if_the_browser_does_not_come_back_nothing_is_restarted_and_the_user_is_told(env, world) -> None:  # noqa: F811
    world["heal_ok"] = False
    add_user(env, "brokena")
    start(env, "brokena")
    assert wait_for(lambda: any("still not answering" in e["message"] for e in world["events"]))
    time.sleep(0.3)
    assert world["starts"].count("brokena") == 1
    assert next(e for e in world["events"] if "still not answering" in e["message"])["level"] == "ERROR"


def test_automatic_restarts_are_capped(env, world) -> None:  # noqa: F811
    add_user(env, "brokena")
    env.mgr._recoveries = [time.time()] * mgr_mod.RECOVER_MAX  # already restarted 3 times in the last 30 minutes
    start(env, "brokena")
    assert wait_for(lambda: any("not restarting it again" in e["message"] for e in world["events"]))
    assert world["heal_calls"] == 0 and world["starts"].count("brokena") == 1


def test_the_card_explains_that_it_is_fixing_the_browser(env, world) -> None:  # noqa: F811
    add_user(env, "jane")
    env.mgr._recover_task = asyncio.new_event_loop().create_future()  # looks like a recovery in progress
    card = next(p for p in env.c.get("/api/v1/profiles", headers=H).json() if p["name"] == "jane")
    assert "start your runs again by itself" in card["why"]["naukri"]["text"]
    env.mgr._recover_task = None


def test_what_counts_as_a_browser_fault() -> None:
    assert browser.is_browser_fault(PlaywrightError("Target page, context or browser has been closed"))
    assert browser.is_browser_fault(PlaywrightError("BrowserType.connect_over_cdp: Protocol error: Browser context management is not supported."))
    assert browser.is_browser_fault(BrowserUnavailable("nope"))
    assert not browser.is_browser_fault(PlaywrightError("Timeout 30000ms exceeded waiting for selector"))
    assert not browser.is_browser_fault(RuntimeError("Target page, context or browser has been closed"))  # not from Playwright


def test_heal_browser_cleans_wakes_and_waits_until_it_really_works(monkeypatch) -> None:
    calls: list[str] = []
    probes = iter([(False, "Protocol error: Browser context management is not supported."), (True, "")])

    class FakePW:
        async def __aenter__(self):  # noqa: ANN204
            return object()

        async def __aexit__(self, *a):  # noqa: ANN002, ANN204
            return None

    async def reset(t: str) -> int:
        calls.append("reset")
        return 2

    async def wake(t: str) -> bool:
        calls.append("wake")
        return True

    async def probe(pw, t: str):  # noqa: ANN001, ANN202
        calls.append("probe")
        return next(probes)

    monkeypatch.setattr(browser, "async_playwright", lambda: FakePW())
    monkeypatch.setattr(browser, "reset_contexts", reset)
    monkeypatch.setattr(browser, "wake_chrome", wake)
    monkeypatch.setattr(browser, "probe_browser", probe)
    assert asyncio.run(browser.heal_browser("http://127.0.0.1:9222", wait_seconds=5, interval=0.01)) == (True, "")
    assert calls == ["reset", "probe", "wake", "probe"]
    assert asyncio.run(browser.heal_browser("", wait_seconds=1)) == (True, "")  # a browser the agent starts itself needs no healing


def test_heal_browser_gives_up_after_the_wait(monkeypatch) -> None:
    class FakePW:
        async def __aenter__(self):  # noqa: ANN204
            return object()

        async def __aexit__(self, *a):  # noqa: ANN002, ANN204
            return None

    async def reset(t: str) -> int:
        return 0

    async def probe(pw, t: str):  # noqa: ANN001, ANN202
        return False, "connect ECONNREFUSED"

    monkeypatch.setattr(browser, "async_playwright", lambda: FakePW())
    monkeypatch.setattr(browser, "reset_contexts", reset)
    monkeypatch.setattr(browser, "probe_browser", probe)
    ok, why = asyncio.run(browser.heal_browser("http://127.0.0.1:9222", wait_seconds=0.2, interval=0.05))
    assert ok is False and "ECONNREFUSED" in why


def test_reset_contexts_removes_only_leftover_contexts() -> None:
    """Against a fake DevTools server: the default context is never listed for removal, every leftover one is disposed."""
    import base64
    import hashlib
    import json
    import struct

    from app.naukri.cdp_wake import reset_contexts

    disposed: list[str] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode()
        port = writer.get_extra_info("sockname")[1]
        if head.startswith("GET /json/version"):
            body = json.dumps({"webSocketDebuggerUrl": f"ws://127.0.0.1:{port}/devtools/browser/x"}).encode()
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
        else:
            key = next(line.split(": ")[1] for line in head.split("\r\n") if line.lower().startswith("sec-websocket-key"))
            acc = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            writer.write(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {acc}\r\n\r\n".encode())
            for _ in range(3):  # list, dispose A, dispose B
                _b1, b2 = await reader.readexactly(2)
                n = b2 & 0x7F
                mask = await reader.readexactly(4)
                msg = json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(await reader.readexactly(n))))
                if msg["method"] == "Target.disposeBrowserContext":
                    disposed.append(msg["params"]["browserContextId"])
                res = {"browserContextIds": ["A", "B"], "defaultBrowserContextId": "DEFAULT"} if msg["method"] == "Target.getBrowserContexts" else {}
                reply = json.dumps({"id": msg["id"], "result": res}).encode()
                writer.write(bytes([0x81, len(reply)]) + reply)
                await writer.drain()
        await writer.drain()
        writer.close()

    async def go() -> int:
        srv = await asyncio.start_server(serve, "127.0.0.1", 0)
        try:
            return await reset_contexts(f"http://127.0.0.1:{srv.sockets[0].getsockname()[1]}", timeout=5)
        finally:
            srv.close()

    assert asyncio.run(go()) == 2
    assert disposed == ["A", "B"]
    assert asyncio.run(reset_contexts("http://127.0.0.1:9", timeout=2)) == -1  # nothing listening: reported, never raised


def test_quiesce_stops_every_run_and_the_schedule_but_keeps_the_app_alive(env) -> None:  # noqa: F811
    add_user(env, "holda")
    add_user(env, "holdb")
    start(env, "holda", "holdb")
    assert wait_for(lambda: all(r["status"] == "running" for r in env.c.get("/api/v1/runs", headers=H).json()))
    assert env.c.post("/api/v1/auto/start", json={"profiles": ["holda"], "interval_minutes": 30, "kind": "cycle"}, headers=H).status_code in (200, 202)
    r = env.c.post("/api/v1/system/quiesce", headers=H)
    assert r.status_code == 200 and r.json()["stopped_runs"] == 2 and r.json()["schedule_was_on"] == 1
    assert {x["status"] for x in env.c.get("/api/v1/runs", headers=H).json()} == {"stopped"}
    assert env.c.get("/api/v1/auto", headers=H).json()["active"] is False
    assert env.c.get("/api/v1/health").status_code == 200  # still serving: the container is stopped afterwards by the launcher
    assert env.c.post("/api/v1/system/quiesce").status_code == 401
