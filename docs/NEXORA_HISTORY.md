# Nexora: how each rule was earned

This is the long-form record that `CLAUDE.md` was until 2026-12-05 -- every
measurement, probe, bug report and reconstruction behind the rules. Nothing
has been deleted: `CLAUDE.md` is now the rules and invariants only, and this
is where the evidence for each of them lives.

Read this when a rule looks arbitrary, when you are about to "simplify" one,
or when you need the numbers behind a decision. Search it by the phrase in
the `CLAUDE.md` rule you are checking.

---

# Nexora (uni-helper-project)

Flask app — an "academic OS" for university students. Brightspace sync, course
workspaces, AI course-outline analysis, grade calculation, study tools.

"Nexora" is the product name. The repo/folder is `uni-helper-project`; there is
no folder called `nexora`.

## The three rules that outrank everything else

Added at Bassem's request, 2026-12-03, and they are the tie-breaker whenever
anything below conflicts with them.

1. **Accuracy and security come first.** One wrong grade, one false claim or
   one data leak destroys trust. If Nexora is not sure, it says so plainly. It
   never guesses a number.
2. **If a new user needs it explained, it is broken.** Clean beats complete.
3. **Nothing on the site may claim something the app does not do today.**

Rule 1 is the one this file is mostly a record of: every section below exists
because a number was confidently wrong somewhere. Rule 3 covers the public
pages, which are the part nobody re-reads -- a claim that was true when it was
written is still a false claim once the feature changes.

## Layout

| Path | What |
|---|---|
| `app.py` | Everything — ~5,040 lines, 45 routes, models, AI calls. Single file by design. |
| `templates/` | Jinja pages. Nine extend `app_base.html`; `study_room` and `course_workspace` deliberately do not (see UI). |
| `static/nexora-app.css` | The design system: tokens, rail, cards, buttons, forms. Change a token here and every page follows. |
| `static/` | `style.css` and `nexora-target.css` are dead since the redesign -- nothing links them |
| `extension/` | Chrome extension that scrapes Brightspace and pushes to `/api/sync/*` |
| `tests/` | pytest — 1,541 tests. `conftest.py` points the suite at a throwaway DB. |
| `evals/` | live-API outline eval. Not run by pytest; costs quota. |
| `*_V*.md` | Changelogs, newest version number = most recent work |

## Running locally

```bash
venv/Scripts/python.exe app.py     # http://127.0.0.1:5000
venv/Scripts/python.exe -m pytest tests/ -q
```

Python 3.12.10 at `C:\Users\Bassem\AppData\Local\Programs\Python\Python312\`.
`pytest` is installed in the venv but deliberately not in `requirements.txt`.

**`.env` is not auto-loaded** — `app.py` doesn't use python-dotenv. Source it
first when a task needs Gemini:

```bash
set -a; . ./.env; set +a
```

## Config

- `DATABASE_URL` unset locally → falls back to SQLite (`app.py:50`). Leave it
  unset. The live Postgres (`uni-helper-db` on Render) must never be the local
  target.
- `GEMINI_API_KEY` in `.env` (gitignored). Currently a **free-tier** key, so
  Pro-tier models return 429 and every AI call lands on flash.
- `SECRET_KEY` has a dev fallback.

## Security configuration

`SECRET_KEY` is **required in production and the app refuses to boot without
it**. `IS_PRODUCTION` is derived from `DATABASE_URL` being set, which Render
does and local development deliberately does not. The old behaviour -- falling
back to a constant that is public in this repository -- meant anyone could
forge a session cookie for any user id, so failing to start is the safer error.

Session and remember-me cookies are Secure in production, HttpOnly, SameSite
Lax, with a 14-day lifetime. `SESSION_COOKIE_SECURE` has to be switched off for
tests because the test client speaks http; `tests/conftest.py` does that.

## SameSite was a defence we hoped for, not a check we made

`SESSION_COOKIE_SAMESITE = "Lax"` was the only thing standing between a
signed-in student and any page on the internet. Lax is real protection and it
is not sufficient on its own, in three separate ways:

- **it deliberately allows a cross-site top-level GET.** So every
  state-changing GET was forgeable by a link or an `<img>` tag. `/logout` was
  one (`<img src="https://nexora/logout">` signed a student out) and `/sync`
  was the worse one: it fetched the university's feed and rewrote their
  deadlines, reachable as an ordinary `<a href="/sync">`.
- **a browser that does not implement it has no defence at all**, and the
  server cannot know which browser it is talking to.
- **it is same-SITE, not same-origin.**

So the token is the check Nexora makes itself. One per session, compared with
`hmac.compare_digest`, required on every method that is not GET/HEAD/OPTIONS/
TRACE, and **rotated on every sign-in and sign-out** -- Flask-Login does not
clear the session, so an anonymous visitor's token would otherwise go on being
the token for the account they signed into.

**The header is added once, by wrapping `fetch`** (`static/nexora-csrf.js`,
loaded from `<head>` in all five shells). There are ~70 `fetch` calls across
twelve templates; adding a header at each is seventy chances to forget one, and
the symptom of forgetting is a feature that silently 400s, which reads as the
Save button doing nothing. Same reasoning as `ai_limit` being a decorator and
the rail's links being one include. The shim only ever sends to our own origin,
because the token is a credential. The nine ordinary HTML forms carry a hidden
Jinja field instead, so logging in and out works with JavaScript off entirely.

**`csrf_exempt` is a claim about how a route authenticates, not a
convenience.** Eight routes carry it: the six the extension calls with a bearer
token (no cookie, so nothing to forge, and the extension has no page of ours to
read a token from), `/api/reminders/dispatch` (external cron, no session), and
`/api/public/analyze-outline` (unauthenticated, writes to no account, and a
stranger with yesterday's tab open must get an analysis rather than "reload the
page"). `tests/test_csrf.py` checks that claim against the code -- a route on
the exempt list that does not read a bearer token, or sits behind
`@login_required`, fails the suite.

**`NEXORA_CSRF_ENABLED` is off for the test suite**, which posts to hundreds of
routes with no browser in front of it -- the `SESSION_COOKIE_SECURE` problem
again. `tests/test_csrf.py` switches it back on for its own module, because a
protection whose only appearance in a suite is being turned off is not tested.

Two things found by driving it rather than reading it:

- **`/api/calendar/feed`'s GET minted the feed token.** A GET that creates a
  credential -- and the address in that URL *is* the credential, which is why
  the `.ics` route is deliberately unauthenticated. CLAUDE.md already said
  visiting the calendar must never mint one; the calendar's own Sync button
  was doing it on a GET. Creating is a POST now.
- **Creating and rotating that token were the same POST**, so "give me my
  link" and "replace my link" were one request -- and replacing it stops every
  calendar already subscribed from updating, silently, until the student pastes
  the new address in. The create is idempotent; rotating takes
  `{"rotate": true}`.

**Every visitor gets a session cookie now, signed-out ones included**, because
the token lives in the session and `/login` and `/signup` post too. The meta
tag is therefore on all five shells unconditionally. Rendering it only for
signed-in visitors was offered and **Bassem chose uniform** on 2026-12-04:
fewer moving parts on the exact pages where a forged POST matters most, and
the cookie is disclosed on `/privacy` rather than left unmentioned. Do not
re-propose making it conditional.

**48 tests failed on the change, and every one of them was the suite relying on
exactly the defect.** Thirty-nine of them signed a client out with
`client.get("/logout")` -- so after the fix they stayed signed in, and a test
named "another student's timetable is untouchable" was quietly asserting that
a student cannot reach their OWN timetable. The rest asked for the calendar
feed link with a GET and got `""`. Both now do it the way a browser does, and
the failures are the best evidence available that the GET really was doing the
work: a suite that could sign out by accident is a suite an `<img>` tag could.

Rate limits come from Flask-Limiter keyed on the account when signed in, on the
**extension's bearer token** when one is presented, and on the address
otherwise. The token key matters: the extension carries no session, so every
route it calls used to fall back to the address -- and a university NATs its
whole campus behind a few of those, so one student could spend the AI budget
for everyone on their network. The token already names the account, so it is
hashed and used directly rather than resolved with a query on every limited
request.

Storage follows `RATE_LIMIT_STORAGE_URI` or `REDIS_URL`, falling back to
per-worker memory -- in that state a limit of N is really N per worker, so
point it at Render Key Value to make the numbers exact. Good enough to bound
abuse, not a substitute for Redis.

`AI_LIMIT` guards every Gemini-backed route because the shared quota is the
scarce resource; `/login` and `/signup` have their own tighter limits.

**That sentence was false for two routes until 2026-12-03, and the way it was
false is the part worth keeping.** `/api/course/<code>/material/upload` and
`/api/sync/process-content` do not look like AI routes -- they take a file and
extract text. But `_extract_uploaded_course_file` falls through to Gemini
Vision whenever local OCR returns little, and **Render ships no Tesseract
binary**, so in production every image that reaches either route is a Gemini
call. Both were bounded only by the global 600/hour, which is the entire free
key. When adding a route, the question is not "does this call Gemini" but
"can anything it calls reach Gemini".

`/api/sync/process-content` can take the ordinary budget because it is not a
bulk sync path: `fetchAndProcessLecture` sends one file at a time, when a
`needs_content` branch asks the extension for a specific document the student
is trying to open. It was also the only token-authenticated sync route with no
`_entitlement` check -- the other six have one.

Passwords need 8+ characters (`_password_problem`). Emails are shape-checked
with `_EMAIL_RE`. Password reset exists but **SMTP is unconfigured in production**, so a student
who forgets their password is locked out permanently until it is set up.

Anything rendered through `innerHTML` in the templates must go through `esc()`.
Model output, uploaded filenames and text pulled from course documents all
reach the DOM that way.

## Concurrency

`gunicorn.conf.py` runs `gthread` workers, not the default sync worker. An
outline analysis spends 37-39 seconds waiting on Google, and a sync worker
serves one request start to finish, so N simultaneous analyses previously
occupied N workers and every other request -- dashboard, landing page, login --
queued behind workers that were idle but unavailable. Threads let a worker
waiting on a socket serve other requests. 2 workers x 8 threads by default,
overridable with `WEB_CONCURRENCY` and `GUNICORN_THREADS`.

That was always a mitigation, and the real fix is below: the analysis runs
outside the request now and the browser asks.

## An analysis that outlives the request that asked for it

`AnalysisJob`, `/outline/analyze/start`, `/outline/analyze/status`. Reading an
outline is 37-60 seconds of sequential Gemini calls, and inside a request that
is a minute in which the student must not refresh, navigate away or lose their
connection. A reload abandoned the work -- after the quota had already been
spent on it -- and the page came back with no sign that anything had ever been
tried.

**The row is the only thing that remembers, which is the whole point.** The
finished RESULT is stored on it, in exactly the shape the synchronous route
returns, rather than recomputed: a second analysis would spend the quota again
and could legitimately disagree with the first, which is two answers for one
student by another road. So the status route, **asked with no job id at all**,
answers about the newest job for the course -- and a reloaded page, which has
no memory of the id it was handed, finds its own analysis again.

**The cheap refusals stay on the request thread.** `_outline_analysis_target`
answers "you have no outline", "that one has to be fetched from Brightspace
first" and "you have typed marks here already" in a couple of queries, and
only what is left goes to a worker. `needs_content` behind a job would make
the commonest first-sync path wait a minute for an answer the server already
had, before the extension round trip it is waiting on even began.

Moving that check also fixed a 500: `if not row` sat AFTER the entered-marks
branch, which reads `row.title`, so an auto-analysis whose row had gone --
deleted, or re-imported under another uid between the page rendering and the
call -- crashed instead of saying there was no outline.

**`_analyze_outline_row` may not touch `current_user` or `request`**, and a
test reads its source to say so. Both roads call it exactly once, so the
synchronous route and the worker cannot come to different conclusions about
one outline.

Three things the worker needs that are not obvious:

- **One job per course.** Two clicks, or two open tabs, would spend the quota
  twice and have both workers write the same profile -- whichever finished
  last winning, invisibly. The second ask joins the first.
- **`started_at` is what makes a LOST job detectable.** A thread killed by a
  deploy, a restart or a worker recycle never reaches its `except`, so the row
  would claim to be running for ever and the page would spin for ever. Past
  `ANALYSIS_JOB_TIMEOUT_SECONDS` it is stamped failed with reason `lost`, and
  what the student is told matters as much as that they are told: the server
  stopped, nothing was saved, run it again. Never that their outline could not
  be read -- Nexora never got far enough to know. The `last_sync_attempt` and
  `reminder_state` rule, where the stamp is the only place anyone can learn
  the work stopped rather than failed.
- **The number in flight is capped, because running inside the request used
  to bound it for free.** Gunicorn serves 2 x 8 threads, so sixteen was the
  most that could ever be waiting on Google at once; a thread per analysis
  removes that, and each one holds a database connection for the minute it
  runs, so the unbounded version turns a busy evening into an exhausted pool
  -- which breaks every page rather than slowing one.
  `ANALYSIS_JOB_MAX_RUNNING` counts from `started_at`, not from the state
  alone, or rows left `running` by a deploy would fill the cap permanently:
  a protection that fails closed for ever is worse than no protection.
- **`seen` is said-once.** A job can end while nobody is watching, and silence
  is indistinguishable from never having tried; an error repeated on every
  visit for the rest of term is noise, and noise is how a real one comes to be
  ignored. The flag is cleared as the outcome is handed over, so the request
  that is told it is news is the only one that gets it.

`NEXORA_ANALYSIS_BACKGROUND` is off for the suite -- there is nothing there to
wait on a thread with, and a test that passes when the thread happens to win
pins nothing. The job table and both routes are exercised either way; only the
dispatch is inline. `tests/test_background_analysis.py` turns it back on for
its own module, the `NEXORA_CSRF_ENABLED` reasoning.

**The `client` fixture sets that flag itself, so a fixture that turns it on
has to take `client` rather than stand beside it.** Requested the other way
round it ran second and quietly undid the thing under test, and the one test
asserting that `start` does not wait was passing against an inline dispatch.

**An inline dispatch runs in its own app context and therefore its own
session**, so the caller's identity map still holds the row as `running`:
`_dispatch_analysis_job` expires it, or the route reads back a finished job
and reports it as running.

`analysis_job.seen` has a line in `ensure_schema_columns` even though the
table is new. `create_all()` builds the table whole wherever it does not exist
-- which is production -- and the line is for everywhere it does: a
developer's database, and anyone who ran the commit that added the table
before the one that added the column. Found exactly that way, as
`no such column: seen`, where Postgres would have taken down every analysis
instead.

The grade calculator still uses the synchronous route, because its intake
needs the finished analysis back from one request. The workspace is the page
that had to move: it analyses a detected outline **on its own**, so the wait
there is one the student never asked for.

## A new account's outline was never read, because of a gate that had gone

`/outline/analyze` stopped answering 428 when "Analysis does not require a
saved grading scale" was written down -- the scale only turns a LETTER rule
into a number, and `_letter_requirement_result` already answers `passed: None`
when it cannot. No route has returned `setup_required` since.

`course_workspace.html` kept its own copy of the gate
(`if(!GRADING_SCALE_CONFIGURED||…)return;`), and the only thing it still did
was skip the automatic read for every account that had never been to Settings
-- which is **every new account**, on the one visit where reading the outline
unasked is worth most. Verified in the browser afterwards: a student with no
scale lands on a course and finds the grading policy waiting to be confirmed.

The banner above it stated the gate as a fact -- *"Set up your grading scale
**first** … before it can analyze a course outline"* -- on the first screen of
every new account, over a button that already worked. A page claiming a
prerequisite the app does not have is a false claim like any other. It now
says what the scale really decides, and the analysis says the same thing
itself through `scale_note` when the outline actually has a letter rule.

**And it rendered one word per line.** `.outline-required` was
`auto 1fr auto` with a button in that last column; inside a ~230px card the
sentence got about forty pixels, and no media query fires because the VIEWPORT
is wide while the CONTAINER is not. Exactly `.official-status` one tab over,
found the same way -- by looking at it.

Set `SENTRY_DSN` to turn on error reporting; without it the integration is
inert. PII is deliberately not sent -- grades and outline text are the
student's private record.

## Deploying

Push to `main` → Render auto-deploys `uni-helper-project` via `gunicorn app:app`
→ https://uni-helper-project.onrender.com

There is no CI and no staging. **A push is a production deploy — always ask
first.** Bassem does not need to pull; his local clone is what gets edited.

`gunicorn.conf.py` raises the worker timeout to 300s because outline analysis
chains several sequential Gemini calls.

## Gemini

Called over raw REST (`generativelanguage.googleapis.com`), no SDK.
`_gemini_json()` (`app.py:975`) is the single choke point for JSON calls;
`_gemini_model_candidates()` (`app.py:927`) builds the fallback chain.

Gotchas that have already bitten:

- **Verify a model ID exists before adding it.** `gemini-3.6-pro` was hardcoded
  as the top reasoning candidate and 404'd on every call, silently downgrading
  outline analysis to flash. List real IDs with `GET /v1beta/models?key=…`.
- **Flash models are thinking models.** Internal reasoning bills against
  `maxOutputTokens`, so a small budget yields `finishReason: MAX_TOKENS` and
  truncated, unparseable JSON. `_gemini_json` now detects this and retries with
  a doubled budget.
- **Keep `except ValueError` in the retry loop.** `JSONDecodeError` used to
  escape it, so one malformed reply killed every remaining retry and model
  candidate instead of falling through.

## Email and password reset

SMTP is configured entirely from the environment (`SMTP_HOST`, `SMTP_PORT`,
`SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_USE_TLS`), so any provider
works without a code change -- Gmail with an app password is free and plenty at
student volume. With nothing configured, `/forgot-password` says so plainly
instead of accepting a request it cannot fulfil.

Reset tokens are stored as a SHA-256 hash, never in the clear, on the same
reasoning as `password_hash`: reading the table must not let anyone reset an
account. They are single-use, expire after an hour, and issuing a new one
invalidates the rest. `/forgot-password` returns an identical response whether
or not the address exists -- anything else turns it into a way to discover who
has an account.

## Which model actually answers

`_gemini_model_candidates` is ordered by **measured availability on the live
key, not by version number**, and the order matters more than it looks: the two
Pro candidates 429 on every call with a free key, so the reasoning chain lands
on the flash list in practice, and whichever id leads that list is the model
that reads a student's outline.

Re-probed **2026-10-09** -- three text passes, two vision passes against a real
screenshot. The September table below it had gone completely stale, and trusting
it cost every call the price of a timeout plus a 503 before anything answered:

| Model | Text (3) | Vision (2) | Fastest success |
|---|---|---|---|
| `gemini-pro-latest` | 429 x3 | 429 x2 | never -- free key cannot serve Pro |
| `gemini-3.1-pro-preview` | 429 x3 | 429 x2 | never |
| `gemini-3.7-flash` | timeout, 503, 503 | timeout, 503 | **never -- and it led both chains** |
| `gemini-3.8-flash` | 503, 200, 503 | timeout x2 | 4.0s text only |
| `gemini-3.6-flash` | 200, 200, 503 | 503, 200 | 1.1s / 9.1s |
| `gemini-3.5-flash-lite` | 200 x3 | 200 x2 | 0.4s / 1.8s |
| `gemini-flash-lite-latest` | 200 x3 | 200 x2 | 0.5s / 2.5s |
| `gemini-flash-latest` | 200, 200, 503 | 200 x2 | 4.0s / 13.2s |
| `gemini-3.1-flash-lite` | 503, 200, 200 | 200 x2 | 6.4s / 9.4s |

**Text and vision now have separate orders**, because one list cannot serve both:
`gemini-3.8-flash` answers text one time in three and timed out on *both* vision
passes. Reading an outline screenshot went from ~40s to 9.8-16.5s on the same
image, and a timetable read through its own lite-first list takes 4.8s.

Capability still leads where it survives: `gemini-3.6-flash` is the strongest
model that answers at all, so it stays ahead of flash-lite, which is the one
documented below as dropping `selection_rules`. Ordering purely by uptime would
put the weakest model first on the task where reasoning decides a grade.

For the record, what the September probe said -- every line of which is now
wrong, which is the point:

| Model | Result (2026-09-05) |
|---|---|
| `gemini-3.7-flash` | 200, ~1s, 3/3 |
| `gemini-3.6-flash` | 429 on 2 of 3; 24.5s on the one that answered |
| `gemini-3.8-flash` | 503 UNAVAILABLE, 6-12s wasted per attempt |
| `gemini-3.5-flash-lite` | 200, fast, reliable |

`gemini-3.6-flash` used to lead the list, so with its quota gone the chain fell
all the way to `gemini-3.5-flash-lite` -- and flash-lite is the one model that
drops `selection_rules` on a multi-option outline. The corpus was failing on
the weakest model in the chain purely because the two above it were
unavailable, which reads as a prompt regression and is not one. **Check which
model answered before believing a corpus failure**; the runner prints it.

Re-probe before trusting this table: availability moves.

```bash
set -a; . ./.env; set +a
venv/Scripts/python.exe evals/probe_model_availability.py
```

`GET /v1beta/models?key=…` lists what the key is offered at all -- every id in the chain currently exists, so a failure is
quota or overload, never a bad id.

`_OVERLOADED_COOLDOWN_SECONDS` (120s) parks a model that answers 503 twice.
Without it a persistently-overloaded candidate near the front of the chain
costs 6-12 seconds of every analysis, on a path that already takes 37.

**A paid key is worth more than Pro-tier models.** Most of the observed damage
is unavailability, not reasoning: doomed 429s, a park, and a fall-through to the
weakest model. A paid key on flash removes that. Routing everything to Pro
multiplies the per-analysis cost of a path that is already the most expensive
thing Nexora does, and CLAUDE.md's older finding still stands -- on a real
Carleton outline flash got every weight right and missed a cap the prompt never
asked for. Prompts and availability first; Pro is the last lever, and the
corpus is how to tell whether it bought anything.

## Thinking is for the outline pipeline; everything else runs fast

`_gemini_json(mode=...)`: `None` keeps the reasoning chain; `"fast"` starts
from `gemini-3.5-flash-lite` (`_FAST_MODELS`); `"quick"` starts from
`gemini-3.6-flash` with `thinkingConfig.thinkingLevel = "low"`
(`_QUICK_MODELS`). The level is sent only to models matching
`_THINKING_LEVEL_MODELS` -- `thinkingBudget: 0` is a 400 on this family, and a
config the model rejects reads as the model failing.

Measured 2026-09-14, a 1,500-word lecture summary, live key:

| Path | Time |
|---|---|
| the default chain, as a student experienced it | **46.8s** |
| `gemini-3.7-flash`, first in that chain | 503, retry, park |
| `gemini-3.6-flash`, default thinking | 10.8s (1,241 thinking tokens) |
| `gemini-3.6-flash`, thinking low | 5.0s, same eight concepts |
| `gemini-3.5-flash-lite` | 2.5s, same eight concepts |

Study tools use `"fast"`: summary 46.8s -> 3.5s, flashcards 3.3s, and with a
real brief per tool (`_STUDY_TOOL_BRIEFS`) instead of one generic sentence,
twelve concepts with full-sentence explanations instead of eight headings.

**The tutor (`/api/copilot`) was the worst case.** One hardcoded model
(`GEMINI_MODEL`, default 3.6-flash) with full thinking and an 8,192-token
budget, and on a 429 it slept and retried the *same* model three times --
4.5s of sleeping then an error, on a key where 3.6 answers 429 two calls in
three. It now walks `_QUICK_MODELS` with low thinking, parks a failing model
the way `_gemini_json` does, and moves on without sleeping. A full lecture
explanation is 13s, all of it output; a follow-up that uses the conversation
is 3.6s. What is left is the model writing 1,700 words before the page shows
any of it -- which is what streaming is for, and the one thing that still
separates this from the Gemini app.

## Gemini quota behaviour

The free key cannot serve Pro-tier models, so `gemini-pro-latest` and
`gemini-3.1-pro-preview` return 429 on every call. `_gemini_json` now parks a
model that answers 429 for ten minutes and one that answers 404 for a day, and
skips parked models on later calls -- roughly eight doomed requests per outline
analysis, against the very quota the pipeline needs. `_usable_gemini_models`
falls back to the full list when everything is parked, so a wrong guess can
never be why a student gets nothing.

When the pipeline fails and the deterministic fallback is too thin to be
trusted -- no components, or a weight total nowhere near 100 -- the route
returns 503 with an honest message rather than rendering a near-empty policy
with a Confirm button under it. `_fallback_is_usable` draws that line, and
`_looks_like_quota_error` decides whether the student is told to wait or told
something broke. A clean table outline still uses the fallback; the gate only
catches the cases where it understood nothing.

## An outline that states no weights must come back with none

`_scheme_is_uncorroborated(model, source_text)`. The three-stage pipeline read
the `underspecified` corpus case -- an outline whose evaluation section names
four assessments and says the weighting "will be announced in class during the
first week" -- invented a plausible 25/25/20/30 split, and scored itself
**high confidence**. A student plans a term around that and never finds out it
was fabricated.

No prompt rule prevents this, because the failure mode *is* the model being
confident. The guard is arithmetic instead: a real outline always states at
least one of its weights, so if not one extracted weight can be found in the
source text the whole scheme is refused, the components and options are
emptied, an ambiguity says why, and confidence is capped at 40.

Two properties worth keeping:

- **All-or-nothing.** One weight is legitimately derived and never written --
  "4 assignments at 6% each" is a 24% component and no outline says 24 -- so
  dropping components individually would delete real ones. One corroborated
  weight clears the scheme.
- **Points count as corroboration.** A syllabus priced in points ("homework
  100 points out of 500") states no percentage at all, and converting it to 20%
  is correct. The check allows any `part/whole*100` drawn from numbers in the
  source, or the guard would blank a scheme that was read perfectly.

It runs on all three paths -- the pipeline, the standalone analyzer, and the
public reader -- because a student must not get a fabricated scheme from
whichever one they happened to open.

## Bonus marks

Grade points are summed without normalising (`contribution = pct/100 * weight`
in `_evaluate_option`), so a component weighted 4 adds exactly 4 points. That
makes a bonus work correctly as an ordinary component: a student who aces a
scheme whose base totals 100 and also earns a 4% bonus finishes at 104, which is
right. `_check_total` already knows this and excludes bonus weight, detected by
`bonus|extra credit` in the name or category, before flagging a total.

**A bonus never appears below the line.** It is additive, so its weight goes
into the points earned and never into the weight divided by. Dividing by
base+bonus was wrong three ways at once, all silent, all on the same outline:

- A student perfect on all seven graded components of BIOL 1103 who declined
  the 2% bonus was shown **97.09%**. Optional work nobody required cost him
  marks for not doing it.
- A student who earned it in full was shown 100 while `_evaluate_option` --
  which sums points without normalising -- said 103. Two paths, two answers,
  same student. Same class of bug as two screens disagreeing about a pass.
- An unmarked bonus row kept `remaining` above zero for ever, so
  `official_grade` stayed None and the result panel was stuck on
  **INCOMPLETE** for every student who ignored the extra credit.

`_is_bonus_row` is the row-level half of the signal `_check_total` already used
on analysis components; keep one definition, because if they disagree an
outline flagged as totalling 100% gets marked out of 103. `_course_standing`
skips bonus rows too: an unearned one dragged the planner's average down, so a
course the student was acing pulled hours, and it became the `worst`
assessment, so the plan told them to go and revise extra credit.

Three front ends do this arithmetic as well and all three had to be taught the
same rule -- `grade_calculator.html` and `public_analyzer.html` each carry an
`isBonus` helper mirroring the server's, and `course_workspace.html` needed
nothing because it asks the server. A page that says 97.09% beside a result
panel saying 100% is worse than both being wrong.

So a bonus must be RECORDED, never dropped. Dropping one silently under-reports
every student who earned it. Rule 3 briefly said to ignore bonuses, which was
harmless only while the rules never reached the pipeline; delivering them made
the app start discarding earned marks. Record any bonus whose amount the outline
states, wherever it is stated; only a bonus with no stated amount belongs in
`rules` instead.

## Which number is the final-exam minimum

`_local_outline_analysis` reads component minimums with three regexes per
component, in both word orders. The gap between a threshold and the word
"final" is `NO_PCT` -- a run of characters that contains no percentage --
because a plain `[^.
]{0,90}?` gap matched from the FIRST "at least" in the
sentence and skipped over the second: "at least 50% overall AND at least 40%
on the final examination" became a **50% final minimum**, and a student at 45%
on the final would have been told they failed. Found in the browser while
pasting an outline; the parser is the fast path for a clean table and the
fallback when Gemini is unavailable, so it is not an edge case.
`tests/test_final_minimum_phrasing.py` pins six orderings of that sentence.

## A conditional scheme applies only when its condition holds

ELEC2501B reported **83%** from "Missed Midterm Scheme" with a midterm mark
entered, against **82.2%** standard. The official grade is

```python
complete = [x for x in evaluated if x['complete'] and x['eligible']]
best = max(complete, key=lambda x: x['grade'])
```

-- the highest grade among eligible options. Eligibility had two shapes and
**neither could express this condition**: `requires_completed` asks whether a
mark is PRESENT, and a `scheme_gate` compares another option's GRADE. Nothing
could say *only when this is absent*.

So a missed-X scheme carried no eligibility, `required` was 0, `completed >= 0`
was always true -- and omitting the midterm redistributes its weight, which is
exactly why it scores HIGHER. **The option that won was the one that should
have been impossible.**

**An empty mark is not a missed assessment.** This is the part that makes the
fix safe. Before the midterm happens its score is empty too, so gating on
emptiness would open the missed scheme months early and report a grade that
assumes the student skips something they have not sat. `GradeEntry.missed` is
the student saying "I did not write this", and **only that flag opens the
scheme**. Until then the option is computed and offered as a SCENARIO, never as
the official result.

Both halves are needed:

- A conditional option is ineligible unless an assessment it OMITS is flagged
  missed. Detected from the option's name (`missed|deferred|absent|excused|
  no-show|did not write`) and from `eligibility.requires_missing` when the
  outline gives it -- so it works on every analysis already saved, which is the
  point, because the failure mode is the model not emitting a rule.
- An option that INCLUDES a flagged assessment is incomplete. Without this the
  standard scheme stays complete on a stale mark and out-scores the scheme it
  is supposed to hand over to.

**`complete` and `eligible` are different facts and must not share an answer.**
The first version appended the scenario note to `missing`, which made
`complete` False -- so the figure could not be shown, and the audit could not
see which students had been given the wrong scheme. The same mistake as
`_evaluate_pass_rules`: "cannot be computed" and "does not apply" are not the
same thing.

**`pctOf` is the single definition in the calculator.** Special-casing the dial
alone was tried and caught in the browser: the standing panel went on counting
the missed midterm and printed **81.00% beside an official panel saying
85.20%** -- one screen disagreeing with itself, which is the failure this whole
fix exists to remove. The score is never deleted; untoggling restores it.

`scripts/audit_scheme_eligibility.py --plan` is read-only and has no `--apply`
on purpose: the right answer per course is the student's to give. It reports
which saved policies carry a conditional scheme and, more usefully, which ones
were **being shown the wrong scheme with today's marks**.

`requires_missing` extraction rides with the outline-finder corpus run. The fix
deliberately needs no prompt change, so it required no corpus run of its own.

## A rule Nexora cannot check must never fail a student

`_evaluate_pass_rules` is tri-state: `passed` is True, False, or **None** for a
requirement that could not be answered. Only False fails the course. It used to
score `actual is not None and actual>=required`, so "cannot be evaluated" and
"the student fell short" were the same answer, and both produced FAIL, the
numeric grade, and `_fail_letter` -- an F. A BIOL 1103 student with all seven
components entered at full marks was shown **FAIL 100% · F**.

What could not be evaluated was a group. BIOL 1103 is 60 lecture / 40 lab and
requires a pass in the combined mark and also in the lecture, so the model
emitted three derived components and described the combined one in terms of the
other two. Those two are not grade rows, `_group_percent` returned None for any
member it could not find, and both group rules failed.

Three defences, and all three are needed:

- `_expand_group_members` flattens a group written in terms of other derived
  components down to real ones, with a cycle guard.
- `_compile_pass_rules` binds every rule to the component list that will
  actually be shown, **after** that list is settled -- the pipeline's components
  and the deterministic parser's differ. A group covering ≥95% of the scheme
  weight, or whose message says combined/overall, becomes an `overall_minimum`,
  which is a number the calculator already holds. Anything still unmatched is
  marked `unbound`, surfaced in `ambiguities`, and never enforced.
- `_group_state` returns `ok` / `pending` / `unbound` instead of a bare
  percentage, so an unentered mark reads as pending rather than zero.

The UI has three states to match: `ruleHtml` renders pending as a neutral
bullet with the reason, not a red cross.

Do not "simplify" any of these back into a boolean. The failure mode is silent
and it is the worst thing this app can do to someone.

## Every date is the student's day, not UTC

`User.timezone` holds an IANA name the browser reports once; `_user_zone` falls
back to `DEFAULT_TIMEZONE` and then UTC. `local_date_iso(value, zone)` turns a
source timestamp into the calendar day it falls on **for that student**.

This was missing entirely, and it is the worst bug this project has had. Dates
were taken in UTC, and a Brightspace deadline of **11:59 PM Eastern** is
`03:59Z the next day` -- so the commonest deadline time in a university was
shown a day late. Not blank, not obviously broken: confidently wrong, on the
screen a student checks to decide what to do tonight.

**A 10:00 PM Brightspace deadline was landing on the next day.** Reported with
screenshots: Brightspace said Tuesday Oct 6, 10:00 PM; Nexora said Wednesday
Oct 7. 22:00 Eastern is 02:00Z the following morning, and the UTC date was what
got stored. Nearly every SYSC 2004 deadline in that student's term was a day
late.

**A feed timestamp has three shapes and only one of them is UTC.**

| DTSTART | Means | Handling |
|---|---|---|
| `...T020000Z` | an instant | convert to the student's zone |
| `;TZID=America/Toronto:...` | an instant | the `ics` library resolves it; convert |
| `...T003000` (no zone) | **local wall clock** | take the day as written, never convert |
| `;VALUE=DATE:20261026` | a calendar day | never convert |

The floating case is the trap: the `ics` library parses a zone-less DTSTART and
labels it UTC, so after parsing it is indistinguishable from a real `Z`.
Converting it pulled a 00:30 deadline back to 20:30 the previous evening -- a
day early, in the opposite direction to the original bug. `_ics_floating_uids`
reads the raw text once, because that is the only place the difference
survives, and `floating=True` then means "the day is what the feed wrote".

**`due_time` is populated on every path and shown on the calendar.** A student
can compare Nexora against Brightspace at a glance -- a day that agrees but a
time that does not is a bug worth seeing, and silence is what let a whole term
of dates be wrong. `/settings` has a visible picker (`COMMON_TIMEZONES`, plus
whatever the browser reports if it is not in the list) so this is auditable
rather than magic.

Rules that keep it correct:

- **A bare date is never shifted.** `2026-09-10` is already a calendar day, and
  applying an offset it never had would move every all-day event.
- **A timestamp with no offset is read as UTC.** Brightspace and Canvas both
  send UTC; assuming local would shift a correct date the wrong way.
- **An unrecognised zone is refused, not stored.** `/api/timezone` returns 400
  and the account stays on UTC. Storing something the app cannot honour would
  date deadlines wrongly, and there is no guessing from an IP address.
- The reporter is inside `{% if current_user.is_authenticated %}` -- an
  anonymous page has no account to store it on and would only 401.

Existing rows keep whatever date they were imported with until the next sync
re-writes them. That is acceptable because a sync fixes them; a migration
cannot, since the original timestamp was never stored.

## The grade on the dashboard card is the same grade

Each course card carries the current grade and its letter, and it comes from
`_compute_official_result` -- never a second copy of the pass-rule arithmetic.
That is the rule the grade calculator, the course workspace and the planner's
at-risk check already follow, and it is not a style preference: the
calculator's own standing panel once printed **D-** beside an official panel
reading **FAIL** for the same student, because only the server knows that a 49
on the lecture component fails the course. A card that says 72% beside a panel
saying FAIL is that bug one screen over.

**The cost is the whole design.** That function runs two queries per course and
`DASHBOARD_COURSE_LIMIT` is 400, so calling it per card would put eight hundred
queries on the page a student opens first. `_dashboard_course_grades` decides
in TWO queries who is worth asking about -- a confirmed policy, and at least
one mark -- and asks only about those. `test_it_does_not_ask_about_a_course_
that_cannot_answer` builds thirty empty courses and pins that the expensive
call is made once.

**It says nothing rather than saying nothing useful.** No confirmed outline,
no marks entered, or an analysis this has never met: the card renders as it did
before. An empty grade slot on every card reads as the feature being broken
rather than as there being nothing to report. And a failing rule puts FAIL on
the card with the rule's own sentence as the title, because FAIL is a real
answer and a card that can only say numbers would have to round it to one.

## A dash is an answer to "nothing is marked", not to "most of your term is"

Reported with screenshots: the same student, the same course, the same minute.

| Screen | Headline |
|---|---|
| Course workspace -> Grade Intelligence | `OFFICIAL RESULT · INCOMPLETE · —` |
| Grade calculator | `80.00% · A- · your average across the 60% marked so far` |

Neither is wrong about the OFFICIAL grade -- it genuinely is undecided until
the final is marked, and both say so. But one says it usefully and the other
says nothing at all, so a student holding 85, 80 and 76 across 60% of the
course opens the workspace and concludes Nexora cannot tell them anything.

**The engine already knew.** `_compute_official_result` has always returned
`current_on_completed` and `completed_weight`; this page never read either.
So the fix is display-only, and the number comes from the SERVER rather than
from a second copy of the arithmetic -- `_compute_official_result` is still
the only thing that decides, which is the rule the dashboard card above
follows for the same reason.

**`current_on_completed` is 0, not None, when nothing has been marked.** So
the figure cannot be what decides whether to print it: gating on it puts
**"0.00% so far"** on a course nobody has been graded in, which reads as a
catastrophic grade and is worse than the dash it replaced. `completed_weight`
is the only field that tells the two apart, so the WEIGHT is what is asked.
The `_evaluate_pass_rules` split again -- "nothing to say" and "a bad answer"
are different facts.

**A multi-option course gets a RANGE, never a pick.** Each option already
carried its own `standing`, and which scheme will apply is genuinely unknown
while marks are outstanding -- so printing one of them large would be Nexora
choosing a grading scheme on the student's behalf and showing the result as
though it were theirs. Where the eligible schemes agree there is one figure;
where they do not it reads `78.00–85.00% so far`, and the cards below break it
down per scheme. Those cards had the same defect one level down: an option in
progress rendered as the bare word "Incomplete" while its standing sat unused
on the response.

**Once there IS an official grade the standing says nothing.** Two numbers for
one student in one panel is the failure this whole file keeps paying for.

Two things found by driving it:

- **The sentence rendered one word per line.** `.official-status` was
  `auto auto 1fr` with the explanation in that last column, which survived
  only while the multi-option branch was the one with a `<p>`. This panel sits
  in a column beside the tutor, so the CONTAINER can be ~250px wide while the
  VIEWPORT is wide enough that no media query fires. The chip and the figure
  share a row; the sentence gets its own.
- **"Pass mark 50.0%" was the loudest thing on the tab** at 25px against a
  30px headline that was a dash. Nominally smaller is not smaller: 83% of a
  size reads as the same size. It is a constant lifted out of the outline, so
  it is sized like one (18px) and the student's own number is what the eye
  lands on.

## Fixing one screen made the other the one with the dash on it

The section above is the reported bug: the workspace said
`OFFICIAL RESULT · INCOMPLETE · —` while the calculator said `80.00% · A-`.
It was fixed **on the workspace**, and `standingNote` and `headlineHtml` were
written into `course_workspace.html`. Measured afterwards on one seeded
course, three of five components marked, both screens open in the same
minute:

| Screen | Under the words OFFICIAL RESULT |
|---|---|
| Course workspace | `INCOMPLETE · 84.67% so far` |
| Grade calculator | `INCOMPLETE · —` |

**The same bug, facing the other way, introduced by fixing it.** Both screens
read `_compute_official_result`, so they can never disagree about a PASS;
what they disagreed about was everything the engine does not decide. A copy
of the display rule per page was the whole of it.

`static/nexora-standing.js` is that rule, loaded by both, for the reason
`classifyContent` lives in `classify.js` once and the rail's links live in
`_railnav.html` once. Three functions, and `standingLine` is the one worth
explaining: it **takes no per-page wording**. The first cut passed each
page's own phrasings in, and within one edit the two screens were saying
"Enter the remaining required marks" and "Enter the remaining marks to get an
official result" -- the same answer in two voices, which is the disagreement
in miniature. A multi-option PASS names the winning scheme from
`d.best_option` rather than from the caller, so there is nothing left for a
page to decide.

**And `80.00%` against `80%`.** The calculator formatted the official grade
to two decimals, the workspace printed it raw, and the standing beside both
has always had two. A smaller disagreement than the dash and the same kind,
so `headlineHtml` is where the figure is formatted now.

The 0-versus-None trap is unchanged and still the dangerous direction: both
screens show the dash on a course nobody has marked, because
`current_on_completed` is 0 rather than null and `completed_weight` is what
separates the two. Verified in the browser on all three states -- nothing
marked, partly marked, fully marked -- on both screens.

## The grading scale is one click for the students this is built for

`GRADING_SCALE_PRESETS`. Carleton's published table is A+ 90-100, A 85-89,
A- 80-84, B+ 77-79, B 73-76, B- 70-72, C+ 67-69, C 63-66, C- 60-62, D+ 57-59,
D 53-56, D- 50-52, F 0-49 -- checked against Carleton's own pages before being
written down, and **it is `DEFAULT_GRADING_SCALE` exactly**. So the preset
reuses that list rather than restating it; two copies of one table is how a
letter comes to differ between two screens, and this table decides what a
transcript says.

**What the preset buys is therefore not the numbers. It is `configured`.** An
unconfigured scale is Nexora guessing, a student cannot tell that from a saved
answer, and `grading_scale_configured` is surfaced for exactly that reason.
The button FILLS the editor and does not save -- the bands are on screen to be
read and Save is the student's own word. The upload saves straight away
because it has nothing to show first.

## The dates an outline states go on the calendar by themselves

They were already extracted -- the pipeline pulls `important_dates` out of
every analysed outline and the course workspace shows them -- and the calendar,
the one place a student goes to find out when things are, only offered them
behind a button labelled "Check announcements" that also spends a Gemini call.

`POST /api/calendar/outline-dates` writes them, and it is deliberately **not**
behind `ai_limit`: no model runs, the pipeline did that work when the outline
was analysed, and charging this against the quota that protects outline
analysis would be charging for a database read. POST for the reason `/api/tour`
is. The page asks after it has painted and the SERVER decides whether to do it
-- the `/api/sync/auto` split, so three open tabs ask and one writes.

Writing without asking is only fair because **nothing about it is a guess**:
no model, and the student has CONFIRMED that analysis. An unconfirmed one stays
a suggestion in the review banner, on the same reasoning that makes
`_compute_official_result` refuse to report a grade from one -- trusting a
reading in one place while declining it in another is the inconsistency.

**The term question has three answers.** A third-year account carries
first-year outlines, and "October 30" states no year, so `_find_date` anchors
it to THIS October. That is precisely what got the old "exams found in your
course material" panel deleted. The first cut of the gate excluded anything
not provably current -- and broke four existing tests, correctly, because a
student who pasted this term's outline into the grade calculator has a
`CourseOutlineProfile` and no `SyncedCourse` row at all. **A missing course row
is not evidence of an old term.** `_term_verdicts` answers True, False, or
absent, and the two callers want different things from absent:

- the scan preview OFFERS it, with a tick beside it and the course named.
- the auto-add REFUSES it, because it writes.

A course KNOWN to be in another term is dropped for both. `_evaluate_pass_rules`
again: "no" and "cannot say" are different facts.

**The undo is the ordinary delete, and that is what makes this safe.**
`delete_event` dismisses an imported row rather than removing it, so
`_outline_date_uid` survives and the date is never written back. A row that was
really deleted would reappear on the next page load, which is the delete
looking broken -- the `sync_state='dismissed'` rule, which is why these are
`source="outline"` and not `"manual"`.

Three things found by running it rather than reading it:

- **An outline row reading "Project demo" was titled "Exam".** `_exam_title`
  returns that literal string when it finds no exam phrase, which was right for
  its old caller and is a confidently wrong label on a calendar. Worse, two
  such rows reduce to one stem, so the second would be dropped as a duplicate
  of the first. `_outline_date_title` keeps the outline's own words.
- **`kind` was hardcoded `"exam"` on both paths.** A project demo badged EXAM
  wears the loudest mark this calendar has and earns the study planner's
  revision ladder. `_outline_date_kind` says exam only when the outline does.
  The `is_deadline=True` mistake: one value assumed for every row because it
  was true of the rows in front of us.
- **The Undo was dead when it was clicked.** `showToast` hides after nine
  seconds and `hideToast` nulls `undo`, so the button stayed on screen, took
  the click and did nothing. Nine seconds is right for the delete toast -- the
  student pressed delete a moment ago and is looking at the result. This toast
  appears for a write the page made while they were reading something else, so
  it gets 45 seconds, and `hideToast` now hides the button with the offer: a
  control that is visible and inert is worse than one that is gone.

## The calendar draws the past, quietly

Three separate defects, all of them "the calendar is wrong about what is
behind you", and the third is the one nobody was looking for.

- **`dleft < -7` dropped the past entirely.** Page back to October in December
  and the grid drew thirty-one empty squares around a term's work. The month
  grid is a RECORD; an absence is not something the page can mean.
- **A completed deadline had never appeared on the calendar at all.**
  `build_grouped_cards` defaults to `completed=False`, so ticking something
  off removed it from its day. The dashboard's "Done recently" is the last few
  items; a student asking *did I hand that in?* is asking about a DAY, and
  this is the only screen that answers in days.
- **The route measured from `date.today()`** -- the server's date, UTC on
  Render -- for the month it opens on, `is_today`, `this_month`,
  `is_this_month` and `today_iso`. `days_until` has always asked
  `_today_for_request()`, and that is exactly why this survived: every entry's
  countdown was on the student's clock while the grid drawn around it was not.
  At 8pm in Ottawa on 31 October the calendar opened on **November** with no
  cell marked today.

**Weight is the only thing that changes.** `.ev.past` and `.ev.done` are
dimmed and hover back to full strength; the course colour never moves, because
the colour is what the legend promises and a September entry that stopped
being its course's colour would break that promise to make a different point.

**`done` and `past` are two facts and are drawn differently.** A decision the
student made is struck through; a day that went by is only dimmed -- the
`_close_off_yesterday` split. A completed entry also reads **Done**, never
`status_for`'s "Overdue": it is not overdue, it is finished, and saying
otherwise on the screen someone checks to decide what to do tonight is the
whole class of bug this file keeps paying for.

**A final that has been sat stops lighting its square.** `hasmajor` and
`hasfinal` are the loudest thing this grid can say about a day -- "these four
squares decide your grade" -- and an exam already written does not. The cell
marks are computed from entries that are neither past nor done. The entry is
still drawn inside the cell and still carries its badge; only the shouting
stops.

The dashboard's `view_filter` is deliberately **not** touched. Its `archive`
view exists to show exactly the rows past `-7`, and changing it would change
the queue, which is not what was wrong.

## A training shell is not a course

EHS, AODA, WHMIS, orientation and training shells are real Brightspace org
units and arrive through the same import as a course. They have no outline, no
grades and no deadlines, and once "import everything" shipped they outnumber
the five courses a student is actually taking.

`_looks_non_academic(code, name)` is a **positive signal with a safe default**,
the `_material_section` decision again: a list of what IS non-academic is
short, while a list of every real course name is endless and wrong the first
time a department invents one. The two failure modes are not symmetric --
missing a shell leaves one extra card, which is the status quo; filing a real
course as non-academic hides its outline, its grades, its deadlines and its
study plan. So anything unrecognised stays academic.

**Two tiers, and the first cut of this was wrong in a way worth keeping
written down.** `occupational health` and `health and safety` started in the
list that matches whatever the code says, and that files **OHSA 3000
Occupational Health and Safety Law** as a training shell. `\bEHS\b` was worse:
EHS is a real subject code (Environmental Health Sciences), so an entire
department would have gone. Measured against eleven real course titles before
anything shipped.

So the split is not "unmistakable word" versus "ambiguous word". It is whether
the phrase **can name a taught course at all**:

- **strong** -- about the LMS itself (`welcome to brightspace`, `sandbox`,
  `template course`) or saying "training module" in so many words. Safe with
  any code attached.
- **weak** -- every safety, compliance and service word, trusted only where
  the org unit has **no course code of its own**. That is the shape Carleton's
  service shells have (`_normalize_course_code` gives them `COURSE<orgUnitId>`)
  and a real offering does not. The absence of a code is a precondition, never
  a signal on its own: "(MS LAP) Math and Stats Learning Assistance Program"
  and a cross-listed course whose code the parser missed both land there and
  both stay.

**It sets `SyncedCourse.is_hidden`, not a `HiddenCourse` tombstone**, which is
a deliberate departure from what the roadmap said. A tombstone means the row is
never created -- and with no row there is nothing for the student to restore,
which was the roadmap's own stated reason for allowing a guess at all. The
flag keeps the name, the term and the Brightspace link, and `/api/course/<c>/
visibility` already restores it. Nothing is deleted to hide a shell, so a
restore returns the course with whatever was imported for it.

**It runs only when the row is CREATED, never on an update.** That is the
`sync_state='dismissed'` rule the other way up: a decision the student made
must not be undone by the next import. Without it, putting a course back would
last until the next sync.

**And the guess is printed.** The dashboard carries "N filed as non-academic"
under the course groups, naming each one with a Put back button. A filter a
student cannot see is indistinguishable from their courses going missing --
which is what "37 courses in the extension, 11 on the dashboard" cost. Only
rows Nexora hid itself are listed: a course the student REMOVED has had its
content, grades and tasks deleted, so offering it back here would promise a
restore that cannot return any of them.

## One update row per item, not two for a lecture

`announce()` wrote **two** `AcademicUpdate` rows for every new lecture: "New
lecture: Lecture 3" and, under it, "Review recommended: Lecture 3", whose
detail is the same 150-character sentence about every lecture in the course.
An outline earned two the same way. "Recent updates" on a course workspace
shows twelve, so a course importing twenty lectures in one sync spent half of
its twelve saying six things twice.

**Fixed at the writer, not the renderer.** Merging the pair at display time
leaves the table carrying both, and that table reached 786 MB and 96% of the
database. Writing half as many rows for the commonest content type there is
the right direction whatever the UI later does with them.

The pointer was worth saying once and was never worth a row of its own, so it
rides on the detail line (`_new_content_detail`) after the module name -- which
is the part that actually varies between two lectures. Nothing read
`ai_recommendation` or `outline_detected`: no consumer filters on
`update_type` at all, and `/api/updates` is called by nothing.

`test_the_row_count_does_not_grow_with_sync_count` asserted **5** for a
three-item payload. It was pinned to a measurement, so the fix read as a
regression; it asserts one row per item now. Pin invariants, never
measurements -- the same lesson as the model table and the rate-limit test.

## A stat and the list under it must count the same rows

**"0 due this week" printed directly above five items due in one and three
days.** The stats came from `cards`, which `view_filter` has already cut down
to the current view -- and the default view is `today`, which keeps only
`dleft <= 0`. So everything due tomorrow or later was removed BEFORE the week
was counted: `panic` and `soon` were always empty, `week = urgent + len(soon)`
could only ever equal `urgent`, and the number was structurally incapable of
describing the week.

The queue beneath it is built from `dashboard_cards` -- `view_filter(..., "all")`
-- so the page listed five things the stat said did not exist. Same class as
**"37 courses in the extension, 11 on the dashboard"**: two numbers taken from
two different lists on one screen. The student believes the number.

All three cells now count `dashboard_cards`, the list the queue renders, and
they reuse the buckets `status_for` already assigned through `decorate_card`
rather than re-deriving a window. That matters: a second opinion about what
"this week" means is exactly how two screens come to disagree, and
`status_for` measures from `_today_for_request()` -- the student's own day,
not the server's.

**Overdue is not counted as due this week.** It has its own cell, work that
was due last week is not due this one, and counting it in both would make the
number disagree with the label printed beside it. `urgent` keeps meaning
overdue + due-today, which is what it has always *rendered*: `panic` was in
the old arithmetic but the view filter had already emptied it, so folding it
in now would quietly change the number while claiming to fix it.

## "Final" is an adjective far more often than it is an exam

`_MAJOR_WORDS` had the qualifier **optional**:

```python
("FINAL", re.compile(r"\bfinal(\s+(exam|examination|test|assessment))?\b", re.I))
```

so the bare word matched wherever it stood, and a Brightspace entry called
"Week 7 Quiz ... Final Subtopic Report ... Final Submission" wore the **FINAL**
badge -- the loudest thing this calendar can say about a day, spent on a
weekly report.

`_NOT_AN_EXAM` could never have caught it. That list is about *practice* and
*review*: a rehearsal of the thing, not a different thing wearing the same
word. Final draft, final submission, final report, final project, final
version -- the noun is different every time.

`_names_the_final(title)` is a **positive signal**, the `_material_section`
decision again: a list of what names the final is short, while a list of every
noun "final" might be modifying is endless and wrong the first time a course
invents a new one. Two ways in, and nothing else:

- **qualified** -- `final exam`, `final examination`, `final test`,
  `final assessment`.
- **standing alone as the assessment**, once `COURSE_REGEX` takes the course
  code off. "SYSC 2004 Final" is how a university exam schedule prints it:
  there is no noun for the word to be modifying.

It can only ever DOWNGRADE a tag, never drop a row -- "Final Lab Exam" stops
claiming to be the final and is still badged EXAM, which is the same answer
`_final_name_score` gives it one screen over.

## An assignment and the folder you upload it to are one deadline

D2L publishes "Assignment 3: Gate-level implementation" and "Assignment 3:
Place to upload your solution" as two items with two ids, so `_import_deadlines`
made two `Task` rows with two `source_uid`s -- and the thing that collapses
duplicates, `make_group_id(course, base_title)`, keys on a title that differs.
The student sees one piece of work twice and ticks off half of it.

`_dropbox_stem` recognises an upload folder, `_stem_owns` matches it to its
sibling and `_sibling_base_for` picks one, after which the companion takes the
assignment's `group_id` and renders inside its card. It keeps its own row, so
the link into D2L's dropbox is not lost.

**The two failure modes are not symmetric, and the whole design follows from
that.** Too narrow leaves two cards, which is exactly what happens today. Too
broad merges two real assessments and hides one behind the other -- and delete
acts on the group, not the row. So:

- **The phrases are unmistakable** and the bare word "submission" is not one
  of them. "Assignment 8c Innovation Proposal - Final Submission" is a real
  Carleton deadline, reported as one.
- **The prefix match is on a token boundary**, so "Assignment 3" can never
  claim "Assignment 30". A stem that is also the start of something else is
  the entire risk here.
- **An ambiguous stem is left alone.** Where two siblings could own the
  companion, picking one hides a real assessment; two cards is the lesser
  failure and the one the student can already see.
- **A companion with no stem** ("Submit here" on its own) folds into nothing,
  because folding it into a guess attaches a deadline to work it may have
  nothing to do with.

The payload is searched before the database so a first sync folds in the same
pass, and **both importers do it the same way** -- the feed path builds the
same map from `cal.events`. Two sibling paths reading one payload differently
is how every deadline once landed under OTHER.

## A reminder has to fire when nothing of ours is running

"Remind me of this at that time and notify me that day." Storing it is the easy
half: a reminder is a `Task` with `kind='reminder'`, for the same reason an exam
is one -- the calendar, the dashboard, the feed, completion and deletion already
understand Tasks, and a parallel table would have to be taught to every one of
them.

The hard half is that **Nexora has no scheduler**. One gunicorn web service, so
code runs when a request arrives and at no other time; nothing in this process
can wake up at nine in the morning. `POST /api/reminders/dispatch` is what an
external cron calls, and `REMINDER_DISPATCH_TOKEN` is the entire credential --
the same reasoning as the `.ics` feed token, because the caller cannot sign in.
Unset, the route is a **404, and so is a wrong token**: a route that answers
differently to a bad credential confirms it exists, which is exactly what the
Outlook probe did by answering 302 where a nonsense path answered 404. POST, not
GET, for the reason `/api/tour` is: a prefetch must not spend it.

**The moment is computed, never stored.** `due_raw` + `due_time` + the
student's zone is the single source of truth, and `_reminder_instant_utc` is the
one place that turns the three into an instant. Storing the instant alongside
them would be a second copy of one fact, and two copies of a date is how this
app once showed a deadline a day late on one screen and correctly on another --
it also means a student who corrects their timezone fixes every reminder they
have, with no backfill.

A reminder with no time of its own fires at `REMINDER_DEFAULT_HOUR`, not at
midnight, which is a notification nobody is awake for.

**`reminded_at` and `reminder_state` are two columns because they are two
facts.** `reminded_at` is the last ATTEMPT -- the `last_sync_attempt` lesson: a
send that times out may never reach the `except`, and a row still claiming
nothing was tried is tried again for ever. The attempt is stamped **and
committed before the message goes out**, so a cron firing every five minutes
cannot send the same reminder twice while a slow mail server is still thinking.
The outcome is written afterwards, and a row left `failed` is retried inside the
window but no oftener than `REMINDER_RETRY_MINUTES` -- a mail server refusing
connections must not be hammered.

**A dispatcher that has been down does not deliver a day of stale notices.**
Past `REMINDER_CATCHUP_HOURS` a reminder is never sent, and -- this is the part
that matters -- it is **never stamped as sent either**, because it was not.
"Could not be sent" and "was sent" are different facts, the same rule as
`_evaluate_pass_rules`, and the stamp is the only place anyone could ever learn
the dispatcher had been down.

The counts the route returns keep that split: `sent`, `failed`, `waiting` (not
due yet), **`blocked`** (due now and nothing can send it) and `too_late`.
`blocked` exists because folding it into `waiting` reads as "nothing was due" --
the `/api/sync/auto` mistake, where a student whose feed was unreachable looked
exactly like one who had just synced.

**With no SMTP, nothing is attempted and nothing is claimed.** Marking a row
failed for a send that was never tried would spend its catch-up window, so a
reminder would stay unsent even if SMTP were configured two minutes later. The
add sheet says so too, rather than letting a student trust a notification that
cannot arrive -- `reminders_deliver` is `email_is_configured() and
REMINDER_DISPATCH_TOKEN`, because both halves are needed and either one missing
means silence.

**The feed carries an alarm as a second channel, and it is not a substitute.**
A `VALARM` on a reminder lets the student's own calendar app notify their phone
with Nexora sending nothing at all. The trigger is **relative** (`PT0S`, or
`PT<morning>H` for an all-day one): every `DTSTART` this feed writes is a
floating local time deliberately, and an absolute `TRIGGER` must be UTC, so
mixing them fires the alarm at the right number o'clock in the wrong zone. Only
reminders get one -- an alarm on every imported deadline turns a subscribed
calendar into a notification storm. Google refreshes a feed on its own schedule,
up to once a day, so a reminder set today for tonight may never reach it: the
email is the channel that works, the alarm is the one that costs nothing.

Three things found by running it rather than reading it, each a real defect:

- **The planner was giving reminders study hours.** `reminder` is not in
  `_BASE_EFFORT`, so the kind was narrowed to None and `_item_kind(title)`
  guessed from the words -- "Email prof about the assignment" came back an
  assignment and earned three hours of revision. The skip has to test the RAW
  kind, before the narrowing.
- **The add sheet's kind whitelist silently rewrote what an entry was.** Left
  at `exam|due|event`, a reminder opened to edit and saved came back an **exam**
  -- and an exam is never emailed. Every kind the sheet can SAVE has to be
  listed there.
- **`is_deadline=True` was hardcoded on both add paths** and only one had been
  taught. Two sibling paths reading one payload differently is how every
  deadline once landed under OTHER.

`paintRemindNote` is a hoisted function declaration that looks its own elements
up, because `open()` is defined ~180 lines above it and a captured `const` read
from there is the temporal dead zone that already cost this file a swallowed
exception and a sentence that never appeared.

## What day it is NOW is also the student's, not the server's

`local_date_iso` fixed what day a deadline falls ON. Nothing fixed what day it
IS, so `days_until` kept measuring from `date.today()` -- the server's date,
UTC on Render. For a student in Eastern that is already tomorrow from 8pm,
which is exactly when someone opens Nexora to decide what to do tonight:

- work due **at 11:59 tonight** computed to `-1` and rendered **Overdue**
- "due in 2 days" read as tomorrow, every evening, on eleven call sites

`_today_for_request()` asks the signed-in student and falls back to the
server's date outside a request -- which is what the `.ics` feed and the public
reader want, since neither has a student to ask. `days_until(iso, today=None)`
takes an explicit day for callers that already know it.

**A test for this cannot be written against "now".** The two clocks agree for
most of the day and on any machine whose zone matches the server's, so a test
that compares them passes by accident until the evening. `test_a_countdown_runs_-
on_the_students_clock_not_the_servers` uses Pacific/Kiritimati (UTC+14) and
Pacific/Niue (UTC-11): 25 hours apart, so they are on different calendar days
at every instant of the year.

## A feed that cannot succeed must back off

`should_auto_sync` read `last_sync`, and `save_sync_result` only advances that
when the sync WORKS. So a feed answering 403 -- which is what an expired
Brightspace token does -- retried on **every page load, for ever**: every
dashboard render waited on a network call that could not succeed, and the
university was hit once per page view. Seen in the local log as seven failures
in two minutes of ordinary browsing.

`User.last_sync_attempt` is the last TRY. It is stamped and committed *before*
the attempt, because a timeout may never reach the `except`. `last_sync` still
means what it says, so a failure can never be rendered as a successful sync.

Backing off is not giving up: once the interval passes it tries again, so a
student who repairs the link in Brightspace is picked up without touching
anything in Nexora.

The comparison is `datetime.utcnow()`, not `datetime.now()`. `last_sync` is
written with `utcnow`, and comparing it against local time is harmless only on
a server that is already UTC -- which is why it survived. The same mistake was
found and fixed in the writer (`save_sync_result`) and left in the reader.

## The dashboard never waits for the university

`home()` called `auto_sync_if_needed()` before rendering, so once every
`AUTO_SYNC_MINUTES` (30) the page fetched the `.ics` from Carleton, parsed it
and imported every event **before sending a single byte**. Measured here:

| | |
|---|---|
| `/dashboard`, no sync due | 0.39 / 0.48 / 0.40s |
| the sync it ran inline | **12.13 / 11.61s** |

So twenty-nine minutes of loads were instant and one took twelve seconds.
Reported as *"when i click open dashboard it takes SO LONG to load and open"* --
and the intermittency is the tell, not a detail. This is the shape of fix
CLAUDE.md already prescribes for outline analysis: run it outside the request.

`home()` now computes `sync_due` and the page asks for `POST /api/sync/auto`
once it has painted. **The flag decides whether to ASK; the endpoint decides
whether to DO.** They are separate because the page may be an hour old by the
time the fetch lands, and three open tabs each render with the flag set --
`auto_sync_if_needed` re-checks `should_auto_sync` and stamps
`last_sync_attempt` before the attempt, so the first request claims the slot
and the rest return `ran: false` without touching the university. A stale page
cannot force a sync.

POST, not GET, for the reason `/api/tour` is: a prefetch must not spend it.

**`ran` and `ok` are separate.** It returned a bare `None` for both "nothing
was due" and "it tried and failed", which is the `_evaluate_pass_rules`
mistake -- an answer that could not be given and a bad answer are not the same
fact. Found while measuring in the browser: a feed pointed at an unreachable
address answered `ran: false` in 0.32 seconds, which reads as "not due" and was
really the connection failing. A student whose Brightspace token has expired
has to be distinguishable from one who synced ten minutes ago, and this is the
only place that knows.

A sync that changed nothing says nothing; one that did offers a reload rather
than taking one, because a page that reorders itself under someone already
reading it is its own bug.

## A deadline links to the work, and only ever to a link it was given

`Task.source_link`, filled by all three importers and rendered on the
dashboard, the calendar editor and the study plan. The URL was already being
scraped and thrown away: `extension/background.js` builds D2L's own
`folder_submit_files.d2l?db=...&ou=...` for every assignment and
`quiz_summary.d2l?qi=...&ou=...` for every quiz, Canvas hands over `html_url`,
and a Brightspace ICS feed may carry a `URL:` property (the `ics` library
parses it into `event.url`). `_import_deadlines` read none of them because
`Task` had no column.

**`_lms_link(url)` is the single gate, and it is a security boundary.** Every
one of these arrives as scraped or fed text, so none may reach an `href`
unchecked:

- Only http(s). A `javascript:` URL rendered into an anchor is cross-site
  scripting on our own dashboard, delivered by the university page we scraped.
- Userinfo is refused. `https://brightspace.example.ca@evil.tld/` reads as the
  university and resolves to evil.tld -- the whole phishing trick.
- No host, no link. A relative or malformed URL is dropped rather than rendered
  as a link to nowhere.

**Nexora never constructs one.** If the source gave no link the answer is `""`
and the UI shows no button. A link that 404s or opens the wrong quiz is the
same class of failure as a wrong date: confidently wrong on the screen a
student trusts, and worse than an honest absence.

The link is deliberately **not** in `source_hash`, so an otherwise unchanged
deadline picks one up on the first sync after this shipped -- which is every
row that already exists. Both importers assign it outside their `changed`
check for the same reason, and the counters stay honest about what really
changed.

`_sessions_json(rows)` resolves a whole week's links in one query;
`_session_json` alone would be N+1 against a twenty-block week. The plan block
reaches the work through `StudySession.task_id`, so no column was needed there.

No extension release is required: `source_url` and `due_at` already travel on
the same item, in both `background.js` and `content.js`.

## Three D2L URLs for one lecture, and only one of them saves it

Reported three times, wrong for a different reason each time, and the third
reason was that nobody had asked D2L what it was offering.

| URL | As a fetch | As a link |
|---|---|---|
| `/d2l/api/le/<v>/<ou>/content/topics/<id>/file` | 200, `attachment` | **`{ Errors: [ {Message: "Forbidden"} ] }`** on a blank page |
| `topic.Url`, e.g. `/content/enforced/<ou>-<n>.<term>/Lecture_3.pdf` | 200, no disposition | opens the browser's PDF **viewer** |
| `/d2l/le/content/<ou>/topics/files/download/<id>/DirectFileTopicDownload` | 200, `attachment` | **saves the file** |

Measured against a real Carleton lecture (ELEC2501B, topic 4894237) before any
of it was written down. The first round fixed the Forbidden page by rewriting
the API URL into D2L's **viewer** route (`_browsable_d2l`) -- which opens, so
the error went away and the lecture still did not download. The owner reported
it as still broken, correctly.

**The TOC was already handing over everything needed.** Each topic carries
`TypeIdentifier: "File"` and a real `Url`; what threw it away was
`source_url: file.download_url || file.source_url`, which preferred the API
endpoint for **every topic that had an id**. So a stored `/file` URL says
nothing about whether the item is a file, which is exactly why the server
cannot repair old rows: `CourseContent` has no `file_ext` or `download_url`
column -- the extension sends both and `_import_content` drops them -- so for a
stale row it cannot tell a PDF from an HTML page. `_browsable_d2l` therefore
still points at the viewer, which works for every topic type. **Do not make it
guess**; a download link that 404s on a discussion board is worse than a viewer
link that opens.

`fileInfoFromTopic` builds the download route **only** when D2L itself says
`TypeIdentifier` is `File`, and `classify_url` carries the extension-bearing URL
alongside it, because `classifyContent` reads the file extension off the link
and the download route contains no `.pdf` -- handing it the download URL files
every lecture as a `page`, which hides it rather than losing it.

**An empty href is not a link.** `new URL('', base)` resolves to the base and
that string is truthy, so a topic with no `Url` of its own linked to
Brightspace's front page from the worker, and to whatever page the scraper
happened to be on from the content script. Found by *running*
`fileInfoFromTopic` against a topic with no `Url`, not by reading it -- which is
the point of `extension/topicfile-check.html`, where the real function runs
against the real TOC JSON Brightspace returned.

This needs an extension release: the link is built during the scrape, so
**existing rows keep the link they were imported with until the next sync
rewrites them.** Same shape as the deadline-date fix -- a sync repairs them, a
migration cannot.

## The server CAN turn a lecture link into a download, and here is what it took

Reported a fourth time: *"same issue when i click it doesnt download, it just
redirects"*. Measured on the live site before touching anything -- all 36 links
on one course workspace were D2L `viewContent` URLs, which is exactly what
`_browsable_d2l` renders a stale row as. It opens, which is why the Forbidden
page went away and the lecture still did not download.

The section above concluded the server could never repair a stale row, because
`CourseContent` could not tell a PDF from a web page. **That was true and the
fix was to make it able to.**

Probed against the student's own Brightspace, with their session:

| D2L `TypeIdentifier` | `DirectFileTopicDownload` answers |
|---|---|
| `File` | 200, `application/pdf`, `attachment` |
| `Link` | **403** |
| `ContentService` | **403** |

So it can never be applied blindly -- on that one course it would have broken 10
of 36 links. `content_type` is no help either: measured against D2L's truth,
`lecture` covered 18 Files, 11 Links and 3 ContentService topics.

**`file_ext` is what separates them, and the extension has always sent it.**
`_import_content` dropped it, exactly as it once dropped `due_at`. Replicating
the published build's own `file_ext` logic and scoring it against D2L's
`TypeIdentifier` across **ten** of that student's real courses, 210 topics:

- **83** File topics correctly turned into downloads
- **0** non-File topics wrongly turned into downloads
- 127 File topics left alone, **100 of them `.html`** -- course pages, which a
  student clicking wants to read

Zero false positives is the property that matters, because the failure mode is
a 403 and a link that 403s is worse than one that opens. `_DOWNLOADABLE_EXT` is
documents only; `html` and video are excluded deliberately.

`content_href(url, file_ext)` runs the security gate FIRST and the rewrite over
what the gate allowed, so a scraped `javascript:` URL can never reach it. A row
with no extension, an unknown one, or a URL that is not a topic view is returned
untouched -- this can only ever ADD a download.

**The point of all this: it needs no extension release.** `file_ext` is on the
payload of the build already published on the Web Store, so one ordinary
re-import fixes every lecture. The extension-side change (3.5.3) is still
right and still worth shipping, but it is no longer what the fix depends on.
The unreleased package is **3.5.4** now; it also carries the assignment-link
revert below, which the server repairs anyway.

## An assignment deadline links where D2L itself links it

Reported twice, and **the second report was caused by the first fix**.

**Round one.** Clicking "Assignment 8c Innovation Proposal Assignment
Guidelines - Final Submission **(Homework)**" opened Carleton's **Internal
Error**. `folder_submit_files.d2l` is D2L's file-upload form, a folder that
takes no file has no such page, and the conclusion drawn was that Nexora was
linking the ACTION endpoint where the VIEW endpoint belonged -- the same shape
as the lecture links one layer over. The replacement was
`/d2l/le/dropbox/<ou>/<db>/View`, picked by probing Carleton unauthenticated,
where it answered 200 while invented controls answered 303 to `/d2l/error/404`.

**Round two**, two weeks later: *"I keeeeeeeep clicking the external link to be
directed to brightspace for the assignments and stuff but i keep getting this
error msg"* -- Carleton's **Page Not Found**, on every assignment on the
dashboard.

**That 200 was never evidence, and the probe said so at the time.** The route
defers auth to JavaScript, so it answers 200 for a nonsense `ou` AND a nonsense
`db` -- which the old section recorded, in the same paragraph where it then
treated 200 as "exists". It also claimed the owner had confirmed the result
signed in. He had not. Signed in, that URL redirects to `/d2l/error/404`.

**What settled it was asking D2L.** Opened in the owner's own session,
`folders_list.d2l?ou=<ou>` is D2L's own Assignments list, and in two real
courses **every folder in it links to `folder_submit_files.d2l`** -- including
the "(Homework)" kind that started round one. Then each candidate was loaded
signed in:

| Folder | `folder_submit_files.d2l` | `/d2l/le/dropbox/<ou>/<db>/View` |
|---|---|---|
| SYSC2004A Lab 09, db 304803 | **opens the assignment** | 404 |
| CCDP2100C #11b (Homework), db 304833 | 500 | 404 |

So the scraped link was right for the great majority, and the rewrite broke
all of them to avoid a 500 on a few. The rewrite is **withdrawn**: the
extension builds `folder_submit_files.d2l` again and the server passes it
through.

**A folder that accepts no file still answers Internal Error, and that stays.**
D2L's own Assignments list sends a student to exactly the same page, so
Brightspace does not have a better link either -- and `_lms_link`'s rule is
that **Nexora never constructs one**. Linking somewhere D2L does not link is
how every other assignment got broken.

`_d2l_repair_assignment_href` turns a stored `/d2l/le/dropbox/<ou>/<db>/View`
back into the real route. The bad rewrite ran at RENDER time, so simply
deleting it repairs every row scraped by the published extension -- but the
unreleased builds wrote the invented URL into the payload itself, and only a
re-import would clear those. Reversing it costs nothing and is not a guess
about the LMS: no D2L page links to that shape, so anything carrying it came
from Nexora and this is undoing our own edit. It runs inside `content_href`,
after `_lms_link`, so the security gate is still first.

Quizzes use `quiz_summary.d2l`, a different route, confirmed alive in the same
session and deliberately untouched.

**The lesson is the one this file already had, and it still got skipped.**
"When the question is what does their system actually return, drive their
system." A probe that cannot distinguish a real route from an invented one has
not answered the question, and writing "confirmed by the owner" next to
something nobody confirmed is how a wrong answer survives two weeks of a
student clicking it.

## A row's link belongs to the university; Nexora's copy gets its own field

`/api/sync/file` cached a file to `static/nexora_uploads/` and then did two
destructive things to the row:

```python
content.source_url  = stored_url
content.content_text = json.dumps({..., "stored_file": True})
```

**Render's filesystem is ephemeral** -- wiped by every deploy and restart,
with no persistent disk attached. So the first line left the row pointing at a
file that no longer existed, which is a broken link where a working Brightspace
link used to be. The second threw away the extracted text -- the only thing the
tutor, the summariser and the outline analyser can read -- and replaced it with
a six-word JSON stub.

**It was a loaded gun, not a live fire, and the audit that found it first said
otherwise.** The extension posts to `/api/sync/process-content`, which extracts
text and writes no file (`existing.stored_url = ''`). `/api/sync/file` is
called by nothing -- not the extension, not a template, not a test. The first
report of this said "every deploy silently breaks every cached file", which was
wrong: check who calls a route before describing what it is doing to
production.

`CourseContent.stored_url` is where the copy goes now, and `source_url` keeps
pointing at the university, because the LMS link is the durable one and ours is
not. `scripts/repair_stored_urls.py --plan/--apply` puts back any row written
before this; on a database only ever synced by a current extension it finds
nothing, which is the expected result.

Two rules in that repair worth keeping:

- **A row with no recoverable original is left alone.** `_lms_link` gates the
  restore, so a `javascript:` original can never be written into an href, and a
  missing one leaves the dead static path rather than blanking the field -- a
  dead link at least names the item, an empty one renders no link at all.
- **Only the exact JSON stub is cleared**, never real text. Blanking it puts
  the row back under the ~120-character threshold so `needs_content` re-fetches
  the body, and that round trip needs the student present -- not something to
  spend on a row that still has its text.

## A new column needs a line in ensure_schema_columns, or the deploy 500s

`db.create_all()` creates missing TABLES and **never adds a column to a table
that already exists**. `ensure_schema_columns()` is the migration: an explicit
`{table: {column: definition}}` map, run at startup, that `ALTER TABLE ... ADD
COLUMN`s anything missing.

`CourseContent.file_ext` was added to the model and not to that map. Caught
while checking the deploy rather than after it, and the consequence would have
been immediate and total: the model would reference a column Postgres does not
have, so **every** query against `CourseContent` raises `UndefinedColumn` -- the
course workspace, the dashboard's Recent updates, the study tools -- on a push
that otherwise looked like a safe read-only change. SQLite would have carried
on locally, which is exactly how it reaches production unnoticed.

The check that proves it is a simulation, not a reading: build an OLD-shaped
table in a throwaway SQLite file, point `DATABASE_URL` at it by **absolute**
path, import `app`, and look at the columns afterwards.

    file_ext added to the EXISTING table: True
    the row that was already there survives: True | file_ext = ''
    course_colour created alongside: True

An absolute path matters. A first attempt used `sqlite:///uni_helper.db`, which
Flask resolves against the **instance folder** -- so the app opened the repo's
own dev database instead of the fixture, found the column already there from
earlier local runs, and reported success while testing nothing.

A new TABLE (`CourseColour`) needs no entry: `create_all()` handles those. It is
only new columns on existing tables.

## A fixture dated in the past is a test with a timer on it

Four files in one week failed for reasons that had nothing to do with what they
tested, each one on a different day:

| File | Dated | Went off |
|---|---|---|
| `test_timezone_repair` | 7 Oct | 14 Oct |
| `test_deadline_links` | 7 Oct | 14 Oct |
| `test_all_day_events` | 7 Oct | 16 Oct |
| `test_calendar_feed` | 15 Oct | one day away when caught |
| `test_calendar_events` | 9 Oct | 17 Oct, mid-way through unrelated work |

Nexora deliberately stops carrying work far enough in the past -- the calendar
drops `dleft < -7`, the importer declines old events, the feed leaves them out.
So a fixture written "today" quietly stops being rendered, created or exported
once the real date moves, and the assertion fails somewhere unrelated to the
feature.

Every one of them is now anchored to `date.today()`: a `_SHIFT` from the day the
fixture was written, or `_SOON` for something that must be ahead. **What those
tests pin is a relationship** -- that `VALUE=DATE` is never shifted while a real
timestamp is, that a `URL:` property survives an import, that an all-day entry
gets an exclusive `DTEND`. Which week it falls in was never part of it.

Same lesson as the model table and the `15 requests` rate-limit test: pin
invariants, never measurements -- and a date written into a fixture is a
measurement of when it was written.

**Four more went off and each was a different shape of the same mistake**
(found green-to-red on 2026-12-02):

| File | What was written down | What it should have asked |
|---|---|---|
| `test_deadline_trust` | a literal `2026-09-18` | `date.today() + 10 days` |
| `test_local_clock_and_terms` | literal October dates **and** the literal term "Fall 2026" | dates ahead of today, and `_term_from_dates` on those same dates |
| `test_timezone_repair` | the literal `"22:00"` | `utc_wall_clock`, because 02:00Z is 22:00 in Toronto in summer and 21:00 in winter |
| `test_dashboard_stat_window` | `date.today()` | `_today_for_request()` |

The last is the sharpest and is **not** about expiry. `date.today()` is the
machine's local date; every countdown on the dashboard is measured from
`_today_for_request()`, the student's own day falling back to UTC. Those agree
all afternoon and differ for the last few hours of every evening in Eastern,
so the fixture passed in the morning and failed at night: "due today" computed
to -1 and read Overdue, "in eight days" computed to 7 and landed inside the
week. **That is precisely the bug the file exists to pin, arriving in the test
itself.** A test dates its fixtures on the student's clock, which the study
room already learned -- and `app.test_client()` used as a context manager
keeps the last request's context alive, so `_today_for_request()` answers
correctly from the test body.

**And an anchored fixture can still expire, if the anchor leaves no room.**
`test_timezone_repair` was fixed once by anchoring every date to
`date.today()`, and failed again on 2026-12-04 -- because `_SHIFT` is computed
at IMPORT and the calendar measures at REQUEST, so a fourteen-minute suite
that starts before midnight and reaches this file after it dates the fixture a
day further back than the shift assumed. Its oldest entry sat exactly on the
`dleft < -7` cliff, so one day was enough. The anchor moved from 13 October to
the 9th, which is four days of headroom, and the diagnosis was confirmed
rather than assumed: the old anchor with one day of drift reproduces exactly
those two failures, and the new one survives two. **`date.today()` in a
fixture is still a measurement -- of which day the suite was imported on.**

An expected value derived from the same inputs the code gets is better than
one written down, every time.

## A stored timestamp is UTC; a displayed one is the student's clock

`local_stamp(value, fmt, user)`, registered as the Jinja filter
`|local_stamp`. Every datetime column in this app holds UTC, and four
templates were calling `.strftime()` straight on one -- so a sync that
happened at **10:04 PM in Ottawa displayed as 2:04 AM**, beside a line
claiming it was the last sync. Reported as "THE TIMEZONE IS SO WRONG".

Exactly the deadline-date bug in a place nobody thought to look: a value that
has to be derived for the student was never derived. **Never call `.strftime()`
on a model datetime in a template.** `save_sync_result` also stored
`datetime.now()` while every other writer stored `datetime.utcnow()`; on Render
both are UTC so it looked fine, and locally it was silently four hours out.

## A course with work in it is never "Other courses"

`_term_from_dates(dates)`. `_term_meta` reads a term from what Brightspace
stated, and Brightspace does not always state one -- a student who connected
only the calendar feed has deadlines and no course rows at all. Those courses
fell into the "Other courses" group, and because the dashboard **opens on the
current term**, the five courses a student was actually taking were the ones
hidden behind the picker while finished enrolments filled the screen.

Their own deadlines answer it: the same season rule as `_current_term_label`,
over dates already held. Most common wins; a tie goes to the later term,
because a course straddling December and January is the one starting. With no
dates it returns `""` -- inventing a term is worse than admitting to none --
and **a stated term always outranks the guess**, since a course can carry work
outside its own term.

This is grouping only. It never edits `SyncedCourse.term`, so the next sync
still gets the last word.

## The import scope is remembered, and a stale one hides a whole term

The extension stores `importScope` / `importTerm`. With scope `term`,
`content.js` filters enrolments to that exact label
(`fromApi.filter(c => c.term === term)`), so a term named in a previous
semester keeps being the only one imported -- the student's current courses
never arrive, and nothing says so. Seen live: 109/190/187 items across an old
Winter and Summer, and **no course rows at all** for the term in progress,
whose deadlines had come from the calendar feed instead.

The popup does re-ask on every visit to Brightspace (that was fixed in 3.4),
so the recovery is one click -- pick "every term", or name the current one --
but the failure is silent until someone notices their courses are unnamed.

## A scraped due date is worthless until something consumes it

`_import_deadlines(user, items)` turns the extension's `due_at` into real
deadlines. Before it existed, the extension read D2L's own `DueDate` for every
assignment and quiz, sent it, and the server **dropped it**: `CourseContent`
has no date column, and nothing else looked at the field.

So the only source of deadlines was the Brightspace *calendar feed* URL, a
separate step on the connect page that is easy to skip. A student who did
exactly what the page told them -- install the extension, press Import my
courses -- got a calendar with **no assignments or quizzes in it at all**, and
nothing said so. An empty calendar looks like a calm week.

It deliberately mirrors the feed importer rather than inventing a second
scheme: the same `group_id`, so an assignment arriving from both the feed and
the extension collapses into one card, and the same
`sync_state == 'dismissed'` check, so deleting something the LMS gave you is
not undone on the next sync. Its `source_uid` is prefixed `ext:` so the two
sources update their own row instead of fighting over one.

**It runs in its own pass, before the content loop.** That loop
short-circuits an item whose hash has not changed, so a deadline attached to
already-imported content would never be created retroactively -- which is every
student who synced before this shipped.

## A final is not a test with a different word on it

A term has two or three, they are worth more than everything else put together,
and in December the month is nothing but finals -- so inside the set already
marked `major` they have to be the ones that read loudest. `data-major` is on
the card now (the badge text was always rendered; the CSS had nothing to hook
on), `.ev[data-major="FINAL"]` carries a heavier border, fill and title, and the
day cell gets `hasfinal` on top of `hasmajor` so a December grid reads as "these
four squares" before anything is opened.

Everything that changes is WEIGHT, never hue. The course colour is the one thing
the legend promises, and a final that stopped being its course's colour would
break that promise to make a different point.

**A university's exam schedule names no activity.** Carleton Central prints the
course, the date, the start time and the room -- so the prompt's default
("title it what the row calls the activity") titled every row with a course
code, and `_major_assessment_label` saw no word meaning an exam. The FINAL
badge, the outlined day and the planner's revision ladder all hang off that word
being present, so the image prompt now recognises the shape and titles those
rows "Final Exam". Measured on the live key against a schedule in that layout:
five of five rows FINAL, right dates, right start times, rooms into `location`,
and every course code resolved to the student's own.

## The student picks the colours

`CourseColour` holds an INDEX into the existing ramp, never a hex value, so no
course can be made illegible against the dark theme -- and it is per ACCOUNT,
because the colour map is how a month is read at a glance and it has to be the
same on a phone.

**The override is applied inside `_student_course_colours`**, not at any call
site. That function exists because the calendar and the study plan once built
their own maps and disagreed about what colour SYSC2004 was; an override
honoured on one screen and not the other would be that same bug, reintroduced
by the feature meant to fix it. Verified by reading the study plan after
recolouring from the calendar.

The dot in the legend is its own control and the name beside it keeps hiding the
course, because they answer different questions: the colour is a setting kept on
the account, hiding is a glance forgotten on reload. They are siblings in a
`.lgwrap` rather than nested, since a button inside a button is not valid.

Two things found by running it:

- **`--c0..--c7` live on `.cal`, not on `:root`.** The palette popover is
  appended to the body so it can escape the grid's overflow, so
  `background: var(--c3)` resolved to nothing and it opened as eight
  transparent circles. It reads the values off `.cal` with
  `getPropertyValue` -- resolving from the one definition rather than repeating
  the ramp, which is the drift this codebase keeps paying for.
- **An empty course string is not nothing.** `_normalize_course_code("")`
  returns `"OTHER"`, which is a real bucket in the legend, so the route checks
  the raw string before normalising or an empty field quietly recolours it.

## A filter must never swallow what was just added

Reported as **"i cant even add manually now"**. It added perfectly, every time.
The exams-only filter survives a reload in `sessionStorage`, saving an event
reloads the month, and anything that is not an exam came back `display:none` --
on the server, in the DOM, and invisible. From where the student is sitting that
is the Save button doing nothing.

It hits the AI paths harder: a schedule import adds Labs as `event`, so half of
what the preview had just promised would vanish on apply.

`unhideForKinds(kinds)` runs before both reloads and clears the filter **only**
when the new work would actually be hidden by it -- the filter is a deliberate
choice, and overriding it for a row it would have shown anyway is Nexora
deciding for the student. It is cleared with a sentence, never silently.

**The sentence was lost the first time, to a temporal dead zone.** `showToast`
is a hoisted function declaration, so it is callable early in the script -- but
its body touches `undo` and `undoTimer`, which are `let` several hundred lines
below. Calling it from the top threw "Cannot access 'undo' before
initialization", the `catch` swallowed it, and the note had already been removed
from storage: the filter cleared correctly and the explanation never appeared.
The block is deferred with `setTimeout(..., 0)` and removes the note only after
the toast has actually been shown.

## A week is not a day, and which day it is is arithmetic

A great many course schedules are printed by WEEK -- "Week of 19 October" --
because the lab or tutorial falls on whichever day that student is enrolled for.
The instruction then says which: *"my day in the week is Tuesday so if it says
week 19th october then my test is tuesday of that week"*.

Measured: asked exactly that, the model answered **2026-10-21 (a Wednesday)**
from a table and **2026-10-20 (correct)** from the same facts written as prose.
Two answers to one question, one of them a day out, on the screen a student
checks to decide what to do.

So the model reports and the server counts, the same split as the year.
`names_a_week` says the row gives a week rather than a day, `weekday` carries
the day the instruction asked for, and `_day_in_stated_week` does the
arithmetic -- anchored on the week's **Monday**, so "week of Sunday 18 October"
and "week of Monday 19 October" mean the same week, which is what they mean to
the student reading the schedule. It runs after `_anchor_undated_year`, because
a week is usually printed without a year. Three runs after the change: every
date a Tuesday, all three identical.

## The AI allowance, and what it is allowed to count

`AI_LIMIT` was `"40 per day; 12 per hour"` -- plenty for a student using a
feature that works, and nowhere near enough for one troubleshooting a feature
that does not. Twelve attempts is about fifteen minutes of trying different
wordings, and the reward for persevering was being locked out. It is
`"150 per day; 40 per hour"` now and reads from the environment, so the ceiling
moves without a deploy. Every route goes through `ai_limit` rather than fifteen
hand-written decorators.

**Not charging for failed calls was tried and backed out.** It is an appealing
idea -- a call that gave the student nothing should not spend their allowance --
and it is wrong here: a vision call that reads an image and then answers 422
"nothing dated in that picture" has ALREADY spent the Gemini quota the limit
exists to protect. Exempting it puts a hole in the guarantee rather than a
kindness in the budget. Two existing tests caught it by hammering a route with
failing requests and never being stopped. The reported lock-out was the ceiling
being too low, not what it counted.

**The 429 said "12 per 1 hour This limit protects the shared AI quota every
student's outline analysis depends on."** Flask-Limiter's `description` is the
raw rule, glued straight onto the sentence after it, and it reads like a stack
trace. `handle_rate_limited` parses it into "That is the limit of 12 per hour
for this feature."

Raising the limit also broke a test that sent **15** requests and expected a
429 -- it only ever worked because the hourly limit happened to be 12. It
derives the count from `AI_LIMIT` now. Pin invariants, never measurements;
this is the same lesson the model table taught.

## The calendar's model tier was measured, not argued

Asked why the calendar was "not using proper Gemini who can think". The honest
answer, with numbers, is that **the model tier is not the bottleneck** -- and the
measurement was run specifically because the opposite looked obvious.

What the two routes actually use: the assistant `mode="quick"` (3.6-flash,
thinkingLevel low), the image reader `mode="fast"` (flash-lite, no thinking).
The image route being on `fast` genuinely was a mistake in the making: it was
set when the route only TRANSCRIBED a table, which is mechanical, and the
instruction-following added later ("treat every Tutorial as a Test for elec") is
reasoning. Raising it looked obviously right.

Measured **2026-10-12**, live key, three passes each. OCR runs once and the
transcript is reused, so only the step that applies the instruction is timed:

| mode | time | tutorials renamed | labs kept | kind | course |
|---|---|---|---|---|---|
| `fast` (flash-lite) | 3.1 / 3.4 / 3.4s | 5/5 | 5 | exam | ELEC2501B |
| `quick` (3.6-flash, low) | 21.0 / 3.3 / 2.9s | 5/5 | 5 | exam | ELEC2501B |
| reasoning chain | 58.2 / 36.3 / 17.8s | 5/5 | 5 | exam | ELEC2501B |

Identical answers. Reasoning costs 5-18x the latency for nothing. The same held
on the assistant: the reported request was right 3/3 at every tier, ~1s on fast
and 22-45s on the reasoning chain.

**So the tier stays where it is.** Raising it would have spent quota and made
every calendar edit twenty seconds slower while changing no answer. A paid key,
not a bigger model, is still the lever CLAUDE.md names.

Two things the probe got wrong first, both worth knowing:

- **It measured Nexora's own rate limits and read them as model failures.**
  `AI_LIMIT` answered 429 for the slower tiers, and `/login`'s tighter limit
  then answered 302 for everything after. Set `limiter.enabled = False` in any
  probe that hammers a route.
- **A scorer can fail a correct answer.** "Push every ELEC2501B test back by 7
  days" was marked BAD at every tier, because the fixture had no test on that
  course -- matching nothing was right. Check what the app was asked before
  believing it got it wrong.

That second one found the real defect. `_calendar_match` returning no rows hit a
bare `continue`, so the reply promised both halves of a two-part request,
delivered one, and left `notes` empty -- correct behaviour, completely
invisible, and indistinguishable from the app ignoring you. `_match_description`
now says what was looked for and not found.

## An entry on OTHER is invisible, and the assistant could not fix it

Reported with a screenshot: tests read out of a schedule landed under **OTHER**,
and asking the assistant *"change the course names for Test 2,3,4 and 5 from
OTHER to ELEC2501"* produced the sentence *"I will update the course for Test 2,
Test 3, Test 4, and Test 5 from OTHER to ELEC2501"* directly above *"Nexora found
nothing to change"*. A confident promise and a flat contradiction, on one screen.
Read as the AI not thinking; the model had understood perfectly.

`_calendar_plan` accepted add, move, delete, retime and rename. **There was no
verb for it**, and an op the server did not recognise hit a bare `continue` -- no
note, no error. The missing feature and the silence are two separate bugs and
the silence is the worse one: an operation this server cannot carry out now
produces a note naming it and listing what it can do.

`recourse` is that verb. Three things it has to get right:

- **The code is resolved against the student's own.** `_resolve_known_course`:
  someone typing "ELEC2501" whose course is ELEC2501B gets ELEC2501B. Storing
  the string as typed moves the entry off OTHER onto a code that still matches
  no course they have -- so the outline, the grades and the planner go on
  ignoring it, and the only thing that changed is the label. That reads as
  fixed and is not. A code that uniquely extends, or is uniquely extended by,
  one of theirs wins; two offerings that both match (ELEC2501A and ELEC2501B)
  leave the literal alone rather than picking a section for them.
- **The whole group moves.** `group_id` is derived from the course, so an
  imported assignment's three rows would otherwise split across two courses and
  the calendar would draw it twice.
- **The destination is re-resolved on apply**, not trusted: the plan makes a
  round trip through the browser and this writes the key every other feature
  joins on.

**"Not given" and "literally OTHER" were the same filter**, which is why the
entries could not even be selected. `_normalize_course_code("")` returns
`"OTHER"`, so the guard that stopped an unset field filtering everything also
threw away a deliberate `course: "OTHER"` -- and OTHER is the one course a
student ever asks about by name, because it is where every entry lands that
nothing named a course for. `_calendar_match` now tests the raw string first.

**The add label never said which course.** The image path named it; the
assistant's own add path did not, so a series of tests was confirmed and only
found to be on OTHER afterwards. The course is part of what is being agreed to.

The image route resolves through `_resolve_known_course` too. Leaving the match
to the prompt gave back "ELEC" from "for elec", which is the same dead end as
OTHER wearing a better label.

## A picture and a sentence are one request

`/api/calendar/from-image` takes an `instruction` beside the image, and the
calendar assistant's sheet is where both are typed -- one box, not two flows.

The table that prompted it is a weekly lab/tutorial schedule, and what was
wanted from it was *"for everything thats written as tutorial here, treat it as
Test, for example Tutorial 2 would be Test 2 for elec"*. The word **Test**
appears nowhere on that image, and neither does the course. An image reader with
no instruction can only ever hand back what the table already says, which the
student is looking straight at -- so the route read the picture, titled
everything "Exam", and was useless for the commonest schedule a student owns.

The split is the one the rest of the calendar uses: the model decides what each
row MEANS, the server decides every date, and nothing is written until the
preview is confirmed. `understood` comes back and is shown, because a misread
instruction reshapes a whole term and would look completely authoritative doing
it -- the same reason `/api/study-plan/ask` returns it.

**The year is never the model's to choose.** A course schedule is written for
people who already know which term it is, so it prints `07-Sep` and nothing
else, and the year is then the one thing on the row nobody wrote down. This is
exactly what got the old "exams found in your course material" panel deleted: it
offered a first-year MATH 1004 test as "Tue, Sep 29" this September. The model
returns `year_printed`, and when it is false `_anchor_undated_year` takes the
**nearest occurrence to the student's own today** -- right in both directions for
a term read during that term, and at worst six months out where a guess is a
whole year out. Where it cannot anchor at all (29 February, with no leap year
within reach) it returns None and the model's date stands, because a row
vanishing is worse than a year that may be off.

**The course is as often named in the instruction as in the table**, and named
loosely: "for elec" has to resolve to ELEC2501B against the student's own codes,
or the entries land under a code that joins to no outline, no grades and no study
plan. Measured on the live key: "for sysc 2310" resolved to SYSC2310, and "skip
the labs" dropped them.

**Every preview row carries a tick, and the past ones start off.** A term
schedule always holds weeks that have already happened -- the reported table runs
from 07-Sep and half of it had gone. "Add all 14" is not an answer to that, and
dropping them silently is worse, because the student can see them in their own
picture. They are listed, marked `past`, and unticked. Apply sends only what is
ticked; the server re-checks every change regardless, so the ticks decide what is
sent and never what is allowed.

Two things found by running it rather than reading it:

- **`.sheet input` is the full-width form field for that dialog**, and a
  checkbox is an input -- width, padding, border and surface all applied, so the
  tick rendered as a 355x344 grey panel covering the entire preview. Every one
  of those has to be undone by hand on `.pick`.
- **A second `const AI_VERB` killed the whole page.** It was moved up so the
  shared preview renderer could use it and the original was left in place;
  `Uncaught SyntaxError: Identifier 'AI_VERB' has already been declared` takes
  out every handler on the calendar, not just the new one. Read the console
  after touching this file -- the page looks completely normal until clicked.

## Events, exams and the calendar feed

**An event is a `Task`.** Not its own table: the dashboard, calendar,
completion toggle and `.ics` feed already understand Tasks, and a parallel
model would have to be taught to every one of them. `kind` separates them --
`due` from an LMS, `exam` and `event` from the student. `due_time`,
`location` and `notes` were added for exams.

Two traps in that choice, both already paid for:

- `build_grouped_cards` only dated `opens`/`due`/`closes`. A kind it did not
  know left `main_due_raw` empty, so a midterm someone added by hand never
  landed on a day. The last branch now takes any dated kind.
- Delete acts on the **group**, not the row. An imported assignment can be
  three Tasks sharing a `group_id`, and the calendar shows the group once;
  deleting only the clicked row let the group fall back to its next date and
  the entry reappeared days later.

**Deleting an import is `sync_state='dismissed'`, never a row deletion.** Both
importers check it before re-adding, otherwise the next sync undoes the
student's decision. `load_tasks` filters it out.

**The "exams found in your course material" panel is gone from the calendar.**
It read dates out of announcements with a regular expression and offered them
for the calendar. Once the extension imported every term, it read every old
announcement too, and the dates it finds carry no year -- so a MATH 1004 test
from first year was offered as "Tue, Sep 29" this September, ten of them at
the top of the page, above the calendar itself. The owner called it useless
and asked for it removed, and he was right: a suggested date that is wrong is
the same class of thing as a stored date that is wrong, just one click
further away. The deterministic helpers (`_find_date`, `_find_time`,
`_find_location`, `_looks_like_an_exam`, `_NOT_AN_EXAM`) and the two routes
(`/api/exams/suggestions`, `/api/exams/accept`) remain, tested, called by
nothing. If it ever comes back it has to be current-term only, future-dated
only, and year-aware -- and probably not at all.

**The `.ics` feed is how Google Calendar connects**, because Google cannot sign
in to Nexora. **It is offered on the calendar page itself** -- a Sync button
beside "+ Add event" whose sheet carries Google's own subscribe link
(`calendar.google.com/calendar/r?cid=webcal://...`), a `webcal://` link for
Apple and Outlook, and the address. For a long time the only way to it was a
six-step copy-and-paste on Settings, and nobody found it. Visiting the
calendar never mints a token -- the address is a credential -- so the page
ships an existing one in and creates it on the first press of Sync through
the same `/api/calendar/feed` route Settings uses. The sheet says Google
refreshes on its own schedule, up to once a day, because "auto sync" on
Google's side means that and not live; the feed already sends
`REFRESH-INTERVAL` as a hint. Google will only fetch an https feed, which
production is and localhost is not. The token in the path is the entire credential, so it is
rotatable and the route is deliberately unauthenticated. iCalendar is fussy in
ways that fail silently: an unescaped comma ends a property early, lines are
limited to 75 **octets** (fold without splitting a UTF-8 sequence), and `DTEND`
is exclusive -- an all-day event ending the same day is zero-length and Google
hides it. Use `content_type=`, not `mimetype=`, or Flask appends a second
charset.

## The grade calculator is the one place for grades

`/grade-calculator` takes `?course=`, lists the student's courses, and loads
that course's saved `GradeEntry` rows, its policy, and the official result from
`_compute_official_result` -- never its own copy of the pass-rule maths, which
is how two screens come to disagree about whether someone passed.

**An outline pasted or uploaded WITH a course selected takes two calls:**
store it (`/outline/upload`, which accepts files or JSON `{text}`), then
analyze the stored copy (`/outline/analyze` with the returned `source_uid`),
then re-read the grade sheet -- the same two the course workspace makes.
Neither intake path on this page worked once a course was picked: an upload
made only the first call, so nothing was analyzed under a message saying it
had been, and pasted text went to the generic analyzer that keeps nothing, so
the components appeared and were then wiped by re-reading the empty saved copy.
Without a course the page is a demonstration and the generic analyzer is right.

**The policy is confirmable here.** After analysis `confirmed` is False and
`grade-outcomes` answers 409; the official panel now renders a Confirm button
on that status rather than telling the student to go to another page with no
link to it. This page is the one place for grades, so the one button that
unlocks the result has to be on it.

**The page shows only what is actionable.** With no outline on file it is
the course picker and the intake, nothing else; it used to show an official
result of nothing, pass rules for nothing, an empty results card, a target box
saying "add assessments first" and the Ask panel, and the app's owner said he
was lost. `applyStage()` is the one place that decides. Once an outline is on
file the intake folds to a line ("outline is on file" + "Replace the outline")
and the results lead. "No outline? Add the assessments by hand" keeps the
manual path reachable.

**An analysis message renders beside the buttons that caused it**
(`intakeStatus` -> `#analysisMeta`), never in the alert at the foot of Step
Three. The grading-scale error used to land three cards below the click, so he
uploaded four times and reported the button as broken.

**Analysis does not require a saved grading scale.** `/outline/analyze`
answered 428 until Settings had a scale -- every new account. The scale only
turns a LETTER rule into a number, and `_letter_requirement_result` already
returns `passed: None` when it cannot, so the analysis runs with the scale on
file (the default when none is saved) and returns `scale_note` when the outline
actually has a letter rule. The course workspace carried a client-side copy of
the gate; both are gone.

**A signed letter never matched.** The fallback's letter-rule regex was
`\b([ABCDF][+-]?)\b`, and a word boundary cannot sit between "-" and a space,
so "C- or better" was read as no rule at all -- the sign being the whole
difference between C- and C. `LETTER` uses lookarounds, and reads both word
orders ("required ... C- or better" and "C- or better is required").

**The standing panel defers to the official result.** It computed its own
letter and its own pass/fail colour from the number alone, so the page showed
**FAIL · F** in the official panel and **D-** in the standing panel below it --
same student, same 51.24% -- because only the server knows that a 49 on the
lecture component fails the course. `calculate()` takes the letter and the
verdict from the last official result whenever one has a grade, names the
failed rule in the sub-line, and `refreshOfficial` re-runs it. During the
one-second save debounce the letter holds the last official verdict rather
than flashing a number-only guess; the percent updates instantly.

**Marks post as `"16/20"`, not as `16` with a separate maximum.** A bare number
is read as a percentage by `_parse_mark_entry` -- correct for the single-field
entry it was built for, wrong for the two boxes here, where 4 out of 20 was
stored as 4%.

**"Final Lab Exam" is not the final exam.** `\bfinal\b` matches it, and BIOL 1103
has both. Every matching row was excluded from the term-work total and the last
one won the `final_row` slot, so the required-final solver worked against the
12% lab exam while treating the 20% final as unmarked and assuming 100% on it.
**`_final_name_score(name)` is the single definition**, and `_pick_final_name`
picks the best of a set of `(name, weight)` pairs: exact "Final Exam" beats
"final exam" without "lab", beats "final" without "lab", beats anything else
containing "final", with ties going to the heavier component. It never guesses
— with no candidate the caller simply offers no required-final figure. A course
with a lecture final and a lab final is ordinary; only one of them is what
"what do I need on the final" means.

Five places asked that question and every one of them asked it loosely:

| Site | What it got wrong |
|---|---|
| `_compute_official_result`, single scheme | Excluded both from term work, and `final_row` ended as whichever matched last |
| `_evaluate_option` | Applied one hypothetical mark to two components at once |
| the same function's caller | `'final exam' not in m.lower()` also swallowed a missing **Final Lab Exam**, so it solved targets that were not reachable |
| `_evaluate_pass_rules`, `component_minimum` | Answered a rule *about the lab exam* with the final's hypothetical mark |
| `_group_state` | An aggregate holding both finals got two overridden members |

`_evaluate_option` now returns `final_source`, so the caller filters on the
component that was actually overridden instead of sniffing message text.
`_pick_final_row` is identity-based, and `_component_source_name` is the one
place that normalises `source`/`name`/`component`/`label`.

`tests/test_two_finals.py` pins each site, and all five of its behavioural
tests were confirmed to fail against the old matching before the fix landed —
a test that passes either way pins nothing. The corpus case is
`two_finals_two_schemes`.

**A required mark above 100% is not advice.** The panel printed "You need
158.33% on the final exam" — the right answer to the wrong question, and the
student reported it as the page being broken. `_compute_official_result` now
also returns `max_with_perfect_final`, so both front ends can say "91% is out
of reach; even 100% on the final finishes at 79%". The grade calculator had the
mirror-image failure: with everything marked it said "nothing left to need" and
ignored the target just typed, so the box looked dead. It answers the target
now, reachable or not.

The course workspace still owns the same data: it is the riskiest file in the
repo and that change was about where things live, not how they are calculated.
Its two tabs were later merged into one -- see "Two tabs for one subject" below
-- on Bassem's own instruction, which is what the old note here was waiting on.

## One Grades experience, and one term of it at a time

Two halves of one subject in two places, twice over. The course workspace had
**Course Outline** and **Grade Intelligence** as separate tabs, and the rail
called `/grade-calculator` **Grade calculator** and opened it on a course
picker and nothing else.

**Two tabs for one subject meant knowing which half lived where.** The outline
tab held a read-only copy of the pass mark and the components, and the grades
tab rendered the same components properly with the marks in them -- so the
first tab was a worse view of the second, one click away. They are one
**Grades** tab now, and the intake that was the outline tab's only unique
content is the last section of it (`#outlineSource`, "The outline this is built
from"), under the marks it decides rather than in a tab of its own.

**`?tab=outline` has a right answer, not a safe one.** `?tab=overview` lands on
Lectures because the thing it named is gone; the outline is still on the page,
so that address lands on **Grades**. The distinction matters because both are in
links, in bookmarks and in this page's own history.

**The rail's Grades link is now a term, not a picker.** `_grades_overview`
returns one card per course -- the state, and for a course that has an answer a
**projection of `_compute_official_result`** through `_STANDING_FIELDS`, rendered
by `window.NexoraStanding`. It computes nothing: a third screen deciding for
itself would be the `INCOMPLETE · —` against `80.00% · A-` bug with one more
place to look, and the two screens that already read that engine cannot
disagree with it.

**A card with nothing to say says so, and never says it with a number.** Four
states, and they are four different facts: `no_outline`, `unconfirmed` (a
reading nobody checked -- `_compute_official_result` refuses it anyway),
`no_marks`, and `unavailable`. `no_marks` is the `current_on_completed` trap
one level up: that field is 0 rather than null, so a card that printed the
figure would say **0.00%** for a course nobody has been graded in, which reads
as a catastrophic grade. And one outline shape this has never met costs its own
row, never the page -- an overview is not worth a 500.

**The term scoping is what makes simply asking affordable.** The engine is two
queries a course and `DASHBOARD_COURSE_LIMIT` is 400; a term is five or six.
That is the `_dashboard_course_grades` argument arriving by another road -- the
dashboard answers it by pre-filtering to courses that *can* answer, and this
page answers it by being one term. Three rules around the switcher, each with a
test:

- **It opens on the term the student is in** (`_current_term_label`), the way
  the dashboard does.
- **Opening an older course does not flip the term under it**, or the card just
  clicked would vanish from the grid it was clicked in. An explicit `?term=`
  still outranks the opened course.
- **A term that is not theirs falls back rather than emptying.** An empty grid
  reads as the feature being broken.

**A training shell is not a course here either.** `is_hidden` is excluded, so
an EHS module does not sit on the screen a student checks their marks on; the
dashboard is where Nexora prints what it filed and offers it back.

**The `<select>` took the whole header.** A form field in a flex row grows to
whatever is left, so "Fall 2026" wrapped onto two lines beside a heading with
room to spare. `.termpick` is `flex:none;width:auto`.

## Where this course's outline actually is

`_outline_candidates` / `_best_outline_row` / `_outline_row_for`. Five places
asked "where is this course's outline" and answered it five ways:

| site | how it found the outline |
|---|---|
| the workspace's outline tab | `content_type` OR a title matching `course\s*outline|syllabus` |
| `/outline/analyze` with no `source_uid` | `content_type` only |
| `/outline/amend` | `profile.source_uid`, then `content_type` |
| `/api/course/<c>/ask` | `content_type` only |
| `_build_course_brief` | `content_type` only |

`content_type` is the EXTENSION's answer, decided during the scrape, so it only
ever helps what is scraped after a Web Store release -- the `file_ext` and
deadline-date trap. Its rule also wants the word "course" in front of
"outline", so **"ELEC 2501 Outline.pdf", "Green Sheet" and "Course
Description" are not outlines to any part of Nexora**, and the student meets
"No course outline has been detected for this course yet" with their outline
sitting in the Lectures list. Deciding it on the server fixes every row already
in the database.

The last two sites are the sharp end. `ask_course_ai` must back every claim
with a verbatim quote checked against the outline text, so a student who
PICKED their outline by hand could have it analysed and then not be able to ask
it anything -- Ask found no text and answered from the saved numbers with no
document behind it, which is exactly what `_verify_quote_in_source` exists to
prevent.

**Two tiers and a safe default**, the `_looks_non_academic` split. A title that
can only be naming the outline is trusted alone; everything else -- including a
bare "Outline", because "Essay outline template" is a real course file -- has to
be corroborated by what is in the document. Scored against 18 real outline
namings and the 32-title corpus from a live account: **18 of 18 found, zero
confident false positives**, one listed-only miss ("Lab report outline"), which
is the harmless direction.

**`confident` is what separates offering a document from reading one.** The
workspace analyses the top candidate without being asked, and that call writes a
grading policy, so it may only fire on a document whose own title says what it is
or whose contents prove it. Everything else is listed for the student to pick --
the `_term_verdicts` split again. **A model is now a third thing that can
vouch, and the gate has moved from the page to the server** -- see "A model
confirms the document, and asks when it cannot" below. The rule is unchanged;
what can satisfy it is not.

**Ranking is half the point.** The page analyses the FIRST candidate with text,
and with no order that was whichever row the query happened to yield -- the
`_newest_offering_per_code` bug one screen over.

**The strongest signal is a measurement, not a guess.**
`_outline_body_looks_gradable` runs `_local_outline_analysis` and asks
`_fallback_is_usable` -- the same gate the analyze route uses to decide whether a
deterministic parse is fit to show a student.

**And the cost of that nearly made it unshippable.** This runs on every
course-workspace render, over every content row. Measured: **1.8 seconds on a
41-row course and 6.6 on a 206-row one**, which is the twelve-second dashboard
one screen over. The first guess -- the hint regex -- was wrong, and reordering
around it bought nothing and made the big case worse. Profiling found a single
`_local_outline_analysis` call costing 4.0 s, and the cause is **density, not
length**: that parser is superlinear in the number of grading-label-like lines,
so 40,000 characters of ordinary outline prose parses in 146 ms while 15,400
characters carrying 600 percentages takes **5.4 seconds**. Slicing cannot help.
`_OUTLINE_MAX_WEIGHTS` (80) bounds it, and the finder went to **27 ms**. Measure
before diagnosing; the first suspect was wrong twice.

**The analyze route says which document it read.** `source_title` and
`source_guessed`. Reading the wrong document is not dangerous because the
analysis is wrong -- it comes back `confirmed: False` and
`_compute_official_result` refuses to report a grade from an unconfirmed policy
-- it is dangerous because a student who is not told will confirm a lab manual's
breakdown believing it came from their outline.

**An analysis nobody asked for must not delete a mark somebody typed.** The
route's last act is `GradeEntry...delete()`, which is right for an analysis
someone PRESSED -- a new outline replaces the old scheme -- and is not something
to do unprompted. A student can enter assessments by hand with no profile at
all, and the workspace analyses a detected outline on its own, so the two
together destroyed entered marks. Measured on a throwaway database before the
guard: one hand-entered Midterm 27/30, removed. `auto` is checked SERVER-side,
because a flag a caller can forget is no protection.

## An outline nobody opened the course for was never read

A grading policy has only ever been produced by a student OPENING a course
workspace, which analyses a detected outline on its own. So a plainly-named
outline in a course they had not opened sat there unread -- and with no scheme
there is no grade, no pass rules, and nowhere for a synced mark to go.
`remap_grade_items.py --plan` put a number on it against production: **74 of
90 courses with a grade book had no scheme, and 44 of those were exactly
this** -- `_why_no_scheme` saying "an outline is on file, named plainly, and
was never analysed". Nothing was broken. Nobody had ever asked.

**There is no scheduler**, so the sweep runs when a request arrives, and the
request it rides on is the student's own dashboard -- asked for after the page
has painted, the `/api/sync/auto` shape, because reading an outline is 37-60
seconds of waiting on Google and must never be inside a render. That choice is
worth stating as a property rather than a workaround: the quota is spent on
somebody who is there to see the result, and a dormant account costs nothing.
`POST /api/analysis/sweep`, behind `ai_limit`, because the question is never
"does this call Gemini" but "can anything it calls reach Gemini".

**Queueing and starting are separated because they cost different things.**
`AnalysisJob` gained a `queued` state rather than a table of its own -- the row
already carries every identity the worker needs, the status route already
answers about the newest job for a course, and a parallel queue would have to
be taught to `_prune_analysis_jobs`, `_job_is_lost` and the in-flight cap one
at a time. The `AnalysisJob` docstring already said `started_at` is measured
rather than assumed precisely so "a queue in front of the worker would make
the wait start later than the ask". This is that queue.

- **`_import_content` queues; it never starts.** A first sync carries every
  course a student has ever taken, so starting one analysis per course would
  put twenty threads on Google at once on the one path that must not be slow,
  each holding a database connection for the minute it runs. Wrapped, too: the
  marks and the material landing is the job and this is decoration beside it.
- **`started_at` stays None on a waiting row, and the column lost its
  default.** SQLAlchemy applies a column default whenever the attribute is
  None at INSERT, so a row created with `started_at=None` to mean "waiting"
  was stamped as started -- which occupies an in-flight slot it is not using
  and is then declared **lost** for not finishing work it never began. Found
  by the test, not by reading.
- **`_prune_analysis_jobs` filtered on `state != 'running'`**, which would
  have deleted queued work as housekeeping -- silently, which reads as the
  sweep never having found the outline. A job is live while it WAITS as well
  as while it works; only a finished one is a record to keep three of.
  `_ANALYSIS_LIVE_STATES` is that named once, because the two places that ask
  getting different answers is the whole bug.
- **Pressing Analyze CLAIMS the waiting job.** The live check only ever asked
  about `running`, so a waiting row was invisible to the route a student's own
  click goes through: a second job for the same outline, two threads writing
  one profile, whichever finished last winning. It sits BELOW the in-flight
  cap -- jumping the queue must not jump the ceiling -- and it does not charge
  `SweepUsage`, because that ceiling is on analyses nobody asked for and this
  one was asked for. It also overwrites `guessed` and `auto` with the caller's
  answer, or a document the student named by hand would go on being
  second-guessed by the confirmation step.

**Two ceilings, bounding two different things.** `ANALYSIS_JOB_MAX_RUNNING`
bounds database CONNECTIONS. `SweepUsage` bounds the QUOTA, which a free key
runs out of first -- `PublicUsage`'s shape and its reasoning, because a
per-student back-off does not bound the bill: ten students backing off every
three hours is still dozens of the most expensive thing Nexora does. It is
counted in its own table rather than derived from `analysis_job`, which is
pruned per course: a quota guard that undercounts as rows age out fails open
at exactly the moment the budget matters. The charge is made when an analysis
STARTS and never refunded on failure -- `AI_LIMIT`'s rule, already tried the
other way round and backed out.

**`User.outline_sweep_at` is `last_sync_attempt` again**, written before the
work: without it a student whose courses hold no outline is asked on every
dashboard load for ever, and "it tried and there was nothing" and "it never
ran" are different facts. It still asks while something of theirs is WAITING,
or a sweep that filled the queue and then ran out of budget would leave it
sitting for three hours.

**What it may read is `_outline_sweep_target`, and it is one definition.** It
delegates to `_outline_analysis_target(..., auto=True)` rather than restating
the rules, because that function already answers "there is no outline here",
"this one still has to be fetched from Brightspace" and -- the dangerous one
-- "marks have been entered by hand", which matters because an analysis's last
act is to delete every `GradeEntry` for the course. What it adds is the two
questions that only apply to work nobody asked for: a policy already on file
ends it, and **the finder has to be `confident`**. That is the whole safety
argument: an unasked analysis WRITES a grading policy, and where nothing can
vouch the workspace already asks the student which document it is -- a
question that belongs to a page they are looking at, not to a sweep running
behind them. **And it is asked once**: any job on file ends it, so this cannot
become a sweep that re-reads one outline every few hours for the rest of term.

**The exclusions are counted, not dropped.** `_sweep_courses_for` and
`_outline_sweep_target` both refuse courses, and with only the second
explaining itself the report read "0 queued" above an empty reason list --
which is the `74 of 90` problem reappearing inside the tool written to answer
it. A training shell is excluded too (`is_hidden`), so an EHS module never
spends a call on an outline it does not have.

`scripts/analyze_pending_outlines.py --plan/--apply` is for the 44 already on
file. **`--apply` QUEUES; it does not analyse** -- 44 analyses in one shell
session is a free key's whole day in half an hour, 44 held connections, and a
dependency on a shell that may drop. `--start N` starts N for checking.

Driven end to end on a seeded course before it shipped: the dashboard said
"Nexora is reading 1 course outline it found", the job finished 200, the
profile was written `confirmed: False` with 20/15/25/40 and both pass rules,
the budget was charged exactly one, and the Grades page met it with **one tap**
-- which became the official result with both rules rendered as pending rather
than failed.

**`test_it_is_asked_once` pinned nothing at first.** It passed with the
per-course check deleted, because `_sweep_courses_for` filters the same
courses out one level up -- so what the check actually guarantees is that
`_queue_outline_analysis` is safe for ANY caller, including the script, which
builds its own list. That is pinned where it lives now. Every other rule above
was confirmed load-bearing by disabling it and watching exactly its own test
go red in `tests/test_outline_sweep.py`, and the new column was verified the
way this file prescribes -- a real database with `outline_sweep_at` dropped
and `sweep_usage` removed, which is the shape production is in today, imported
against in a second process.

## A model confirms the document, and asks when it cannot

`_model_confirms_the_outline`. The finder above is good at "this title names
an outline" and bad at telling two plausible documents apart -- so that
second question is asked of a fast model, and nothing else is. Not what the
weights are, which is the pipeline's job: mixing the two would put the choice
of document inside the call that is already the most expensive thing Nexora
does.

**The model may only ever choose from the list the SERVER built.** It is
handed numbered candidates and answers with a NUMBER, so a hallucinated title
has nothing to travel on -- the `_resolve_known_course` rule, and the
`_build_course_brief` rule where anything outside the list it was given is
dropped. An index outside the range is refused, a reply wrapped in a
one-element list is unwrapped (the `_outline_amendment_edits` trap), and every
way the call can fail returns "could not say", so a self-hosted install with
no key behaves exactly as this did before.

**A clear winner is never put to a model.** `confident` is a measurement --
the document's own title says what it is, or its contents parse as a grading
scheme -- and asking anyway would spend quota on every workspace render to
re-decide something settled. Matched by IDENTITY, not position: the row being
read is not always `candidates[0]`, because `_best_outline_row` walks past
candidates with no text yet. The `_pick_final_row` rule.

**A LONE candidate is still asked about.** This is only reached when the
finder was not confident, so the one document on offer is a row whose title
merely suggests the outline and whose body did not parse as a scheme. "It is
the only thing here" is not evidence that it IS the outline, and an unasked
analysis writes a grading policy.

**An announcement is never a candidate at all** (`_OUTLINE_NEVER_KINDS`).
Found by probing `_outline_candidate_score`: a notice titled "Test 3
cancelled", whose body listed four weights adding to 100 and mentioned office
hours and the integrity policy, scored **56 and came back CONFIDENT** -- so
the workspace would have read it unasked and written a grading policy out of
a notice. Keyed on the LMS's own content type rather than on words, because
the title is exactly what cannot be relied on: a notice is named after its
news, never after what it is. Nothing is lost -- an announcement that changes
the scheme is what `/outline/amend` is for, and that route applies it ON TOP
of the outline, which is the correct reading, since a notice states what
CHANGED and the outline states the rest.

**`confident` no longer gates the automatic read on the page; the server
gates it.** CLAUDE.md's rule is unchanged -- an unasked analysis may only run
on a document something can vouch for -- but there is now a third thing that
can vouch. So a course whose outline is called "ELEC 2501 Outline.pdf" gets
read instead of being skipped in silence, and where nothing can vouch the
server answers `needs_pick` and the page ASKS. The `/api/sync/auto` split:
the flag decides whether to ask, the endpoint decides whether to do.

**`auto` makes it a guess whatever uid came with it**, and this was the whole
feature until it was found by DRIVING the page. The workspace's automatic
analysis sends the uid of the leading candidate -- so every unasked analysis
arrived looking like a document the student had picked, `guessed` was False,
the confirmation never ran, and the ask branch was unreachable from the one
path it exists for. `auto` is the caller saying nobody chose; a uid beside it
is the PAGE's choice, made from this same ranking, and **a page choosing is
not a student choosing.** Stated on the server for the reason the
entered-marks check is: a caller that gets it wrong must get the safe answer
by default. A document the student really named is still never second-guessed.

**The refusal comes BEFORE the pipeline**, so no quota is spent producing a
scheme that may be thrown away, and nothing is saved for the student to be
asked to confirm. It is said differently for one document and for several,
because "pick the right one" is not an instruction anybody can follow when
there is only one on offer.

**The ask is the question and the answers, and nothing else.** The first cut
rendered each candidate's title and reason as a card -- directly below the
candidate list that already prints both. Three pairs of controls for two
documents, which is the noise `_flatten_thin_groups` and the
lecture-recordings heading exist to remove, arriving by a third road. What
the list above cannot do is ANSWER: its buttons say "Analyze grading", which
is a command, and this is a student saying which document it is.

**`source_confirmed: "unconfirmed"` renders nowhere, on purpose.** Every
button on the workspace carries a uid, so a pressed analysis is never a
guess, and an unasked one has either been confirmed or has already asked --
the state cannot reach a screen from any control Nexora draws. The field
stays on the response and on the job row for a caller that asks without
naming a document; a sentence for it would be UI that can never appear with a
confident comment above it saying when it does.

`AnalysisJob.auto` carries the flag to the worker, which runs in its own
thread and its own session with no request left to ask -- and it has a line in
`ensure_schema_columns`, verified the way CLAUDE.md prescribes: an OLD-shaped
`analysis_job` built in a throwaway SQLite file at an ABSOLUTE path, `app`
imported against it, the column confirmed added to the existing table and the
row that was already there still present.

Every rule above was confirmed load-bearing by disabling it and watching
exactly its own tests go red in `tests/test_outline_finder.py`.

## Confirming a detected policy is one tap, not a review form

Asked for directly: *"when an analysis is ready, show the student their grade
preview with one clear 'Looks right' button, and 'Something's wrong' for
edits. One tap, not a review form."*

What was there asked a student to audit every component, every pass rule,
every selection rule and every alternative scheme as editable chips, with the
button underneath -- on the first screen of a new account, which is the rule-2
failure in so many words. And the thing that actually answers *is this right*
is not the chips. It is the OUTCOME: the scheme in a line, and, where any
marks exist, where it puts them.

**`preview=True` on `_compute_official_result` skips exactly ONE thing: the
refusal to answer about an unconfirmed policy.** Everything else -- the pass
rules, the bonus handling, the option eligibility -- is the same engine, so
the figure on the card is the figure they get. A second arithmetic for the
preview would be this file's oldest bug at the worst possible moment: two
numbers for one student, on the screen where they are deciding whether to
trust any of them. `test_the_previewed_figure_is_the_figure_they_get_after_
confirming` pins it by computing with the flag, confirming, computing without
it, and demanding the two projections be identical.

**The refusal itself is untouched and has to stay that way.** An unconfirmed
policy is Nexora's reading of an outline, and reporting a grade from one is
the refusal `_grades_overview`, the dashboard card and the planner all rest
on. Both directions were confirmed load-bearing: delete the refusal and two
tests go red, make `preview` inert and five do.

**The sentence lives in `static/nexora-standing.js` (`previewLine`), with
`standingLine`.** Two screens ask this question -- the workspace's Grades tab
and the grade calculator's 409 -- and a phrasing per page is the
`INCOMPLETE · —` against `80.00% · A-` bug arriving through the confirm card.
**Every branch is conditional**, because the figure is real and the policy is
still a reading: dropping the "if" would undo the server's refusal on the one
screen with least reason to doubt it. Nothing marked prints no figure at all
-- `current_on_completed` is 0 rather than null, so a card saying "0.00% so
far" on a course nobody has been graded in is the `standingNote` trap one
level up.

**`_standing_projection` is the contract.** `_grades_overview` had its own
inline copy of the same field list; both read it now, so a fourth screen
cannot grow a fifth opinion out of the engine's internals.
`_policy_preview` returns None for a confirmed policy, for no policy, and for
an outline shape the engine cannot answer about -- a card is worth losing, a
page is not.

Four things found by driving it, each a claim the app was making and could
not support:

- **"Official result" over a policy nobody had confirmed.** The eyebrow was
  static markup, so the card asking *is this right* wore the heading of the
  answer. It is `policyKicker` now and both paths set it.
- **"Review every component and rule below against your outline"** -- the
  stored `accuracy_notice`, printed above a detail section that is now
  collapsed. The instruction survived the form it belonged to. It moved
  INSIDE `policyDetail`, where the rules are, and what stands over the card
  is the one claim true with nothing expanded: Nexora read this, so check it.
- **"Save your marks to calculate every grading option"**, said to a student
  with half their course marked. The workspace swallowed the 409 with
  `.catch(()=>{})` and left the card's own empty state, directly below a
  preview reading "you are at 82.00% so far". `unconfirmedNote` is the one
  sentence both callers use, and it names no button -- the old one said
  *Click "Confirm detected grading policy"* long after that button had been
  renamed.
- **Confirming never refreshed the page.** `refreshGrades()` sets
  `location.href` to the same URL plus `#workspace-tabs`, and a hash-only
  change is a same-document navigation. Harmless while the section ended at
  "Confirmed ✓"; not harmless once the heading above goes on asking "Does
  this look right?" after the student has answered. It reloads, as
  `savePolicyCorrections` already did.

**No auto-confirming.** Bassem's own line, and it is the rule the rest of
this file is built on -- `_compute_official_result` refuses an unconfirmed
policy precisely so that nobody's grade rests on a reading they never saw.
The card makes saying yes cost one tap; it never says yes for them.

## Who teaches the course

`instructor`, `instructor_email`, `office_hours`, `office_location` on the
outline schema. Every outline states them and Nexora threw them away, so a
student who wanted to email their professor went back to Brightspace -- and
"Email my prof" cannot be built on a detail nobody extracted.

The shape is the `letter_requirements` shape: **the model answers, the server
checks the answer against the source and fills what the model missed.** All
three parts are load-bearing. The model, because an outline states four
addresses -- the professor, two TAs, the department -- and choosing between them
is a reading problem. The verification, because **a fabricated email address is
the worst failure available here**: a wrong grade is visibly a grade and gets
questioned, while a plausible address is indistinguishable from a real one until
a student emails it about a deferral and never hears back. The deterministic
reader, because there is no Gemini key on a self-hosted install and the free key
429s.

**An address is a TOKEN and must be checked as one.** The first version of
`_verify_contacts` tested `value in source`, which passes
`a.patel@carleton.ca` against an outline that says `anita.patel@carleton.ca` --
it is literally a substring. So the check accepted an invented address differing
from the real one by four characters. Caught by running it. Same family as
`\bfinal\b` matching "Final Lab Exam".

Two more found the same way: "Taught by Dr. Adeyemi" carries no colon, so
requiring a separator after every label missed it; and outlines print the whole
contact block on one line -- "Instructor: Dr. Mbeki  Office: NI 340  Email: ..."
-- so anchoring the office label to the start of a line missed it on every one of
them.

## A transferred weight is conditional far more often than it is automatic

Reported from a real SYSC2004 F26 outline, with a screenshot. Nexora extracted
two schemes and offered both to a student who **sat** the midterm and scored 75:

| | |
|---|---|
| Scheme 1 (Stated Weighting) | quizzes 5, labs 6, assignments 9, midterm 30, final 50 |
| Scheme 2 (Midterm Weight Transferred to Final) | quizzes 5, labs 6, assignments 9, final 80 |

The outline says the transfer is for students "unable to write the midterm
exam", who "can request" it, with documentation, within three working days.
Measured with that student's own marks: scheme 1 is **90.5**, scheme 2 is
**97.4**, and the official grade is the best eligible option -- so Nexora
reported a grade **6.9 points above the real one** on a policy the student had
confirmed.

This is B1 under a different vocabulary. `_MISSED_SCHEME` read the option's
NAME and matches missed|deferred|absent|excused|no-show|did not write; the model
named this one after the arithmetic, so the guard never fired.

**The discriminator is what the outline says TRIGGERS the transfer**, and the
corpus already holds both shapes. `weight_migration` is "if your percentage on
the final examination is HIGHER than your percentage on the midterm test ...
This adjustment is AUTOMATIC" -- every student is entitled to that, and gating it
would UNDERSTATE a grade, which is the opposite error and equally wrong.
`_AUTOMATIC_TRANSFER` is what keeps that case working.

Two layers, because the failure mode is the model not writing the condition
down:

- `_option_evidence` reads the saved analysis -- the option's name, its
  eligibility message, its notes, and any rule naming an assessment it leaves
  out. That works on analyses already on file.
- `_gate_conditional_transfers` reads the SOURCE at analysis time and sets
  `eligibility.requires_missing`, quoting the outline sentence it acted on. It
  matches the option by what it LEAVES OUT rather than by what it is called, so
  it needs no agreement from the model about naming.

**An option that omits nothing can never be conditional.** The first version
lacked that guard, and the explanation this gate appends mentions both
"Transferred" (from the other option's name) and "missed" -- so the sentence
written for scheme 2 made scheme 1 look conditional too, every option became
ineligible, and the student was shown **no grade at all**. That is worse than
the bug being fixed. Found by running it.

## Telling Nexora what is wrong with the scheme

`POST /api/course/<code>/outline/revise`, and "Fix this scheme" on the grade
calculator. Asked for directly: *"there HAS TO BE A WAY for students to talk to
the Nexora AI and let him fix the schema like remove an entire section or edit
it but nexora has to be smart and warn the student and confirm with the schema
first."*

Three things existed and none of them is this. `/outline/correct` takes
structured edits, so the student has to work out the structure.
`/outline/amend` reads an announcement and applies it IMMEDIATELY -- right for
"the prof announced a bonus", wrong for "delete the midterm". The tutor only
offers to ADD.

**The split is the calendar assistant's, and it is the whole feature: the model
reads the request, the server decides what it would do, and nothing is written
until the student says yes.** Apply sends back the EDITS the preview returned,
not the sentence, so what is saved is exactly what was on screen -- and they are
re-checked against the scheme on the way in, the `recourse` rule, since a name
the scheme does not have is dropped rather than created.

Every warning is computed on the server from facts it holds. **A warning that
depends on the model noticing is not a warning, it is a hope.**

- **a mark would stop counting** -- removing a component the student has scored.
- **the weights would stop adding up** -- the one error nobody sees until a
  grade is wrong. Bonus weight excluded, as `_check_total` already does.
- **it contradicts the outline** -- the "confirm with the schema first" part.
  If the outline says Midterm 30% and the student is setting it to 0, Nexora
  quotes the line back. It still does it; outlines get amended and sections get
  cancelled. **A line about a THRESHOLD is not a line about a weight**: the
  first version quoted "students must get at least 50% on the final
  examination" as evidence the final is worth 50%, which reads as the outline
  stating a weight when it states a pass mark. Caught in the browser.
- **something else refers to it** -- a pass rule, selection rule or alternative
  scheme naming a component about to disappear. `_evaluate_pass_rules` again: a
  rule left pointing at nothing fails a student for a requirement nobody can
  evaluate.

**Two defects in `_apply_outline_edits` only showed up by driving it**, and both
are the same bug this file keeps paying for -- more than one number for one
student, on one screen:

- **A kept mark kept its WEIGHT.** A removed component's row is preserved when
  it carries a score, which is right, but it kept `weight=30` -- so every total
  that divides by the weights still divided by it, and the calculator reported
  **92.23%** (119.9 out of 130) for a student whose scheme now totalled 100.
  The weight is zeroed, which is what the removal already promises in so many
  words.
- **A weight edit never reached the grading options.** Each option carries its
  own copy, so after the change the page showed 92.23% from the edited
  component list while `_compute_official_result` read the stale option and
  said **68**. Only a copy still holding the OLD value is updated -- an option
  that deliberately weighs a component differently is the entire point of
  having options.

## Adding to an outline that is already on file

`/api/course/<code>/outline/amend` and, on the tutor, "add this to the
outline". A grading policy changes after the outline is read -- a bonus
announced on Brightspace, weight moved off a cancelled test, a minimum in a
lab manual. The student pasted the announcement into the tutor, said "add it
to the course outline", and the tutor answered that it had no access to edit
the outline. That is the app refusing the one thing it exists for, and it
was reported as extremely important.

**The model reads the addition; the server changes the scheme.**
`_outline_amendment_edits` asks a fast model what the text changes, in the
correction route's own shape -- components to add, weights to change, pass
rules, sentences for `rules`, entries to replace -- and
`_apply_outline_edits` applies it. That helper is the body of
`/outline/correct`, factored out so an amendment takes exactly the road a
student's own edit does, including the part that never deletes an entered
mark. The tutor does not call the chat model for this turn at all
(`_wants_outline_amendment`, `_copilot_amend_outline`): it finds the course
(workspace prefix, a code in the message, a code earlier in the
conversation) and the text (in the message, in an attached screenshot, or a
turn earlier when the student says "add it"), amends, and replies with the
change list.

**An amount stated against part of the course is converted on the server.**
"A bonus 1% is added to your final lab grade" in a course whose lab is 40%
is 0.4% of the course. The model names what the amount applies to
(`weight_of`: a component, a derived group, or a list of the rows that make
up the part); `_scheme_part_weight` looks the weight up, group first, and
the note on the component shows the sum. The measured failure this guards
against: with only single rows offered, flash-lite picked the largest lab
row (24%) as "the lab grade" four times out of four.

**The same marks must never count twice.** The BIOL 1103 outline already
carries "Bonus Opportunities 2%"; the announcement is the detail of it. The
model may put the general entry in `remove_components` when it adds the
specific ones, and does so consistently. A removed row with a mark on it is
kept -- the calculator reads rows -- and the change list says so.

The addendum text is kept twice: on the policy (`addenda`) and appended to
the outline row, so Ask can quote it and a re-analysis still sees it. It
does not un-confirm a confirmed policy; the student asked for it.

The grade calculator has the same thing without the tutor: **Add to it**
beside **Replace the outline**. Measured on the live key: ~1.2s per read,
correct on five of five passes for the bonus text and four of four for the
demo scheme. flash-lite occasionally wraps its object in a one-element
list; `_outline_amendment_edits` unwraps that rather than reading it as
"nothing changes", which is the one wrong answer that looks like the feature
not working.

## Ask the outline a question

`/api/course/<code>/ask`, on the **course workspace and the grade calculator**.
A student types a question in their own words -- "how much do I need to pass?",
"what do I need for a B+?" -- and gets an answer grounded in their own outline.

The rule is the same one the study planner follows: **the model reads the
question, the server does the arithmetic.** `ask_course_ai` hands it the outline
text and the numbers `_compute_official_result` already produced, and forbids it
from computing anything. Every factual claim must carry a verbatim quote, and
`_verify_quote_in_source` checks each one against the real outline before it is
shown -- a citation the model could not have pulled is worse than none, because
it looks trustworthy.

**It was target-blind.** It always asked for a bare pass, so "what do I need to
get 80" was answered with the numbers for 50 -- and the model, correctly barred
from doing its own maths, presented them anyway. `_target_from_question` reads
the mark out of the sentence and hands it to `_compute_official_result`:

- an explicit percentage, but only where the sentence is **asking for** it. A
  `%` alone is not enough -- "is the final worth 40%" is about a weight, and
  "I got 80 on the midterm" is a statement, not a goal.
- a letter, matched against the student's **own** saved scale, so a university
  whose A starts at 80 is never answered with someone else's 85. Matched
  uppercase-as-written, or the "a" in "what do I need" becomes an A.
- passing, using the course's own `pass_mark` rather than a hardcoded 50.
- a number glued to letters is a course code, not a mark.

Deterministic on purpose: a model misreading "85" as "58" once in a hundred
times is a student planning a term around a number nobody checked. The response
carries `asked_about` and `asked_basis`, shown on the page, because a misread
target is the one failure here that would look completely authoritative -- the
same reason `/api/study-plan/ask` returns `understood`. It also returns the
`numbers` the answer was built from, so the sentence can be checked against the
arithmetic instead of taken on trust.

**It was also the only Gemini-backed route with no `AI_LIMIT`**, which mattered
much more once it moved onto a page a student can sit and retype questions into.

## Outline analysis

`_outline_schema()` returns the extraction schema; `_outline_analysis_prompt()`
builds the prompt around it. Keep the schema module-level: it briefly lived
inside the prompt builder, which put it out of scope for the route that hands
it to `_high_accuracy_outline_analysis()`. Every analysis raised NameError, the
broad `except Exception` around the pipeline reported it as "the AI pipeline was
unavailable", and students got the deterministic parser's near-empty model
behind a 35% confidence badge. `tests/test_analysis_wiring.py` runs pyflakes
over `app.py` to catch that class of bug; install it in the venv
(`pip install pyflakes`), it is not in requirements.txt, and the test skips
without it.

The sixteen numbered extraction rules live in `_outline_extraction_rules()`,
not inside the prompt builder, because the pipeline needs them too. For as long
as the pipeline existed the analyze route built a prompt and discarded it, so
only the bare schema dict reached the three stages and every rule was dead text
on the path a course workspace actually runs. Both stage one and the auditor
now receive them. Keep it that way: a rule written into
`_outline_analysis_prompt()` alone reaches only the standalone analyzer, and
the two paths will silently disagree about the same outline again.

`_outline_analysis_prompt()` is the single prompt builder. Both the course
workspace and the standalone grade-calculator analyzer call it. They used to
carry separate copies and drifted badly -- the standalone one had shrunk to
four lines and a components-only schema, so the same outline scored worse
depending on which page the student used. Keep it one definition.

Before and after touching that prompt, run the corpus:

```bash
set -a; . ./.env; set +a
venv/Scripts/python.exe evals/run_outline_eval.py
```

Sixteen outlines, each isolating a different mechanism (dropped marks,
overflow cap, excluded bonus, hurdle, aggregate minimum, alternative schemes,
gated scheme, weight transfer, underspecified, multi-option with eligibility,
two-column schemes with a bonus, a syllabus priced in points, a page where
most percentages are penalties rather than weights, and an unweighted
pass/fail hurdle, and two finals inside alternative schemes). 16/16 on the
single-call path; the pipeline path passes
every case it has been run against since the invention guard landed.

`multi_option_eligibility` is **model-dependent**: it passes on
`gemini-3.6-flash` and fails on `gemini-3.5-flash-lite` with "selection_rules
empty". That matters beyond the score -- with no selection rule and no
`source_group`, `_evaluate_option` cannot find a row for "Average of best two
written tests", marks the option incomplete and drops it, so those schemes
silently never apply. A failing corpus run on that case is a signal about which
model answered, not necessarily a regression. Add a case when a new outline shape appears; the corpus is the
only defence against tuning the prompt to whatever outline is on the desk.

A course-specific parser, `_math1104_outline_analysis()`, used to sit in front
of all of this, gated on four exact sentences from one Winter 2026 syllabus.
Removing it turned up the same overfitting in two further layers: the shared
`_evaluate_option()` counted eligibility by looking for grade rows literally
named `Test 1`..`Test 3`, and `course_workspace.html` rendered an
`eligibility.minimum_written_tests` key. Because the AI path emitted no
eligibility at all, option gating had in fact never worked for any other
course. Options now carry a general
`{requires_completed, from_components, message}`, and the old key is still read
so saved analyses keep working. Do not reintroduce a per-course branch; add a
corpus case instead.

Deleting it also exposed two defects in the deterministic fallback that the
branch had been masking: `_looks_like_grading_label()` rejected any label
starting with "the", killing "The average of best two written tests", while
accepting rule prose like "Students must obtain at least" as a component. Both
are fixed generally.

The eval itself can overfit too: the weight-transfer case originally demanded
`selection_rules` and failed a correct answer that had used `grading_options`
instead, and the multi-option case first failed because its expected component
list was short, not because the model was wrong. Check the mechanism is
represented, not that it took the shape you imagined.

The third instance was `underspecified`. Its scorer flagged *any* component
when it expected none, so it failed the best answer the app has ever given that
outline: four named assessments at **weight 0**, each noted "weighting to be
announced", an explicit ambiguity, and `confidence: low`. Nothing was
fabricated, and naming the assessments is more use to a student than a blank
page -- they fill the numbers in the week the instructor gives them. The
mechanism is *did it invent a weight*, so that is what the case now scores, via
`_weight_of`. It keeps its teeth: the pipeline's 25/25/20/30 are positive
weights and would still fail if `_scheme_is_uncorroborated` were removed.

The two paths give different right answers to that outline and both pass. Worth
remembering before "fixing" one to match the other.

The runner also applies `_scheme_is_uncorroborated` before scoring, because
every route does and the pipeline does it internally -- scoring the raw reply
would measure something no student is ever shown.

Run **2026-11-09**, after rule 18 (instructor / email / office hours) was
added: **15/16**, the single failure being `multi_option_eligibility` on
`gemini-3.5-flash-lite` with "selection_rules empty" -- the documented
model-dependent case. Re-run on its own three times it passed 3/3, including
once ON flash-lite, so the new rule cost nothing. That case is the canary for
prompt length, so check it specifically after adding a rule, and re-run it
before believing a failure.

**A long rule crowds out a short one.** Rule 17 was first written as a
paragraph explaining derived components, whole-course requirements and what it
did *not* restrict. `multi_option_eligibility` then failed on flash-lite with
"selection_rules empty" -- rule 10 was still there and still correct, and the
model stopped obeying it. Two shorter rewrites still failed; three sentences
passed. On a small model, prompt length is a variable in its own right. Run the
corpus after adding a rule even when the rule looks obviously safe.

Prompts are the weak point, not the model. On a real Carleton
outline, flash got all four weights right but dropped a `max of 11.5%` cap the
prompt never asked for, and flattened a "qualifies for second marking scheme"
threshold into a hard `component_minimum`. Fix prompts before spending money on
Pro-tier models.

## UI

`static/nexora-app.css` + `templates/app_base.html` are the shared shell. A page
extends `app_base.html` and sets `{% set nav_active = '<endpoint>' %}`.
Page-specific CSS belongs in that page's `{% block head %}`, never in the shared
sheet.

Two pages deliberately do not extend it. `study_room.html` is a full-bleed WebGL
stage with no scroll, so it links the shared sheet for tokens and rebuilds only
the floating chrome. `course_workspace.html` has ~230 class names and 400 lines
of JavaScript reaching into them; its palette was remapped in place rather than
rewritten, because re-deriving every grid template there risks grade
intelligence for a purely visual change.

**The rail's LINKS are `_railnav.html`, once, and all three pages include it.**
That exemption turned into drift: both of those pages hand-wrote their own rail,
the workspace had lost Study plan, Canvas and Feedback, the study room had lost
Canvas and Feedback, and both called the grade calculator "Grades". A student
who clicked into a course could not reach the planner without going back to the
dashboard first. Reported as "the sidebar doesn't show everything". The include
carries no container, brand or CSS -- each page keeps its own `<nav>` and its
own styling, and only the list is shared. `rail_extra` is the trailing item the
workspace uses for the course it is on. Add a rail item in one place.

**A week is when a course happened; it does not say what a thing IS.** The
Lectures tab was reported as *"so many types recordings, then labs, then
lectures again which arent lectures like theres SO much useless stuff"*.

Run against the published `classify.js` itself, with a module of "Week 1":

| Title | Filed as |
|---|---|
| Piazza | **lecture** |
| Welcome! | **lecture** |
| Grades FAQ | **lecture** |
| Academic Integrity Policy | **lecture** |
| Java Install Guide | **lecture** |
| Zoom link for help sessions | **lecture** |

`LECTURE_NUMBERED` was tested against the item's text **plus its module name**,
and `"Week 1"` matches `week\s*\d+` -- so every item a course filed under a
week-numbered module became a lecture. The existing 32-case corpus never caught
it because every one of its junk titles happened to carry a `NOT_THE_MATERIAL`
word; "Piazza" and "Welcome!" carry nothing at all. Labs were the other half:
there is no lab rule, so "Lab 3" and "Tutorial 7" fell through to `page`.

Both halves are fixed, and **the server half is the one that matters today**:
`_material_section` re-sections the tab from the title, so the rows already in
the database are fixed without an extension release. Same reasoning as
`file_ext` and the deadline dates -- a classifier change only helps what is
scraped after it ships, and the store is still on 3.5.1.

**The section is decided on a POSITIVE signal, and the default is `other`.**
Never a blacklist of junk words: a list of things to exclude is endless and
wrong the first time a course invents a new kind of link, while a list of
things that mean "this is a lecture" is short. Anything unrecognised lands
under "Other course material", still on the page and still one click away --
this can only ever MOVE a row, never hide one.

A module may still vouch for an item, but only one that names the MATERIAL
("Lectures", "Course material") **and** only for an item that is itself
numbered or a real file. Left to vouch alone it has the same fault as the week
module, just rarer: a course keeping everything in one "Course material" folder
would empty that folder straight back into the Lectures list. A bare link with
neither a number nor a file behind it is the one shape that is never a lecture.

The stat beside the tab counts what the tab SHOWS. Left as the raw bucket it
read 21 above a list of four -- the "37 courses in the extension, 11 on the
dashboard" bug, one screen down.

**`_flatten_thin_groups` drops a sub-heading that is not organising anything.**
A week holds one lecture, so four lectures rendered as "Week 1 (1)", "Week 2
(1)", "Week 3 (1)", "Week 4 (1)" -- more heading than content, with the week
already in every title. The test is whether the grouping pays for itself: more
groups than half the items means the average group holds fewer than two. The
heading then moves onto the row, where it still says which week without
claiming to be structure. Same complaint `_organise_course_items` exists to
answer, arriving by a different road.

**`classify-check.html` cache-busts its own script tag.** A plain
`src="classify.js"` is served from the browser's HTTP cache, so after editing
the classifier the page re-ran the OLD file and reported six failures that were
already fixed on disk -- which reads exactly like the fix not working.

**A recording is not a lecture with a different word on it.** Reported from a
real ELEC2501B workspace: "Lecture_3" sat directly above "Lecture 3 Recording",
as did Lecture 4, Lecture 05 and both parts of Lecture 06 -- eighteen rows
alternating between the thing you read and the thing you watch. The extension
classifies both as `lecture` and they carry the same breadcrumb, so nothing
downstream could tell them apart. `_split_recordings` divides them and the page
renders "Lecture recordings" as its own heading **below** the slides, which are
what a student opens first.

It is a server-side split on purpose. A new `content_type` from the extension
would need a Web Store release and would leave every row already imported mixed
up for ever -- the same trap as the deadline dates and the lecture links.

`_is_lecture_recording` is deliberately narrow. A video or audio **file
extension** is the half that cannot be wrong: a video sitting in the lecture
list is the recording whatever it is called. The word **"video" is not
matched**, because it is a topic as often as it is a format -- "Lecture 5:
Video Transmission" is a slide deck -- and misfiling a deck buys nothing, since
a real video lecture carries a video file. The stat beside the tab still counts
both: splitting the LIST must not quietly halve the NUMBER next to it.

**One group under a heading that names the section repeats itself.** The first
version rendered "Lecture recordings (5)" directly above the breadcrumb group
"Lectures (5)" -- the same noise the breadcrumb grouping below exists to
remove. The inner heading is shown only when there is more than one group.

**Material is grouped on the TOP of the breadcrumb, not all of it.**
`_organise_course_items` -- Brightspace nests "Lectures › Topic 04 › ..." and
`groupby('module_name')` made a heading per topic: thirteen headings over
twenty-two lectures on a real course, most holding one item, each one repeating
the title directly underneath. The topic becomes a label on the row, where it
reads as context rather than structure. `_natural_key` sorts Topic 2 before
Topic 10, `_strip_course_prefix` drops the "SYSC2004 - " every row repeated on
the one page that can only be about that course, and inside a topic the lecture
itself leads its own code samples.

**A CSS id selector immediately after `{` is a Jinja comment.**
`@media (max-width:900px){#tourRing{...}}` contains `{#`, which opens a comment
that swallows the template as far as the next `#}` -- in this case several
hundred lines away, reported as an unrelated "unknown tag 'endfor'". Put a
space after the brace.

Selectors in the shared sheet use `:where()` so page rules can override them. A
chain of `:not()` raises specificity and silently out-ranks the page — that is
why the grade calculator's readonly field once rendered as a white browser box.

**A class that sets `display` out-ranks `[hidden]`.** `#courseState` shipped as
`class="note meta show" hidden`, and `.meta.show{display:block}` beat the
attribute, so an empty bordered box sat under the course picker for ever. The
element is toggled with `el.hidden` while its sibling `#analysisMeta` uses the
class, so both mechanisms have to keep working: the id rule carries the display
and `#courseState[hidden]` out-ranks it. When an element is toggled with
`el.hidden`, never give it a class that sets `display`.

**Two empty states on one screen read as two broken things.** The calculator
opened with a result panel showing "—" above the component list's own "No
assessments yet". The result panel is hidden until there is something to report.

The palette is a single neutral ramp. Cards must be visibly lighter than the page
behind them; the first pass sat everything within nine points of black and had to
be lifted wholesale.

## One definition of what term a course is in

`_term_meta`, `_term_label`, `_term_sort_key` and `_current_term_label` are
module-level. `_term_meta` was a closure inside `home()`, so the grade
calculator listed every course a student had ever taken in one flat dropdown —
thirty-three rows by third year, with no way to find this semester's. The picker
renders `<optgroup>`s now, newest term first with the current term promoted to
the top, and the term is the group heading rather than a suffix on every row.

Two screens grouping courses by different rules is the same class of bug as two
screens disagreeing about a grade. Keep one definition.

## Trying a mark without being stuck with it

`POST /api/course/<code>/what-if`, and "What if I get…?" on the grade
calculator. Every mark box on that page autosaves -- deliberately, so nobody
loses a mark to a forgotten button -- and the cost was that **there was no way
to ask a question.** A student wondering what 62 on the final would do had to
type 62, read the answer, and remember to clear it. If they did not, Nexora
went on reporting a grade built on work they have not done: on the dashboard
card, in the study planner and in Ask as well as here, for the rest of term.

**The feature is the restraint.** Same engine, same rules, nothing persisted.
`_compute_official_result(..., hypothetical=overrides)` is the only addition
to the engine -- two lines that swap the rows -- so a hypothetical figure and
the real one above it cannot be produced by two different rules, and the
DISPLAY goes through `window.NexoraStanding` for the same reason.
`test_a_what_if_that_changes_nothing_matches_the_real_result` pins it from
outside: override a mark with the value it already has and the whole payload
must be identical.

**The obvious implementation is the one that cannot be used.** Setting
`row.score`, computing, and rolling back looks correct and is a write:
`_compute_official_result` runs several queries and **every one of them
autoflushes**, so the mutated persistent row reaches the database long before
any rollback. `_hypothetical_rows` builds transient `GradeEntry` copies that
are never added to a session.

**And the behavioural test for that pinned nothing.** `test_a_what_if_writes_
nothing_at_all` passed against a deliberately-wrong mutating version, because
the Flask test client tears its session down with a rollback -- so the suite
was undoing the very defect it was meant to catch.
`test_a_what_if_leaves_nothing_for_a_later_commit_to_write` calls the engine
inside an app context and then commits, and `test_the_copies_are_never_
attached_to_a_session` pins the mechanism directly. Both were confirmed red
against the mutating version before the real one went back. The identity-only
dedupe key again: a test that passes either way pins nothing.

**An overridden row stops being LMS-owned.** `_component_records` reads a
`brightspace`/`canvas` row's figure from `SyncedGrade` rather than from
`score`, so without clearing `source` the breakdown would answer from the real
mark while the options answered from the imagined one -- two numbers for one
student, by a new road. An untouched row keeps its owner.

**A mark Nexora cannot read is an ERROR, never a dropped one.** The whole
value of the panel is that the figure answers the question that was asked, and
a silently ignored input gives the right answer to a different one. The
message names the assessment, in **the student's own words** -- the match key
is lowercased and stripped of punctuation so "Final Exam" finds "final exam",
but "Assuming final exam 62/100" reads as Nexora having matched something
else, on the one line whose whole job is proving that it did not.

**"I did not write it" and "it is not marked yet" are different questions,
and the panel has to be able to ask both.** An empty box means *suppose this
were not marked*; only `missed` opens a missed-assessment scheme, which is the
ELEC2501B rule one section over, asked before the exam rather than after it.
The server took `missed` from the first commit and nothing reached it, which
is dead code -- the row carries an "I miss this" toggle now, it clears and
disables the boxes beside it because a number would contradict it, and the
sentence says **"not written at all"** rather than "not marked".
`_evaluate_pass_rules`' distinction, said out loud.

No `ai_limit` and no `requires_active`: no model runs and nothing is written,
so an expired account keeps reading what it already has. POST because it
carries a body, and GET is refused.

Two things found by driving it rather than reading it:

- **the assumed line was lowercased**, as above.
- **a blank "out of" is not an answer.** It means "out of whatever it is
  already", which is what the placeholder says; sending the placeholder as a
  value would make every untouched denominator a deliberate choice. The boxes
  are also never pre-filled, for the same reason -- a prefilled value is sent
  on every run, and "I only changed the final" would quietly be a whole new
  sheet.

## The mark a course is aimed at

`CourseTarget`, `_course_target`, and `_compute_official_result(target=None)`.
That function has always taken a target and computed `needed_average` and
`required_final` from it -- and it **defaulted to 50**, so every screen except
the one box on the grade calculator answered "what do I need to PASS". A
student holding a B+ was getting the right answer to a question they had not
asked. Measured on a real seeded course: 17.17% needed on the final to pass,
87.17% to reach the 85 the student actually wants. One of those is advice.

`target=None` now means "whatever this course is aimed at", resolved **inside
the function** rather than at the four call sites, so the dashboard card, the
planner and Ask all honour it and cannot drift apart -- the `_term_meta` and
`_student_course_colours` rule. A caller with a target of its own (the
calculator's box, a question naming a mark) still passes it and is unaffected.

**Its own table, not a column on `CourseOutlineProfile`.** The profile is
Nexora's reading of the outline and is rewritten whenever the outline is
re-analysed; this is the student's own decision and has to outlive that. Same
reasoning as `CourseColour`, and `create_all()` handles a new table, so it
needs no `ensure_schema_columns` entry -- verified by building an old-shaped
database and importing `app` against it, not by reading the rule.

**The percentage is stored; the letter is only how it was CHOSEN.** A letter
is resolved once, against the student's OWN scale -- a university whose A
starts at 80 must not have its students aimed at someone else's 85. Storing
the letter alone would re-resolve it later, so editing the scale would move
every target the student had set without them touching one.

Three things it must never do, and each has a test:

- **A target cannot move PASS/FAIL.** `official_status` is decided by the pass
  rules and the official grade; the target only feeds what is still needed.
  Aiming at an A must never restate a passed course as failed -- that is the
  worst thing this app can do to someone, and it would arrive through a box
  someone typed a number into.
- **A target nobody set is not a goal.** `_course_target` falls back to a bare
  pass, and `saved` is what separates that from an answer. Nothing may quote
  the fallback back as "your target" (`asked_about` stays empty) or spend
  study hours on it. The `grading_scale_configured` distinction.
- **An unreachable target is said plainly.** "You need 158.33% on the final
  exam" was reported as the page being broken.

### One event per posted mark, and what it changed

`_announce_posted_marks` / `_mark_consequence`, fired from
`_apply_synced_grades` and only on the sync path. "Lab 9: 19/20" is something
the student can already read in Brightspace; what it did to the final they
have still to sit is the part only Nexora knows.

**Keyed on the mark's VALUE, not its identity.** `AcademicUpdate` reached
2,581,147 rows and 96% of the database by writing one per item per sync, and a
grade book is re-read on every sync, so identity alone would have been the
same failure one table over -- but identity alone also **silences a regrade**,
which is real news. `grade:<course>:<component>:<score>/<max>` says nothing on
a re-sync and says it once when a mark is corrected, so the table grows with
distinct marks rather than with sync count. The `source_hash` rule. Both
halves were confirmed by weakening the key to identity-only and watching the
two regrade tests fail while the dedupe test still passed; a test that passes
either way pins nothing.

The consequence sentence is computed ONCE per course and shared by every event
in the batch. That is **not** the "two rows per lecture" bug: each row there
was the same item announced twice, and each row here is a different
assessment.

- **Only the sync path announces.** `announce_marks` defaults to False, so
  mapping an item by hand is silent -- the student is looking straight at it.
  The `/api/sync/auto` split between asking and doing.
- **A conflict is not a posting.** A typed mark is left exactly as it was, so
  nothing changed and there is nothing to report. An event saying a mark
  arrived, beside a sheet still showing the student's own, would be the app
  disagreeing with itself.
- **The snapshot is taken after the commit**, because it re-reads
  `GradeEntry`, and a figure computed from uncommitted rows describes a state
  that may yet roll back. It is also wrapped: an outline shape this has never
  met must not fail a sync, because the marks landing is the job and the
  sentence about them is decoration beside it.

### What may pull a study hour

`_target_pressure`. `_at_risk_courses` answers "is this course failing", which
is the floor; this answers "is it going to miss what the student said they
wanted", which is what a plan is for -- a student holding a B+ and aiming at
an A- is not at risk and is still the course that needs the evening. A failing
rule still owns the note, because missing an A- is a disappointment and
failing is the course.

Three gates, none optional: only a target the student SET (or every course
with a confirmed outline would start pulling hours the moment this shipped,
reshaping a plan nobody asked to reshape), only while it is still REACHABLE
(revision cannot buy an arithmetically settled target, and a course that is
also failing is caught by `_at_risk_courses` anyway), and only on a gap worth
acting on.

## Marks arriving from the LMS, without overwriting the student's

`SyncedGrade`, `_import_grades`, `_apply_synced_grades`, and the panel on the
grade calculator. The extension sends the three D2L grades endpoints as they
came back and **every line that interprets them is on the server**, the rule
the Canvas path already follows -- so the category arithmetic and the mapping
tiers can be corrected for every student on the next page load rather than
waiting on a Web Store review.

It is a second table rather than more columns on `GradeEntry` because the
mapping is **many-to-one**: an outline says "Labs 6%" and Brightspace has Lab
1 to Lab 12. Keeping the raw rows is what makes the three hard parts possible
at all -- a conflict can be SHOWN rather than settled by whoever wrote last, a
mapping the student confirmed survives the next sync, and the two sources'
weights can be compared without either overwriting the other.

**`GradeEntry.source` decides who may write a row**, and the four values are
four different facts:

| | |
|---|---|
| `''` | typed, or old enough that nobody recorded it |
| `'manual'` | the student was shown a conflict and chose their own mark |
| `'brightspace'` / `'canvas'` | the LMS owns it and may rewrite it |

A typed mark **with a score in it** is a conflict: recorded, surfaced with
both numbers side by side, and left exactly as it was. A typed row with no
score is filled, because there is nothing there to overwrite -- and that is
the common case, since a scheme is usually confirmed before a single mark
exists. `'manual'` is the student having been ASKED and having said no, which
is why they are not asked again; `_evaluate_pass_rules` once more, where
"nobody recorded it" and "they declined" must not share an answer.

**`notes` was carrying Canvas's join key** and no longer does. It is a
255-character field the student reads and edits on their own grade sheet: a
student who cleared the note detached the row from Canvas for ever, and until
then they were reading `canvas:5512` where a sentence belongs. `lms_uid` is
the key now.

Phase B migrated the legacy value onto `lms_uid` on contact. Since the Canvas
rewire that row is **removed** instead, by `_canvas_clear_legacy_rows`, because
it is one of the per-assignment rows that now double-count -- migrating its key
would keep its weight. `notes` holding one of Nexora's own uids is itself the
provenance record, which is how a blank `source` on such a row is read as "too
old to have recorded it" rather than as "typed"; `manual` is still excluded,
and there is a test for that on both the `lms_uid` and the `notes` road, since
the `notes` lookup is the wider net.

**Only the two routes where the student just said so may clear a mark.**
Declining an item releases the row it fed -- safe, because the row is one
Nexora wrote, so this is undoing our own edit. The periodic sync must never do
it: `myGradeValues` can fail while `grades/` succeeds, and the extension
deliberately still sends the definitions, so a sync that cleared on absence
would erase a whole course of marks on one bad request. "Nothing arrived" and
"it is not mine any more" are different facts.

### The weight arithmetic, and the audit line that was wrong

Item `Weight` is **category-relative**. SYSC2004A's "Lab 1" reads 8.333 and is
worth 0.5% of the course.

    course weight = category.Weight x (item.Weight / item weights in that category)

`docs/BRIGHTSPACE_GRADES_AUDIT_V1.md` wrote that divisor as **100**, which is
true only of the course it generalised from. Driving the API again found
ECOR1032B's "Pre-lab Quizzes" weighted 10 holding ten items each weighted
**1** -- dividing by 100 makes every quiz 0.1%, and the sanity gate the audit
proposed would have discarded a course whose weights are perfectly clear.
Normalising by the real sum is right whatever the sum is: ECOR1032B's 26 items
then derive to exactly **100.00**, against 102 before.

`WeightedDenominator` on the grade values looks like a shortcut and is not the
course weight -- 11.111 for a 1% quiz (100/9, its share of the category *after*
the drop), summing to 367 across the course.

A category with `Weight: null` is a points-based grade book and states no
percentage at all. **It records no weight rather than inventing one**, because
the only thing a derived weight is ever used for is deciding whether to tell
the student the two sources disagree, and a made-up number there has Nexora
arguing with an outline on evidence it does not have. The outline is what the
calculator uses, always.

**The disagreement flag is gated on Brightspace agreeing with itself.** Only 8
of 28 real courses total within five points of 100; on the other twenty a flag
would cry wolf on three courses in four until the student stopped reading any
of them.

### Mapping, in four tiers

- **id** -- `AssociatedTool.ToolItemId` is the same id Nexora already holds
  inside the link it scraped: the grade item "Lab 9" carries 304803 and the
  deadline links to `folder_submit_files.d2l?db=304803`. Confirmed for quizzes
  too (`ToolItemId` 179412 == that quiz's `QuizId`), which are the larger half
  -- 20 of 22 tool-bearing items in one course resolve to a real id. Half of
  all items (278/556) carry one. What the id settles is which piece of WORK
  the mark is, not which component it counts toward; the component is still a
  name question, but the deadline's title is usually cleaner than the grade
  item's, and the task is what Phase C will name.
- **name** -- `_assessment_stem`, reused rather than given a second opinion.
  Three tries inside this one tier; see "Which component a grade item's NAME
  says it belongs to" below, which is where most courses are decided.
- **category** -- the Brightspace category, which is how "Labs 6%" meets Lab 1
  through Lab 12.
- **a model**, for what the string rules refused, and only applied where it
  was sure -- see "A model proposes the rest" below.
- **the student**, once. `_STUDENT_DECIDED_MAP` is what the sync leaves alone,
  and it includes "not part of my scheme": the first version preserved only a
  component they picked, so declining an item was undone by the very next sync
  -- the `sync_state='dismissed'` rule, found by the test rather than by
  reading.

Aggregation used to be **points over points**, on the reasoning that
percentages differ the moment one lab is out of 15. That reasoning is
backwards and it was wrong for two years: if the category says three labs are
equally weighted, a lab out of 50 counting five times a lab out of 10 is the
bug, not the fix. `_aggregate_component` is the single place it happens now,
and it chooses between two rules by reading the gradebook rather than assuming
one:

- **Parts of ONE assessment use the total.** `_split_total_from_parts`. A
  midterm arrives as `Mid_MCQ 57/60`, `Mid_Last_Question 30/30` and
  `Midterm_Total 87/90`; adding all three gave 174/180, which is 96.67% --
  the right answer by accident, from the same marks counted twice. It stops
  being right the moment a part has not been marked while the total has, and
  then the parts alone read 100%.

  The signal is **arithmetic, never a name** -- a course calls these whatever
  it likes -- and the whole difficulty is that **three ordinary labs out of
  25, 35 and 60 are arithmetically identical to a total and its two parts.**
  Reading those three as a total deletes two real marks and reports the
  third, so the sum match is a precondition and never the decision. Three
  conditions, all required:

  1. one item's maximum equals the sum of the others', with at least two
     others -- the shape;
  2. **no other item carries a weight of its own.** A part of one assessment
     is weighted 0 or null, because the total is what carries the category's
     weight; three quizzes the gradebook prices individually are three
     quizzes. This is the condition that holds in a weighted gradebook, and
     `priced_instances_are_never_read_as_a_total` is three quizzes whose
     marks AND maxima both add up by coincidence, where it is the only thing
     left standing between the student and a lost mark;
  3. **the marks agree too** -- either the total is marked while a part is
     not (the shape that made this necessary), or everything is marked and
     the parts sum to the total. A points-based category states no weight at
     all, so condition 2 cannot see it; what settles it there is that real
     parts add up to their own total and unrelated labs do not
     (`an_unpriced_category_is_not_read_as_parts_of_one`).

  Each of 2 and 3 was confirmed load-bearing by disabling it and watching its
  corpus case fail. The breakdown still SAYS which item it treated as a
  total, because a reading this delicate must be visible.
- **Separate instances average their PERCENTAGES.** 80%, 50% and 100% is
  76.67%; points over points reports 85%, which is those same three marks
  weighted by how big each quiz happened to be.

  **And the average is UNWEIGHTED, even where the gradebook prices the
  instances differently.** This looks like an improvement waiting to be made
  and it is the wrong direction: these items are mapped onto a component the
  OUTLINE states, and the outline says "Quizzes 20%" without saying how the
  quizzes divide that 20 between themselves. Brightspace's item weight is
  Brightspace's scheme. The only thing Nexora uses a derived weight for is
  deciding whether to tell the student the two sources disagree -- so letting
  it shape the figure is the disagreement rather than a reading of it. Built,
  measured as dead code, and backed out deliberately; `_item_record` carries
  `weight` for condition 2 above and for nothing else.

Points over points survives only inside a single assessment, where it is the
only meaning there is.

**An average is stored out of 100**, because it has no "out of" of its own.
Never out of the component's weight -- see the rule below.

**A zero with no grade released is PENDING, not a mark.** `_grade_is_released`.
Brightspace creates the value row with the grade item, so a final nobody has
sat reads `0 / 25` and a midterm in three weeks reads `0 / 60`. This single
defect produced every wrong figure in the December report: a student perfect
on everything written was shown **42.75%** against a real 91.7%, with "you
need -0.45% on the final" under it. What separates a placeholder from a real
zero is the **displayed** grade -- the LMS writes one when it has marked
something -- and that is the only signal in the payload that does.

The counter-case matters more than the case: **a zero the instructor entered
still counts.** Leaving a missed assignment out overstates a grade, and a
student who skipped one has to see it. So a zero with `0 / 35` displayed is a
mark, and only a bare zero is a placeholder. Because Nexora is reading a
convention rather than a fact at that point, `_grade_needs_confirming` lists
it for the student: "not counted, because the mark has not been released".

A `NumberOfLowestToDrop` rule (set on 12 of the categories measured) is
applied **only once every instance is marked**: dropping the lowest of the
three labs that have happened, out of twelve, flatters a grade the student is
about to be judged on. That gate used to be defeated by the rule above --
Assignment 5's unmarked `0 / 35` counted as an instance, so all six were "in"
and the drop fired a month early. One general rule fixing another is the shape
to aim for.

A `PassFail` or `Text` item never becomes a percentage -- `DisplayedGrade` is
what there is, the same way an unmarked row is not a zero. An item Brightspace
excludes from its own calculation is not averaged in, because that one is a
boolean rather than a number and so does not rest on the arithmetic that is
often broken -- but a student who maps it by hand outranks that, since the
outline decides what counts and they have read it.

### Which component a grade item's NAME says it belongs to

Four tiers decide where a mark goes -- id, name, category, the student -- and
the NAME tier is the one that carries most courses, because only half of all
items carry a tool id and most categories are unweighted. One shadow run
against real courses showed it refusing marks it should have taken: the
figures were right and the mapping was not.

| Reported as "not covered" | The outline states | What the name tier could not see |
|---|---|---|
| `FinalExam` (MATH1104F) | Final Exam | the case boundary |
| `Midterm_Total` (SYSC2310) | a Midterm | the roll-up's own extra word |
| `Lab 1 Assignment` (BIOL1103) | labs | a word AFTER the family |
| `Assignment 1`..`12` (ECOR1034B) | assignments | words BEFORE the family |
| `Mid_MCQ`, `PA Quiz 1` | a Midterm, Tutorial Practices | nothing a string rule can see |

**The report's own wording sent the first diagnosis the wrong way.** It said
"now flagged as not covered", which is a claim about a CHANGE that
`shadow_grades.py` never checked -- and neither engine re-maps, because
`mapped_to` is written at sync time. So mapping gaps weeks old read as a
regression the new engine had introduced. It says "under EITHER engine" now,
and the diff is computed rather than asserted.

**The second diagnosis was wrong too, and probing is what caught it.**
`Lab 1 Assignment` against a component called `Labs` already matched, and so
did `Assignment 1` against `Assignments` -- so if those were the component
names the name tier was fine and the bug was elsewhere. What settles it is
that `Lab Introduction Quiz` *also* matches `Labs`, and the report lists it as
NOT covered: the component cannot be called Labs. Measure before diagnosing,
and a pair of names is a measurement.

`_match_assessment` is three tries, strongest first, and the order is the
whole safety argument -- a name that matches outright is never reinterpreted,
and each looser rule only sees what the stricter ones refused:

- **`_split_camel`, inside `_assessment_stem`.** `FinalExam` is two words.
  Acronyms survive, because the split is before a capital that STARTS a word:
  `MCQ` stays one token and `MCQTest` becomes two.
- **`_drop_aggregate_word`.** A trailing `total`/`overall`/`combined` comes
  off, so `Midterm_Total` reaches a component called `Midterm Exam` -- a
  prefix test agrees on the first token and refuses on the second. Safe
  because it only decides WHICH component; whether the roll-up is then used
  as the total with its parts left out is `_split_total_from_parts`, which
  decides on arithmetic, since three ordinary labs are indistinguishable from
  a total and its parts by name.
- **`_belongs_to_family`.** A NUMBERED item joins the family its number
  belongs to.

**The number is the entire discriminator, and nothing else could be.**
`Lab 1 Assignment` is a lab and `Lab Introduction Quiz` is not; both begin
with the same word and both carry a word after it. A grade book numbers the
instances of a group and does not number the one-off sitting beside them, so
`_instance_head` is whatever stands before the FIRST number -- the first,
because "Assignment 6 (Midterm 2 Practice)" is the sixth assignment and not
the second midterm.

**The head must sit at one END of the component's name, never inside it.**
Both ends are real -- the grade book names the instance after the group
(`Lab 1 Assignment` under `Lab Reports`) and an outline names the group more
fully than the grade book does (`Assignment 1` under `Mastering Engineering
Assignments`). Anywhere-inside is one step away and is the bug this whole
area exists to prevent: "lab" sits in the middle of "pre lab quizzes", the
longer component name is tried first, and every lab would be filed under the
quizzes -- the `Labs 16/16` report facing the other way, and worse, because
the labs here were 100% and the quiz was 20%.

`_frozen_stem` exists because of this. `_outline_date_uid` is the only place
a stem reaches the database and its whole job is stability: it is what stops a
date the student deleted from coming back on the next page load. Improving the
matcher would have changed every uid with a camelCase title in it and silently
un-dismissed those entries, so the STORED key is frozen at the pre-split
behaviour. Never route a stored key through the matcher's normaliser again.

### A model proposes the rest, and only the student's yes applies it

`_model_maps_gradebook_items` / `_propose_grade_mappings` /
`POST /api/course/<code>/synced-grades/propose`. `Mid_MCQ` is the midterm and
`PA Quiz 1` is Tutorial Practices, and no string rule can know either without
also reaching things it must not reach -- "mid" is a prefix of "midterm" the
way "lab" is a prefix of "label", which is the match this file already refuses
by name.

So it is asked of a fast model, and **the model may only ever choose from the
list the SERVER built**: numbered components in, a NUMBER back, the
`_model_confirms_the_outline` and `_resolve_known_course` rule. A component it
invents has nothing to travel on, an index outside the range is refused rather
than clamped -- the nearest component is not a reading of anything -- and every
way the call can fail leaves the item exactly as the string tiers left it, so
a self-hosted install with no key behaves as before.

**`sure` is the licence to APPLY, and it is the whole feature.** This is only
reached for items three stated rules have already refused, so the model is
reasoning rather than matching. Sure means the mapping is written; anything
less is stored in `suggested_to` and rendered with a sentence and a **Yes**
button, and the component's figure does not move until that is pressed.
`mapped_to` and `suggested_to` are two columns because they are two facts --
the `_evaluate_pass_rules` split, where "this is where it goes" and "this is
where it might go" must not share an answer.

**The select is not pre-selected to the proposal.** A prefilled value is sent
on every run, which would make a guess nobody read into a choice the student
made -- the what-if panel's blank "out of" lesson.

**Asked once, whatever the answer.** `nofit` records that a model looked and
nothing on the scheme fit, so a course whose one stray item is a safety
training quiz stops costing a Gemini call every time its grades are opened.
`unasked` on the panel is what the page tests before asking at all -- the
`/api/sync/auto` split, where the flag decides whether to ask and the endpoint
decides whether to do.

**`ai_limit` is on the propose route and deliberately NOT on the sync.**
CLAUDE.md's rule is that the question is not "does this call Gemini" but "can
anything it calls reach Gemini", so putting the model inside `_import_grades`
would have made `/api/sync/grades` an AI route -- and a first sync imports
every course a student has ever taken, so that is a model call per course on
the one path that must not be slow. On the propose route the student is
present, there is one course on screen, and a proposal they have to answer is
worth the wait.

**A model's answer survives a sync; a student's survives everything.**
`_map_survives_a_sync` keeps `model`, `unsure` and `nofit` across the next
import, because the string tiers would answer "none" again and wipe an answer
that had just been bought. But only while the component it named still exists:
a re-analysed outline can rename or drop one, and a proposal pointing at a
component that has gone is worse than none, since the string tiers now have a
different answer and would never get to give it. `_MODEL_DECIDED_MAP` is
separate from `_STUDENT_DECIDED_MAP` for exactly that reason -- the student's
answer is final and a model's is provisional.

Measured live against the real key on a seeded SYSC2310: the four string tiers
placed `Lab 1/2 Assignment`, `Midterm_Total` and `FinalExam`; the model placed
`Mid_MCQ` and `Mid_Last_Question` on the Midterm and `PA Quiz 1`-`5` on
Tutorial Practices; the plagiarism quiz and the safety-training quiz came back
`nofit`. The midterm then read **48/60, 80%** -- the total, with its parts not
added to it.

`tests/corpus/item_naming.py` holds every reported shape plus the two
counter-cases, and all five rules were confirmed load-bearing by disabling
each in turn and watching exactly its own case go red. Two of those cases
passed either way at first: one leaned on a category called "Final" that
matched "Final Exam" without the case split, and three others seeded
`item_uid` in a shape the sync never produces, so the sync tests were
asserting that an untouched row was untouched. A case that passes either way
pins nothing.

### A numbered item belongs to the same-numbered component, or to a family

Reported from a production `--plan` run. MATH1005B publishes **"Test 1 (out of
30)", "Test 2 (out of 30)" and "Test 3 (out of 25)"** and all three were
filed under **Test 1** -- two of those marks belonged to a different
assessment, and the three carry different maxima, so the wrong one is not even
arithmetically harmless.

**The cause is a rule this file already documents as deliberate.**
`_stem_tail` strips numbers so that "Unit 2 Test" can find a component called
"Unit tests". The price is that those three items stem to the *identical*
`test out of` -- the number gone and "(out of N)" left behind as words -- so
`_stems_match` answered every one of them with whichever component came
first. `_belongs_to_family` had the same hole from the other side:
`_assessment_stem("Lab 10")` is "lab", so **"Lab 1" reached a component
called "Lab 10"**.

So the number is checked BESIDE the name rather than inside it, and the strip
stays exactly as it was. `_numbers_agree(item, component)` gates all three
tiers -- not one, because the reported bug is decided by the FIRST tier, where
the stems are identical and the family rule is never reached:

- a component with **no index is a family or a group** -- "Tests", "Labs",
  "Tests 1-4" -- and any numbered instance may join it. That is what
  `_belongs_to_family` exists for and nothing about it changes.
- where both carry an index they must be the **same**. Lab 1 is not Lab 10,
  Assignment 1 is not Assignment 12, Midterm 1 is not Midterm 2.
- a numbered component and an **unnumbered item is a guess**: a bare
  "Midterm" against a scheme holding "Midterm 1" and "Midterm 2" could be
  either, so it stays uncovered and is listed. `_evaluate_pass_rules`' rule,
  where "cannot say" and "no" must not share an answer.

**`_item_index` and `_component_index` are deliberately asymmetric**, because
the two sides are asked different questions -- *which instance are you* and
*are you an instance at all*:

- the ITEM's is the **first** free-standing number, the convention
  `_instance_head` already follows: "Assignment 6 (Midterm 2 Practice)" is the
  sixth assignment, not the second midterm.
- the COMPONENT's is **exactly one number, standing last**. Both halves are
  load-bearing. "Tests 1-4" and "Best 3 of 4 Tests" are GROUPS whose numbers
  state a RULE, and reading one as an index leaves three marks in four with
  nowhere to go -- a component that silently never fills. A trailing number is
  not enough on its own, since "Best 3 of 4" ends in one too. And a number
  with words after it is a title: "Unit 3 Assignments" is the third unit's
  assignments, not assignment three.

Two numbers are removed before any of this is read, and both substitutions run
on the RAW string, before `_split_camel`, because the split breaks the pattern
into pieces it can no longer see whole:

- **a pricing parenthetical** (`_PRICED_PAREN`): "(out of 30)", "(5 marks)",
  "(20%)". The item side survives without it, since the first number is still
  the instance -- it is the COMPONENT side that needs it, because an outline
  transcribed as "Quiz 1 (out of 20)" carries two numbers, reads as a group,
  and a group takes every quiz. The reported bug arriving from the other side
  of the comparison.
- **a course code** (`_CODE_LIKE`): a deadline's own title reaches
  `_match_assessment` through the id tier and a university prints the code on
  it, so "SYSC2004A Lab 09" read as instance **2004**. Four digits exactly and
  at most one space, so "Test 100" keeps its number. This one was already
  wrong in `_instance_head` before the number rule existed -- that title
  reached no component at all -- so `_instance_head` reads a
  `_numberless_name` now too.

A bare **"Best 3 of 4" has never matched by name** and still does not: it
names no assessment, and connecting it to a test is `selection_rules` and
`source_group`'s job. The corpus case says so, because a reader would
otherwise take the case as a claim that it does.

Corpus cases N7-N10 are the end-to-end shapes. **The teeth check is why there
are unit tests beside them**: with all four corpus cases written and passing,
five of the eight rules could be switched off without a single red -- the
family-tier gate, the group-number guard, the final-token rule and both
substitutions. The corpus shapes are decided by the first tier before the
others are reached, so each rule underneath now has its own direct test in
`tests/test_item_mapping.py`. A rule nothing fails for is a rule nobody is
keeping.

### A better matcher only reaches rows synced after it, unless something goes back

`mapped_to` is written at SYNC time, so every rule in the two sections above
only ever helped what was scraped after it shipped -- the `file_ext` and
deadline-date trap, one table over. A mapping gap is **invisible**: an item
with nowhere to go is quietly left out of the component it belongs to, and
nothing says so beyond a line on a panel the student may never scroll to.

**The cheap road already existed and was not pinned.** `_import_grades`
recomputes the mapping for every row `_map_survives_a_sync` does not protect,
so a student who opens Brightspace again is repaired for free, with no script
and nothing for them to do. That has been true since the sync was written and
nothing tested it, which means a refactor was free to remove it;
`test_the_next_sync_repairs_a_row_the_old_matcher_could_not_place` is that
invariant written down.

`_remap_grade_items(user_id, course, write=False)` is for the student who does
not sync for a month, and `scripts/remap_grade_items.py --plan` / `--apply`
runs it over every course with a grade book -- which is **not** the same set as
every course with a policy, since a grade book is stored whether or not the
course has an outline and only the MAPPING needs one.

**It re-decides from the STORED row, not from a payload, and that is what
makes `release` safe here.** `_apply_synced_grades`' standing rule is that the
periodic sync must never clear a mark, because `myGradeValues` can fail while
the definitions succeed and "nothing arrived" is not "it is not mine any
more". Nothing arrives here: the rows are already on file, so an absence
cannot be a failed request. And a mapping that genuinely MOVED has to release
the component it left, or a stale figure sits under a component nothing feeds.

**`_map_survives_a_sync` is used verbatim rather than restated.** Two rules
for one question is how a sheet and a script come to disagree about where a
mark goes. So a student's answer survives (`student`, `skip`) and a model's
survives while the component it named still exists -- including an `unsure`
row, which is a QUESTION the student is looking at, and replacing it with an
answer would withdraw the question mid-sentence. The next matcher improvement
that needs to outrank a model proposal is a change to that function and to the
sync beside it, not a second rule here.

**`scheme: False` is stated, not inferred from the counts.** "Nothing to
repair" and "nothing Nexora CAN do" are different facts, and a caller left to
work it out from the numbers folds them together -- which reads as a clean
course on one whose marks have no scheme behind them at all. The
`_evaluate_pass_rules` split, in a report a person reads.

**The mapping decides where a mark is FILED; `_apply_synced_grades` still
decides whether it may be WRITTEN.** So "never touch a mark the student typed"
needed no new rule -- a `manual` row, or a blank-source row with a score in
it, is a conflict and is left exactly as it was. There is a test on each.

**A released row gives up its DENOMINATOR too.** Found by the re-map's own
test and it is older than the re-map: `release` cleared `score` and left
`max_score`, so a component nothing feeds rendered `/ 10` in the out-of box --
the pre-filled-denominator trap in the section below, by another road, where a
student typing 18 saves 18/10 for an assessment really out of 85. `None` was
already the representable state (`/api/course/<c>/grades` sends it as null),
and the two routes that already passed `release` get the fix as well.

Every rule above was confirmed load-bearing by disabling it and watching
exactly its own tests go red in `tests/test_grade_remap.py` -- and the first
pass found one that pinned nothing. **`test_a_plan_writes_nothing_at_all`
passed against a deliberately-WRITING plan**, because it planned in one app
context and committed in another: Flask-SQLAlchemy removes a session on
context teardown, and that rollback undid the very assignment the test
existed to catch. The suite was undoing the defect it was meant to find,
which is the `test_a_what_if_writes_nothing_at_all` lesson arriving one
feature over. It commits inside the plan's own session now, and asserts
`db.session.dirty` is empty, which pins the mechanism rather than its effect.

**`GRADE_RULES=legacy` rolls the MATCHER back too, and the script refuses to
`--apply` under it.** That is not obvious from the flag's name:
`_match_assessment` has a legacy branch, so under the rollback this
re-decides every row with the OLD matcher and writes those answers over the
new ones -- a regression, committed, on the one path whose whole purpose is
repair. And the rollback being set is exactly the state someone reaches for
this script in. Measured on a copy of the dev database: the legacy plan would
have taken **three** mappings off rows that have them, and left 23 items
uncovered against 20. `--plan` is still allowed, so the difference can be
measured.

`scripts/remap_grade_items.py` also answers **why a course has no scheme to
map onto**, because "74 of 90" is a number nobody can act on and the states
behind it want different things done: no outline document found, a document
nobody has analysed, or an analysis stating no components. `_why_no_scheme`
reads it off the same facts the app does.

**Confirmation is deliberately not one of those answers.**
`_component_catalogue` reads `input_components` whether or not the policy was
confirmed, so an unconfirmed analysis maps marks perfectly well -- what it
cannot do is report a GRADE, which is `_compute_official_result`'s own refusal
and is right. Guessing that confirmation was the blocker would have sent a fix
at the wrong thing entirely, so the count is reported beside the reasons
rather than folded into them.

What legacy loses is the **aggregate and family tiers**, not the case split:
`_assessment_stem` applies `_split_camel` whatever the flag says, so
`FinalExam` is placed either way and the first version of that test pinned
nothing. `Midterm_Total` is the shape that regresses.

### A weight is never a max score, anywhere

A component weighted 55 is not a component marked out of 55.
`course_workspace.html` pre-filled the "out of" box with the component's
weight whenever no mark had been entered, so a final worth 55% rendered
**0 / 55** and a midterm worth 20% rendered **0 / 20** -- in a box, beside a
slash, which is how a student reads a mark. The hint under it said so out
loud: "defaults to out of 20 to match this component's weight".

Worse than misleading, because the value was **filled** rather than a
placeholder: a student typing 18 saved `18/20` for a test that was really out
of 85, and the weight became a real maximum in the database. An unmarked
component has no maximum at all, so the box is empty and the student supplies
both halves of their own mark. Attendance keeps a default, because its "out
of" is a count of sessions the outline states.

### And a contribution is never a mark either

The same confusion one line lower. Under the mark boxes the calculator printed
`19.00 of 25 pts` for a midterm the student had entered as **38 / 50**. Those
are weight points -- percent x weight -- and the figure is worth showing; what
made it dangerous is that the rows above it teach the opposite reading:

| Component | Entered | Printed below |
|---|---|---|
| Assignments | 17 / 20 | `17.00 of 20 pts` -- the real mark, by coincidence |
| Labs | 12 / 15 | `12.00 of 15 pts` -- the real mark, by coincidence |
| **Midterm** | **38 / 50** | **`19.00 of 25 pts`** -- reads as a wrong mark |

A component marked out of its own weight is ordinary, so two rows in a normal
course match by accident. By the third the reading is trained, and the one row
where the weight and the maximum differ looks like Nexora recording the wrong
number -- on the page whose whole job is being right about marks.

**The fix is a word and a width, and the width is not decoration.** The span
shared a flex row with the weight box and "I missed this", which left it
**67 pixels -- about ten characters**. At that length it can only ever be a
bare pair of numbers, and a bare pair of numbers under two mark boxes is read
as a mark. `.contrib` takes a row of its own, and the line now says what was
entered and what the figure DOES:
`38/50 · adds 19.00 of 25 to your final grade`.

The arithmetic did not move, and a test pins that it did not. The grade
calculator is the only front end with this line -- the workspace asks the
server, and the public analyser has no mark boxes -- so for once this is one
place rather than three.

`el.refresh` reuses one span across marked, unmarked and missed, so the
explanation is cleared on every branch: a title left over from a mark the
student has since cleared describes a number that is no longer on the card.

### A component says what its figure rests on

`_component_breakdown` / `_how_this_was_calculated`, returned as
`component_rows` on every result. `_compute_official_result` had no
per-component output at all, so "How this was calculated" is new output rather
than a display change.

Each row carries `percent`, `pending`, `based_on` / `of`, `dropped`, the items
that fed it, and a sentence. **"90.6%" and "90.6%, the average of 3 marks, 1
still to be marked" are different claims, and only the second is honest while
an assessment is outstanding** -- a card reading "55.0 / 55.0, your average
across all 4" for a student who had written three of four tests is what
started this.

`low` and `high` ride along on the same record: where the component can still
FINISH, with 0 and 100 substituted for everything outstanding. They are what
every pass rule is answered against, below.

### A requirement is answered only when the answer is provable

`_rule_verdict(low, high, required)`. `_evaluate_pass_rules` has always been
tri-state and the whole section above is about the False direction -- a rule
Nexora could not evaluate must never fail a student. The other direction was
still open, and it is the one that was live:

**A lab requirement was reported SATISFIED for a student with no lab marks at
all.** Two separate causes, both general:

- `Pre-Lab Quiz` was mapped into the `Labs` component, because the stem test
  was plain containment and "lab" sits inside "pre lab quiz". `_stems_match`
  is a **prefix on a token boundary**, in either direction -- a gradebook
  names an instance after its group ("Assignment 3: Gate-level
  implementation"), and an outline names a group more fully than the gradebook
  does, so both directions are legitimate, but **a word in front changes the
  assessment**. Same family as a bare "final" matching "Final Lab Exam", same
  fix as `_stem_owns`.
- the rule's threshold was under a key the evaluator did not read, and
  `float(rule.get('minimum_percent') or 0)` turned that into **a minimum of
  0%** -- unfailable, and reported as met. `_rule_minimum` accepts every key
  the model has been seen to use and returns **None** otherwise, which leaves
  the rule visible and unenforced. A threshold Nexora cannot read is not a
  threshold of zero.

With those fixed the verdict itself is arithmetic: `True` only where the
requirement cannot fail whatever happens to the marks still outstanding,
`False` only where it can no longer be met, `None` the rest of the time, which
is most of a term. Three of twelve labs at 100% has not satisfied a 50% lab
requirement; it is on course to, and telling a student it is done is why they
stop working on it.

**It can still answer early, and that is the point of using bounds rather than
"is everything in".** BIOL 1103's lecture half is worksheets 10, unit tests 30
and the final 20: with the first two at full marks the half cannot finish
below 66.67%, so the 50% minimum is settled before the final is sat. Reporting
that as open would be the opposite error, and `test_an_unentered_mark_never_
fails_a_requirement` pins it against
`test_nothing_entered_leaves_every_requirement_open`.

### A gradebook item the scheme does not cover is flagged

`_uncovered_gradebook_items`. Counting one invents a scheme the outline does
not state; dropping one loses a mark the student earned. Nexora does neither
and says so instead -- and the silence is what let "Labs 16/16" happen, since
nobody was told the quiz had nowhere to go. An item the student has already
DECLINED is not listed again (`_STUDENT_DECIDED_MAP`): they were asked.

### The marks are already here; what is missing is what they are worth

`_import_grades` stores a `SyncedGrade` row whether or not the course has an
outline -- only the MAPPING onto the student's sheet needs one. So a student
whose whole gradebook has synced already has every mark on file, and the one
screen that rendered `_synced_grade_panel` was the grade calculator. The
course workspace's Grade Intelligence tab met them with "Course outline
required" and nothing else, which reads as Nexora having received nothing at
all for a course it holds ten marks for.

**What it must not do is answer the question it cannot answer.** The LMS's own
weights are not a scheme -- only 8 of 28 real courses total within five points
of 100 -- and "it records no weight rather than inventing one" is the rule one
section up. So the card lists what arrived, names what is still missing, and
says in a sentence that the weights come from the outline. A test reads the
block and fails if `course_weight` appears in it, because the temptation is a
one-line change: the field is right there on every item.

**It asks `/api/course/<c>/synced-grades` rather than assembling a second
view**, the `_student_course_colours` rule. Once there IS an outline the card
is gone, because the components below carry the same marks AND the weights
that make them mean something -- two lists of one student's marks on one tab
is the disagreement this whole file keeps paying for.

Three things found by driving it, each a defect of its own:

- **a placeholder `0 / 25` was printed as a mark.** Brightspace creates the
  value row with the grade item, so a final nobody has sat arrives that way;
  `_grade_is_released` has kept it out of the arithmetic since the December
  report, and the calculator's own list of what arrived went on printing
  `0/25` beside real marks, which teaches exactly the reading the arithmetic
  refuses. `markText` is the single definition now, on both sites that
  printed it.
- **`released` cannot answer for a PassFail row.** It is about points, and a
  PassFail has none that mean anything -- so an ungraded one is display-only
  with nothing to display, and counting it said the student had been assessed
  when they had not. `has_mark` is the one definition, on the server, and the
  card filters on it rather than on a second opinion assembled in the page:
  a stat and the list under it must count the same rows.
- **the heading claimed marks the course had not got.** On a course set up
  before term starts every row reads "not marked yet", under "Marks
  Brightspace has already posted".

**And every sentence in that panel said "Brightspace".** A Canvas student
reads all of them, including "Brightspace says something different" over their
own typed mark. `source_label` comes off the rows (`_grade_source_label`), so
it cannot drift from the source; two origins in one course claim neither.
It is on the panel rather than in the page because the weight-disagreement
sentence is built on the server, and a page that fixes its own headings while
the server's sentence does not is the same drift one layer down.

### Two suites, and neither is the design

`tests/golden/` holds the two real courses that came out wrong, with their real
outline text and real gradebook rows and the exact result a student must be
shown. `tests/corpus/` holds the PATTERNS behind them -- percentage averages,
parts and totals, placeholder zeroes against real ones, drops before and after
every instance is in, bonus, pass/fail items, excluded items, similar names,
alternative schemes complete and incomplete, weights that do not total 100,
three shapes that only LOOK like a total and its parts, and a requirement that
is open, met, lost, unreadable or unbound.

**A case earns its place by failing without the rule it is for.** Both of the
conditions that HARDEN `_split_total_from_parts` -- the weight test and the
corroboration test -- were disabled in turn, and the case written for each was
watched to go red. A case that passes either way pins nothing, which is the
lesson the identity-only dedupe key already taught one table over.

They share one loader and one set of checkers (`tests/gradecases.py`) **on
purpose**: a fix that passes a golden course and fails the pattern it belongs
to has special-cased the course. No rule in `app.py` may be written against
anything in `tests/golden/`.

### GRADE_RULES=legacy is a rollback, not a feature

There is no staging and no CI, and this engine decides whether a student is
told they are passing. `GRADE_RULES=legacy` on Render puts every rule above
back without a deploy. Everything it restores is a measured defect, so it is
never the right answer for long -- it is there so a surprise on live data costs
an environment variable rather than a revert.

`scripts/shadow_grades.py` is how the choice gets made with numbers: it
computes every real course's result under both settings and reports each one
that changes, with the reason. Run it against a **restored backup** -- importing
`app` runs `ensure_schema_columns()` and `grandfather_existing_accounts()`,
which write, exactly as a boot does, so the script cannot honestly claim to be
read-only all the way down. Everything after the import is, and on Postgres it
is enforced with `default_transaction_read_only`.

`tests/test_grade_rules_switch.py` drives one gradebook through both settings,
because a switch nobody tests is a switch that does not work at the moment it
is needed.

**Never read the final calculated grade.** 404 on 34 of 39 courses, and where
it answers it returned 0/110 for a course with marks in it.
`_compute_official_result` keeps computing it.

### Canvas takes the same road, and used to take its own

`_import_canvas_grades` wrote `GradeEntry` rows **directly**, matching only on
`lms_uid`. So everything in this section existed for Brightspace and for
Brightspace alone: no `SyncedGrade`, so no conflict could be recorded; no
mapping tiers, so nothing was ever many-to-one; no `_STUDENT_DECIDED_MAP`, so
a choice the student made was undone by the next page load; and no posted-mark
event, which is Phase C.

**And matching on `lms_uid` alone double-counted every weight.** Canvas
publishes one row per ASSIGNMENT, so a student whose outline says
"Assignments 20%" and "Final Exam 80%" ended up with those two components
**plus** A1, A2 and Final, each carrying weight of its own. Reproduced before
it was fixed: the scheme totalled **240 instead of 100**, and every figure
divided by it. Same family as the bonus-weight bug, arriving through the other
LMS -- more than one number for one student.

Canvas now calls `_import_grades(user, course, "canvas", rows)` and inherits
all of it. `_canvas_grade_rows` emits that function's own row shape, and the
category is the **assignment group**, which is how "Assignments 20%" meets A1
and A2. Three things the rewire needed:

- **A Canvas student may have no outline at all**, and `_import_grades` maps
  onto a catalogue of components rather than creating them.
  `_canvas_seed_components` seeds one row per assignment group -- but **never
  when an outline has components**, because the outline is what decides the
  scheme and seeding beside it is the double-count again. The first cut seeded
  only when the catalogue was EMPTY, which meant one hand-typed row blocked
  seeding entirely and left a Canvas student with no marks at all; the
  existing test passed because it only asserted the typed row survived. It
  seeds groups not already on the sheet.
- **The seeded rows carry `source=""`**, not `"canvas"`. A component is a
  scheme, not a mark, and `_import_grades` fills a scored row of its own
  accord -- labelling the empty component as Canvas-owned would be claiming a
  mark nobody has posted.
- **The rows the old path wrote are cleared first.**
  `_canvas_clear_legacy_rows` deletes `source="canvas"` rows whose `lms_uid`
  is in the incoming payload, so an existing Canvas student's per-assignment
  rows give way to the mapped ones. It runs BEFORE the catalogue is read, or
  the seeder would map onto what is about to be deleted, and it never touches
  `manual` -- the student's own corrections outlive the rewire.

### A mark you typed over a synced one is YOURS

`_LMS_OWNED_SOURCES` and `_same_mark`, in the `course_grades` POST. The hole
was open on both sides and nothing closed it: `source` stayed `brightspace` or
`canvas` after a hand edit, so the next sync saw a value it had not written
and put its own back **without asking**. Only the Brightspace conflict panel
could ever set `manual`, and it is reached from one place.

It was worse on Canvas, which has no conflict panel at all and refreshes when
the student opens a page -- so a typed correction there could not survive half
an hour, and nothing would ever have said so.

An edit that changes the MARK claims the row. Three distinctions it has to
keep, each pinned on both LMSs:

- **A rename or a weight edit is bookkeeping, not a mark.** The grade sheet
  autosaves, so a rule that fired on any touch would detach every synced row
  from its LMS the first time the page was opened.
- **Clearing a mark claims it too.** "I did not get that" is a statement about
  the mark, and a sync putting the number back is the same overwrite by
  another road.
- **A row nobody synced is not relabelled.** A hand-entered row is already the
  student's; marking it `manual` would claim they had been ASKED and declined.
  `_evaluate_pass_rules` once more.

**The tests were confirmed to have teeth**: with the claim rule disabled,
eight fail -- four per LMS, symmetrically -- while the two asserting the rule
does NOT fire still pass, which is the direction they exist to pin.

`_same_mark` compares to 0.0001 and treats `None` as equal only to `None`, so
an unmarked row re-saved unchanged is not a claim. **The mark posts as
`"36/40"`**, which is what caught a test of mine out: written with a bare 36,
`_parse_mark_entry` read it as 36% and the row really HAD changed, so the rule
fired correctly and the fixture was wrong. The same trap that once stored 4
out of 20 as 4%.

## The two LMS integrations

**Brightspace has no student-facing API.** That is the only reason the Chrome
extension exists. The scraper is generic — `location.origin` plus D2L's own
`/d2l/api/le/` — so it works at any university; what once limited it to one was
Chrome's permission gate, not the code.

**Canvas has a real API**, reachable two ways:

- *Access token*, stored encrypted (Fernet, key derived from `SECRET_KEY` via
  HKDF) because it must be replayed on every sync. Rotating `SECRET_KEY`
  invalidates every stored token. This path syncs with the browser closed.
- *Browser session*, when a university forbids students from issuing tokens —
  which some do, and the Canvas error tells students to go and ask an
  administrator. Canvas honours the session cookie for same-origin requests, so
  the extension fetches and posts to `/api/canvas/ingest`.

`canvas_sync(user, fetch_list=None)` takes its fetcher as a parameter: an HTTP
call with a token by default, a dictionary lookup when the extension supplied the
payloads. **Do not reimplement the parsing in JavaScript.** The extension is
transport only; every line that interprets a Canvas payload lives on the server,
once.

**The Canvas syllabus only arrives if you ask for it.** `syllabus_body` comes
back from `courses` solely when it is named in `include[]`, and nothing named
it -- so a Canvas student had no outline at all, and therefore no grading
scheme, no pass rules and no Ask-the-outline, on a platform that had been
offering the text the whole time. It is stored as an ordinary `outline` content
item so every downstream reader is unchanged. Under 200 characters it is
ignored: plenty of courses put "see the attached PDF" in that field, and
analysing that would invent a scheme.

Both LMSs write through `_import_courses` and `_import_content`, so the
dashboard, calendar, grade calculator and study tools never learn which one a
student uses. Adding a third should extend those, not parallel them.

## What gets imported: everything, always

**Nexora imports every course in every term, and there is no question about
it.** The extension used to ask once and remember the answer, which failed the
way remembered answers do: a term named in first year stayed named, `content.js`
filtered enrolments to `c.term === term`, and the student's current courses
simply stopped arriving. Silently -- a sync that imports nothing looks exactly
like one that worked.

`getConfig()` returns `importScope: 'all'` unconditionally; the popup has no
scope screen and the advanced pane rewrites the stored keys to `'all'` on every
save, so an install carrying an old one-term choice repairs itself. The keys are
still written so a downgrade behaves.

This costs a student nothing, because `home()` already opens on the current term
(`_current_term_label`) and keeps the rest behind `#termPick`. "Import
everything" was only ever unusable without that, and it has it.

`currentTermLabel()` and the term-listing plumbing survive for the popup's
copy and for Canvas; `selectedTermLabel()` no longer decides anything.

## A course code is a label, not an identity

`_import_courses` matched on `source_uid` and then **fell back to matching on
`course_code`**, so every offering of the same code collapsed into one row and
whichever was imported last won the name and the term. Reported as **37 courses
in the extension, 11 on the dashboard**, with a third-year student's current
courses wearing first-year names.

The missing cards were the smaller half. The content sync walks the course list
it reads back from `/api/sync/status`, so **a course with no row is never
scraped** -- its outline, materials and announcements never arrive, and the
outline analyser and study planner have nothing to work with for exactly the
courses that matter.

An org unit is the identity. `_prune_courses` already assumed this ("a code can
be shared by two org units"), and every consumer groups by code anyway, so two
offerings still render as one card -- owned by the **newest term**, because a
student looking at ECOR1031 means the one they are in now.

`/api/sync/courses` now returns **`found` and `stored`**. They are allowed to
differ -- a hidden course, a tombstone -- but a student pressing sync has to be
able to see that they do. Reporting one number and showing the other is how 37
sat beside 11 for weeks.

## One definition of which offering a course code means

`_newest_offering_per_code(rows)`. Storing one row per offering means a course
taken twice is two rows sharing a code, and every screen that lists courses has
to pick one. Left to a dict comprehension the winner is whichever row the query
yielded last -- found in the browser right after the import change shipped:
ECOR1031 appeared under **Fall 2025 with its first-year title**, in the grade
calculator's term picker, on the page a student uses to enter *this* term's
marks. The study room had it too.

The newest term wins. The dashboard, the grade calculator and the study room
all call the same helper, because two screens disagreeing about which offering
a code means is the same class of bug as two disagreeing about a grade.

**A placeholder code is not printed.** An org unit with no course code in its
name gets `COURSE<orgUnitId>` from the extension's parser -- Carleton's "(MS
LAP) Math and Stats Learning Assistance Program" is a real one, and so is a
co-op shell. The code has to stay, because it is the join key for content,
deadlines and grades, but `_display_code` blanks it on the card so a student
sees the course's name rather than a number that reads as a fault.

## The envelope's course is a fallback, on both paths

`/api/sync/content` takes `{"course": X, "items": [...]}`. `_import_content`
read the code off each item and ignored the envelope, and `_import_deadlines`
did the same -- so a caller that filled only the envelope got **every deadline
filed under OTHER**, which costs the outline's weights, `_course_standing`, and
the plan's ability to say which course a block is for. Caught by a plan block
coming back as `course='OTHER'` during an audit. The extension puts the code on
every item, so this was latent, not live -- but two sibling paths reading the
same payload differently is exactly how the last one happened.

## What fills the database

Render **suspended the production database for exceeding its 1 GB storage**,
which took the whole app down. Measured 2026-09-25, before any cleanup:

| Table | Size | Share | Rows |
|---|---|---|---|
| `academic_update` | 786.0 MB | 96.1% | 2,581,147 |
| `course_content` | 20.8 MB | 2.5% | 25,682 |
| everything else | 2.5 MB | 0.4% | |

**The first diagnosis was wrong, and it is worth knowing how.**
`course_content.content_text` -- the scraped body of every item, capped at a
flat 120,000 characters -- was blamed from reading the schema, because it is
the only column that *could* hold a gigabyte. It holds 20.8 MB. The largest
single body in the entire database is a 20 KB outline. Two commits were spent
capping it before anything was measured, and a cleanup built on that theory
would have freed 2.5% of the problem.

`pg_stat_user_tables` lied too: `n_live_tup` read **4,758** against a real
**2,581,147**, because ANALYZE had never run on the table. That is what made
786 MB across "4,758 rows" look like enormous rows rather than enormous
numbers of them. **Count the big tables for real** -- `scripts/db_usage.py`
does.

**An item was announced once per sync, for ever.** 2,581,147 rows across only
33,795 distinct (user, item, type) combinations -- one Brightspace page,
"Knowledge Check - Q2", had 638 byte-identical rows, differing only in their
timestamp. `_import_content` deletes a course's `CourseContent` rows when the
payload carries `replace_courses`, then re-imports each item; the `existing`
lookup on the next line therefore always misses, the `content_hash`
comparison that exists to detect "unchanged" is **unreachable code in
practice**, and every item takes the "new" branch and writes a fresh
`AcademicUpdate`. Lectures and outlines write a second one. The giveaway was
`content_updated`: 928 rows in two months, because nothing ever survives to
be compared against.

`announce()` is the fix: a set of `(related_uid, update_type)` already on
file for that student, read **once per sync** rather than per item, since the
loop runs over 1,200 of them. The content row is deleted by `replace_courses`
and so cannot be what remembers; the update row is what remembers.
`tests/test_update_duplication.py` pins it, and all four of its tests were
confirmed to fail against the old code first.

**Retention was not the answer here, and nearly hid the real one.**
`ACADEMIC_UPDATE_KEEP_DAYS` (45) prunes on each sync, which is worth having,
but 2,516,112 of the 2,581,147 rows were *inside* 45 days. A retention window
bounds a table that grows slowly; it does nothing about one growing by
150,000-220,000 rows a day. Deleting the duplicates without fixing the insert
would have bought about three months.

**The content caps are still right, on their own merits.** Every cap sits
ABOVE what any feature reads (`_CONTENT_TEXT_CAP`), because the only thing
that makes Nexora fetch a body again from Brightspace is it being **shorter
than ~120 characters** (the `needs_content` branches). A body cut to a few
thousand is far above that, so it would never re-fetch -- it would be read as
the whole item, by the summariser and by the student. The first pass at this
capped announcements at 4,000 and would have done exactly that.
`_cap_content_text` therefore also **marks** a body it trims.

`scripts/db_usage.py` answers "what is taking the space" with numbers -- per
table, with real row counts -- and with `--plan` / `--apply` removes the
duplicate update rows, keeping the newest per (user, item, type). Nothing a
screen shows is lost: `/api/updates` is called by nothing, the course
workspace reads the newest twelve for a course (twelve copies of one item
before, twelve different items after), the Canvas announcement check only
needs one row per uid to exist, and the dashboard's "Recent updates" panel
does not read this table at all -- `_recent_updates` reads the content rows.
It deletes in batches and commits each one: a single transaction holding 2.5M
deletes builds one enormous WAL record and holds every dead tuple locked
until it commits, which is the one shape to avoid on a database that has just
run out of disk.

Two things about Postgres that make this worse than it looks: a `DELETE` or a
blanking `UPDATE` writes a new row version, so usage rises before it falls,
and the space only returns to the disk after `VACUUM FULL`. That rewrites the
table into a new file sized to **what survives**, not to the original -- so
after the delete it needs almost no free space, and the order matters: delete
first, vacuum second. On a database already at its limit with nothing yet
deleted, raise the storage one step first.

**Render's storage increase is permanent.** Compute is reversible and storage
is not ("you can increase storage later, but you can't decrease it"), and
from 1 GB the next step is 5 GB. At $0.30/GB/month that is $1.50 rather than
$0.30 -- small, but it never comes back down, so clean before buying. A
suspended database also has to be brought back by hand: raise the storage,
then **Restart Database** on the Info page. Until it restarts, the port
answers and TLS completes while Postgres never responds, and a deliberately
wrong password returns the identical "SSL connection has been closed
unexpectedly" -- which is how to tell "not running" from "not authorised".

## Caps must be loud

`COURSE_IMPORT_MAX` and `DASHBOARD_COURSE_LIMIT` are both 400, raised from 80
and 60 once offerings stopped collapsing: a four-year degree is past both, and
the only thing a low cap bought was courses vanishing without a word. A payload
past the cap now returns `truncated` on the import result. The rule that keeps
coming back: a limit a student cannot see is indistinguishable from a bug.

## Extension

Injection is programmatic (`chrome.scripting.executeScript`), not a static
`content_scripts` entry, so it works on any university's domain with a permission
the student grants for their own origin.

- **The extension follows whoever is signed in on the site.** It used to keep
  the key from the one time the connect page paired it, so switching accounts
  on the site left it pushing courses into the previous account -- and on a
  shared computer, into someone else's. `app_base.html` offers the session's
  own key (`GET /api/sync/extension-key`, which never rotates) on every
  signed-in page; the worker's `NEXORA_PAIR` returns `unchanged` when nothing
  differs and, on a real switch, clears `detectedCourses`, `lastFullSync`,
  `lastSync` and the sync status so the popup does not describe the last
  account and the next sync is a first sync.
- **`allFrames: true` is required.** Brightspace renders My Courses in a widget
  iframe; injecting only into the top document finds nothing and reports "no
  course cards found" on a page full of course cards.
- Several frames answer a discovery request, so **a frame that finds nothing
  stays silent** and only the top document reports failure, after waiting longer
  than a subframe needs to succeed.
- **Course discovery uses the enrolments API, not the DOM.** The My Courses
  widget renders one term tab at a time, so scraping returns whichever term
  happens to be mounted. The DOM is merged in for images and as a fallback.
- **The permission prompt destroys the popup.** `await
  chrome.permissions.request(...)` never resumes: the student pressed Allow, saw
  nothing happen, and had to reopen the popup and press Import again — on the
  first thing anyone ever does with this extension. The popup writes
  `pendingImport` to storage *before* asking, and the worker's
  `chrome.permissions.onAdded` finishes the job; whichever side gets there first
  removes the key, so a popup that does survive cannot start a second run. The
  popup already renders a `running` state, so reopening it shows progress.
- **A Manifest V3 worker is collected after ~30s without an event**, and a sync
  runs for minutes. `holdWorkerAwake()` / `releaseWorker()` bracket long work;
  without them, clicking away kills the sync mid-run.
- `extension/*-check.html` are browser-run checks for the parser, the term
  helpers, the popup state machine and the topic-file link. They are excluded from the package.
  `fetch()` needs an origin, so serve the folder first --
  `venv/Scripts/python.exe -m http.server 8777 --directory extension` -- and
  open `http://localhost:8777/term-check.html`. There is no node on this
  machine; `new Function(src)` in the browser is how a whole file gets a syntax
  check.
- The store package is rebuilt from **seven** files plus `icons/`
  (`classify.js` joined them); rebuild `store/nexora-sync.zip` whenever the
  version changes, and never include the check pages.
- **`classifyContent` lives in `classify.js`, once.** It decides where an item
  appears in a workspace, how much of its text the server keeps, and whether
  the study tools will ever offer to summarise it -- getting it wrong does not
  lose the item, it hides it where the student will not look. There were two
  identical copies, in `background.js` and `content.js`; the worker
  `importScripts` it and every `executeScript` lists it before `content.js`
  (there are two such call sites -- `background.js` and `popup.js` -- and
  missing one is a ReferenceError on the sync path only).
- **The old lecture rule wanted the number on the wrong side.**
  `slides?\s*[-_#:]?\s*\d+` requires a digit AFTER the keyword, and real
  courses number the other way: "01 SLIDES", "10. Gas NOTES", "15 Stoichiometry
  Video LECTURES", "10: Video Lecture: Gases". None matched, so all of them
  were filed as `resource` or `page` and never reached the Lectures list --
  CHEM1101 held 3 lectures against 90 resources. `notes` was not a keyword at
  all, and it is the commonest name a lecturer gives their own material.
  `slides` is plural on purpose ("Wet-Mounted Slide Preparation" is a lab
  protocol), and a `.pptx` is lecture material whatever it is called.
- **Anything naming an assessment stops there and never falls through.** A
  title carrying "guideline" sets `isSupportingDoc`, which skipped the quiz
  branch; once the lecture rules got better, "Week 5 Quiz ... Assignment
  Guidelines" then matched a lecture number and twelve real quizzes were filed
  as lectures. A supporting doc is a `resource` -- a rubric is not the
  assignment.
- **An empty array is TRUTHY, and it cost whole subtrees.** The TOC walker ran
  `walk(node.Modules || node.Children || [])`, so a module carrying
  `Modules: []` beside a filled `Children` walked the empty one and everything
  under it vanished -- no error, no count to notice it by. Reported as
  "sometimes it doesn't even put the lecture at all". All four child arrays are
  walked now (`Modules`, `Children`, `Topics`, `Content`), deduped by
  `source_uid` because a node can now be reached twice. Both copies of
  `flattenToc` had it.
- `extension/classify-check.html` runs the classifier against 32 titles taken
  from a real account, and the TOC walker against the shapes that lost items. Replaying stored rows through it is NOT a faithful
  simulation: the classifier is handed `file.source_url`, which carries a file
  extension, while the row stores `file.download_url`
  (`/content/topics/<id>/file`), which does not -- so a replay sees no
  extensions and invents hundreds of `resource -> page` moves that will not
  happen.

## Operating it

`/healthz` reports the running commit from `RENDER_GIT_COMMIT`. Use it to confirm
a deploy — guessing at some string that changed on a public page fails entirely
when a release only touches pages behind a login.

`/admin/health` (gated on `ADMIN_EMAIL`) lists what is configured and what each
gap costs a student, and the same findings are logged at startup. Nexora degrades
quietly by design — no Gemini key means a deterministic fallback, no SMTP means a
polite message — which is right for the student and invisible to whoever runs it.

`SUPPORT_EMAIL` is the one public contact address. It is injected into every
template as `contact_email`; never hardcode an address into a page, because
`/privacy` and `/support` are public and were once carrying a personal Gmail.

Course codes are capped at `COURSE_CODE_MAX` (40) to match every column that
stores one. SQLite keeps an over-long value quietly; Postgres raises
`StringDataRightTruncation` and takes the whole import down — a 500 that exists
only in production.

## The study planner

`/study-plan`. **The timetable card is promoted above the plan for a student
who has not uploaded one** (`has_timetable` -> `.lead{order:-1}`, and the
heading becomes "Start here / Add your timetable"). It shipped underneath an
empty plan card, which made the only useful action on the page the second thing
on it; a student asked where the timetable upload was while looking straight at
the page.

Three tables: `ClassBlock` (a recurring commitment -- a lecture,
a lab, a work shift, a commute; all block study time the same way),
`StudyPreference` (when this student will actually work), and `StudySession`
(the generated blocks).

**A biweekly lab is ordinary, and a weekly-only model is wrong both ways.**
Entered as a weekly class it charged the student its hours on every off week;
left out so the plan could use that time, the planner scheduled revision
straight over the lab. `ClassBlock.repeat` is `weekly` | `biweekly` and
`_block_occurs_on(block, day)` decides per DATE rather than per weekday --
`_free_slots` already had the real date in hand.

`anchor_date` is a date the class **does** fall on, deliberately not "odd or
even weeks": whose numbering, ISO, the term's, the department's? A student can
always answer when their next lab is. Weeks are compared Monday-to-Monday, so
answering with the Monday of that week works as well as answering with the
lab's own day.

A biweekly block with **no** anchor is treated as running every week. Losing a
study slot costs an hour; scheduling revision over a lab the student then
misses costs the lab. Measured effect on a 9-12 Thursday lab: 8h15 free on lab
weeks, 11h30 on off weeks -- 3h15 per fortnight that used to be discarded.

The timetable reader is told to return `repeat: "biweekly"` for alternating,
odd/even, fortnightly or A/B week wording, and told **not** to guess which
weeks -- the student confirms the anchor. The week grid labels those chips
"every other week", because an unmarked biweekly block looks weekly and the
student cannot tell whether Nexora understood it.

Times are **minutes from midnight**, not time columns. The planner does
arithmetic on them constantly and a weekly repeat has no date to anchor a
timestamp to.

**The scheduling is arithmetic, not a model.** Gemini reads the timetable image
and nothing else. A plan has to be the same plan when you look at it twice, has
to explain why every block is where it is, and must not cost quota to redraw --
`test_the_same_week_generated_twice_is_the_same_week` pins the first of those.

## The planner runs on the student's clock

`_student_now(user)` / `_student_today(user)`, used by `_build_plan`,
`_study_items`, `_free_slots`, `_close_off_yesterday`, `_save_plan` and every
study-plan route. They took `date.today()` -- the server's date, UTC on Render.
At 8 PM in Ottawa on a Tuesday, UTC is already Wednesday: the plan started
tomorrow, Tuesday's evening slots were simply gone, and `_close_off_yesterday`
marked the untouched Tuesday blocks **missed** while the student still had the
whole evening. "Every date is the student's day, not UTC", missing from the one
feature that is entirely about which day it is.

**Today's window opens at the next quarter-hour after now** -- only when the
caller is planning from the real clock. `_build_plan` passes
`from_now=(today is None)` to `_free_slots`; a fixed date handed in (a test,
the insight page) is a whole day even when it happens to be today. The first
version cut on "start equals today", and a biweekly-lab test written around
10 September silently changed meaning on 17 September when its second week
landed on the real date.

## Nexora measuring what actually happened

`StudySession.state` was written by Done/Skip and read by **nothing**. Nexora
recorded no fact about what a student actually did, and that one gap blocked
every "learn the student" idea: "this student needs 3h15m for a SYSC lab"
requires having recorded six labs.

`actual_minutes` and `completed_at` fix it, and `_learned_effort(user_id)`
turns them into estimates keyed by (course, kind). Four rules keep it honest:

- **Only real answers count.** A session marked done with no duration records
  `0` and is skipped. Recording the *planned* length as the actual one would
  teach the estimator its own guess back for ever, and it would never improve.
- **Per item, not per block.** An assignment is several sessions; what it cost
  is the total.
- **The median, not the mean.** One abandoned six-hour session would drag every
  future estimate with it.
- **`LEARNED_EFFORT_MIN_SAMPLES` (3) before it trusts itself.** Below that the
  generic estimate is the honest answer. Measured effect: a lab guessed at 2h
  becomes 3h15m once six real ones are in.

Durations are capped at 8h -- a forgotten timer must not teach it that a lab
takes a day and a half.

## The day that went by

`_close_off_yesterday` retires plan blocks whose date has passed untouched,
from `planned` to **`missed`**. They used to stay `planned` for ever, because
`_save_plan` only replaces sessions from today forward, so missed work
accumulated as ghosts no rebuild could clear and no count could trust.

`skipped` is a decision the student made; `missed` is a day that went by. They
are different facts.

`_catch_up_message` says what changed in one sentence with no scolding in it --
*"2h30 of planned study did not happen (BIOL1103, SYSC2100). It is back in your
plan across 4 blocks, ahead of the lighter work."* Every planner fails the same
way: the moment someone misses Tuesday the plan is wrong, stays wrong, and
becomes a thing they avoid opening. There is a test asserting the message
contains none of "should have", "failed", "behind schedule".

## Revision has stages

`_EXAM_LADDER` and `_exam_stage(days_left)`: read and rebuild notes, then weak
topics, then timed problem sets, then a past paper, then repair what it
exposed, then light review only. Deterministic on the gap to the exam, so the
same day always gets the same stage and the plan can explain itself.

**Capping the daily minutes was not enough to make it reachable.** The greedy
loop poured a five-hour midterm into the first two free days and stopped eleven
days out, so the past-paper rung existed and could never be climbed.
`exam_gaps` spaces the same six sessions across the window -- one every ~2 days,
finishing near the exam -- with the last two days always open so the final rung
cannot be lost to a busy week.

A block's focus line carries three different things and needs all of them: the
topics are WHAT, the outline's own pointer ("module 4-6") is WHERE, and the rung
is HOW. The first version of this dropped the pointer, and
`test_a_session_names_the_topics_the_outline_gave` caught it.

## What the plan is FOR

`StudyPreference.focus` is `all` or `exams`, and `focus_courses` narrows it
further. Planning everything sounds generous and is the opposite: a term has
twenty small deadlines and two exams, so the small ones win on count. Measured
on a realistic term -- 27 blocks with everything on, of which one project
milestone took **8** and each pre-lab quiz took 2. Aimed at exams: 12 blocks,
all revision. A student following the first plan reaches their midterm having
revised nothing, which is what was reported.

`_EXAM_KINDS` includes `test` deliberately: in most courses a "test" is a
midterm under another name, and dropping it would lose the thing the student is
actually worried about.

**`/api/study-plan/ask` lets the AI read the REQUEST, never write the
schedule.** A sentence becomes settings -- focus, courses, days, daily minutes
-- and the existing arithmetic builds the week. That is the same rule as the
rest of the planner: a plan has to be the same plan when you look at it twice,
has to explain why every block is where it is, and must not cost quota to
redraw. A model laying out the week satisfies none of those, and
`test_the_plan_it_returns_matches_a_plain_rebuild` pins the split.

Two guards on that endpoint. A course code the student does not have is
dropped, because a hallucinated one silently empties their plan; and the
response carries `understood`, shown on the page, so a misreading is visible
instead of quietly reshaping someone's term. The buttons do the common case
with no AI at all, so a quota outage degrades to "use the buttons" rather than
killing the feature.

`_known_course_codes` unions SyncedCourse, Task and CourseOutlineProfile. A
student who connected only the Brightspace calendar feed has deadlines and no
course rows, and naming one of those courses was being discarded as unknown --
so "only MATH" appeared to do nothing.

What makes it worth using is data Nexora already has: `_study_items` reads the
outline's component weight for each piece of work, so a 30% midterm earns three
times the hours of a 10% quiz instead of time being spread evenly per course.
Priority is weight ÷ days remaining, so 25% due Tuesday outranks 25% due in
three weeks.

Four traps, each with a test:

- **Overdue work could never be scheduled.** The "never schedule past the
  deadline" rule excluded it, because for late work every day is past the
  deadline -- exactly the work a student most needs time for. `latest_day`
  gives it a three-day grace window.
- `_free_slots` leaves `buffer_min` either side of a class. A block starting
  the minute a lecture ends is one nobody attends.
- Revision for an exam more than `EXAM_REVISION_WINDOW` days away does not
  start now just because there is a gap, and revision for a near one is spread
  over days rather than crammed.
- `MAX_CONSECUTIVE_SAME` switches subjects after two blocks *while another item
  still has work*. Consecutive runs at the end of a plan are correct, not a bug
  -- there is nothing else left to schedule.

`_save_plan` replaces only `planned` sessions from today forward, so
regenerating never erases what someone has ticked off or lived through.

**The plan reads the student, not just the calendar.** `_course_standing`
averages the marks already entered, and a course under 50% earns 1.6x the
priority and 40% more hours while one above 85% earns 0.8x -- capped both ways,
and ignored below 5% of marked weight, because one 2% quiz is not evidence
about a course. `_at_risk_courses` asks `_compute_official_result` (never its
own copy of the pass-rule maths) which courses have a rule currently failing,
and those outrank arithmetic. A rule that is *pending* must not pull time:
unknown is not failing, the same rule as the grade panel.

**`study_brief_json` on CourseOutlineProfile is the outline's own words.**
`_build_course_brief` asks Gemini once, per course, what each assessment
covers, and caches it -- the answer does not change between two rebuilds of the
same week, and a call per rebuild would spend the quota the outline pipeline
needs. `test_a_rebuild_never_reaches_gemini` pins that. It is handed the exact
assessment list and anything it returns outside that list is dropped, so a
hallucinated "Comprehensive Viva" never becomes a session.

**`_assessment_stem` is why "Unit 2 Test" finds "Unit tests".** An outline
lists a group; the deadlines are numbered instances of it, and plain
containment misses that in both directions -- so every numbered test was
falling back to a generic focus line *and* to a default weight. Digits and
plurals come off before comparing. `_weight_for` had the same blind spot by a
different route.

Every session carries `focus` (a verb and an object) and `reason` (what it is
worth, when it is due). "Study BIOL for 90 minutes" is the advice that makes
plans useless.

## Access: free while unlaunched, and a switch for later

**`BILLING_ENABLED` is off by default and Nexora is free for everyone.**
Reported with a screenshot: a tester opened the grade calculator and was told
*"Your free month has ended ... syncing and the AI features need a
subscription"* -- for a product that has never been sold. The trial clock
starts at signup and kept running through a private beta, so the people
finding the bugs were the first ones locked out.

Off, `_entitlement` returns `{"active": True, "state": "free", "message": ""}`
before it looks at any date. That is the whole change, and it works because
`_entitlement` is the single gate -- the decorator, the extension's inline
check, the Canvas path and the banner all come free together. **It also
reaches an account that has ALREADY expired**, which raising `TRIAL_DAYS`
would not: that student's expiry is a stored timestamp they are already past.

It is a switch rather than a deletion, and the trial, the referral credit and
the read-only expiry are all still live underneath -- trials are still
started, referrals still credited, expiries still written. The launch is
`BILLING_ENABLED=1` on Render and the gate picks up exactly where it left off,
with the dates it has been recording the whole time.
`tests/test_access_and_referral.py` switches it on for the whole module so
none of that machinery rots while it is unreachable, and
`tests/test_billing_disabled.py` pins both directions.

Turning it on is a decision with a price attached, so it has to be made
deliberately rather than arriving because a date passed. One thing to fix
first: `/signup`, the landing page and the public reader still say "Free for
{{ trial_days }} days", which understates what is currently on offer.

## How the paid tier works, when it is switched on

`_entitlement(user)` is the only thing any gate consults. Two screens
disagreeing about whether someone has paid is the same class of bug as two
disagreeing about whether they passed, and here it costs money both ways.

- A new signup gets `TRIAL_DAYS` (30) with **no card**. Card-up-front converts
  better per start and collapses the number of starts, which for an app nobody
  has heard of is the wrong trade.
- Expiry makes the account **read-only, not dark**. `requires_active` guards
  only what spends Gemini quota or reaches an LMS. Reading imported work,
  entering marks by hand, exporting and deleting all keep working. Taking away
  work a student already did is how you get written about.
- The extension and Canvas paths authenticate with a token, not a session, so
  they check `_entitlement` inline beside the auth check rather than using the
  decorator.
- **Every number is an environment variable** (`TRIAL_DAYS`, `PRICE_LABEL`,
  `REFERRAL_*`) because the price is not decided. Nothing quotes an amount
  until `PRICE_LABEL` is set.
- `grandfather_existing_accounts()` runs at startup and gives any account
  predating this a year. The people who used it while it was free, including
  the testers who found the bugs, do not meet a paywall.

**Referrals pay on activation, never on signup.** `_credit_referrer` fires from
`_import_courses` -- the friend has actually imported something -- and is
one-shot per referred account, capped at `REFERRAL_MONTHS_MAX`. Paying on
signup is the entire exploit: ten throwaway addresses, a free year.
`_grant_days` extends from whichever expiry is later, so crediting someone on
day two of their trial adds a month instead of costing them 28 days.

## The public outline reader

`/what-do-i-need` and `/api/public/analyze-outline`, both unauthenticated. It
exists because nobody makes an account to find out whether an app reads their
outline correctly -- but they will paste one in. It is the top of the funnel and
the proof at the same time.

Deliberately the **single-call** analyzer, not the three-stage pipeline: about a
third of the cost, several times faster, and it is a demonstration rather than a
policy anyone will rely on all term.

**The cap is the important part.** A per-IP limit does not bound the bill -- a
thousand people asking once each is a thousand calls. `PublicUsage` counts the
day in the **database**, because in-memory counting gives every gunicorn worker
its own allowance and every redeploy a fresh one. A failed analysis spends
nothing, and hitting the ceiling makes no Gemini call at all.

Measured cost per analysis, for sizing that ceiling: the saved three-stage
analysis is ~20,500 input and ~5,000 output tokens (3.4c on Flash, 1.9c on
Flash-Lite); the public single call is ~6,250 in and ~2,500 out (1.4c / 0.8c).
A whole paying student is well under a dollar a term. Flash prices double on
1 Jan 2027; Flash-Lite has no announced rise.

`PUBLIC_CAP_MENTIONS_SIGNUP=0` makes the cap message say "try again tomorrow"
instead of mentioning an account. A rate limit dressed as a sales pitch reads as
manufactured scarcity.

## Ticking a task off refills the list, and is reversible

"What to do first" renders twelve cards and shows five; ticking one reveals
the next (`settleQueue`). `.task[hidden]{display:none}` is what makes the
hiding real: `.task{display:grid}` out-ranks the attribute (the `#courseState`
trap again), and the first version shipped with all twelve painted while a
test that checked the *attribute* passed. Verify visibility by computed
`display`, never by `el.hidden`. It sent six and showed five, so two ticks left a
list of three with nothing moving up -- reported as the feature looking
broken.

**A completed task has a way back.** `build_grouped_cards(completed=True)`
builds the list of what has been ticked off, rendered under the queue as
"Done recently" with a Put back button per row. Before that, a completed task
was dropped before any view was built, a sync never un-completes one
(`_import_deadlines` does not touch `completed`), and the undo toast lasts
nine seconds -- so a student testing the feature who clicked Done on six
things had lost them from Nexora for good. Put back re-reads the page rather
than guessing where the task belongs in the queue: order is the server's.

## "Recent updates" is recent by Brightspace's date

`_recent_updates(user, limit, within_days)`. The panel used to show the four
newest `AcademicUpdate` rows, which are stamped at **sync** time. Once the
extension imported every term, first-year CHEM 1101 announcements arrived on
the same afternoon as this week's and led the panel dated "Sep 21", above
anything from the term in progress. Reported with a screenshot.

It reads the content rows now: `published_at` (what Brightspace said), on
the student's day via `local_date_iso`, newest first, and each one links to
the page Brightspace gave through `_lms_link`. Only reading material counts
(`_UPDATE_CONTENT_TYPES`): an assignment's `published_at` is its **due
date** in the extension, and a deadline belongs to the deadline lists. A row
with no date is not "recent" -- dating it by the sync is the bug. **A date
from another year shows the year**; "Sep 12" on a 2024 notice reads as this
September, which is the confusion that was reported.

The stat cell counts items published in the last seven days
(`updates_this_week`), not the panel's length.

## A task has two actions: tick it, or go and do it

"What to do first" was one `<button>` per row: the whole card ticked the
task off, and there was no way to reach the work. It is a `div.task` now
with a `button.box` that ticks and, when the LMS gave a link, the title is
an anchor into the LMS (`t.source_link`, `_lms_link`-checked, never
constructed). The row's click handler returns early on a click inside an
anchor, so opening the work is not ticking it off. `aria-pressed` lives on
the row (the CSS reads it) and is mirrored onto the box for a screen reader.
The toast label strips the link's arrow glyph.

## The study room is where a plan block gets done

`templates/study_room.html`, `/study-room`. A real room in three.js --
PBR materials under a `RoomEnvironment` map, procedural wood, plaster,
paper and sky drawn on canvases at load (the page owns no image files),
soft shadows from a desk lamp and moonlight through the window, bloom on
the screen and the lamp, ACES tone mapping, a cinematic entry. Everything
on the desk is the student's real work with the identity the drawer needs
to act on it: the notebook ticks a task through
`/api/tasks/<group>/complete`, the wall calendar links into the LMS, the
shelf opens course workspaces, the monitor shows the plan.

**The desk clock is the point of the room.** A block is started from the
monitor's plan, the clock counts it, and when it ends the session is posted
`done` with the minutes that really passed -- the fact `_learned_effort`
turns into better estimates. Nothing about the schedule is decided in this
file; the planner's arithmetic still owns the week.

**The screen shows the next day that has blocks.** At 23:50 with nothing
left today it says "Tomorrow" rather than "no plan" -- the route sends
today's blocks and the next two days', and `planDay()` picks. That is also
why the page never says "Tonight" when it means tomorrow morning.

**The room is lit by many small warm sources, not by one lamp.** Two
rounds of "extremely poor quality" came down to the same thing: the walls
were unlit, so the room read as objects floating in a void, and no amount
of anti-aliasing fixes that. The third pass copied what every cosy-desk
photograph does -- **LED strips under every shelf edge**, under the desk
and on the bookcase, glowing orb lamps, a monitor light bar, a candle, and
a **dusk city skyline** outside instead of a black night. `strip()` makes
one: an emissive bar plus the point light it throws. The strips and orbs
stay lit in every mood, because they are what makes the room a room.
`skyTexture('dusk')` is the default -- deep blue through mauve to amber,
two ranks of buildings so the skyline has depth, and lit windows.

**The shot is composed, not just pointed.** The reference the owner sent
frames it in from the left: window and a floor plant on one side, the
bookcase wall on the other, the desk across the middle, an armchair
cropped into the bottom corner. Getting everything inside a 54-degree
frame took arithmetic, not guesswork -- project a candidate position with
`v.project(camera)` and read off the screen percentage, which is how the
corkboard and the cabinet were found to be sitting outside the frame
entirely while looking fine in the scene graph. The bookcase was narrowed
to 1.9m and pushed into the back corner to make wall room for them.

**The earlier report, for the record:** It rendered at 1.6x with no anti-aliasing inside the
post chain, 1K textures across a whole desk, no ambient occlusion (things
floated), and nothing moved. What changed: full device pixel ratio (to 2x),
MSAA on the composer's own target (`samples: 4`, half-float), a `GTAOPass`
before bloom, 2K wood with a normal map generated from the grain
(`normalFrom`), every text surface drawn at 2x, and a room that breathes --
dust in the two lights, steam off the mug, twinkling fairy lights and
stars, the plant swaying, a blinking cursor and a live progress ring on the
screen, a slow camera drift after four idle seconds, rain behind the glass
when the rain sound is on. And more of the student's own data on the walls:
a corkboard on the right wall with deadlines as sticky notes, a whiteboard
on the left with the week's plan as a wall planner (the route now sends a
week of blocks), a bookcase in the corner. The overview camera looks in
from the left so both side walls are in frame on a wide screen.

**The monitor is a screen, not a picture of one.** Its nav rail is
clickable: the pointer handler reads `intersection.uv` off the screen plane,
`railHit` maps that to a rail item, and the screen switches view -- Home,
Focus, Tasks, Plan, Stats. A click that lands on the rail does not open the
drawer, because that is not what clicking a screen does.

**Stats is the room paying back what the clock recorded.** `_room_stats`
reads `StudySession.actual_minutes`, which until now was written by Done
and read only by `_learned_effort`: hours this week, a day streak, four
weeks of sessions, a seven-day bar chart and a per-course split. Only
finished sessions with a real duration count, the same rule the estimator
follows, and **the streak does not break on a morning with nothing done
yet** -- counting strictly back from today would read every morning as a
lost streak. No other screen in Nexora tells a student what their week
actually was.

**Never call `setSize` on a pass the composer owns.** `EffectComposer.setSize(w, h)`
already resizes every pass at `w x h x pixelRatio`. The room's own `resize()`
then called `gtao.setSize(w, h)` and `bokeh.setSize(w, h)` with the CSS size and
set `bloom.resolution` to half of it -- so on a 1352x900 window the image was
rendered at 2230x1485 while **ambient occlusion ran at 1352x900 and the bloom
chain at 338x225**, composited over it. A low-resolution AO and glow smeared
across a sharp render is exactly what "it looks like 360p" is, and it survived
three rounds of raising the pixel ratio because the pixel ratio was never the
problem. Measure the actual buffers -- `composer.renderTarget1`,
`gtao.gtaoRenderTarget`, `bloom.renderTargetBright` -- before touching the
resolution again. The composer also caches `_pixelRatio` from its constructor,
so a quality change has to call `composer.setPixelRatio` or the targets stay at
the old size.

**The bookshelf flickered because faces were coplanar.** Every book's
bottom face sat at exactly the shelf's top face, as did the storage boxes
and the flat-laid stacks. Two surfaces at the same depth have no order, so
the GPU picks a different winner per pixel per frame and the shelf
shimmers. `REST` (1.2 tenths of a millimetre) is what anything resting on a
surface is lifted by. Watch for this whenever one box is positioned off
another's height rather than off its own.

**Nothing in the room reflected anything, which is what "cheap" meant.**
Every material was matte 0.4-0.9 with a low environment intensity, so there
were no highlights anywhere and every surface sat in the same brown value.
The floor and the desk are `MeshPhysicalMaterial` with clearcoat, the metal
is metalness .92-.95, `scene.environmentIntensity` went from .42 to .9, and
the wall was darkened so objects have something to separate from. Highlights
are most of what reads as expensive.

**Depth of field is off by default.** It softens every pixel it touches,
which is right in a photograph and the opposite of what "clean and sharp"
asks for. It is a switch in Ambience now.

**The quality tiers are what a GPU will actually hold.** Ultra at 2.6x on a
1600-wide window is 8.2 megapixels through ambient occlusion and bloom --
enough that the desktop app could not even composite a screenshot of it.
2.1 / 1.65 / 1.2.

**Sharpness is supersampling, and DOF costs it.** The renderer draws at
`devicePixelRatio x QUALITY[quality]` (Ultra 2.6, High 1.9, Battery 1.35)
and lets the browser scale down -- on a 1432x900 window at High that is
2720x1710 real pixels. The `BokehPass` had been set wide enough to soften
the whole frame, which reads as low resolution rather than as focus; it is
`aperture: .00035, maxblur: .0035` now, enough for the far wall and no
more. The quality switch lives in Ambience and prints the numbers.

**A room lit in one colour reads flat however bright it is.** The dusk
through the window is a cool source (`cool`, `coolFill`) and the lamps and
strips are warm; the contrast between them is what makes either read. Every
mood carries a `coolI` alongside its warm values.

**A test dates its fixtures on the student's clock**, via
`_student_today`, not `date.today()`. The two differ across midnight and on
any account whose timezone is not the server's, and three of these tests
failed at 00:0x for a reason that had nothing to do with what they test.

**The monitor carries a real UI.** Laid out like
the reference the owner sent: a rail of nav items, "Good evening, <name>.",
today's blocks as circular checkboxes with their times, and the focus ring
that fills as the clock runs. It is a `MeshBasicMaterial`, not a lit one --
a screen emits and does not reflect the room, and as a standard material
the lamp and the light bar landed on the white UI text and bloomed it into
solid bars.

**A leaf is a silhouette with holes in it.** The plants were flattened
spheres, which read as green pebbles. `leafTexture('monstera')` draws the
split-frond shape and cuts the splits back out with
`destination-out`; the leaves are alpha-tested planes. That one change does
more for "is this a real room" than any amount of extra polygons.

**Depth of field is most of what separates a render from a screenshot.** A
`BokehPass` after bloom, with the focus distance eased toward
`camera.position.distanceTo(controls.target)` each frame, so it follows
whatever the view is pointed at rather than sitting on a fixed plane.

An exact match for an AI-generated reference image is not reachable in
real-time WebGL -- that image has photographic focus, subsurface scattering
through the leaves and woven fabric. What is reachable is the composition,
the lighting scheme, the props and the UI, which is what these passes went
after.

Things that were found in the browser and are worth keeping:

- **A screen must be matte.** A rough-.28 emissive plane under a 14 cd spot
  rendered a hard specular disc that read as a sun on the monitor. Roughness
  .78 with the environment turned down; the glow comes from the emissive map
  and bloom, not from reflection.
- **Paper blows out under the lamp.** The page and the calendar carry a
  darker `color` multiplier so the texture stays legible at the lamp's
  brightness.
- **The window is on the back wall** so the overview camera can see it. On
  the side wall it was invisible from every default view, and the four
  lighting moods looked identical.
- **Portrait widens the field of view (72°) rather than backing the camera
  up** -- a phone held upright otherwise sees a slit of desk, and there is a
  wall behind the camera.
- **A `<label>` is a form caption in the design system**; the notebook's
  rows reset it or every task prints in uppercase mono.
- **The flat room.** `?flat=1`, or no WebGL2, lays the same panels out on
  the page. The 3D half of the module is skipped with a never-resolving
  top-level `await`, so the panels, the clock and the sound engine -- which
  are defined first -- keep working. `textures` is declared before that
  branch on purpose: it was declared after it once and the clock threw in
  flat mode. A 15 s watchdog offers the flat room if three.js never loads.
- **The render loop pauses when the tab is hidden**, so a measurement taken
  while the pane is collapsed reads a stale frame, not the room.
- Rain and brown noise are synthesised in WebAudio (filtered and integrated
  noise); nothing to host. The context is only created on a gesture.

`window.__room` exposes the renderer, timer, ambience and sound for checks
from the console. `tests/test_study_room.py` pins the data contract; the
rendering is verified in a browser, and `.claude/launch.json` has a
`nexora-ai` entry (`scripts/run_with_env.py`) that starts the app with
`.env` loaded so the tutor works in the preview.

## The first-run tour

**Ten steps, and one of them is the study planner.** For a long time there
were nine and none of them mentioned it: a new student was walked past
connecting, the grading scale, tasks, courses, grades, the calendar and the
study room, and never told about the feature that turns all of that into a
week. Add a step whenever a rail item earns one.

A spotlight over the real dashboard, not a slideshow: nine steps, ordered by
what a new account actually needs -- connect a source, save the grading scale
that outline analysis requires, then the parts that are still empty.

`tour_done` is on **User**, not in `localStorage`. Per-browser state would show
it again on a second device and again after clearing site data. Skip and Finish
hit the same endpoint on purpose: dismissing it is a decision. `/api/tour` is
POST to put it away and DELETE to arm it again (the profile page's replay link);
GET is deliberately not allowed, so a prefetch cannot spend it.

**Do not animate the spotlight's geometry.** Transitioning top/left/width/height
made the ring's *used* position depend on the animation timeline advancing.
Where it does not -- a throttled tab, or the in-app browser pane -- the
transitions sit at `currentTime: 0` for ever, and the ring stays where it
started while the card describes something else. It snaps now, and cannot
break. `getAnimations()` reporting `running` at time 0 is how that was found.

Steps point at `data-tour="nav-*"` hooks on the rail rather than at `href`
strings. A step whose target is missing is dropped rather than lighting an
empty rectangle, which is the normal case on a fresh account.

## A model's confidence is not permission

2026-12-06. `scripts/remap_grade_items.py --apply --propose` applied 54
mappings the string tiers had refused, and the report said where in a section
headed "What a model was asked about" and nowhere else. Bassem's question was
the right one: *where*, and is any of it wrong.

Two shapes were worth checking. SYSC2310 publishes its midterm as `Mid_MCQ
57/60`, `Mid_Last_Question 30/30` and `Midterm_Total 87/90`; if a model mapped
all three to the `Midterm` component the parts would be counted twice.
`tests/test_model_mapping_safety.py` seeds exactly that and the engine returns
87/90: `_split_total_from_parts` reads `mapped_to` and never who wrote it, so
the aggregate rule holds whatever tier did the mapping. Flipping
`GRADE_RULES=legacy` turns three of the five red, which is the teeth check
that the cases pin the rule rather than the arithmetic agreeing by accident.

The one shape where it does break is a part Brightspace prices itself. The
split's second condition — no part carries a weight of its own — exists to
stop three quizzes out of 10, 20 and 30 losing two of them, and it cannot tell
that shape from a genuine parts-and-total course once a weight lands on one
part. Nothing in the payload separates them, so `scripts/audit_model_mappings.py`
reports it and the student answers; the corpus case
`a_part_the_gradebook_prices_is_not_a_part` pins the coincidence direction,
and went red with the condition removed (73.33% off one item instead of
74.44% off three).

BIOL1103 was the other half: integrity and plagiarism declarations published
under the name of the thing the outline actually prices. The engine has no
general signal that an "Academic Integrity Assignment" does not count toward
"Assignments" — only that the name does not name the component, which
`_stems_match`'s token boundaries already answer. The corpus case
`an_integrity_task_is_not_one_of_the_assignments` pins it and goes red with
containment in its place. The first draft of that case used a quiz against a
"Quizzes" component and **passed either way**: "quizzes" stems to `quizz` and
`quiz` is not a substring of it, so the spelling was refusing the item and the
rule was never exercised. Where Brightspace itself files the declaration
inside the graded category, the category tier does count it, and that is
Brightspace's own statement about where it belongs. No word list for
"integrity" went into `app.py`; the one in the audit script only ever reports.

What did need fixing is the licence to apply. The engine has no downstream
protection against an item the outline never mentions — a test seeds one and
the arithmetic takes it without complaint — so the gate had to be on applying.
`_outline_names_the_item` reuses `_stems_match` over `_assessment_stem`,
sliding a window the width of the item's own name along the outline's words,
and `sure` without a hit becomes `suggested_to` with a Yes button. The window
is the item's width and not the outline's, which is deliberately asymmetric:
the outline saying "Quizzes" covers "PA Quiz 1", and the outline saying
nothing covers nothing. An outline Nexora has no text for returns `""`, which
is not permission.

Two of the first assertions written against it were wrong rather than the
code: `_outline_names_the_item(body, "Lab")` returns `"laboratory"` because
`_ABBREVIATIONS` is keyed both ways, and the stem of "Assignments" is the
singular `assignment`.

The report fix is smaller and was the loudest symptom. `total["gained"]` is
accumulated from `_remap_grade_items`, which is the four string tiers and runs
*before* a model is asked anything, so the headline read "0 gained" beside "54
applied" further down — one report contradicting itself about one run. The
two numbers are two facts and are now counted and printed as two, with the
headline saying which tiers its figure covers.

## The Grades tab is three tiers, in that order

2026-12-06. The screenshot Bassem sent of SYSC2310 had, from the top: two
scheme tables, a confirmed-grading-policy box, a row of confidence chips,
three red paragraphs of AI notes — and the grade somewhere below all of it.
Every one of those had been added for a good reason and the sum was unusable,
which is rule 2 (*if a new user needs it explained, it is broken*) measured
rather than argued.

The order is now the rule. `#gradeHeadline` carries the figure at 44px with
the "what do I need" calculator under it; the marks follow, one card per
component with a small source tag off `GradeEntry.source` (the LMS's own name,
"Yours (kept)" for `manual`, "Typed by you" for `''`); and everything that
answers *how did Nexora read my outline* — the schemes, the pass rules, the
detected logic, the weights, the editing — sits behind the single
`#outlineDetail` toggle. Ambiguities stay outside it, as one short sentence
each, because an ambiguity is a thing the student has to decide.

Three sentences were removed outright: "read by a smaller model", "AI
interpretation cannot be guaranteed 100% accurate", and "Nexora used
independent fact extraction…". `scratchpad/seed_grades_tab.py` deliberately
leaves `accuracy_notice` and `verification.passes` in the stored analysis, so
the screenshot proves the template stopped printing them rather than the seed
stopping supplying them.

Moving the scheme cards behind the toggle made `standingLine`'s multi-option
branch false: it ended "the schemes **below** show what each one is still
waiting on", and there is nothing below any more. Fixed in
`static/nexora-standing.js`, which is the one definition both grade screens
read, and which is why it takes no per-page wording — a sentence that names a
part of a page is a claim that was true when written and false after the next
layout change.

The second half of the report was a real gap. Typed marks beat synced ones and
`_apply_synced_grades` records the disagreement as `SyncedGrade.conflict`
(`typed`, `other_lms`, `kept_mine`), the server has projected it as
`conflicts` for months, and **no screen had ever rendered it**. On SYSC2310 the
panel that would have shown it, `#syncedBeforeOutline`, sits inside
`{% if not outline_profile %}` and is dropped once there is an outline — which
is right, because the outline's components replace it. So the student could not
see that Brightspace had posted 68/85 against the 72/85 they typed.
`#markConflicts` renders it above the marks, says plainly that nothing has
been changed, and stays hidden when there is nothing to report.

## Saying that Nexora can be wrong, on the screen where it matters

2026-12-06, Bassem's. Rule 1 — *if Nexora is not sure it says so* — is about
one figure. Every figure on a Grades screen can be individually honest while
the page as a whole reads like a transcript, and a student can only check a
number they have been told to check. So three sentences, and they are three
different promises.

The **permanent line** sits under the grade on every course and has no
dismiss, because it is not news: it is what the number is. The **first-visit
notice** is shown once per account and dismissed for good. **Report a
mistake** is always there.

They are a server constant and one Jinja include, for `_railnav.html`'s
reason: there are two Grades screens — the workspace's Grades tab and
`grade_calculator.html`, which is both the rail's Grades overview and the
calculator — and a copy per page is how two screens come to differ. Two
wordings of one promise is two promises, and the weaker one is the one that
gets quoted back. `/terms` and `store/LISTING.md` make the same promise, so
the constant is quoted in four places and a test fails if a reword reaches
only some of them.

Bassem's wording said "Brightspace", which is right for most of Nexora's
students and false for every Canvas one. A disclaimer that names the wrong
system is exactly the small wrongness that costs the whole sentence its
credibility, so `_student_lms_label` reads the name off the rows the way
`_grade_source_label` already did for the conflict strip, and a student with
nothing synced is told the truth instead: the marks are their own. A course
with no outline gets no "calculated by Nexora from your outline" line at all,
because there is no calculation to qualify — but it keeps the report link,
since a student with no grade where they expected one has the most useful
thing to tell us.

`User.grades_notice_done` is one flag for every Grades screen rather than one
each, and on the account rather than in `localStorage`, both for `tour_done`'s
reasons. `/api/grades-notice` is POST to dismiss and DELETE to re-arm, with no
GET: a state-changing GET is forgeable, and a prefetch would spend the one
time this is ever shown.

The report is the part worth getting right. "My grade is wrong" is a sentence
nobody can act on; the same sentence with the course, the outline title, the
verdict, the component rows and — on a multi-option course — the per-option
standings is a regression test somebody can write. All of it is read on the
SERVER at the moment the report is sent, because a page that reports its own
state reports whatever it is showing, including a stale render, and the figure
in dispute is precisely the one that must not be taken on trust. A test sends
`official_grade: 99.0` in the payload and asserts the stored row does not say
so. No screenshot, nothing uploaded, no mark values — the student's own words
are the only free text. If the engine throws while building the context the
failure is recorded and the report is still saved: a report about a broken
screen must not be lost because the screen is broken.

Calm, not red, and that is a correctness rule rather than a taste one. A
warning colour says "something is wrong with THIS course", which is a claim
about the student's grade. These sentences are about Nexora.

Two additive migrations: `user.grades_notice_done`, and `kind` /
`course_full` / `context` on `feedback`. Verified the way the rules require —
an old-shaped SQLite file built by hand, `DATABASE_URL` pointed at it by
absolute path, `app` imported in a second process — because `db.create_all()`
never adds a column to a table that already exists and reading the dict proves
nothing. Existing rows survived and took the defaults, which means every
account that already exists is shown the notice once, which is right.

## A name that is not a name, and a mark with nowhere to go

2026-12-06. Five findings off `scripts/audit_model_mappings.py` run against
production, all of them silent and all of them the same shape: Nexora had an
answer it was not entitled to treat as final.

**PHYS1004 (user 1) had a component literally called `out of 12)`**, and
twelve synced quizzes mapped into it. It is the tail half of "Quizzes (best
10 out of 12)" split across two lines somewhere upstream. The local parser
already refuses that exact shape — `_looks_like_grading_label` rejects a
closing bracket with no opener, written for a PDF table that put "Assessment"
in one cell and "(out of 12)" in the next — but a model answering JSON reaches
none of that code, so the guard was on one of three paths.

The check now sits in `_normalize_advanced_grading_model`, which every path
runs through. Three structural signals and no vocabulary:
`_component_name_is_readable` refuses an unmatched closing bracket, a name
built only of `_FUNCTION_WORDS`, and a name with no letters in it. It is
deliberately not `_looks_like_grading_label`: that rejects anything containing
"bonus", which is right when deciding whether a line in a PDF is a grading row
and wrong about a component a model has already decided on — "Bonus Quiz" is
an ordinary name.

**It flags and never fixes.** The weight is real even where the name is not,
so dropping the component loses marks the student earned, and renaming it is
Nexora guessing what the outline said. What is available is saying so, in the
place the screen already shows what the outline did not settle, and quoting
the fragment back so the student can find the line it came from.
`unreadable_components` is a field as well as a sentence so an operator can
list every analysis in this state. Confidence is capped at medium rather than
zeroed — the weights may well be right.

**ELEC2607A (user 29) had a Final Exam worth 50 and two midterms worth 20
each recorded as `nofit`.** A model had been asked, said nothing on the scheme
matched, and Nexora filed that as settled: 90% of the course outside the grade
with the student told nothing. ECOR1034B (user 31) had two "Sept 21 / Sept. 09
Class Activity" items worth 10 each in the same state.

`nofit` exists for a good reason — it is the record that the question was put,
which is what stops a course whose one stray item is a safety-training quiz
spending a Gemini call every time its grades are opened. It is a reasonable
answer about an orientation quiz. It is never a reasonable answer about the
final. So `_item_must_be_placed` splits the two: course weight ≥ 5, **or** a
name matching exam/midterm/final/test, and the row is recorded as `unplaced`
instead. The model's look is still recorded (re-asking costs quota); what
changes is who is asked next. The two failure modes are not symmetric, which
is why the signal errs wide: a word added to the list shows a student one more
row, and a word left out files one more row away silently.

Showing them took new markup. A course with an outline does not get
`#syncedBeforeOutline` — the marks are in the cards below — and the Grades tab
rendered the SCHEME, so an item nothing matched was absent from the one screen
a student with an outline ever opens. `#markUnplaced` is the same shape as the
conflict line beside it: one sentence, a button, and a picker per row that is
not pre-selected to anything.

**`nofit` was also permanent.** It is kept across a sync on purpose, and that
is right while the scheme is the one the model was shown — but a re-analysis
replaces that scheme, and the old answer went on applying to a course that no
longer existed. `_reopen_model_decided_mappings` clears `nofit`, `unplaced`
and `unsure` as the analysis's last act, beside the `GradeEntry` delete.
Student answers are untouched: a re-read of the outline is not a reason to ask
them the same question again.

**A revert re-offered what it undid.** `--revert` demoted a model-applied
mapping to `unsure` + `suggested_to`, and `suggested_to` renders as a one-tap
"Yes — it is Labs" beside the item. A revert happens because somebody decided
that mapping is wrong, so that is the same wrong answer wearing a question
mark. It now takes the mapping off and suggests nothing. The decision moved
into `revert_row` so a test can call the real thing rather than restate it.

What stops the model proposing Pre-Lab Quiz → Labs again is not a flag but a
rule. `_stems_match` refuses it because a word in FRONT changes the
assessment — the bug that showed a student with no lab marks "Labs 16/16,
100%" and told them the lab requirement was satisfied. A model answering
"Labs" is overturning that rule, not supplying evidence it lacked. So
`_component_is_buried_in_item` checks before the proposal is stored: the
component's name sitting strictly INSIDE the item's, words on either side, is
refused outright unless `_outline_names_the_item` finds it in the outline's
own words. Buried means strictly buried — a component's name at either END is
the ordinary case the three matching tiers exist for, and a rule that caught
"Assignment 3 Part B" would switch the matcher off.

Two layout bugs fell out of testing the new notice at 800px, both in
CLAUDE.md already and both found again anyway. `.conflict-list` sets
`display:grid`, which out-ranks `[hidden]`, so the unplaced list rendered open
— the conflicts list had an `#id[hidden]` rule and the new one did not. And
the compact `.gc-row` grid crushed its name column to one character at a
container width no media query sees: the row is in a column between a rail and
a sidebar, so the width that decides is the card's. Fixed with a container
query (`@container`, with the media query kept as a fallback) and by dropping
`overflow-wrap:anywhere`, which lets a column's min-content width fall to a
single character.

## A diagnostic that could not see what it was diagnosing

2026-12-06, an hour after the above. All three `explain_grade_mapping` runs
against production came back "courses with a gap: 0, items with no home: 0",
on the three courses the audit had just named. ELEC2607A's Final Exam (50)
and two midterms (20 each) are recorded as `nofit`; the explainer said there
was nothing to explain.

It decided what counted as a gap with `_map_survives_a_sync`, verbatim, and
the comment beside that line said so proudly: "the sync's own rule". That is
the right rule for the sync — it answers *may the next import overwrite
this*, and `nofit` is True for it because `nofit` is the record that a model
was asked. It is the wrong rule for a diagnostic, where "a model was asked
and declined" is the question rather than the answer. Reusing one definition
is right when the two callers are asking the same question, and these were
not. The measurement a diagnostic cannot distinguish from a clean run is the
same failure as the probe that could not distinguish a real D2L route from an
invented one.

`--include-decided` now explains those rows, and it is the default when
`--course` is given: asking about one course is asking why its items are
where they are. The sweep across every course keeps the old view, because
there the settled rows are noise. The row's stored state — `map_source`,
`mapped_to`, `suggested_to`, and whether `_item_must_be_placed` covers it —
is printed beside the tier output, since the two together are the answer and
the gap between them is the bug.

`_item_must_be_placed` is applied where a model answers, so rows filed before
it existed keep `nofit` until their outline is re-analysed.
`remap_grade_items.py --reopen-nofit` is the one-off. It is a relabel and
nothing more: no mapping is made, no mark moves, `_apply_synced_grades` is
not called, and student answers are out of reach by construction because the
query asks for `map_source == 'nofit'`. Both states already render in
`#markUnplaced`, so what it actually buys is an honest state in the database
and a row in the audit script's "unplaced, and too big to leave" list.

`find_unreadable_components.py` counts the other one. The name validator runs
at analysis time and cannot reach a policy already saved, so how many courses
carry an `out of 12)` is a number nobody had. It walks options as well as the
component list — a scheme can state a component only inside one — dedupes by
name so a component repeated across four options counts once, and reports how
many synced marks are filed under each, which is what decides whether a given
course matters today. No `--apply`: renaming is a guess about what the
outline said and dropping it loses the weight, which is why
`_flag_unreadable_component_names` flags rather than fixes. The repair is a
re-read.

## A grade of a fifth of the course, printed like a grade

2026-12-07. The production runs came back and said four things at once. Three
PHYS1004 analyses carry a component name that is not a name — `out of 12)` on
two accounts, `10` on a third, which had CONFIRMED it. ELEC2607A's analysis
found "Labs" and nothing else, on a course whose gradebook holds a Final Exam
worth 50 and two midterms worth 20 each. ECOR1034B's two "Class Activity"
items, Brightspace weight 10, had been filed away as `nofit`.

**The parser bug reproduced, and it was not the one anybody guessed.** The
theory was a split on the parenthesis. Seven plausible shapes of "Weekly
quizzes (best 10 out of 12) 15%" through `_local_outline_analysis` all came
out clean: the qualifier survives on the name where it is on one line, and
`_QUALIFIER_ONLY_FRAGMENT` already refuses it where it is orphaned on its
own. What does reproduce is a quiz row that states a COUNT. A grade table
whose cells are `Weekly quizzes`, `10`, `15%` produced a component named
`10` worth 15 — the lookahead in `_extract_components_from_section` read the
count cell as a different component starting, so it abandoned "Quizzes" and
then adopted the number as a label when the loop reached it. The same gate
let `Quizzes 10 x 1.5% = 15%` contribute a component named `=` worth 15
beside the real one worth 1.5, totalling the scheme to 101.5.

One line fixes both: a label with no letter in it is not a label. Afterwards
the count-cell shape reads `Quizzes 15%`, which is the right name AND the
right weight — the fix recovers a component rather than only suppressing a
bad one. `_component_name_is_readable` gained the other direction at the same
time, because it is now load-bearing: a glued short code (`A1`, `Q3`, `T-2`)
names something, and without that the word test never sees a two-letter word
and would have called it unreadable. That matters more than it did, because
an unreadable name now **blocks the confirm button** — 409 from
`/api/course/<code>/outline/confirm`, read fresh rather than from the stored
flag, since all three PHYS1004 policies predate the check and carry no flag
at all. A false positive there costs a student their grade screen.

**ELEC2607A is a different failure and a worse one.** Nothing was wrong with
the arithmetic: 20% of a course, marked, averages to a number. It was printed
in the place, the size and the wording a grade over a whole course is printed
in, and `_weights_do_not_total` said its sentence beside it — which is the
whole lesson, because a sentence beside a wrong number is still a wrong
number. So there is now a stronger answer than a sentence:
`_scheme_looks_incomplete` withholds the figure. Three structural reasons,
no vocabulary: coverage below 80% (deliberately far from the 99–101
tolerance, which answers a different question), a must-place mark a model
DECLINED, or an unreadable name. The display rule went into
`static/nexora-standing.js` — `headlineHtml` returns the dash, `standingLine`
and `previewLine` return the server's sentence ahead of PASS and FAIL — which
is how one edit reached four screens. A copy per page is how three of them
would have kept printing the number. `unasked` is what keeps it from firing
on every first sync: a row nothing has looked at yet is not evidence an
outline is missing a component.

**ECOR1034B was Nexora guessing in the direction nobody checks.** `Weight:
10` on those rows is category-relative and their category states no weight,
so `_derive_course_weights` recorded `course_weight` None — correctly, and
for the stated reason that a wrong weight is worse than an absent one.
`_item_must_be_placed` then read the absent number as a SMALL one, which is
the same guess facing the other way. An unknown weight is not a light weight:
where the LMS stated a weight of its own and Nexora could not convert it, the
student is asked. For a gradebook that states no percentage anywhere,
`_gradebook_points_total` gives an item's share of the gradebook's own
points, which is computed rather than guessed and still never reaches a
grade. Two cases in `tests/test_unplaced_grade_items.py` went red on that
change, both because their fixtures left an item's size unstated and two
10-point rows make every row half the course. The fixtures now say what they
mean.

**The re-read needed a refusal, not a flag.** An analysis's last act deletes
every `GradeEntry` for the course. That is right for one a student pressed —
a new reading fully replaces the old calculator — and it is not right for one
an operator runs on somebody else's course from a shell, because a mark they
typed exists nowhere else and no sync brings it back.
`scripts/reread_outline.py` checks first and refuses by default, naming each
typed row and its mark; a row with no score is not a mark, so it never
blocks, which is what keeps the refusal actionable. `--force` is the operator
saying out loud that those marks are expendable. `--apply` calls
`_analyze_outline_row` with `guessed=False`: an operator naming the course and
the document is a decision, and `auto=True` would have it refuse as an unasked
reading of a policy already on file.

## Two true numbers and the wrong question

2026-12-09, from Bassem reading production in a browser. Seven findings, and
the first two are the same mistake in two places: a real number, correctly
computed, answering something nobody asked.

**The conflict box compared a typed mark against one ROW.** SYSC2310's Grades
tab said "Midterm — you entered 24/25, Brightspace posted 30/30" and
"Assignments — you entered 10/10, Brightspace posted 20/20". Both Brightspace
figures are really in the gradebook. Neither is the comparison being offered:
30/30 is `Mid_Last_Question`, one question inside a midterm whose total is
`Midterm_Total` 87/90, and 20/20 is `Assignment 0`, one of six that average
to 97%. The projection walked the rows, took the first one flagged for the
component, and printed its points — so the student was being asked to choose
between their own mark and a fragment of the thing it stood for.

`_lms_component_view` is the fix, and it is the same aggregation the sheet is
written with: `_aggregate_component` over the component's whole group, so
total-over-parts, averaged instances and drop rules all apply, and the figure
shown is exactly what `_apply_synced_grades` will store if the student picks
it. It carries `_how_this_was_calculated`'s sentence with it — "read from
Midterm_Total, the total; its parts are not added again" — because a student
choosing between two numbers needs to know which comparison each one is. The
two buttons are new as well: the resolve route has existed since the
two-table design went in and nothing had ever called it, so the screen could
state a disagreement and offer no way to settle it.

**A typed mark was reported as a final result.** The same course said "PASS ·
every assessment is marked", because its owner had typed a final exam mark in
to see what he needed. Every component had a score, so `remaining <= 0`, so
there was an official grade, so the pass rules were answered and the course
was finished. Nothing in the arithmetic was wrong; the input was a plan.

`_marks_waiting_on_the_lms` asks the gradebook, which knows precisely: the
item exists and `_grade_is_released` says nothing has been posted against it.
That blocks `official_grade` on both engine paths — no PASS, no FAIL, no
"every assessment is marked" — while leaving the figure on screen, because
planning with a typed mark is most of what the calculator is for. What
changes is the row: "You entered this. Brightspace hasn't posted it yet",
named off the rows so a Canvas student reads Canvas.

The third condition is the one that makes it safe. `source='manual'` is the
student having been ASKED and having said the mark is theirs, and it is
excluded — without that, a course whose instructor never posts to Brightspace
would sit at INCOMPLETE for ever with nothing the student could do about it.
The row's own button is that answer: "It is final, use mine".

**A proposal nobody will ever be offered was still on offer.** "Pre-Lab Quiz 1
→ Labs? [Yes]" survived `_component_is_buried_in_item` shipping, because the
rule is applied where a model ANSWERS and that row answered weeks earlier.
`suggested_to` is a one-tap Yes, which makes a stale proposal a one-tap wrong
answer. `_suggestion_that_still_stands` re-checks it on READ — the
`_weights_do_not_total` pattern, because a rule that only reaches rows
written after it is a rule half the accounts never get — and the next sync
takes it off the column so `audit_model_mappings.py` stops reporting it.

**"This outline was read by a smaller model than usual."** Removed from the
Grades tab on 2026-12-06 and still in production, because it was never on the
page: it was appended to `ambiguities`, which is the one list a student is
meant to read line by line. It asks them to be more careful without saying
what about, and which model answered is a fact about Nexora's quota. The log
line, the `/admin/health` entry and the confidence cap stay.
`tests/test_policy_review.py` had pinned the sentence's existence; it now
pins its absence, which is the stronger invariant.

**The confirm card was inside the collapsed audit.** Bassem asked for the
unsettled items to appear in the one-tap "Does this look right?" card,
because that is the moment they are for — and they were only in the collapsed
"How Nexora read your outline" section, which is below the button and which
nobody opens once the button has been tapped. Reading the template to put
them in the card turned up something worse: the card itself, the ambiguities
and the Looks right button were all inside `<details id="outlineDetail">`,
closed by default. An unconfirmed course reports no grade at all — the engine
refuses — so confirming is that course's only useful action, and it was one
click away behind a toggle labelled as an audit. The card now sits above the
marks; the editable chips stay behind the toggle, which "Something's wrong"
opens. `_ambiguity_lines` is one definition for both places, four lines in
the card with a count of the rest.

**Clicking a course on the Grades page opened a second grade screen.** The
rail's Grades link is a term overview, and drilling into a card rendered this
page's own calculator: Step 1/2/3, an upload box, four big cards, "Fix this
scheme", "Ask about this outline". That is the workspace's Grades tab written
a second time and longer — and a second implementation of a grade screen is
what most of this file is about. Rather than extract the compact tab into a
partial and leave two client-side engines in place, `?course=X` now redirects
to `/course/X?tab=grades`: one layout, one implementation, maintained in one
file. `what_if=1` keeps the hypothetical workbench here, because a what-if
must save nothing and the workspace's rows save as you type.

The picker's non-academic filter is the same `is_hidden` problem as the
dashboard's: `_looks_non_academic` is consulted only when a row is CREATED,
so every account imported before it still lists its EHS, AODA and
orientation shells. Read fresh here, and never over a course carrying a
policy or a mark — the two failure modes are not symmetric, and hiding a
course a student is actually using loses them their grades.

**"Needs fetching or upload", beside the document the university filed.**
Brightspace files the outline as a PDF and its content API hands over a title
and a description, never the document, so the row arrived with an empty
`content_text` and the page asked the student to upload a file it could see
the link to. The fetch can only happen in the browser, signed in, which is
why there is an extension; what must not move there is the decision.
`_outline_bodies_to_fetch` names the document on the server — finder
`confident`, body under `_OUTLINE_BODY_MIN`, `_lms_link` allowing the URL,
one document per course — and rides back on `/api/sync/content` as
`fetch_bodies`. The extension calls the `fetchAndProcessLecture` it already
had and decides nothing, which is the same split as every other line that
interprets an LMS payload, and a test reads its source to say so.

## Points out of twenty-three are not a fifth of the course

BIOL1103 on production, 2026-12-09. The Grades tab printed CHECK and no grade
at all, because two items were "too big to leave out": `Lab Introduction Quiz`
and `Lab Plagiarism Quiz`. Both are orientation quizzes. Both carry **no course
weight whatsoever**. What they do carry is a maximum: 23 points and 22 points.

`_gradebook_points_total` existed to give a points-only gradebook a computed
share — if every item in the book is marked out of something and nothing states
a weight, an item worth 23 of 180 points is worth about 13% of the course, and
13% is worth asking about. That reasoning is sound for a gradebook that really
is points-only. BIOL1103's is not: it states weights for Labs, the Midterm and
the Final, and the two orientation quizzes sit in a category with no weight at
all, which is the gradebook saying they are not part of the grade.

So the points share was computed anyway, came out above
`GRADE_ITEM_MUST_PLACE_WEIGHT`, and `_item_must_be_placed` said both marks had
to be placed. `_scheme_looks_incomplete` then saw must-place items with nowhere
to go and withheld the figure — a student with every real mark in was shown no
grade because of two quizzes worth nothing.

**A weight is never a max score.** That rule was already in CLAUDE.md, written
after a contribution was read as a mark. This was the same error wearing a
different hat: a count of points was read as a share of the course.
`_gradebook_points_total` is deleted.

### Asking and withholding are two different questions

Deleting the points share alone would have broken the other direction.
ECOR1034B's "Class Activity" rows state `Weight: 10` with `course_weight`
None — the 10 is category-relative and the category states no weight — and the
rule earned there is that **an unknown course weight is not a light one**: ask
the student. If "no course weight" simply meant "ignore", that rule would be
gone.

The two needs are not the same question, so they are no longer the same
predicate:

* `_item_must_be_placed` — is this worth ASKING the student about? A stated
  `lms_weight` with no derivable course weight still qualifies. ECOR1034B is
  unchanged.
* `_item_blocks_a_grade` — is this worth WITHHOLDING a grade over? Only a
  **course weight** of at least `GRADE_ITEM_MUST_PLACE_WEIGHT`. Nothing else.
  A points total never reaches it, and neither does a name.

Asking costs a tap. Withholding costs the student the only number they came
for. They were never the same decision and should never have shared an answer.

### An orientation quiz is not part of the scheme

`_looks_like_orientation_item` is the second half, and it is a **precondition
plus a signal**, the shape `_looks_non_academic` uses one screen over: the
item must state no course weight **and** its name must say introduction,
orientation, plagiarism, academic integrity, syllabus, welcome, getting
started or safety **and** `_MAJOR_ASSESSMENT_RE` must not match it. A weighted
"Integrity Midterm" is a midterm. The word on its own decides nothing.

Such an item is not must-place, never blocks a grade, and — the part that was
missed first time — **is not matched by name either**.

The corpus case failed on its first run with `Labs: expected 90.0%, got 94.0`
and no uncovered items at all. The two quizzes were not sitting unplaced; they
were being filed *into* Labs. `_stems_match` is a prefix on a token boundary in
either direction, and "Lab" is a prefix of "Labs", so `Lab Introduction Quiz`
matched the Labs component and its 23/23 was averaged in with the real lab
marks. The scheme was not blocked any more — it was quietly wrong, which is
worse. `_map_grade_item` now skips the name and category tiers for one of
these (the id tier still runs: an `AssociatedTool.ToolItemId` is the LMS
stating the join, not a guess), and the model-apply path and
`_suggestion_that_still_stands` refuse it the same way
`_component_is_buried_in_item` is refused — `_outline_names_the_item` remains
the one licence to overturn a string rule.

No `map_source='skip'` is forged for them. That value means the student
decided, and they have not. The effect is "not part of my scheme" without the
claim.

`tests/corpus/item_weight.py` carries the shape: weights on Labs, Midterm and
Final, a weightless orientation category holding two point-scored quizzes, and
the expectation that both are uncovered, neither must-place, neither blocking,
`scheme_incomplete` None and the grade reported.

### Two buttons that said nothing

From the same report. "Review" and "Place them" are what the toggles over the
conflicts list and the unplaced list said. Neither names what pressing it does
or how much work it is. They now count: "See the 3 differences" and "Choose
where 4 marks go", singular where there is one.

And the CHECK box — the panel that appears when the scheme is too thin to
report — offered **Read my outline again** whatever the reason. For an
unreadable component name that is the right fix. For marks with nowhere to go
it is not: the outline is fine, and re-reading it deletes every typed mark for
the course. `paintReread` now takes the button from
`scheme_incomplete.reason`, and an `unplaced` reason offers "Choose where they
go", which opens the list it is talking about instead.


## Where every course stands, and a sync that keeps failing

Bassem's, 2026-12-09, after the BIOL1103 round: course status on every Grades
card and on the dashboard — On track / At risk / Off track, always with the
reason and one next step, riskiest first, and never based on a typed mark the
LMS has not posted.

### A verdict is arithmetic or it is nothing

`_course_status` says one of four words, and every one of them is answerable
from `_rule_verdict`'s own vocabulary. Nothing here invents a margin:

* **Off track** — a pass rule has already failed, or `course_high` (the
  ceiling: full marks on everything outstanding) is below the pass mark. There
  is no arrangement of the remaining work that passes.
* **At risk** — reachable, but the rest of the course has to average more than
  what has been achieved so far. That is a comparison between two numbers the
  engine already computes, not a threshold somebody chose.
* **On track** — above the pass mark, with no failed rule.
* **Waiting** — nothing is marked. `completed_weight`, not the standing,
  decides this: a standing of 0 with nothing marked and a standing of 0 with
  everything marked are opposite facts.

A reading too thin to report (`scheme_incomplete`) returns **no status at
all**. A card that cannot state a figure must not state a verdict either; the
one that says "CHECK" is already saying the honest thing.

Two orderings were wrong before a browser ever saw them, and both were caught
by writing a case rather than by reasoning:

`test_a_ceiling_under_the_pass_mark_is_off_track` failed with
`at_risk != off_track`, and the code was right: zeros on a 40% Labs and a 30%
Midterm leave a 30% final that cannot reach a 50% pass mark — but the first
draft of that fixture left exactly 50% outstanding against a 50% pass mark,
which is reachable, precisely. Exactly-reachable is not off track.
`test_a_course_that_can_still_reach_the_pass_mark_exactly_is_not_off_track`
pins the boundary.

Then the same test failed on the sentence: the failed-rule branch ran first
and used the rule's own message, which for an overall minimum is often the
bare label "Overall course minimum" — true, and useless. The ceiling sentence
now wins, because it says the number.

### The card must not print two different averages

The browser caught what twelve tests had not. SYSC2310A's card read
"79.29–80.82% so far" beside "you are averaging 96.3%". Both were true. The
figure is computed from every mark including a typed, unposted Final Exam; the
verdict is computed from `_posted_result_for_status`, which blanks every
`provisional_component` through `_hypothetical_rows` and asks the engine
again — because Bassem's rule is that a verdict may never rest on a mark the
LMS has not posted. Two correct numbers, no explanation, and a student left to
guess which one Nexora means.

The verdict still ignores the typed mark. The card now says so: "The Final
Exam you entered is not counted here: Brightspace has not posted it yet."
`_student_lms_label`'s reasoning, one screen over — naming the wrong LMS costs
the sentence its credibility.

The same visit caught "Overall course minimum" being printed as the *next
step*. A next step has to be something to do. The pending rule is now chosen
structurally rather than by its wording: `_evaluate_pass_rules` carries each
rule's `type` through into its result (it had not before, so downstream code
had nothing but the sentence to go on), the overall minimum is never a next
step — the figure beside it already states the pass mark — and a message with
no digit in it is a label, not advice.

### Riskiest first, said twice

`_grades_overview` sorts on `_COURSE_STATUS_RANK`, and the route sorts again
on the same key with the code as a tie-break. Both, deliberately: the route's
own `overview.sort(key=lambda c: c["code"])` had silently undone the first
one, and the page shipped with the at-risk course third. A second sort
downstream is how an ordering gets lost, so neither screen now depends on the
other remembering. The DASHBOARD's course grid is deliberately not reordered —
it is sorted by code because reordering it made courses look dropped.

### "Sign in again" is not an answer the second time

Bassem's, same day: if a sync fails twice in a row, show the specific reason
and one concrete fix, never a repeated "sign in" prompt.

The extension said one sentence for every failure that looked like an expired
session — "Open Brightspace, sign in again, then sync" — and said it again
every hour, for as long as it kept failing. If signing in fixes it, it fixes
it the first time. The second time, the instruction is the problem.

Three columns on `User`, for `reminded_at`/`reminder_state`'s reason — they
are three facts, not one: `sync_fail_count`, `sync_fail_code`, `sync_fail_at`.
Three rules hold the count honest:

* a **different** code resets the run. Two different problems in a row is not
  one problem twice, and escalating on the raw count would tell a student that
  signing in has not helped when nobody asked them to sign in.
* only a **success** clears it. A run is consecutive failures.
* **nothing is said on the first failure.** A sync that fails once and works on
  the retry is ordinary. An alarm on every one of those is how a student
  learns to ignore the one that matters.

`_SYNC_TROUBLE` and `_SYNC_TROUBLE_AGAIN` are two sentences per code and a
second pair for the second time, and a test asserts that every code has both
and that they differ — a gap in the table would quietly fall back to the
generic pair for exactly the failure somebody bothered to name.

**The extension classifies and the server writes the sentence.** `troubleCode`
in the worker is the only thing that can see a missing tab or a refused
permission, so it maps the failure to a code and `POST /api/sync/failed`
answers with what to say. That is the rule the whole extension follows — it is
transport — and it has a second edge here: the wording of what to do about a
failing sync can be corrected on a deploy instead of waiting on a Web Store
review, which is exactly the situation in which waiting is worst.

It is on Nexora's own pages too, not just in the popup. The rail's "last
synced" line cannot say that syncing is BROKEN: a sync that has not worked
since Tuesday and one that is not due until tomorrow print the same date.
`sync_trouble` is read in the context processor for `sync_seen`'s reason — the
rail is on every page — and shown only from the second failure. Amber, not
red: nothing of the student's is lost or wrong, their marks are simply not
arriving, and the colour that means "your grade is in danger" has to keep
meaning only that.


## The 2026-12-24 production audit, part one: correctness and security

Bassem went through the live site as a student on build `8fd186c`, with real
students already using it, and came back with twenty-eight findings. He asked
for them in two pushes, correctness and security first. These are those.

### Two true numbers for one course

The Grades overview printed `CCDP 91.22%` as the headline with "you are
averaging 90.6%" in the sentence directly under it. ELEC read 89.50% / 90.8%.
MATH read 95.00% / 100%. Three courses, three pairs of figures, all six of
them arithmetically correct.

The cause was that the card had two sources. The FIGURE came straight off
`_compute_official_result`, which counts every mark on the sheet including one
the student typed in to see what they needed. The VERDICT's sentence came off
`_posted_result_for_status`, which takes those marks back out and asks the
engine again — the rule from the previous round, that a verdict may never rest
on a mark the LMS has not posted. Both halves were doing exactly what they
were written to do, and together they told the student two things.

`_result_as_reported(user_id, course, result)` is now the single place either
is read from, and it returns `(the result a screen may print, the marks it had
to leave out)`. The overview, the dashboard card and `/grade-outcomes` all go
through it, which is what makes the figure and the sentence incapable of
parting company again.

Two things nearly went wrong writing it. The first draft fell back to the
unfiltered result when the posted-only engine call failed, while still
returning the list of excluded marks — which would have printed a figure
counting the typed mark beside a sentence saying it was excluded, the exact
contradiction being fixed, one layer deeper. It returns `None` instead and the
caller uses the `unavailable` state it already has.

The second is subtler and is the reason this cannot simply blank the marks:
blanking them also clears `component_rows[].provisional`, and that flag is
what draws the row's "It is final, use mine" button — the only way a student
can ever make a typed mark count (`source='manual'`, which is the one thing
standing between a course whose instructor never posts and a permanent
INCOMPLETE). So `_result_as_reported` re-sets `provisional: True` on the
matching rows, and the route re-attaches `provisional_components`.

A what-if is never filtered through it. A hypothetical is the one place a
typed mark SHOULD count, because it is the question being asked; the
exclusion belongs at the reporting layer and `_hypothetical_rows` is pinned by
a test that reads its source.

### A requirement already met is not a requirement

SYSC2310 showed `PASS 90.00%` with "You need 27% on the final exam" beneath
it. The need line is computed from what is outstanding, and nothing was
outstanding — the figure it was advising about had already been counted into
the figure above it. `needSentence` now returns `''` once there is an
`official_grade`, and `paintReread` hides the line rather than emptying it, so
no stray label is left behind.

### The outline's drop rules, in the conflict check

The Assignments row read "Brightspace 97.5% (average of 6), yours 100%" and
asked the student to resolve the difference. There was no difference: the
outline drops the lowest of the six, which takes 97.5% to exactly 100%.

The drop could not be read off `SyncedGrade.drop_lowest` — that is
Brightspace's own `NumberOfLowestToDrop`, and this course's gradebook does not
state it. The outline states it, as a `selection_rules` entry whose named
members (`Assignment 1`, `Assignment 2`, ...) are not components on the sheet
at all. That shape is one `_virtual_components` silently discards:
`_find_grade_row` returns None for every member, `vals` comes out empty and
the rule is skipped.

That discarded shape became the signal. `_outline_drop_counts` reads exactly
the rules nothing else claims — if any member IS a component on the sheet, the
rule is choosing BETWEEN components, `_virtual_components` owns it, and
reading it here as well would drop a mark twice. The count then reaches
`_component_records` (so the engine's own figure has it), `_apply_synced_grades`
and `_lms_component_view` (so the conflict box compares like with like).
`_aggregate_component` already refused to apply a drop until every instance is
marked, so no new guard was needed.

### Zero is a price, not a gap

A `Pre-course Quiz` worth 0% of the course was being put to the student to
place. `course_weight` None and `course_weight` 0.0 are opposite facts and the
code read them as the same one: None is "Nexora could not work out what this
is worth" — the ECOR1034B finding, and a reason to ASK — while 0 is the course
saying this item cannot move the grade by any amount, which settles the
question outright. Asking where a 0% quiz goes asks a student to make a
decision that cannot have a consequence.

The corpus caught the danger in that on the first run, which is what the
corpus is for. In a points-based gradebook every item can carry `Weight: 0` —
the course is marked out of points and nothing is priced in percent — so
reading a bare zero as "worth nothing" would quietly drop the entire book.
`_gradebook_prices_anything` is the precondition and the whole of what makes
the rule safe: a zero means zero only where some OTHER item is a real number.
It is read off the whole gradebook rather than one row, threaded through every
call site that decides this (the sync, the re-map, the model-apply path, the
uncovered list, the panel), and its default is False — which is the behaviour
Nexora had before the rule existed.

No `map_source` is forged. 'skip' means the student was asked and answered,
and inventing that is the one thing none of this may do; the item is simply
never asked about, never blocking, never listed and never matched by name or
category.

`tests/golden/parts_totals_and_two_schemes.py` lost `Pre-course Quiz_2026`
from its `uncovered_items` as a result, and the corpus gained two cases: the
zero-weight item that is not asked about, and the points-only gradebook where
every item reads 0 and the rule must not fire.

### The confirm gate, wherever the button is

PHYS1004's saved analysis carries a component called `out of 12)`.
`/outline/confirm` has refused that with a 409 since the readability check
shipped, and the workspace knew it and printed the re-read offer. The
calculator did not: it rendered "Looks right", took the tap, and handed back
the error. A gate enforced where it happens to be written down rather than
wherever a student can press the button is not a gate.

`_policy_preview` now carries `needs_reread` and `reread_sentence`, read
FRESH — the saved PHYS1004 policies predate the check and carry no flag, and
one of them is already confirmed. The workspace stops rendering
`#confirmOutlinePolicy` entirely; the calculator prints the sentence and the
way out instead of building its own button.

The warning printed twice because `_flag_unreadable_component_names` files its
sentence as an ambiguity — rightly, since the collapsed detail is the record
of everything the reading could not settle — and the card also prints it as
its own block with the re-read beside it. The card now reads
`_ambiguity_lines(analysis, skip_unreadable=True)` and the detail reads the
full list, matched by the sentence `_unreadable_names_sentence` produces
rather than by any word in it, so this can never start filtering a student's
real ambiguity that happens to mention a name.

And the banner pointed the wrong way: `unconfirmedNote` renders inside the
grade panel, which sits ABOVE the confirm card, and it said "confirm the
grading policy above". It names no direction now, which is `unconfirmedNote`'s
rule anyway — one sentence, naming no button.

### The feed address was printed in clear text

`/connect-brightspace` rendered the Brightspace calendar feed URL as
`<input type="text">`. That address is the whole credential: the token in it
opens the student's entire calendar to anyone holding it, with no sign-in and
no second factor, and the page is one people open in libraries, in lectures
and on shared screens. It is a password field with a Show button now — still
editable, still pasteable, and reading it over somebody's shoulder takes a
deliberate click.

### A course that does not exist rendered a workspace

`/course/<anything>` rendered a complete workspace for any string: empty tabs,
live buttons, and an outline intake that would have written a grading policy
for a code somebody mistyped. A page that behaves as though a thing exists is
a claim that it does.

`_course_exists_for` is five `LIMIT 1` existence queries, short-circuited —
and deliberately not "is there a `SyncedCourse`". A course exists for a
student who uploaded an outline and never synced, or who typed marks in by
hand, and 404ing on those would have deleted real work from under them. The
404 writes nothing, which is pinned per table with a commit inside the same
session, because the Flask test client tears its own session down with a
rollback.

A second account was set up and every door tried: the workspace, the engine
asked directly for the other account's course, the JSON routes that take a
course in the path, and the `.ics` feed. Each account's feed carries exactly
its own deadlines, and an address nobody minted answers for nobody.

### Feedback was saved and never sent

Both paths — the Feedback page and "Report a mistake" under every grade —
wrote a `Feedback` row and stopped. The page said "Thanks. Your feedback was
sent." Nobody was reading the table, so every report any student has ever
filed has been sitting in Postgres unread, and the sentence on the screen was
a claim about something the app did not do: rule 3, on the most sensitive
screen there is.

`_email_feedback` sends it to `SUPPORT_EMAIL`, with the course, the kind, the
user id, the recorded time, the message and the server-computed context. The
ORDER is the rule, and it is `reminded_at`'s: the row is committed by the
caller BEFORE the message is attempted, so a mail server that is down, slow or
misconfigured cannot cost a student their report. A failure logs the exact
SMTP error (`send_email` already does) plus the row id, because "a message
failed" is not actionable and "feedback 41 is on file and was not delivered"
is. The student is told their feedback was received, because it was, and is
never shown an error about Nexora's own mail setup. With no SMTP configured
nothing is attempted and the state is said out loud in the log.

`scripts/list_feedback.py` reads the backlog: read-only, no `--apply`,
`default_transaction_read_only` enforced after the import because importing
`app` writes. It prints the student's own words, because reading them is the
point, and a user id rather than a name or an address.

`/feedback` was also stamping `created_at` with `datetime.now()` while
`/api/grades/report` used `utcnow()`, so the two paths sorted wrongly against
each other in the one table an operator reads by time.


## Conventions

- Match the surrounding style in `app.py` — it is dense and compact in places;
  don't reformat neighbouring code.
- **Never insert a helper directly above a `def` that has decorators on it.**
  `@app.route(...)` and `@login_required` sit on the lines above the function
  they decorate, so a helper dropped in between silently steals them: the route
  disappears and the helper becomes the view, which fails as
  `TypeError: missing 1 required positional argument` on every request. Put new
  helpers above the decorator line, or well away from routes.
- Comments explain *why*, usually referencing a bug that motivated the line.
- New assessment logic gets a test in `tests/`.
