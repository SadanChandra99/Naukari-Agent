"""Compare jobs the agent recorded as applied with Naukri's own Applies page (/myapply/historypage).
Usage: PYTHONPATH=. .venv/bin/python scripts/verify_applied.py me [friend ...]"""
import asyncio
import re
import sqlite3
import sys

from app.config import load_settings
from app.naukri.browser import NaukriSession, goto
from app.naukri.login import ensure_login
from app.notify import Notifier


def _n(t: str) -> str:
    return re.sub(r"\W+", " ", t.lower()).strip()


async def check(name: str) -> None:
    s = load_settings()
    prof = next(p for p in s.profiles if p.name == name)
    async with NaukriSession(s, prof) as sess:
        await ensure_login(sess, s, Notifier(s.notify))
        await goto(sess.page, "https://www.naukri.com/myapply/historypage", s.browser)
        for _ in range(8):  # scroll to load the list
            await sess.page.mouse.wheel(0, 4000)
            await sess.page.wait_for_timeout(1000)
        page_text = _n(await sess.page.inner_text("body"))
    db = sqlite3.connect(s.storage.data_dir + "/naukri_agent.db") if False else sqlite3.connect("data/naukri_agent.db")
    rows = db.execute("select data from jobs where profile=? and status='applied'", (name,)).fetchall()
    import json
    missing, ok = [], 0
    for (d,) in rows:
        j = json.loads(d)
        title = _n(j.get("title", ""))
        if title and title in page_text:
            ok += 1
        else:
            missing.append(f'{j.get("title")} @ {j.get("company")}')
    print(f"[{name}] recorded applied: {len(rows)} | confirmed on Naukri Applies page: {ok} | not found: {len(missing)}")
    for m in missing:
        print("   not found:", m)


async def main() -> None:
    for n in sys.argv[1:]:
        await check(n)

asyncio.run(main())
