"""Early-access 'Share interest on EVERY card' (real Chromium, mock page, no network)."""
from __future__ import annotations

import asyncio

import pytest

from app.ai.qa_agent import QAAgent
from app.config import BrowserCfg, QACfg
from app.db import models as m
from app.naukri.job_apply import JobApplier
from app.naukri.job_search import EARLY_ACCESS_URL

pw = pytest.importorskip("playwright.async_api")


class _N:
    async def notify(self, *a, **k):
        return None


# 12 cards: the list lazy-loads 5 more each time the page is scrolled; two cards share the same title+location (different
# companies), one is already shared, one company is blacklisted. Sharing re-renders the card (button replaced by text).
PAGE = """<body style="height:99999px"><div id=list></div><script>
let n = 0; const TOTAL = 12;
function card(i) {
  const company = i === 3 ? 'Accenture' : 'Company';
  const shared = i === 7;
  return `<div class="cust-job-tuple layout-wrapper lay-4 listing-s2j-tuple">
    <div class=row1><a class=title>${i < 2 ? 'Java Developer' : 'Role ' + i}</a><span class=job-post-day>1d ago</span></div>
    <div class=row2><a class=comp-name>${company}-${i}</a></div>
    <span class=exp-wrap><span class=exp>3-6 Yrs</span></span><span class=loc-wrap><span class=loc>Hyderabad</span></span>
    ${shared ? '<span>Interest shared</span>' : '<button class=unshared onclick="this.outerHTML=\\'<span>Interest shared</span>\\'; window.__clicked=(window.__clicked||0)+1">Share interest</button>'}
  </div>`;
}
function more() { for (let k = 0; k < 5 && n < TOTAL; k++) list.insertAdjacentHTML('beforeend', card(n++)); }
more(); window.addEventListener('wheel', () => setTimeout(more, 50));
</script></body>"""


def test_share_all_clicks_every_card(repo):
    async def go():
        async with pw.async_playwright() as p:
            b = await p.chromium.launch()
            page = await b.new_page()
            await page.route(EARLY_ACCESS_URL, lambda r: r.fulfill(body=PAGE, content_type="text/html"))
            bc = BrowserCfg(delay_min_seconds=0.0, delay_max_seconds=0.0)
            ja = JobApplier(bc, QACfg(use_llm=False), QAAgent(QACfg(use_llm=False), repo, None), _N(), True)
            res = await ja.share_all_early(page, ["Accenture"])
            clicked = await page.evaluate("window.__clicked || 0")
            await b.close()
            return res, clicked
    res, clicked = asyncio.run(go())
    by = {j.title + "|" + j.company: r for j, r in res}
    assert len(res) == 12, f"only {len(res)}: {sorted(by)}"
    statuses = [r.status for _, r in res]
    assert statuses.count(m.APPLIED) == 10 and clicked == 10
    assert by["Role 7|Company-7"].reason == "interest already shared"
    assert by["Role 3|Accenture-3"].reason.startswith("company blacklisted")  # never shared
    assert len({j.job_id for j, _ in res}) == 12  # stable, distinct ids even for look-alike cards
    assert all(r.status != m.FAILED for _, r in res)
