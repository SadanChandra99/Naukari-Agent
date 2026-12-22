# CONTEXT: owner's requirements and everything learned so far

This file is read by the agent at startup (`context_file: CONTEXT.md`, override with `NA_CONTEXT_FILE`).
- The block between the `LLM:START` / `LLM:END` markers is injected into the LLM prompts (Ollama, Groq, Gemini…),
  so keep it short and unambiguous. It guides **judgement** (job fit, answers to unusual questions).
- Hard behaviour (no application cap, company lists, ordering, retries, fallbacks…) is enforced in **code and
  config**, not by the LLM. Sections 3–8 describe that behaviour so the code, the config and the LLM stay aligned.
- Keep **secrets out of this file** (passwords, API keys, tokens live only in `.env` / the cloud secret store).
- Facts about the candidate (skills, years, location, notice, links) live in
  `config/profiles/<name>/profile_data.yaml`: the single source of truth. This file holds *preferences and policy*.

<!-- LLM:START -->
You are the decision assistant of an automated Naukri job-application agent working for ONE candidate (see
CANDIDATE DATA for facts). Follow these standing requirements:

GOAL: apply to as many relevant jobs as possible every day, freshest postings first, with no daily cap.

PREFER: product-based companies and high-paying roles (stated pay of 20+ LPA is good, 30+ is excellent).
AVOID / never apply: IT-services and staffing firms (Infosys, TCS, Cognizant, Wipro, HCL, Tech Mahindra,
Capgemini, Accenture, LTIMindtree, Mphasis, Virtusa, Coforge, Hexaware and similar), interns, trainees, unpaid roles.
Relevant roles: Forward Deployed Engineer (FDE) / solutions / integration engineer roles (customer-facing, Java/Python, APIs, AI/LLM), Java / Spring Boot / Kafka / microservices backend, software engineer and SDE roles, ~3-7 years
experience, locations Hyderabad, Bengaluru, Pune, Chennai (or remote). Roles that are clearly another stack
(Python-only data science, frontend-only, testing-only, embedded) are a poor fit.

ANSWERING SCREENING QUESTIONS (truth first, never invent facts):
- Use ONLY the candidate data. If a fact is not in it and cannot be directly inferred, say it is not answerable.
- Current CTC and expected CTC: answer exactly what the candidate data says (the owner explicitly chose 0 LPA).
- Notice period: use the candidate data (60 days). Relocation: yes, to the candidate's preferred cities.
- "How did you hear about us": Naukri.com. Work authorisation for India: Yes.
- Pick exactly one of the offered options when options are given; numbers must be digits only; keep text short.
- A skill with years > 0 means "Yes, experienced". A skill not listed means you cannot claim it.

NEVER: invent employers, skills, certifications, salaries or dates; create accounts on company sites; claim an
application succeeded without a confirmation.
<!-- LLM:END -->

---

## 0. Standing rules (owner, 2026-12-09)

- For EVERY profile (me, friend) each run must: apply live (not dry-run) to relevant job postings AND share interest in
  relevant Early-access roles; answer chatbot questions only from that profile's data (never filler text);
  then CONFIRM the result: the agent marks a job `applied` only after the "Applied" label / confirmation is seen, and
  `scripts/verify_applied.py <profile>` cross-checks against Naukri's Applies page (/myapply/historypage).

## 1. Purpose

Automate a Naukri job search end to end for the owner, locally (Ollama) or in the cloud (hosted free LLM):
1. keep the profile fresh and complete, 2. discover relevant jobs (search, recommended, early access, NVites),
3. apply to as many as possible every day, answering recruiter/screening questions truthfully, 4. keep going on its own.

## 2. Operating principles

1. **Truthful**: answers come from `profile_data.yaml`; the LLM may only infer directly from it. Unknown → skip.
2. **Maximum volume**: no cap on applications per run or per day (`max_applications_per_day: 0`,
   `max_applications_per_run: 0`; `0` = unlimited). Human-like pacing and the circuit breaker stay on.
3. **Freshest first**: every queue is ordered by posted age (newest first), then match score.
4. **Never get stuck**: a page that fails to load, a popup, a rejected upload must lead to a fallback or a skip, not a crash.
5. **Verify, don't assume**: "applied" is confirmed on the page (the "Applied" label / a success message).
6. **Stop safely** when a human is needed (CAPTCHA/OTP, account walls, unanswerable required fields) and log/notify.

## 3. What to apply to

| Rule | Behaviour in code/config |
|---|---|
| Product companies preferred | `search.company_whitelist` (~110 names) → **+10** score |
| Service/staffing firms excluded | `search.company_blacklist` (~57 names), whole-word match (so "TCS" ≠ "Etcsoft") |
| High pay preferred | stated max pay ≥18 LPA +2, ≥25 +5, ≥35 +8; `salary_min_lpa: 20` skips jobs whose stated max is lower; undisclosed pay is NOT rejected |
| Excluded keywords | `intern`, `unpaid`, `trainee`, `walk-in`, `fresher` |
| Experience / location | `experience_min: 3`, `experience_max: 7`; Hyderabad, Bengaluru, Pune, Chennai (+ remote) with Bangalore/Bengaluru-style aliases |
| Keywords | Java Developer, Java Spring Boot Developer, Backend Engineer, Software Development Engineer, SDE 2 Java, Senior Software Engineer Java |
| Score | rule score (skills 55 %, title 15 %, experience 20 %, location 10 %) + bonuses; LLM blends in only for borderline scores; `min_match_score: 70` |

**Sources** (all feed one queue): keyword search (`sort=f` newest first), recommended jobs, **early-access roles**
(`/mnjuser/recommended-earjobs`, action = "Share interest"), **NVites** (`/mnjuser/inbox`, recruiter invitations,
action = Apply / "Share interest"; hard filters apply but the score bar is waived), and **"Apply on company site"** jobs.
The search widens its time window only when nothing relevant is left waiting: `freshness_ladder_days: [1, 3, 7]`.

## 4. How to apply

**Naukri jobs.** Open the posting → click Apply → if the chatbot appears, answer each question → verify.

- *Questions*: custom answers → rules (notice period → nearest bucket, CTC, years per skill, total experience, location,
  relocation incl. "which of these cities", company, role, education, names, links) → cache → LLM → policy
  (`unanswerable_policy: skip_job`).
- *CTC*: the owner explicitly wants **0 LPA** answered for current and expected CTC (`answer_ctc_even_if_zero: true`).
  Without that flag a CTC of 0 is treated as "unset" and the job is skipped.
- *Resume step* ("Please upload your resume / Upload Resume / I'll do it later"): try uploading the local CV; if Naukri
  rejects it or Save stays disabled, click **"I'll do it later"** so the resume already on the profile is used, and **continue
  applying**. Also handled when it appears as a popup outside the chatbot.
- *Save button* is a disabled `div.sendMsg` until a step is valid → wait for it to enable, never click blindly.
- *Verification*: after the flow, re-open the job and look for the "Applied" label; use it as ground truth (fixes
  false "failed"/"skipped" statuses after the "later" fallback).

**Early access**: click **Share interest** on the matching card. **NVites**: select the invitation, click Apply/Share interest,
then the normal chatbot flow.

**Apply on company site** (`apply_on_company_site: true`): click the button, switch to the employer's tab, read every field, answer from profile data,
upload the CV as `<Full_Name>_Resume.pdf`, tick consent boxes, click Next/Submit through steps; count it applied **only on a
confirmation message**. It STOPS (status `needs_review`, URL logged + notification) on: login/account wall (never creates
accounts), CAPTCHA (headed mode waits for the owner), unanswerable required field, no confirmation.

**Dedupe**: one application per `(profile, job_id)`; already-applied postings are detected and skipped.

## 5. Profile maintenance

- Every profile refresh (default 12 h): `edit_headline` (toggles a trailing period on the existing headline, never replaces
  its content), `reupload_resume` (CV re-uploaded under a professional file name, success message confirmed),
  `complete_profile` (fills Naukri's pending "current job description" from `current_job_description.txt` if empty or a stub).
- The profile is at **100 %** completeness (it was 92 % because the current-job description was just "Ok").
- Never overwrite real content; never add skills that are not in `profile_data.yaml`.

## 6. Daily operation ("apply as many as possible")

- Daemon schedule: `update` every 12 h and **`cycle`** every `job_cycle_interval_minutes` (45): a cycle = search → apply
  everything queued → search again, repeating up to `max_cycles_per_run` (5) while each round still applies to something.
- `max_runs_per_day: 48` (per profile), `active_hours: null` (any time), jitter ±10 min.
- Pacing: 20–60 s between applications, human-like typing/clicks. Circuit breaker: stop for 6 h after 5 consecutive failures
  or immediately on a 403/429/"access denied".
- One instance per account, ever. Run **headed locally** for best acceptance by Naukri; the cloud runs headless and may be challenged.

## 7. Lessons learned about Naukri (do not regress)

| Symptom | Cause | Fix in place |
|---|---|---|
| "Oops! Something went wrong / error loading the page" on search pages | the URL parameter **`sort=1`** crashes Naukri's frontend (API returned 200) | use **`sort=f`** (Date). On any error screen: reload ×3 with backoff → alternate URL (filters stripped) → warm-up via naukri.com → leave the job queued. A watchdog logs URL/stage/screenshot (`data/debug/`) |
| Early detector never fired | it required a short page; real error pages include header+footer | detect the **visible message element** instead |
| Chatbot resume upload "File upload was unsuccessful" | the chatbot uploader rejects files set programmatically | fallback to **"I'll do it later"** (profile resume); profile-page upload of the same file works |
| Save click timed out | `div.send.disabled` until valid | wait for `div.send:not(.disabled) .sendMsg` |
| Jobs marked failed/skipped but actually applied | no success banner after the "later" fallback | verify the **"Applied" label** on the page |
| `button:has-text('Save')` hit a hidden duplicate | `.first` returned an invisible element | `find()` scans all matches for a visible one |
| Headline edit timed out | typing 250 chars key-by-key > 15 s | `fill()` for text > 60 chars |
| Early-access cards have no job page | different DOM (no link) | parse them separately, id = hash of visible fields, click **Share interest** |
| Headless, logged-out request got `403 Access Denied` | bot protection at the edge | use a logged-in, headed session; never retry-hammer; breaker trips on 403/429 |
| Relocation question was a list of cities | rule only knew Yes/No | pick options matching preferred locations |

All Naukri selectors live in `app/naukri/selectors.py` (override: `config/selectors.override.yaml`).

## 8. Needs a human

CAPTCHA/OTP at login; company sites that require an account; required questions with no truthful answer; the premium
"hidden jobs / Exclusive unlock" NVites (paid feature); Naukri account restrictions. The agent logs these (`needs_review`,
notifications if configured) and keeps going with the next job.

## 9. Running it

- **Local with Ollama**: see `docs/SETUP.md` (install Ollama, `ollama pull llama3.1:8b`, `LLM_PROVIDER=ollama`,
  `python -m app --llm-test`, `make dry`, then `make live` / `make run`).
- **Cloud**: `APP_ENV=cloud`, Groq/Gemini keys, persistent `/data`, cookie file seeded from a local headed login (see `docs/SETUP.md`).
- This file is read in both. Set `NA_CONTEXT_FILE=/path/CONTEXT.md` to use another file; the whole repo copy is baked into the Docker image.

## 10. Change log (newest first)

- Context file + LLM brief; daemon runs `cycle` jobs; unlimited daily applications.
- Fixed Naukri "Oops" screens: `sort=f`; robust detector; reload/alternate-URL/warm-up; apply-flow recovery; watchdog diagnostics.
- NVites (recruiter invitations) as a source; early-access "Share interest"; company-site applier for external forms.
- Product-company preference, service-company blacklist, pay bonus, `salary_min_lpa: 20`.
- Resume handling: local upload → "I'll do it later" fallback; verify on page; professional file name; `reupload_resume` on.
- Profile completeness 92 % → 100 % (current-job description); notice period corrected to 60 days (matches Naukri profile).
- Freshest-first queue and widening time ladder; unlimited caps; cycles.
- Chatbot Q&A rules incl. relocation city lists; CTC answered as 0 by owner's choice.
- Core: Playwright agent, Ollama/Groq/Gemini/OpenAI-compatible providers, SQLite, FastAPI control API, Docker, cloud deploy files.
