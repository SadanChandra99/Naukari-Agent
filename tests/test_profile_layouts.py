"""The Naukri profile refresh works on BOTH profile page layouts Naukri serves (old: #lazyResumeHead..., new: #resumeHeadline React drawer),
adds/removes only the trailing '.', and does not report success when the editor stays open."""
from __future__ import annotations

import asyncio
from pathlib import Path

from playwright.async_api import async_playwright

from app.config import BrowserCfg, ProfileUpdateCfg, Settings
from app.naukri.profile_updater import ProfileUpdater

OLD = """
<div id="lazyResumeHead"><span class="edit icon" aria-label="Edit resume headline" onclick="document.getElementById('f').style.display='block'">e</span></div>
<form id="f" style="display:none" onsubmit="window.saved=document.getElementById('resumeHeadlineTxt').value;this.style.display='none';return false">
  <textarea id="resumeHeadlineTxt">__TEXT__</textarea><button class="btn-dark-ot" type="submit">Save</button></form>
"""
NEW = """
<div id="resumeHeadline"><span role="button" tabindex="0" class="styles_edit-icon__NJ9to" aria-label="Edit Resume headline" onclick="openEd()">e</span></div>
<div id="profileSummary"></div>
<div id="ed" style="display:none"><form id="resumeHeadline" onsubmit="done(this);return false">
  <div id="load">Loading...</div><textarea id="FIELD_GPT_TEXTAREA_EDIT" style="display:none">__TEXT__</textarea><span id="FIELD_GPT_TEXTAREA_EDIT_err">__ERR__</span>
  <button class="btn-dark-ot" type="submit">Save</button></form></div>
<script>
function openEd(){ document.getElementById('ed').style.display='block';
  setTimeout(()=>{document.getElementById('load').remove();document.getElementById('FIELD_GPT_TEXTAREA_EDIT').style.display='block'},1500) }  // slow drawer
function done(f){ if('__REJECT__'==='1') return; window.saved=document.getElementById('FIELD_GPT_TEXTAREA_EDIT').value; document.getElementById('ed').style.display='none' }
let added=false; window.addEventListener('wheel',()=>{ if(added) return; added=true;   // the summary section only renders once the page is scrolled
  document.getElementById('profileSummary').innerHTML='<span role="button" aria-label="Edit Profile summary" onclick="openEd()">e</span>' });
</script><div style="height:4000px"></div>
"""


class _Repo:
    def kv_incr(self, key: str) -> int:
        return 1


def _updater(tmp_path: Path) -> ProfileUpdater:
    s = Settings.model_construct(browser=BrowserCfg(delay_min_seconds=0, delay_max_seconds=0.01))
    s.storage = type("S", (), {"data_dir": str(tmp_path)})()
    u = ProfileUpdater(s, _Repo())  # type: ignore[arg-type]
    return u


async def _run(tmp_path: Path, html: str, text: str, method: str, reject: bool = False) -> tuple[str, str | None, Path]:
    async with async_playwright() as pw:
        b = await pw.chromium.launch(headless=True)
        page = await b.new_page()
        await page.set_content(html.replace("__TEXT__", text).replace("__ERR__", "Minimum 5 words" if reject else "").replace("__REJECT__", "1" if reject else "0"))
        session = type("S", (), {"page": page})()
        u = _updater(tmp_path)
        who = type("P", (), {"name": "me"})()
        res = await getattr(u, method)(session, who, ProfileUpdateCfg())
        saved = await page.evaluate("window.saved ?? null")
        await b.close()
        return res, saved, tmp_path


def test_old_layout_toggles_the_period_both_ways(tmp_path) -> None:
    res, saved, _ = asyncio.run(_run(tmp_path, OLD, "Java Developer", "_headline"))
    assert res == "done" and saved == "Java Developer."
    res, saved, _ = asyncio.run(_run(tmp_path, OLD, "Java Developer.", "_headline"))
    assert res == "done" and saved == "Java Developer"


def test_new_layout_headline_and_lazy_summary_are_refreshed(tmp_path) -> None:
    res, saved, _ = asyncio.run(_run(tmp_path, NEW, "Java Backend Developer | 4+ Yrs | Spring Boot", "_headline"))
    assert res == "done" and saved == "Java Backend Developer | 4+ Yrs | Spring Boot."
    res, saved, _ = asyncio.run(_run(tmp_path, NEW, "Backend dev with 4 years.", "_summary"))  # summary pencil appears only after scrolling
    assert res == "done" and saved == "Backend dev with 4 years"


def test_a_rejected_save_is_not_reported_as_done(tmp_path) -> None:
    res, saved, _ = asyncio.run(_run(tmp_path, NEW, "Java Developer", "_headline", reject=True))
    assert res.startswith("failed") and "Minimum 5 words" in res and saved is None


def test_missing_edit_control_saves_a_snapshot_for_debugging(tmp_path) -> None:
    res, _, _ = asyncio.run(_run(tmp_path, "<p>no profile here</p>", "x", "_headline"))
    assert res == "skipped: edit control not found"
    assert list((tmp_path / "debug").glob("naukri-*.html")) and list((tmp_path / "debug").glob("naukri-*.png"))
