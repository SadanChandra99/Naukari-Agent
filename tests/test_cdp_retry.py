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
