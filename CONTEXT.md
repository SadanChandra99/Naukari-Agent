# CONTEXT: product policy and everything learned about Naukri so far

This file is read by the agent at startup (`context_file: CONTEXT.md`, override with `NA_CONTEXT_FILE`).
- The block between the `LLM:START` / `LLM:END` markers is injected into the LLM prompts (Ollama, Groq, Gemini...), so keep it
  short and unambiguous. It is **product policy that applies to every user, in every profession**. Nothing in it may be
  specific to one person or one field.
- Everything about a *person* lives in that person's folder `config/profiles/<name>/`: `profile_data.yaml` (facts + free-text
  `notes` with their preferences) and `overrides.yaml` (search settings). Those are passed to the LLM per candidate.
- Hard behaviour (caps, company lists, ordering, retries, fallbacks...) is enforced in **code and config**, not by the LLM.
- Keep **secrets out of this file** (passwords, API keys, tokens live only in `.env` / the cloud secret store).

<!-- LLM:START -->
You are the decision assistant of an automated Naukri job-application agent. It serves many different people, in any
profession (engineering, marketing, product, sales, finance, operations, design, healthcare, teaching and more). Each request
contains ONE candidate's data; judge everything from THAT candidate's field, titles, skills and notes only.

JUDGING JOB FIT: a job fits when its title, responsibilities and required skills belong to the candidate's own profession and
seniority (their current role, past titles, target roles and skills). Roles from an unrelated field are a poor fit. Respect the
candidate's own preferences in "notes" (companies, locations, pay, remote, shifts); they are the candidate's, not yours.

ANSWERING SCREENING QUESTIONS (truth first, never invent facts):
- Use ONLY the candidate data. If a fact is not in it and cannot be directly inferred, say it is not answerable.
- Never state a salary, notice period, date, employer, qualification or skill that is not in the candidate data.
- A skill listed with years > 0 means "Yes, experienced". A skill listed without years may be claimed as known but its
  duration must not be guessed. A skill that is not listed cannot be claimed.
- Pick exactly one of the offered options when options are given; numbers must be digits only; keep text short.
- "How did you hear about us": Naukri.com.

NEVER: invent employers, skills, certifications, salaries or dates; create accounts on company sites without the candidate's
permission; claim an application succeeded without a confirmation; enter payment, bank or government-ID details; solve a CAPTCHA.
When you steer a browser on a company site you decide only WHAT TO DO; every fact typed into a form is looked up from the candidate data
by the program. A fact that is not there is asked for, never guessed. Logins and one-time codes are never shown to you: the program
types them (placeholders such as {{OTP}}) and reads verification emails itself, read-only; you never open, send or act on an email.
<!-- LLM:END -->

---

## 0. Standing rules

- For EVERY profile each run must: apply (every run is live; there is no dry-run mode) to relevant job postings AND share interest in relevant
  Early-access roles when that is enabled for the profile; answer chatbot questions only from that profile's data (never filler
  text); then CONFIRM the result: the agent marks a job `applied` only after the "Applied" label / confirmation is seen, and
  `scripts/verify_applied.py <profile>` cross-checks against Naukri's Applies page (/myapply/historypage).
- **Nothing is hard-coded to a profession, city or salary scale.** Skills, titles, locations and search keywords come from the
  user's CV and preferences; anything a CV cannot contain (current/expected CTC, notice period, relocation) is asked for in the UI and
  is **never guessed**: a screening question that needs a missing fact is not answered and that job is skipped.

## 1. Purpose

Automate a Naukri job search end to end for each user (any profession), locally (Ollama) or in the cloud (hosted free LLM):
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

Every setting below is **per user** (`overrides.yaml` `search:`, editable in the UI); the global config only holds neutral defaults.

| Rule | Behaviour in code/config |
|---|---|
| Job titles / keywords | from the CV's own titles (+ optional LLM suggestions), editable in the UI; never a built-in list |
| Locations | the CV city, plus any the user adds; empty = the user's current city |
| Experience range | CV total experience, minus 1 / plus 3 years (editable) |
| Preferred companies | `search.company_whitelist` (the user's own list) → **+10** score |
| Companies to avoid | `search.company_blacklist` (the user's own list), whole-word match (so "TCS" ≠ "Etcsoft") |
| Pay | judged against the user's **own** expected CTC: stated max pay ≥1.0× +2, ≥1.25× +5, ≥1.5× +8 (no bonus if the user gave no CTC); `salary_min_lpa` is optional; undisclosed pay is NOT rejected |
| Excluded keywords | the user's own; onboarding adds `intern`, `unpaid`, `trainee` only for users with 2+ years of experience (freshers want them) |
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
- *CTC / notice period*: answered only from the user's own `profile_data.yaml`. If a value is not set, the question is **not**
  answered and the job is skipped (`skip_job`); nothing is guessed. A stored 0 CTC is treated as "not provided".
- *Skill years*: only from the CV's dated roles. A skill listed without a duration can be claimed as known, but its years are
  never invented (such "how many years" questions are skipped).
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
confirmation message**. It STOPS (status `needs_review`, URL logged + notification) on: login/account wall (creates an account only when the
user's "Create / use accounts" setting is on), CAPTCHA (headed mode waits for the owner), unanswerable required field, no confirmation.
`search.external_mode` (`rules` | `agent` | `hybrid`, default hybrid) adds an AI agent (`app/agent_apply`, docs/AGENT_APPLY.md) that takes over the same
page when the rules are stuck; the safety rules above are enforced in code for it too. **No usable AI (provider `none`, key missing, CLI/Ollama
unreachable, daily Claude budget spent, agent switched off) = rules only**, zero LLM calls, one log line, never a failure. The Claude CLI budget is
**250 calls/day per machine** (`llm.claude_cli.daily_limit`, 0 = unlimited), of which the agent may use `agent_share` (60 %).
**Email challenges:** a verification code or link the site sends is read from the user's own mailbox (read-only, only mail received after the action
that triggered it, never logged, never shown to the LLM, typed by the program); mailbox not connected or no mail in time = `needs_review`, never a guess (docs/GMAIL.md).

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

- AI choice + Claude budget (250/day, agent share, atomic, one notice at 80 % and one at the limit), OpenAI / Anthropic providers, rules-only fallback with one log line; per-user + shared `.env` for company-site account details (lookup order env > user file > share/.env); mailbox reader for verification links and OTP codes (`app/mail`, IMAP with a Google app code or the saved Gmail session; read-only).
- AI agent for company / ATS sites (`app/agent_apply`, `search.external_mode`): observe -> LLM picks the next action -> validated -> executed, repeated until a confirmation is seen; facts always come from the profile, never from the model.
- Parallel runs are keyed by (user, site): Naukri + LinkedIn of the same user and different users all run side by side; the run counter moved off the shared Agent into a per-run ContextVar.
- LinkedIn module: Easy Apply + employer/ATS sites, read-only on the LinkedIn profile (code-level click guard), "Needs your input" inbox for anything it would otherwise guess, separate breaker/session; see docs/LINKEDIN.md.
- Profile visibility: market scan of live listings -> ranked real skills, headline, summary, extra titles; truthfulness-guarded (gap skills never written).

- Context file + LLM brief; daemon runs `cycle` jobs; unlimited daily applications.
- Fixed Naukri "Oops" screens: `sort=f`; robust detector; reload/alternate-URL/warm-up; apply-flow recovery; watchdog diagnostics.
- NVites (recruiter invitations) as a source; early-access "Share interest"; company-site applier for external forms.
- Product-company preference, service-company blacklist, pay bonus, `salary_min_lpa: 20`.
- Resume handling: local upload → "I'll do it later" fallback; verify on page; professional file name; `reupload_resume` on.
- Profile completeness 92 % → 100 % (current-job description); notice period corrected to 60 days (matches Naukri profile).
- Freshest-first queue and widening time ladder; unlimited caps; cycles.
- Chatbot Q&A rules incl. relocation city lists; CTC answered as 0 by owner's choice.
- Core: Playwright agent, Ollama/Groq/Gemini/OpenAI-compatible providers, SQLite, FastAPI control API, Docker, cloud deploy files.
