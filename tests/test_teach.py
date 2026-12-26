from __future__ import annotations

import json

from playwright.sync_api import sync_playwright

from app.teach.recorder import RECORDER_JS, host_of, lessons_from, load_playbook, match_regex, save_playbook


def test_lessons_keep_answers_and_entry_clicks_and_drop_private_fields():
    ev = [{"k": "click", "text": "Apply now"}, {"k": "click", "text": "Random menu thing"},
          {"k": "field", "label": "First name *", "value": "Pujitha", "type": "text"},
          {"k": "field", "label": "Password", "value": "hunter2", "type": "text"},
          {"k": "field", "label": "Enter the code we emailed you", "value": "123456", "type": "text", "name": "otp"},
          {"k": "field", "label": "Card number", "value": "4111", "type": "text"},
          {"k": "field", "label": "Are you willing to relocate?", "value": "Yes", "type": "radio"},
          {"k": "field", "label": "Are you willing to relocate?", "value": "No", "type": "radio"},  # the user changed their mind: last wins
          {"k": "click", "text": "Next"}]  # after the first field: not an entry click
    les = lessons_from(ev)
    assert les["answers"] == {"First name": "Pujitha", "Are you willing to relocate?": "No"}
    assert les["entry_clicks"] == ["Apply now"] and les["skipped_private"] == 3


def test_match_regex_matches_exactly_that_question():
    import re
    rx = match_regex("Are you willing to relocate?")
    assert re.search(rx, "Are you willing to relocate? *", re.I) and not re.search(rx, "Are you willing to relocate to Pune?", re.I)


def test_playbook_roundtrip_and_host(tmp_path):
    assert host_of("https://www.careers.acme.com/jobs/1?x=1") == "careers.acme.com"
    save_playbook(tmp_path, "careers.acme.com", ["Apply now"])
    save_playbook(tmp_path, "", ["x"])
    assert load_playbook(tmp_path) == {"careers.acme.com": {"entry_clicks": ["Apply now"]}}


def test_the_in_page_recorder_reports_answers_clicks_and_done_but_never_passwords():
    got: list[dict] = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context()
        ctx.expose_binding("__teachEvent", lambda _s, payload: got.append(json.loads(payload)))
        ctx.add_init_script(RECORDER_JS)
        pg = ctx.new_page()
        html = ("""<button>Apply now</button><label for=a>Notice period (in days)</label><input id=a>
            <label for=pw>Password</label><input id=pw type=password>
            <fieldset><legend>Relocate?</legend><label><input type=radio name=r value=y> Yes</label><label><input type=radio name=r value=n> No</label></fieldset>
            <select aria-label="Country"><option>India</option><option>Other</option></select>""")
        pg.route("**/*", lambda r: r.fulfill(status=200, content_type="text/html", body=html))
        pg.goto("http://company.test/apply")
        pg.wait_for_timeout(900)
        pg.click("text=Apply now")
        pg.fill("#a", "30")
        pg.fill("#pw", "secret")
        pg.check("input[value=y]")
        pg.select_option("select", label="Other")
        pg.click("text=Done teaching")
        pg.wait_for_timeout(300)
        b.close()
    kinds = [e["k"] for e in got]
    assert "done" in kinds and {"k": "click", "text": "Apply now"} in got
    assert {"Notice period (in days)": "30", "Relocate?": "Yes", "Country": "Other"}.items() <= {e["label"]: e["value"] for e in got if e["k"] == "field"}.items()
    assert not any(e.get("type") == "password" or "secret" in json.dumps(e) for e in got)


def test_answers_are_site_scoped_and_opaque_ids_are_never_learned(tmp_path):
    from app.teach.recorder import GLOBAL_OK, norm_label
    les = lessons_from([{"k": "field", "label": "Phone Device Type *", "value": "b81c649a5bdc101fb07c89999854eb9f", "type": "text"},
                        {"k": "field", "label": "Company", "value": "Netcracker", "type": "text"},
                        {"k": "field", "label": "Email Address", "value": "a@b.c", "type": "text"}])
    assert les["answers"] == {"Company": "Netcracker", "Email Address": "a@b.c"}  # the widget's internal id is dropped
    assert GLOBAL_OK.search("Email Address") and not GLOBAL_OK.search("Company") and not GLOBAL_OK.search("Overall")
    save_playbook(tmp_path, "jobs.acme.test", ["Apply Now"], les["answers"])
    book = load_playbook(tmp_path)
    assert book["jobs.acme.test"]["answers"][norm_label("Company *")] == "Netcracker" and book["jobs.acme.test"]["entry_clicks"] == ["Apply Now"]


def test_verification_link_is_the_verify_link_not_unsubscribe_or_policy():
    from app.teach.mailbox import pick_link
    links = [("Privacy Policy", "https://acme.com/privacy"), ("Unsubscribe", "https://acme.com/unsubscribe?x=1"),
             ("Verify my email", "https://careers.acme.com/auth/confirm?token=abc"), ("Help", "https://support.google.com/mail")]
    assert pick_link(links) == "https://careers.acme.com/auth/confirm?token=abc"
    assert pick_link([("Click", "https://x.test/activate/123")]) == "https://x.test/activate/123"  # no text clue: the href says it
    assert pick_link([("Home", "https://x.test/")]) == ""


def test_sign_up_page_text_is_not_mistaken_for_account_exists():
    from app.naukri.external_apply import ALREADY_EXISTS_RX
    assert not ALREADY_EXISTS_RX.search("Create account. Already have an account? Sign in")
    for real in ("An account with this email already exists", "This email is already registered", "Email already in use", "That username has already been taken"):
        assert ALREADY_EXISTS_RX.search(real), real
