from __future__ import annotations

import asyncio


from app.config import ProfileData
from app.ai.qa_agent import (QAAgent, Question, pick_notice_option, pick_numeric_option, pick_option,
                             rule_answer)
from app.config import QACfg
from app.errors import LLMUnavailable


def ans(q, data):
    a = rule_answer(q, data)
    return a.value if a else None


NOTICE_OPTS = ["15 Days or less", "1 Month", "2 Months", "3 Months", "More than 3 Months"]


def test_notice_period_variants(data):
    assert ans(Question("What is your notice period?", "radio", NOTICE_OPTS), data) == "1 Month"
    assert ans(Question("Notice period (in days)", "number"), data) == "30"
    assert ans(Question("What is your notice period?", "text"), data) == "30 days"
    data.notice_period_days = 0
    assert ans(Question("What is your notice period?", "radio", NOTICE_OPTS), data) == "15 Days or less"
    data.notice_period_days = 200
    assert ans(Question("What is your notice period?", "radio", NOTICE_OPTS), data) == "More than 3 Months"


def test_ctc(data):
    assert ans(Question("What is your current CTC (in LPA)?", "number"), data) == "18"
    assert ans(Question("What is your expected CTC?", "number"), data) == "24"
    assert ans(Question("Expected salary", "text"), data) == "24 LPA"
    assert ans(Question("Any other compensation details?", "text"), data) is None  # not a CTC question -> LLM
    assert ans(Question("What is your expected CTC?", "text"), data) == "24 LPA"


def test_experience_per_skill_and_total(data):
    assert ans(Question("How many years of experience do you have in Python?", "number"), data) == "5"
    assert ans(Question("Experience in Docker (years)", "number"), data) == "2.5"
    assert ans(Question("Years of experience in FastAPI?", "radio", ["0-1", "2-3", "4-5", "6+"]), data) == "2-3"
    assert ans(Question("What is your total experience?", "number"), data) == "5"
    assert ans(Question("Total years of experience", "radio", ["0-2 years", "3-5 years", "5+ years"]), data) == "3-5 years"


def test_yes_no_skill_questions(data):
    yn = ["Yes", "No"]
    assert ans(Question("Do you have experience in Python?", "radio", yn), data) == "Yes"
    assert ans(Question("Do you have experience with Machine Learning?", "radio", yn), data) == "No"  # years = 0
    assert ans(Question("Do you have experience in Python?", "text"), data) == "Yes"
    assert ans(Question("Do you have experience in Haskell?", "radio", yn), data) == "No"  # skill not listed -> cannot claim it


def test_location_relocation_and_profile_fields(data):
    assert ans(Question("What is your current location?", "text"), data) == "Bengaluru"
    assert ans(Question("Current city", "radio", ["Pune", "Bengaluru", "Delhi"]), data) == "Bengaluru"
    assert ans(Question("Are you willing to relocate?", "radio", ["Yes", "No"]), data) == "Yes"
    assert ans(Question("Preferred location", "text"), data) == "Bengaluru, Hyderabad, Pune"
    assert ans(Question("Current company", "text"), data) == "Acme"
    assert ans(Question("Current designation", "text"), data) == "Senior Software Engineer"
    assert ans(Question("Highest qualification", "text"), data) == "B.Tech in Computer Science"
    assert ans(Question("Your email address", "text"), data) == "t@example.com"
    data.willing_to_relocate = False
    assert ans(Question("Are you willing to relocate?", "radio", ["Yes", "No"]), data) == "No"


def test_custom_answers_win(data):
    a = rule_answer(Question("Are you authorized to work in India?", "radio", ["Yes", "No"]), data)
    assert a and a.source == "custom" and a.value == "Yes"


def test_unknown_question_has_no_rule(data):
    assert rule_answer(Question("Describe your favourite design pattern", "textarea"), data) is None


def test_pick_helpers():
    assert pick_option("yes", ["Yes", "No"]) == "Yes"
    assert pick_option("1 month", ["15 Days", "1 Month"]) == "1 Month"
    assert pick_option("banana", ["Yes", "No"]) is None
    assert pick_numeric_option(0.5, ["Less than 1 year", "1-3 years"]) == "Less than 1 year"
    assert pick_numeric_option(10, ["0-5", "6-9", "10+"]) == "10+"
    assert pick_notice_option(45, NOTICE_OPTS) == "2 Months"


# ---- LLM path, cache, policies ------------------------------------------------ #
class FakeLLM:
    def __init__(self, reply=None, fail=False):
        self.reply, self.fail, self.calls, self.last_prompt = reply, fail, 0, ""

    async def complete(self, system, prompt, **k):
        self.calls += 1
        self.last_prompt = system + prompt
        if self.fail:
            raise LLMUnavailable("down")
        return self.reply


def run(c):
    return asyncio.run(c)


def agent(repo, llm, **cfg):
    cfg.setdefault("unanswerable_policy", "use_default")  # these tests exercise the fallbacks; the product default is skip_job
    return QAAgent(QACfg(**cfg), repo, llm)


def test_product_default_skips_instead_of_inventing():
    assert QACfg().unanswerable_policy == "skip_job"


def test_llm_answer_is_cached_and_logged(repo, data):
    llm = FakeLLM('{"answerable": true, "answer": "Yes", "confidence": 0.9}')
    a = agent(repo, llm)
    q = Question("Are you comfortable with on-call rotations?", "radio", ["Yes", "No"])
    first = run(a.answer("me", data, q))
    second = run(a.answer("me", data, q))
    assert (first.value, first.source) == ("Yes", "llm")
    assert (second.value, second.source) == ("Yes", "cache")
    assert llm.calls == 1  # second answer came from the cache
    assert len(repo.list_qa("me")) == 2  # every question is logged
    assert "TRUTHFULLY" in llm.last_prompt and "Test User" in llm.last_prompt
    assert "t@example.com" not in llm.last_prompt  # contact details are not shared by default


def test_llm_answer_must_match_options(repo, data):
    llm = FakeLLM('{"answerable": true, "answer": "Maybe", "confidence": 0.95}')
    a = agent(repo, llm, unanswerable_policy="skip_job")
    res = run(a.answer("me", data, Question("Comfortable with on-call?", "radio", ["Yes", "No"])))
    assert res.value is None and res.action == "skip_job"
    res = run(agent(repo, llm).answer("me", data, Question("Comfortable with on-call?", "radio", ["Yes", "No"])))
    assert res.value == "Yes" and res.action == "answer"  # default policy never skips


def test_low_confidence_or_unanswerable_triggers_policy(repo, data):
    q = Question("Do you hold a security clearance?", "text")
    low = FakeLLM('{"answerable": true, "answer": "No", "confidence": 0.2}')
    assert run(agent(repo, low, unanswerable_policy="skip_job").answer("me", data, q)).action == "skip_job"
    assert run(agent(repo, low).answer("me", data, q)).value == "No"  # default: low-confidence LLM value beats a generic default
    unans = FakeLLM('{"answerable": false, "answer": "", "confidence": 0}')
    assert run(agent(repo, unans, unanswerable_policy="pause_and_notify").answer("me", data, q)).action == "pause"


def test_use_default_policy(repo, data):
    cfgd = dict(unanswerable_policy="use_default", default_answers={"text": "See resume", "yes_no": "No"})
    down = FakeLLM(fail=True)
    assert run(agent(repo, down, **cfgd).answer("me", data, Question("Anything else?", "text"))).value == "See resume"  # explicit config wins
    blurb = run(agent(repo, down).answer("me", data, Question("Anything else?", "text"))).value
    assert "years of experience" in blurb and "refer" not in blurb.lower()
    yn = run(agent(repo, down, **cfgd).answer("me", data, Question("Do you hold a clearance?", "radio", ["Yes", "No"])))
    assert yn.value == "No" and yn.source == "default"
    # built-in defaults cover every field type: a question is never left blank or skipped
    n = run(agent(repo, down, **cfgd).answer("me", data, Question("Lucky number?", "number")))
    assert n.value == "0" and n.action == "answer"
    opt = run(agent(repo, down).answer("me", data, Question("Pick a shift", "radio", ["Select", "Day", "Night"])))
    assert opt.value == "Day"


def test_no_llm_mode_still_answers_rules(repo, data):
    a = agent(repo, None)
    assert run(a.answer("me", data, Question("What is your notice period?", "number"))).value == "30"
    about = run(a.answer("me", data, Question("Tell us about yourself", "textarea"))).value
    assert "refer" not in about.lower() and "years of experience" in about  # built from the profile, never "see my resume"


def test_number_coercion(repo, data):
    llm = FakeLLM('{"answerable": true, "answer": "about 3 years", "confidence": 0.9}')
    res = run(agent(repo, llm).answer("me", data, Question("Years managing teams?", "number")))
    assert res.value == "3"


def test_unset_ctc_and_notice_are_never_guessed(data):
    d = ProfileData(**{**data.model_dump(), "current_ctc_lpa": 0, "expected_ctc_lpa": None, "notice_period_days": None})
    assert (d.current_ctc_lpa, d.expected_ctc_lpa, d.notice_period_days) == (None, None, None)  # 0 = a leftover placeholder
    for text, kind in (("What is your current CTC?", "number"), ("Expected salary?", "number"), ("What is your notice period?", "number"),
                       ("Your last working day?", "text"), ("When can you start? start date", "text")):
        a = rule_answer(Question(text, kind), d)
        assert a is not None and a.value is None and a.action == "skip_job", text  # the job is skipped, not answered with a made-up number
    a = rule_answer(Question("Are you an immediate joiner?", "radio", ["Yes", "No"]), d)
    assert a is not None and a.action == "skip_job"
    e = ProfileData(**{**data.model_dump(), "current_ctc_lpa": 12, "expected_ctc_lpa": 14, "notice_period_days": 0})
    assert rule_answer(Question("What is your current CTC?", "number"), e).value == "12"
    assert rule_answer(Question("What is your notice period?", "number"), e).value == "0"
    assert rule_answer(Question("Are you an immediate joiner?", "radio", ["Yes", "No"]), e).value == "Yes"


def test_skill_listed_without_duration_is_claimed_but_years_not_guessed(data):
    d = ProfileData(**{**data.model_dump(), "skills": [{"name": "Content Strategy", "years": None}, {"name": "SEO", "years": 4}]})
    yes = rule_answer(Question("Do you have experience in Content Strategy?", "radio", ["Yes", "No"]), d)
    assert yes.value == "Yes"
    yrs = rule_answer(Question("How many years of experience do you have in Content Strategy?", "number"), d)
    assert yrs.action == "skip_job"  # duration unknown -> not invented
    assert rule_answer(Question("How many years of experience in SEO?", "number"), d).value == "4"


def test_unlisted_skill_in_own_field_is_not_auto_zero(data):
    d = ProfileData(**{**data.model_dump(), "current_role": "Digital Marketing Manager", "target_roles": ["Growth Marketer"],
                       "skills": [{"name": "SEO", "years": 4}]})
    q = Question("How many years of experience in marketing analytics?", "number")
    assert rule_answer(q, d) is None  # same field as the candidate: left to the LLM / policy instead of answering 0
    far = Question("How many years of experience with Kubernetes?", "number")
    assert rule_answer(far, d).value == "0"  # clearly outside the profession: truthful 0


def test_versioned_skill_names_match(data):
    d = ProfileData(**{**data.model_dump(), "skills": [{"name": "Python", "years": 3}, {"name": "Excel 2019", "years": 5}]})
    assert rule_answer(Question("Years of experience in Python 3?", "number"), d).value == "3"
    assert rule_answer(Question("Years of experience in Excel?", "number"), d).value == "5"


def test_relocation_location_list_picks_your_cities(data):
    q = Question("Which of these locations are you willing to relocate to?", "checkbox",
                 ["Chennai", "Pune", "Hyderabad", "Kolkata", "Bengaluru / Bangalore"])
    a = rule_answer(q, data)  # data prefers Hyderabad, Pune; lives in Bengaluru
    assert set(a.value.split("||")) == {"Pune", "Hyderabad", "Bengaluru / Bangalore"}
    data.willing_to_relocate = False
    assert rule_answer(Question("Where can you relocate to?", "radio", ["Chennai", "None of these"]), data).value == "None of these"


def test_face_to_face_interview_is_always_yes(data):
    yn = ["Yes", "No"]
    assert ans(Question("Are you comfortable with a Face to Face interview?", "radio", yn), data) == "Yes"
    assert ans(Question("Can you attend the F2F round on Saturday?", "radio", yn), data) == "Yes"
    assert ans(Question("Is an in-person interview round fine with you?", "text"), data) == "Yes"


def test_last_working_day_and_location_ok_and_no_refer_to_resume(repo, data):
    from datetime import date, timedelta
    a = agent(repo, None)
    lwd = run(a.answer("me", data, Question("What is your Last working Day?", "text"))).value
    assert lwd == (date.today() + timedelta(days=data.notice_period_days or 0)).isoformat()
    ok = run(a.answer("me", data, Question("The position is for Bangalore location is it ok for you", "radio", ["Yes", "No"])))
    assert ok.value == "Yes" and ok.source == "rule"
    for t in ("text", "textarea"):
        v = run(a.answer("me", data, Question("Have you developed real-time integrations using Kafka? Explain your implementation.", t))).value
        assert v and "refer" not in v.lower()


def test_a_text_box_that_says_in_days_gets_digits_only(data):
    assert ans(Question("What is your notice period (in days)?", "text"), data) == "30"
    assert ans(Question("How soon can you join us (in days)?", "text"), data) == "30"
    assert ans(Question("What is your notice period?", "text"), data) == "30 days"  # no unit in the question: keep the unit


def test_age_and_pan_questions(data):
    for qtext in ("Are you at least 18 years of age or older?", "Are you above 18 years?", "Are you over the age of 18?", "Are you of legal working age?"):
        assert ans(Question(qtext, "radio", ["Yes", "No"]), data) == "Yes", qtext
    data.date_of_birth = "2015-01-01"
    assert ans(Question("Are you at least 18 years of age or older?", "radio", ["Yes", "No"]), data) == "No"  # judged from the real birth date when there is one
    data.pan_number = ""
    a = rule_answer(Question("Kindly Mention your pan number?", "text"), data)
    assert a is not None and a.value is None and a.source == "unset"  # never guessed
    data.pan_number = "ABCDE1234F"
    assert ans(Question("Provide your PAN number to check duplicacy of your application", "text"), data) == "ABCDE1234F"
    assert ans(Question("Do you work for a company panel?", "text"), data) != "ABCDE1234F"
