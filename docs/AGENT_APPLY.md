# AI agent for company / ATS sites

The built-in form filler (`app/naukri/external_apply.py`) handles the common career-site layouts with rules. The **agent** (`app/agent_apply`)
is for the rest: unfamiliar layouts, odd widgets, multi-step wizards. It looks at the page, asks the LLM what to do next, checks the answer,
acts, and looks again, until the page shows a confirmation or a person is needed.

## Who decides what

| The LLM decides | The program decides (in code) |
|---|---|
| Which button to press, in what order, when the form is finished | Every **fact** typed into a field: it is looked up from the profile (taught answers, rules, cache, an LLM that sees only profile data, policy). The model's own text is never typed. |
| How to get past a landing page, a login or sign-up screen, a validation message | Passwords (placeholders `{{EMAIL}}`, `{{PASSWORD}}`, `{{NEW_PASSWORD}}`; the model never sees a password) |
| When to stop and ask for a person | Whether an action is allowed at all, whether the job is **applied** (needs a confirmation on the page) |

## Modes (`search.external_mode`, per user; UI: "How company-site forms are filled")

| Mode | Behaviour |
|---|---|
| `rules` | Built-in filler only. **No LLM calls.** Exactly the behaviour before the agent existed. |
| `hybrid` (default) | Rules first. If they end in a *recoverable* stop (no form found, no submit button, form keeps rejecting, too many steps), the **same page** is handed to the agent. CAPTCHA, email verification, missing profile facts and blocked sites are *not* handed over. The "finish by hand" notification is held back and dropped if the agent completes the job. |
| `agent` | The agent first. If it cannot start (no LLM, Claude CLI daily limit used up, daily agent cap reached) the rules run instead, silently. |

Both the Naukri path and the LinkedIn "Apply on employer site" path go through `ExternalApplier`, so both get it. With no LLM configured, or
`qa.use_llm: false`, or `agent_apply.enabled: false`, every mode behaves as `rules`.

## The loop (`loop.py`)

1. **Observe** (`observer.py`): URL, title, visible text (trimmed), validation messages, and an indexed list of form fields (label, type, required,
   current value, options) and buttons / links, each with a `data-ag` id. From the DOM, not screenshots. Passwords are blanked; the account email shows as `{{EMAIL}}`.
2. **Decide without the LLM** (cheap checks first): confirmation visible -> applied; CAPTCHA, "access denied", email-verification wall
   (Gmail-assisted verification if the user connected Gmail), a *required* payment / bank / ID field -> stop for a person.
3. **Ask the LLM** for strict JSON `{"thought_summary", "actions": [...]}` (one action may also be sent as `"action"` / `"args"`). Up to
   `max_actions_per_step` actions per reply, so a whole page is filled in one call. A bad reply is asked for once more.
4. **Validate** (`actions.parse_actions`): only the vocabulary below, ids must exist in *this* snapshot, keys / urls / numbers are checked.
5. **Act** (`actions.Executor`) through Playwright, with the safety checks below. A page-changing action ends the batch.
6. Repeat. Same page 3 times -> the prompt demands a different approach; 5 times -> stop. Limits: `max_steps`, `max_llm_calls_per_job`.

Actions: `click`, `fill`, `select`, `check`, `upload_resume`, `press` (Enter / Tab / Escape / Arrow keys), `goto` (job's site or known ATS only),
`wait` (<= 10 s), `switch_tab`, `request_user_input`, `finish`. Nothing else exists; LLM text is never executed as code.

**Applied only on proof.** `finish("applied")` is accepted only if the rule check (`SUCCESS_RX` / success URL) passes, or the model's quoted
`evidence` text is really on the page and no required field is empty. Otherwise it is rejected and the loop continues. A proof screenshot is saved
(`<user folder>/agent_apply/proof/`) and its path is in the job's result text (LinkedIn jobs keep using LinkedIn's own proof file).

## Safety rules and where they are enforced

| Rule | Enforced by |
|---|---|
| Truthful: no invented facts | Values come from the profile pipeline, not from the model (`Executor._do_fill` -> `ExternalApplier._fill_fields`). A field with no truthful answer is reported back; `request_user_input` stops the job (LinkedIn: also the "Needs your input" inbox). |
| Secrets never reach the LLM | Prompt and snapshot are redacted (`logging_setup.redact`, generated passwords are registered); password fields only accept the placeholders; transcripts and logs are redacted. Contact details, PAN and date of birth are not in the facts block. |
| No payment / bank / government-ID details | `guards.SENSITIVE_RX`: a *required* such field stops the job before anything is touched; an optional one is never filled. |
| Stay on the job's site | `guards.host_allowed`: the job's own registrable domain, a list of known ATS / sign-in / CDN hosts, plus `agent_apply.extra_allowed_domains`. Checked for `goto`, link clicks, new tabs and after every click (off-site pages are closed / left). |
| No social sign-in, nothing destructive | `guards.click_blocked`: "Continue with Google / LinkedIn ...", delete, sign out, unsubscribe, cancel ... are refused. |
| Consent / EEO | Only mandatory consents are ticked; optional marketing / alert boxes stay unticked; demographic questions use "prefer not to say" unless the profile states a value. |
| No CAPTCHA bypass, no mailbox reading | CAPTCHA -> needs_review (headed mode waits for the owner). Email verification only through the existing Gmail flow if the user connected it. |
| Accounts | Only when the user's "Create / use accounts" setting is on. One account per site. The password is generated and saved to `site_accounts.json` (chmod 600) **before** the sign-up form is submitted; the user's Naukri / LinkedIn password is never used. "Account already exists" with a password we generated -> it is discarded and the model is told to use "Forgot password" (mail arrives in the same inbox), else needs_review. |
| Do not submit incomplete forms | Next / Submit / Enter are refused while a required field is empty or invalid (`GATE_JS`). |
| Budget | `max_llm_calls_per_job`, `daily_job_cap` (per user, per day), and the provider's own limit (the Claude CLI's `daily_limit` applies). Hitting a limit never loops: the agent stops, or falls back to the rules. |
| Pacing, active hours, circuit breaker | Unchanged: the agent only runs inside the existing per-job flow. `search.external_exclude_companies` (Naukri) and `li_skip_sites` (LinkedIn) are checked before the company site is opened. |

## Configuration

Global caps in `config.yaml` (`agent_apply:`, see `config/config.example.yaml`):

| Key | Default | Meaning |
|---|---|---|
| `enabled` | true | false = rules only for everyone |
| `max_steps` | 25 | observe -> act rounds per job |
| `max_actions_per_step` | 25 | actions per LLM reply |
| `max_llm_calls_per_job` | 30 | LLM calls per job |
| `daily_job_cap` | 20 | jobs per user per day handled by the agent (0 = unlimited) |
| `step_timeout_seconds` | 45 | one LLM call / browser action |
| `mail_wait_seconds` | 120 | how long to wait for a verification email (code / link), see [GMAIL.md](GMAIL.md) |
| `transcripts` | true | per-job step log |
| `extra_allowed_domains` | [] | more hosts the agent may visit |
| `vision` | false | reserved, see limitations |

Per user: `search.external_mode` (`rules` / `agent` / `hybrid`) in `overrides.yaml` or the profile form.

## Which AI drives it, and when there is none

Settings -> AI model is the single choice for everything that uses an AI: screening answers, borderline job matching and this agent. Providers:
Claude (your own CLI, no key), Ollama (local), OpenAI, Anthropic API, Gemini, Groq, any OpenAI-compatible server, or **No AI (rules only)**.
`llm.fallback_chain` lists the ones to try next. The same choices can be set in `share/.env` (`LLM_PROVIDER`, keys); what you save on the Settings page wins.

**No usable AI means rules only.** If the provider is `none`, a key is missing, the CLI or Ollama is unreachable, today's Claude budget is spent, or
`agent_apply.enabled` is false, the company-site flow runs on the built-in rules, makes **zero** LLM calls, never fails because of it, and logs ONE line:
`AI unavailable (<reason>): using rules`. `search.external_mode` is effectively `rules` in those cases and goes back to normal when the AI is usable again.

## Cost and budget (Claude CLI: 250 calls a day)

Each agent round is one LLM call; a typical one-page form is 1-3 calls, a login + two-step wizard 4-8.

* **Budget:** `llm.claude_cli.daily_limit`, default **250 calls per day** (0 = unlimited), edited on the Settings page ("Claude calls today: 143 / 250").
  A call is one prompt that reaches the Claude CLI or the bridge (retries count, calls refused locally do not). It is counted at ONE place, atomically,
  and saved in `<data dir>/claude_cli_usage.json`, so a restart does not reset it, parallel jobs can never go over it, and the day starts again at midnight in
  your time zone. The budget is **per machine** (per data folder), shared by every feature and every user on it.
* **Agent share:** `llm.claude_cli.agent_share` (default 60 %) caps what the company-site agent may use (150 of 250). The rest is always kept for matching and screening
  answers, so a busy agent day can never leave them without Claude. 100 = no separate share.
* **When it is spent:** Claude is not called again until tomorrow; the chain moves to the next AI, and with none the rules run. ONE line is logged
  ("Claude daily limit of 250 reached: using the next AI in your chain, or the built-in rules, until tomorrow") and one notification goes out at 80 % used
  (event `ai_budget`, on by default) so you can raise the limit.
* **Saving calls:** the rules, regexes and saved playbooks go first; identical screening questions are answered from a per-user cache; one reply can carry a whole
  page of actions; a page that does not change is abandoned; reading a code from your email is a regex (no AI call) unless the mail is unusual.
* Choose `rules` for a user to spend nothing on company sites; lower `max_llm_calls_per_job` / `daily_job_cap` to cap the spend further.

## Accounts and email codes

* Account details: `SITE_ACCOUNT_EMAIL` / `_PASSWORD` / `_USERNAME` / `_PHONE`, and `SITE_<HOST>_EMAIL` / `_PASSWORD` for an account you already have on a site (sign in, never create),
  come from the environment, the user's own `config/profiles/<name>/.env`, or `share/.env` (first hit wins; see `share/.env.example`). New accounts are saved BEFORE the sign-up form is submitted.
* Verification links and one-time codes are read from the user's mailbox, read-only, only from mail received after the action that made the site send it: [GMAIL.md](GMAIL.md).
  The code is typed by the program (`{{OTP}}`); the model and the logs never see it. Actions `read_email_otp` and `open_email_verification_link` exist for pages the program did not recognise.
* The model never sees any of these values; it only uses the placeholders `{{EMAIL}}`, `{{PASSWORD}}`, `{{NEW_PASSWORD}}`, `{{OTP}}`.

## What you see

* **Live activity**: lines starting `agent step:` ("AI agent started on example.com", "Signing in ...", "Submitted - confirmation seen").
* **Transcript**: `<user folder>/agent_apply/transcripts/<job id>.jsonl` (step, URL, actions, results; redacted; no page text).
* **Playbook** (`<user folder>/agent_apply/playbooks.json`): after a success, the button / field *labels* that worked on that host. The next job on
  the same host replays the known way in without an LLM call and shows the path to the model. It never stores typed values or secrets.

## Try it on one job

1. Make sure an LLM is configured (Settings -> AI model; "Test the saved AI settings").
2. Edit the user -> "How company-site forms are filled" = `agent`, and set the per-run application limit to 1.
3. Start a run on a job that says "Apply on company site" (or a LinkedIn job that opens the employer's site).
4. Watch *Live activity* for `agent step:` lines; open the transcript file afterwards. The result text says how many steps / LLM calls it used.

Without a live site: `python -m pytest tests/test_agent_apply.py` runs the whole agent against fake employer sites in a real browser with a scripted LLM.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Nothing changes after switching to `agent` | No usable LLM (provider missing key, Claude CLI limit used, `qa.use_llm: false`) or `agent_apply.enabled: false`: the rules ran. The log says "AI unavailable (<reason>): using rules". |
| "the page stopped changing" | The agent tried the same thing 5 times; open the job link and finish by hand. |
| "used its allowance of N LLM calls" | Raise `max_llm_calls_per_job` or the form is too unusual. |
| "led to <host>, outside the company's site" | Add the host to `extra_allowed_domains` if it is a legitimate ATS. |
| "could not answer required field(s)" | The profile lacks that fact: add it (Edit user), or answer it in "Needs your input". |

## Known limitations

* **Text only.** `vision` is reserved: the LLM providers in this app take text, so screenshots are not sent. Pages that are mostly canvas / images
  (or controls without any text or label) are hard for the agent.
* Custom widgets (date pickers, drag-and-drop, heavily scripted dropdowns) are filled through the existing generic filler and can fail; the agent
  then reports it and may try again, but some forms will end as `needs_review`.
* The confirmation check is text-based: a site that confirms only by email, or with an image, ends as `needs_review` (it is never counted as applied).
* Free-text answers are as good as the profile: the agent does not invent experience, so forms with essay questions the profile cannot support go to a person.
* It has been tested against local fixture sites and a scripted LLM, not against live career sites.
