# Part 2 — full audit

Read-only. Nothing in this pass was changed; this is the report the plan asks
for before Parts 3–6 are built.

**How it was done.** The security half is a route-by-route reading of `app.py`
(107 routes) against your checklist. The page half was done by *running* the
app against a seeded local database and looking at the screens as three
people: a brand-new account with nothing in it, an existing student with two
courses, three marks and four deadlines, and a recruiter who reads the public
pages and leaves. Every finding below was reproduced, not inferred — where I
could only read the code and not drive it, it says so.

Two accounts were seeded into the local SQLite dev database (which was empty).
Nothing touched production.

---

## The one-line verdict

**Nothing here leaks another student's data, and the grade engine's new
tri-state rules are correct on screen.** What is wrong is almost entirely
rule 1 and rule 3: the app tells the student things that are not true — a
sidebar that says "no course data yet" to someone looking at their courses, a
landing stat that cannot report a failure, a grading-policy panel that claims
four AI stages that did not run, and a privacy policy that does not mention it
syncs grades.

Two security gaps are real but latent. One is a one-line fix.

---

## A. Security

Your checklist, item by item. **Four of the seven come back clean**, which is
worth stating as plainly as the failures.

### A1. Ownership — clean, except one line

Every id-bearing route filters on the signed-in account. I checked all nine
(`update_event`, `delete_event`, `restore_event`, `complete_task_group`,
`timetable_block`, `study_session_state`, `update_day_note`,
`clear_course_colour`, `delete_group`) and every `/api/course/<code>/*` query,
including the multi-line `filter_by(` calls that a quick grep misses
(`app.py:4197, 4201, 8218, 8514, 8835, 10106, 13824, 17797`). All scoped.
`/course/<code>` cannot show another student's course.

**The exception — `app.py:9303`, `_session_links`:**

```python
found = Task.query.filter(Task.id.in_(list(ids)[:400])).all()
```

No `user_id` filter. It is **latent, not live**: the ids come from the
student's own `StudySession.task_id` rows and no route lets a client supply
one. But it is the only unscoped id query in the file, it would leak another
student's `source_link` (their LMS URL), and it is one line to close.

### A2. The shared outline cache — does not exist

There is no cross-user cache to leak from. The only module-level mutable is
`_gemini_model_cooldowns = {}` (`app.py:3135`), which holds model names and
timestamps and no user data. Every analysis is per-account on
`CourseOutlineProfile(user_id, course_full)`. **Clean.**

### A3. Auth on state-changing routes — clean

The seven routes with no `@login_required` that change state all authenticate
through `_extension_user_from_request()` → 401 first:
`/api/sync/process-content`, `/api/sync/courses`, `/api/sync/status`,
`/api/sync/content`, `/api/sync/grades`, `/api/sync/file`,
`/api/canvas/ingest`.

**But `/api/sync/process-content` is the only one of the seven with no
`_entitlement` check.** The other six return 402 for an expired account; this
one does not. Latent while `BILLING_ENABLED` is off — live the day it is
turned on, and it is the route that can spend Gemini vision quota (A5).

### A4. CSRF — one layer, and two routes it does not cover

There is no CSRF token anywhere. `SESSION_COOKIE_SAMESITE = "Lax"`
(`app.py:100`) is the entire defence, and the comment there is honest about
that. Lax covers the JSON endpoints well (they also need a content type that
forces a preflight), but it does **not** protect state changes reachable by
GET, and there are two:

- `/logout` is `methods=["POST", "GET"]`. I confirmed it live: a plain
  navigation logged the session out. Any page can sign a student out with an
  `<img src=".../logout">`. Nuisance, not a breach.
- `@app.get("/sync")` triggers a calendar-feed sync on a GET.

### A5. Rate limits — the one claim in CLAUDE.md that is false

`AI_LIMIT` ("150 per day; 40 per hour"), login (10/min; 60/hour), signup and
the password routes are all sensible, and `_rate_limit_identity` keys on the
account when signed in, which is the right call.

CLAUDE.md says *"`AI_LIMIT` guards every Gemini-backed route"*. **It does not
guard two of them.** Both reach `_extract_uploaded_course_file`, whose image
branch calls Gemini Vision (`app.py:4647`) whenever local OCR is absent or
thin — and Render ships no Tesseract binary, so **in production every image
upload is a Gemini call**:

| Route | Auth | `AI_LIMIT` |
|---|---|---|
| `/api/course/<code>/material/upload` (`12284`) | `login_required` + `requires_active` | **none** |
| `/api/sync/process-content` (`4662`) | extension token | **none**, and no entitlement check |

Both fall back to the global 600/hour. Six hundred vision calls an hour on a
free key is the whole quota, taken by one account.

Two smaller notes: login has **no per-account throttle**, so a password spray
across many addresses at one account is unbounded (60/hour is per IP); and
with `memory://` storage every limit is really N × the worker count, so the
numbers mean what they say only once `REDIS_URL` is pointed somewhere.

### A6. Secrets — clean

No secrets in code (only test fixtures). `SECRET_KEY` refuses to boot in
production without it (`app.py:83-95`). The Gemini key travels in the URL but
**nothing logs a URL, endpoint, token or key** — I grepped every
`logger.*` call for it. Sentry has PII off.

### A7. Extension tokens — scoped? no. Revocable? not really.

`secrets.token_urlsafe(32)`, which is fine. The problems are around it:

- **Stored in the clear** in `User.extension_token`, unlike the Canvas token,
  which is Fernet-encrypted on the reasoning that it must be replayed. This
  one is replayed on every sync too.
- **Reachable from every signed-in page.** `app_base.html:76` does *not* print
  the token (I first read it that way and it is worth being exact): the page
  fetches it from `/api/sync/extension-key` when the extension's bridge
  announces itself. But that endpoint is a same-origin GET that never rotates,
  and the only check on the announcement is `e.source !== window` — which an
  injected script satisfies. So any XSS anywhere in the app can simply call it
  and walk away with a permanent, full-account sync credential. Same severity,
  different mechanism.
- **Not scoped.** One token imports courses, content, grades *and* uploads
  files. There is no read-only form of it.
- **No revoke control.** POST to `/api/sync/extension-key` rotates it, but the
  only two callers are on the connect page (`connect_brightspace.html:252`,
  `:296`); nothing is labelled "revoke this".

### A8. Leftovers

`/outlook-test`, `/outlook-test/start`, `/outlook-test/callback` are live in
production behind `_outlook_test_admin_only()`. Gated, but they are debug
routes on the public app.

---

## B. Public pages — false claims

Your list had seven. **Three are already fixed** (the "Free for 30 days"
claims on the landing page, `/signup` and the public reader are now
conditional on `billing_enabled` and read "Free while we are in beta"). One
turns out to be **true already**. Three stand, and I found four more.

### B1. ✅ Already true: "every card carries the slide it came from"

I traced it end to end rather than assuming. The schema carries
`"source": "Slide 1"` on every card, question, concept and section
(`app.py:14092-14095`); the prompt asks for it four times
(`_STUDY_TOOL_BRIEFS`); `renderArtifact` renders it through `esc()` on all
four artifact types; and the deterministic fallback fills it too. **Leave it.**
The only soft spot is that it is the model's word, unverified — there is no
`_verify_quote_in_source` equivalent for slide numbers — so if you want to be
strict, "as the model read it" is the honest qualifier.

### B2. ❌ "<60s from upload to your real grade" — false

`landing.html:265`. Outline analysis alone is 37–39s of Gemini, and your own
measurement of the default chain was 46.8s. Then the student has to **confirm**
the policy (`_compute_official_result` refuses to report a grade from an
unconfirmed one) and enter or sync marks. There is no path where 60 seconds
ends in a real grade.

### B3. ❌ "16/16 grading patterns handled" — a stat that cannot fail

It renders as `{{ corpus_cases }}/{{ corpus_cases }}` — **N over N**. It will
say "17/17" the day someone adds a case, whatever the run returns. And your
own last recorded corpus run (2026-11-09) was **15/16**, with
`multi_option_eligibility` documented as model-dependent. This is the same
shape as "0 due this week" above five items: a number structurally incapable
of describing what it claims to describe.

### B4. ❌ The demo feed is six weeks stale — and contradicts itself

`landing.html:301-307`. Today is 3 December. The feed shows:

| Shown | Pill | Reality |
|---|---|---|
| Today / Thu | Due 6pm / 3 days | fine, relative |
| **Oct 18** | **2 WEEKS** | 6½ weeks *past* |
| **Oct 21** | **3 WEEKS** | 6 weeks *past* |

The dates and the pills beside them disagree with each other *and* with the
calendar. The 3D hero card also prints a hardcoded `'October'`
(`landing.html:489`).

### B5. ❌ "keeps deadlines … current without you opening Brightspace again"

`landing.html:272`. **Half true, and the half that is false matters.** I read
the worker: the alarm fires `syncAllCourses('automatic')`, which uses
`brightspaceFetch` against the stored origin and needs no tab — so background
sync is real. But:

- it stops the moment the university session cookie expires, which is hours,
  not a term. The code knows this: it has a `connectionExpired` state and a
  notification reading *"Open Brightspace and sign in again."*
- Chrome has to be running.
- **new** courses still need an open Brightspace tab (`findBrightspaceTab`
  throws otherwise).

"Again" promises never. Claim what happens: current in the background for as
long as your university session lasts.

### B6. ❌ New — the grades demo contradicts its own evidence

`landing.html`, section 02. The quoted outline says *"pass the final
examination (at least 50%), and achieve at least 4/10 on the lab component"* —
and the table beside it labels **Assignments** `min 4/10` as well. The outline
text shown says nothing about an assignment minimum. On the one section whose
whole pitch is *"so you can check it rather than trust it"*.

### B7. ❌ New — "CONFIDENCE 100%" is a number Nexora never shows

The demo badge reads 100%. In the real product confidence is capped by
`_scheme_is_uncorroborated` (40), by `small_model_used`, and by the
flash-lite path. Showing 100% sets an expectation the app is deliberately
built never to meet.

### B8. ❌ New — "4 AI passes per outline"

The pipeline is documented everywhere as **three** stages; the fourth call
only happens on a repair. Printed as a flat measurement.

---

## C. Privacy policy — highest priority of the public pages

You were right that it is out of date, and it is worse than "doesn't list
grades": three of its statements are now false.

### C1. It does not disclose that the extension sends grades

The "What the browser extension does" list has five bullets — courses,
deadlines, announcements, links, and lecture text. **Grades are not one of
them.** The extension reads all three D2L grades endpoints
(`background.js:731-737`) and posts them to `/api/sync/grades`. The Canvas
section *does* say "your own marks"; the Brightspace section does not. This is
the single most sensitive category the app collects and the policy is silent
on it.

### C2. "Nothing is granted at install" — false

`manifest.json` grants `https://*.onrender.com/*` as a **host permission** at
install, plus a `content_scripts` entry that runs `nexora-bridge.js` on your
own site at `document_start`. The university origin is indeed optional and
asked for one at a time, which is the good part — but the sentence as written
is not true.

### C3. The `notifications` permission is missing

The manifest declares `storage, alarms, tabs, scripting, **notifications**`.
The policy's "Permissions, and why each one exists" list has four of the five.

### C4. Lecture text is not only sent "when you ask"

The policy says the text of a file is sent *"**only** for the specific file you
ask Nexora to summarise, analyse, or turn into study tools"*. In fact the sync
fetches a body automatically whenever a stored item is shorter than ~120
characters (the `needs_content` branches) and posts it to
`/api/sync/process-content`. That is ordinary sync, not a request.

### C5. "It does not read anything outside your LMS"

It also reads Nexora's own pages, via the bridge content script, to pick up
the session's pairing key. Benign, and one sentence fixes it.

---

## D. The help page

**It contradicts itself inside one section.** "Using Canvas instead?" opens
with *"There is no extension to install"* and ends three paragraphs later with
*"Install the Nexora Sync extension, open Canvas, and press Import."* Both are
true of different cases; as written the reader cannot tell which applies.

It also never mentions **grade sync** at all, which is now one of the main
things the product does, and the troubleshooting advice *"Open the item in
Brightspace once so it can be read"* describes a mechanism that is not how
`/api/sync/process-content` works.

---

## E. Logged-in pages

### E1. 🔴 The sidebar tells every extension and Canvas user they have no data

This is the worst thing in the audit and I found it by looking at the screen.

`app_base.html:29` reads `current_user.last_sync`. That column is written in
exactly one place — `save_sync_result()` — which is called **only from the
`.ics` calendar-feed paths**. The extension's `/api/sync/courses`,
`/api/sync/content` and `/api/sync/grades` never touch it, and the Canvas sync
writes `CanvasAccount.last_sync` (`app.py:17673`), a different column on a
different table.

So on **every signed-in page**, a student who connected the way the product
tells them to sees:

> ● Not synced
> Nexora has no course data yet.
> Manage sync →

…beside a dashboard listing their courses and deadlines. I reproduced it: two
courses, four deadlines, three marks on screen, and the rail saying there is no
data. It is the "37 courses in the extension, 11 on the dashboard" bug one
screen over, and the link under it sends them to connect again.

### E2. 🔴 The grading-policy panel claims four AI stages that did not run

`course_workspace.html:313`, rendered **unconditionally**:

> "Nexora ran independent fact extraction, policy compilation, adversarial
> verification, and mathematical checks."

That sentence appears for every policy, including one produced by
`_local_outline_analysis` — the deterministic parser, with **no AI involved at
all** — and for the single-call analyzer, which runs one pass. On the one
screen in the app that asks a student to sign off on how their grade is
calculated, it is a specific, confident claim about provenance that is often
false. Rule 3, at the highest-stakes point in the product.

### E3. 🟠 "19.00 of 25 pts" under a midterm the student entered as 38/50

Grade calculator, `grade_calculator.html:1081`:

```js
b.textContent = (now / 100 * w).toFixed(2)
contribution.append(b, document.createTextNode(` of ${w} pts`))
```

These are **weight points** — percent × weight — and the figure is useful. The
problem is the label sits directly under the mark-entry boxes, and the rows
above it taught the student to read it as a mark:

| Component | Entered | Printed below |
|---|---|---|
| Assignments | 17 / 20 | "17.00 of 20 pts" ← *coincidentally identical* |
| Labs | 12 / 15 | "12.00 of 15 pts" ← *coincidentally identical* |
| **Midterm** | **38 / 50** | **"19.00 of 25 pts"** |

Two rows match the real mark by accident, which trains the reading, and then
the third one appears to show the wrong mark. One word fixes it ("weight
points", or "contributes 19.00 of 25%").

### E4. 🟠 Two screens, one course, and only one of them answers

Same student, same course, same minute:

| Screen | Headline |
|---|---|
| Course workspace → Grade Intelligence | `OFFICIAL RESULT · INCOMPLETE · —` |
| Grade calculator | `80.00% · A- · your average across the 60% marked so far` |

They do not disagree arithmetically — both say the official grade is undecided
until the final is marked, which is correct. But the workspace shows a **dash**
to a student holding 85, 80 and 76 across 60% of the course, and never shows
`current_on_completed` at all. A student who opens the workspace concludes
Nexora cannot tell them anything. This is the single strongest argument for
Part 4 and it is live today.

Also on that tab: **"Pass mark 50.0%" is the largest number on the screen** —
bigger than the student's own standing. A constant from the outline out-shouts
the grade.

### E5. 🟠 A brand-new account's first screen is eight zeros

The top banner is good ("Nexora is empty until you connect your university →
Set it up"). Under it, before a new student has done anything:

> Nothing behind · 0 due this week · 0 courses, no term set · Nothing new this
> week · Nothing queued · Your courses will appear here · Your week is clear ·
> Nothing dated from Brightspace yet

Eight empty states, plus "Nothing urgent today. Good place to get ahead." to
someone with no courses, plus two buttons ("Plan my day", "Open grade
calculator") that both lead to empty pages. Rule 2 — clean beats complete.
This is Part 6's problem and it is worth seeing before designing the fix.

### E6. 🟡 Duplicates and noise on the course workspace

- The marks table repeats *"This component is worth N% of the course, which is
  not what it was marked out of"* and *"Enter your mark as it was given, e.g.
  72/85"* **once per component** — eight sentences for four rows, under a
  paragraph that already said both.
- "Course updates 0" in the header stats and "Recent updates / No course
  updates yet" as a full-height right-hand panel: the same emptiness twice,
  and on the grades tab that panel occupies a third of the viewport.
- "Enter all completed non-final marks first, then calculate" is shown when
  all the non-final marks *are* entered.
- The dashboard has the same doubling: "NEW FROM BRIGHTSPACE 0 / Nothing new
  this week" above "Recent updates / Nothing dated from Brightspace yet."
- The dashboard stat grid renders three cells on one row and one on the next
  beside an empty dark rectangle.

### E7. 🟡 Wording a new user has to decode

- "YOURS — Anything Nexora cannot know about — it never puts anything here
  itself." Two em-dashes, three clauses, and the reader still has to guess
  that it means "things you add by hand".
- "AI COURSE INTELLIGENCE READY" as a status badge.
- "Grade Intelligence" / "Course Outline Intelligence" / "Course intelligence"
  as three different names for overlapping things.
- Dashboard rows print the year on every date ("Dec 05, 2026") though your own
  rule is that the year appears only when it is *not* this year.

### E8. ✅ What is working, confirmed on screen

Worth recording, because these were the expensive fixes:

- The tri-state pass rules render correctly: the overall rule shows a neutral
  bullet reading *"Waiting on a mark that has not been entered yet"*, and the
  lab rule shows ✓ with *"Actual: 80 · Required: 50"*. **Nothing was failed for
  want of data, and nothing was called satisfied without it.**
- "OVERDUE 1 / 2 due this week" matches the four items in the queue beneath —
  the stat and the list count the same rows.
- An unmarked component's "out of" box is **empty**, with a hidden default of
  100, not the component's weight.
- `_display_code`, the non-academic filter ("1 filed as non-academic") and the
  term grouping all behave.

---

## F. Stale documentation

| Says | Actually |
|---|---|
| CLAUDE.md: "~5,040 lines, **45 routes**" | **107** routes |
| CLAUDE.md: cookies have a "**14-day** lifetime" | `timedelta(days=30)` (`app.py:107`) |
| CLAUDE.md: "`AI_LIMIT` guards **every** Gemini-backed route" | two routes uncovered (A5) |
| ROADMAP.md | the shadow run against real data is still not done |

---

## G. Ranked

| # | Severity | Finding | Where |
|---|---|---|---|
| 1 | **High** | Sidebar says "no course data yet" to every extension and Canvas user, on every page | E1 |
| 2 | **High** | Policy panel claims four AI stages that often did not run | E2 |
| 3 | **High** | Privacy policy does not disclose grade sync | C1 |
| 4 | **High** | Two Gemini routes with no `AI_LIMIT`; one with no entitlement check | A5, A3 |
| 5 | Medium | "19.00 of 25 pts" reads as a mark and is not one | E3 |
| 6 | Medium | Workspace shows "—" where the calculator shows 80% A- | E4 |
| 7 | Medium | "<60s to your real grade" — false | B2 |
| 8 | Medium | "16/16" is `N/N` and cannot report a failure | B3 |
| 9 | Medium | Privacy: "nothing granted at install" false; `notifications` missing; lecture text claim wrong | C2–C4 |
| 10 | Medium | Help page contradicts itself on Canvas; no grade sync | D |
| 11 | Medium | Extension token: cleartext, on every page, unscoped, no revoke | A7 |
| 12 | Low-Med | Demo feed six weeks stale and self-contradictory | B4 |
| 13 | Low-Med | "without you opening Brightspace again" overclaims | B5 |
| 14 | Low-Med | `_session_links` unscoped query (latent) | A1 |
| 15 | Low | Grades demo contradicts its own quoted outline; "CONFIDENCE 100%"; "4 AI passes" | B6–B8 |
| 16 | Low | `/logout` and `/sync` reachable by GET, no CSRF token layer | A4 |
| 17 | Low | New account opens on eight empty states | E5 |
| 18 | Low | Duplicate empty states, repeated hint sentences, stale instruction | E6 |
| 19 | Low | Confusing wording; three names for "intelligence"; year on every date | E7 |
| 20 | Low | No per-account login throttle; limits multiplied by worker count | A5 |
| 21 | Low | `/outlook-test*` debug routes live in production | A8 |
| 22 | Low | CLAUDE.md route count, cookie lifetime, AI_LIMIT claim stale | F |

---

## H. One decision I need from you

**The Canvas rewire push.** The plan says *"Pending: the Canvas rewire. I've
taken a backup, so push it once green if not already done."* It is green —
but `main` now carries three later commits on top of it, and you also said
*"Report before pushing"* and *"I review before the new engine becomes what
students see."*

```
0f5b184  Measure the engine against real data before it answers anyone
d9c4859  A weight is never a max score
f1ff1f8  Grade engine: seven general rules, behind a rollback switch
3763741  Canvas marks take the same road, and a mark you typed is yours  ← authorised
```

Pushing `main` deploys all four. Three options:

1. **Push only the Canvas rewire** — `git push origin 3763741:main`, which
   honours exactly what you authorised and leaves the engine here.
2. **Push all four**, with `GRADE_RULES=legacy` set on Render first, so the new
   engine is deployed but dormant until you flip it.
3. **Hold everything** until the shadow run has been done against a restored
   backup.

I recommend **2**: the rollback switch exists precisely so the deploy and the
decision can be separated, and leaving the Canvas fix unpushed while
double-counted weights sit live is its own cost. But it is a production deploy,
so I am not doing any of them without you saying which.
