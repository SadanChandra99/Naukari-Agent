"""Every dashboard card says, per site, WHY the agent is not applying right now."""
from __future__ import annotations

from tests.test_api_v1 import H, add_user, env, wait_for  # noqa: F401  (env is a fixture)


def why(env, name: str, site: str) -> dict:
    card = next(p for p in env.c.get("/api/v1/profiles", headers=H).json() if p["name"] == name)
    return card["why"][site]


def set_prefs(env, name: str, **v) -> None:
    assert env.c.put(f"/api/v1/profiles/{name}", json=v, headers=H).status_code == 200


def log_run(env, name: str, kind: str, status: str, detail: str = "") -> None:
    env.mgr.repo.log_run(name, kind, status, detail)


def test_a_new_user_with_no_schedule_is_told_to_click_start(env) -> None:
    add_user(env, "jane")
    w = why(env, "jane", "naukri")
    assert "not run yet" in w["text"] and w["next_run_at"] is None


def test_linkedin_switched_off_is_explained(env) -> None:
    add_user(env, "jane")
    assert "LinkedIn is switched off" in why(env, "jane", "linkedin")["text"]


def test_paused_user_is_explained(env) -> None:
    add_user(env, "jane")
    assert env.c.post("/api/v1/profiles/jane/pause", headers=H).status_code == 200
    w = why(env, "jane", "naukri")
    assert w["level"] == "warn" and "Paused" in w["text"]


def test_an_open_circuit_breaker_says_how_long_and_how_to_reset(env) -> None:
    add_user(env, "jane")
    env.agent.breaker_for("jane").record_failure("blocked", severe=True, cooldown_hours=2)
    w = why(env, "jane", "naukri")
    assert w["level"] == "error" and "safety" in w["text"] and "Reset block timer" in w["text"]
    assert "Paused for safety" not in why(env, "jane", "linkedin")["text"]  # the other site is not blocked


def test_browser_failure_points_at_chrome_not_at_the_site(env) -> None:
    add_user(env, "jane")
    log_run(env, "jane", "cycle", "failed", "browser: cannot reach Chrome on your computer at http://host.docker.internal:9222")
    w = why(env, "jane", "naukri")
    assert w["level"] == "error" and "Can't reach your browser" in w["text"]


def test_daily_limit_reached(env) -> None:
    add_user(env, "jane")
    set_prefs(env, "jane", max_applications_per_day=1)
    env.mgr.repo.add_job("jane", {"job_id": "1", "title": "t", "company": "c", "location": "l", "url": "u"}, "queued", 90, "")
    env.mgr.repo.set_job_status("jane", "1", "applied")
    log_run(env, "jane", "cycle", "ok", "ok")
    w = why(env, "jane", "naukri")
    assert "daily limit of 1" in w["text"]


def test_nothing_new_and_next_round_time(env) -> None:
    add_user(env, "jane")
    log_run(env, "jane", "cycle", "ok", "search: 0 new")
    env.mgr.auto = {"profiles": ["jane"], "interval_minutes": 28, "kind": "both", "rounds": 1, "started_at": 0, "next_at": 1234.0}
    w = why(env, "jane", "naukri")
    assert "Nothing new" in w["text"] and w["next_run_at"] == 1234.0


def test_a_naukri_only_schedule_explains_why_linkedin_never_starts(env) -> None:
    add_user(env, "jane")
    set_prefs(env, "jane", li_enabled=True)
    log_run(env, "jane", "linkedin", "ok", "x")
    env.mgr.repo.add_job("jane", {"job_id": "9", "title": "t", "company": "c", "location": "l", "url": "u"}, "queued", 90, "")
    env.mgr.auto = {"profiles": ["jane"], "interval_minutes": 28, "kind": "cycle", "rounds": 1, "started_at": 0, "next_at": 1.0}
    assert "never starts by itself" in why(env, "jane", "linkedin")["text"]


def test_answers_waiting_are_called_out(env) -> None:
    add_user(env, "jane")
    log_run(env, "jane", "cycle", "ok", "x")
    env.mgr.repo.add_job("jane", {"job_id": "2", "title": "t", "company": "c", "location": "l", "url": "u"}, "needs_input", 80, "q")
    w = why(env, "jane", "naukri")
    assert w["level"] == "warn" and "waiting for your answer" in w["text"]


def test_a_running_run_says_running(env) -> None:
    add_user(env, "holdjane")
    env.c.post("/api/v1/runs", json={"profiles": ["holdjane"], "kind": "cycle"}, headers=H)
    assert wait_for(lambda: why(env, "holdjane", "naukri")["level"] == "ok")
    assert "running now" in why(env, "holdjane", "naukri")["text"]


def test_the_page_is_never_cached_but_hashed_assets_are(tmp_path) -> None:
    """After an update the browser must fetch the new index.html (otherwise it keeps showing the old UI, e.g. without a new Settings option)."""
    from fastapi.testclient import TestClient

    from app.api.v1 import create_v1
    from app.config import load_settings
    from app.db.repository import Repository
    from app.runtime.events import EventBus
    from app.runtime.manager import RunManager
    from app.scheduler import AgentScheduler
    from tests.test_api_v1 import FakeAgent
    import yaml

    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>new</html>")
    (dist / "assets" / "index-abc123.js").write_text("console.log(1)")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(yaml.safe_dump({"profiles_dir": str(tmp_path / "p"), "storage": {"data_dir": str(tmp_path / "d")}, "llm": {"provider": "none"}}))
    s = load_settings(cfg, env={})
    repo = Repository(s.storage.db_path)
    bus = EventBus()
    mgr = RunManager(s, AgentScheduler(s, FakeAgent(repo, s), repo, []), repo, bus)
    with TestClient(create_v1(s, mgr.scheduler, repo, bus, mgr, "t" * 16, dist)) as c:
        assert c.get("/").headers["cache-control"] == "no-cache"
        assert c.get("/some/spa/route").headers["cache-control"] == "no-cache"
        assert "immutable" in c.get("/assets/index-abc123.js").headers["cache-control"]
    repo.close()
