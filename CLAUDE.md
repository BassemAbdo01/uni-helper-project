# Nexora (uni-helper-project)

Flask "academic OS": Brightspace/Canvas sync, course workspaces, AI outline
analysis, grade calculation, study tools. Product name Nexora; folder
`uni-helper-project`.

**Rules and invariants only. The evidence for every one — the measurements,
probes and bug reports that earned it — is in
[docs/NEXORA_HISTORY.md](docs/NEXORA_HISTORY.md). Search that file for a rule's
phrase before you delete, soften or "simplify" it.** Almost every rule exists
because a number was confidently wrong somewhere, and the failure modes are
silent.

## The three rules that outrank everything else

Bassem's, 2026-12-03. The tie-breaker whenever anything below conflicts.

1. **Accuracy and security first.** If Nexora is not sure it says so. It never
   guesses a number.
2. **If a new user needs it explained, it is broken.** Clean beats complete.
3. **Nothing on the site may claim something the app does not do today.**

## Layout, running, config

| Path | What |
|---|---|
| `app.py` | Everything — models, ~45 routes, AI calls. One file by design. |
| `templates/` | Nine extend `app_base.html`; `study_room`/`course_workspace` deliberately do not. |
| `static/nexora-app.css` | The design system. `style.css`, `nexora-target.css` are dead. |
| `extension/` | Chrome extension; scrapes Brightspace into `/api/sync/*`. |
| `tests/` | pytest; `conftest.py` points at a throwaway DB. |
| `evals/` | live-API outline eval. Not in pytest; costs quota. |
| `docs/` | `NEXORA_HISTORY.md` plus older notes. |

```bash
venv/Scripts/python.exe app.py                     # http://127.0.0.1:5000
venv/Scripts/python.exe -m pytest tests/ -q
set -a; . ./.env; set +a                           # .env is NOT auto-loaded
```

- Python 3.12.10. `pytest`/`pyflakes` in the venv, deliberately not in
  `requirements.txt`. `.claude/launch.json`'s `nexora-ai` loads `.env`.
- **`DATABASE_URL` stays unset locally** (SQLite). The live Postgres
  (`uni-helper-db` on Render) must never be the local target.
- `GEMINI_API_KEY` is free-tier: Pro models 429, everything lands on flash.
- `SECRET_KEY` required in production — the app refuses to boot without it.
  `IS_PRODUCTION` derives from `DATABASE_URL` being set.
- `SUPPORT_EMAIL` → `contact_email`. **Never hardcode an address into a page.**
- `COURSE_CODE_MAX` (40) matches every column storing a code. Postgres raises
  `StringDataRightTruncation`; SQLite keeps an over-long value quietly.

## Deploying

Push to `main` → Render auto-deploys `gunicorn app:app` →
https://uni-helper-project.onrender.com. **No CI, no staging. A push is a
production deploy — always ask first.** Bassem's local clone is what gets
edited; he does not pull.

- `/healthz` reports `RENDER_GIT_COMMIT`; use it to confirm a deploy. Guessing
  at a changed public string fails for login-only releases.
- `gunicorn.conf.py`: `gthread` 2 × 8 (`WEB_CONCURRENCY`/`GUNICORN_THREADS`),
  300s timeout. A sync worker serves one request start to finish.

## Security

- **CSRF: the token is the check Nexora makes itself** — `SameSite=Lax` allows
  a cross-site top-level GET, is unimplemented in some browsers, and is
  same-SITE not same-origin.
- One token per session, `hmac.compare_digest`, every non-GET/HEAD/OPTIONS/
  TRACE, **rotated on sign-in and sign-out**.
- **The header is added once, by wrapping `fetch`** (`static/nexora-csrf.js`,
  `<head>` of all five shells), only to our own origin. The nine ordinary forms
  carry a hidden Jinja field, so login works with JS off.
- **Every visitor gets a session cookie**, signed-out included; the meta tag is
  unconditional. Bassem chose uniform 2026-12-04; **do not re-propose making it
  conditional.**
- **`csrf_exempt` is a claim about how a route authenticates.** Eight: the six
  the extension calls with a bearer token, `/api/reminders/dispatch` (cron),
  `/api/public/analyze-outline`. `tests/test_csrf.py` checks the claim.
- **A state-changing GET is forgeable**: `/logout`, `/sync`, feed-token minting
  are POST. **Create and rotate are different requests** — rotating silently
  stops every subscribed calendar. Create is idempotent; rotate takes
  `{"rotate": true}`.
- Cookies Secure in production, HttpOnly, Lax, 14 days. `conftest.py` disables
  `SESSION_COOKIE_SECURE` + `NEXORA_CSRF_ENABLED`; `test_csrf.py` turns CSRF
  back on for its own module.
- **Rate limits key on the account, else the extension's hashed bearer token,
  else the address** — a university NATs its campus.
  `RATE_LIMIT_STORAGE_URI`/`REDIS_URL`; per-worker memory makes N really N per
  worker.
- **`AI_LIMIT` guards every Gemini-backed route; the question is never "does
  this call Gemini" but "can anything it calls reach Gemini"** —
  `_extract_uploaded_course_file` falls through to Gemini Vision and Render
  ships no Tesseract.
- `AI_LIMIT` is `"150 per day; 40 per hour"` from the environment; `/login` and
  `/signup` tighter. **Failed calls are still charged** — not charging was tried
  and backed out.
- Passwords 8+ (`_password_problem`), `_EMAIL_RE` shape-checks. Reset tokens
  SHA-256, single-use, one hour, a new one invalidates the rest;
  `/forgot-password` answers identically either way. SMTP is unconfigured in
  production.
- **A feed address is a credential and is rendered like one** — the token in
  it opens the whole calendar with no sign-in, and `/connect-brightspace`
  printed it as plain text. `type="password"` + a Show button.
- **A course nobody is enrolled in is a 404, not an empty workspace**
  (`_course_exists_for`, five `LIMIT 1` existence queries): an outline or a
  typed mark counts as the course existing, so a paper-only course still
  opens, and the 404 writes nothing. A page that behaves as though a thing
  exists is a claim that it does.
- **Anything through `innerHTML` goes through `esc()`.**
- Canvas tokens Fernet-encrypted from `SECRET_KEY` via HKDF; rotating the key
  invalidates them. PII is deliberately not sent to Sentry. **Do not store
  email content in the database.**
- **`_lms_link(url)` gates every scraped or fed URL**: http(s) only, userinfo
  refused, no host → no link. **Nexora never constructs a link** — no source
  link means `""` and no button.

## The grade engine

**`_compute_official_result` is the only place the pass-rule arithmetic lives.**
Six screens read it; none may carry a second copy.

- **`_evaluate_pass_rules` is tri-state** — `passed` True/False/**None**, and
  only False fails. **Do not "simplify" it into a boolean.**
- `_expand_group_members` flattens groups defined via other derived components
  (cycle guard).
- `_compile_pass_rules` binds each rule to the component list that will be
  shown, *after* it is settled; promotes a group covering ≥95% of weight to
  `overall_minimum`; marks anything unmatched `unbound` — surfaced in
  `ambiguities`, never enforced.
- `_group_state` returns `ok`/`pending`/`unbound`, never a bare percentage;
  `ruleHtml` renders pending as a neutral bullet, not a red cross.
- **A requirement is answered only when the answer is provable.**
  `_rule_verdict(low, high, required)`: True only if it cannot fail whatever
  the outstanding marks do, False only if it can no longer be met, else None.
- **`_rule_minimum` returns None for a threshold it cannot read** — not zero.
- **`_is_bonus_label` is the one bonus signal** (`_is_bonus_row`,
  `_check_total`, `_evaluate_option`, `_scheme_base_total`).
- **A bonus never appears below the line**: its weight goes into points earned,
  never the divisor. `_check_total` excludes it, `_course_standing` skips bonus
  rows. **A bonus must be RECORDED, never dropped.** `grade_calculator.html`
  and `public_analyzer.html` each mirror `isBonus`.
- **A scheme whose weights do not add up is said beside the figure.**
  `_weights_do_not_total(analysis)`, tolerance 99–101, bonus excluded, **None
  when there is nothing to total**, and it never moves PASS/FAIL.
- That flag is **computed fresh on every read, never stored** — a stored flag
  goes stale on an edit and cannot reach a policy already saved. The SERVER owns
  the sentence; the review chip, both grade panels, the confirm card, the Grades
  card, the dashboard card and the public reader all print it.
- **A reading too thin to report has no figure at all** —
  `_scheme_looks_incomplete(analysis, weights, uncovered)`, fresh and never
  stored, three structural reasons: coverage below `_SCHEME_COVERAGE_FLOOR`
  (80, deliberately far from the weights tolerance — that one is answered
  BESIDE the figure), a must-place mark a model DECLINED (`unasked` False), or
  an unreadable name. `scheme_incomplete` rides `_STANDING_FIELDS`;
  `headlineHtml` prints `—`, `standingLine`/`previewLine` print the server's
  sentence before PASS/FAIL, the panel's status word becomes CHECK, the
  weights sentence goes quiet (one fact, one warning), and the dashboard card
  prints CHECK and **no number**. ELEC2607A: labs only, 20% of the course,
  reported as a grade.
- **`_pick_final_name`/`_final_name_score` is the one definition of which
  component "the final exam" means** — `\bfinal\b` matches "Final Lab Exam".
  `_evaluate_option` returns `final_source` so callers filter on the component
  actually overridden; `_pick_final_row` is identity-based;
  `_component_source_name` normalises `source`/`name`/`component`/`label`.
- **A required mark above 100% is not advice** — `max_with_perfect_final` lets
  both front ends say a target is out of reach.
- **A conditional scheme applies only when its condition holds.** The official
  grade is the best ELIGIBLE option: a conditional option is ineligible unless
  an assessment it OMITS is flagged `missed`; one that INCLUDES a flagged
  assessment is incomplete.
- **An empty mark is not a missed assessment** — only `GradeEntry.missed` opens
  the scheme; until then it is a SCENARIO. **`complete` and `eligible` must not
  share an answer.**
- **A transferred weight is conditional far more often than automatic.**
  `_gate_conditional_transfers` reads the source at analysis time,
  `_option_evidence` the saved analysis (so it works on existing ones),
  `_AUTOMATIC_TRANSFER` keeps the automatic case. **An option that omits nothing
  can never be conditional.**
- **`pctOf` is the single definition in the calculator.**
- **`_component_breakdown`/`_how_this_was_calculated`** returns
  `component_rows`: `percent`, `pending`, `based_on`/`of`, `dropped`, the items
  that fed it, a sentence, and `low`/`high` — what every pass rule is answered
  against.
- **An uncovered gradebook item is flagged** (`_uncovered_gradebook_items`),
  never counted and never dropped; one the student DECLINED is not re-listed.
- **The engine refuses an unconfirmed policy.** `preview=True` skips **only**
  that refusal; keep both directions.
- **A what-if writes nothing** — `_hypothetical_rows` builds transient
  `GradeEntry` copies never added to a session; mutate-and-rollback fails
  because the engine autoflushes.
- An overridden row stops being LMS-owned. A mark Nexora cannot read is an
  ERROR, never dropped. Boxes are never pre-filled; a blank "out of" is not an
  answer.
- **`CourseTarget` is resolved INSIDE the engine when `target=None`**, so every
  screen honours it. Own table (the profile is rewritten on re-analysis).
- The target PERCENTAGE is stored; a letter resolves once against the student's
  own scale. A target cannot move PASS/FAIL; a target nobody set is not a goal
  (`saved`); an unreachable one is said plainly.
- **`GRADE_RULES=legacy` is a rollback, not a feature, and is not set on
  Render** — production has always run the new engine. It rolls back
  `_match_assessment` too, so `remap_grade_items.py` refuses `--apply` under it.
  `scripts/shadow_grades.py` computes every course under both.
- **Never read the LMS's final calculated grade.**
- **A weight is never a max score**, a contribution never a mark. An unmarked
  component has no maximum (attendance keeps the outline's default). `.contrib`
  takes its own row and says what the figure DOES.
- **Marks post as `"16/20"`**, not `16` — `_parse_mark_entry` reads a bare
  number as a percentage.
- `tests/golden/` is real courses, `tests/corpus/` the patterns behind them, one
  loader (`tests/gradecases.py`). **No rule in `app.py` may be written against
  anything in `tests/golden/`.**

## Marks arriving from the LMS

`SyncedGrade`/`_import_grades`/`_apply_synced_grades`. A second table, because
the mapping is **many-to-one**. **Every line that interprets an LMS payload
lives on the server** — the extension is transport only; never reimplement
parsing in JavaScript.

- **`GradeEntry.source` decides who may write a row**, and its four values are
  four facts: `''` typed or unrecorded, `'manual'` the student was asked and
  chose, `'brightspace'`/`'canvas'` the LMS owns it.
- A typed mark **with a score** is a conflict: recorded, shown with both
  numbers, left alone. A typed row with no score is filled.
- **A conflict compares the COMPONENT, never one row** (`_lms_component_view`)
  — the same aggregation the sheet is written with, carrying
  `_how_this_was_calculated`'s sentence, and "use theirs" stores that figure.
  SYSC2310's midterm is `Midterm_Total` 87/90, not its 30/30 part.
- **And it drops before it compares** (`_outline_drop_counts` →
  `_course_drop_counts`, into `_component_records`, `_apply_synced_grades` and
  `_lms_component_view`): the OUTLINE's own drop lives in a `selection_rules`
  entry whose members are NOT components on the sheet — the shape
  `_virtual_components` discards, which is what guarantees it is not applied
  twice. A rule whose members ARE components is choosing between them and is
  not a drop. Six assignments read 97.5% against a student's 100%, and the two
  were the same answer.
- **A typed mark the LMS has not posted is not a result**
  (`_marks_waiting_on_the_lms`): the item exists and nothing is released, so
  **neither engine path has an `official_grade`** — no PASS, no "every
  assessment is marked". The figure is still shown, the ROW says who entered
  it, and `source='manual'` is the student settling it, which is the only
  thing standing between a course whose instructor never posts and a
  permanent INCOMPLETE.
- **A mark you typed over a synced one is YOURS** (`_LMS_OWNED_SOURCES`,
  `_same_mark`). A rename or weight edit is bookkeeping; clearing a mark claims
  it too; a row nobody synced is not relabelled `manual`.
- **Only the two routes where the student just said so may clear a mark** — the
  periodic sync never may, because `myGradeValues` can fail while `grades/`
  succeeds.
- **Item `Weight` is category-relative**: `category.Weight × (item.Weight /
  item weights in that category)`. Normalise by the real sum, never 100
  (`docs/BRIGHTSPACE_GRADES_AUDIT_V1.md` is wrong). `WeightedDenominator` is
  not the course weight.
- A category with `Weight: null` **records no weight rather than inventing
  one**. The disagreement flag is gated on Brightspace agreeing with itself.
- **A zero with no grade released is PENDING, not a mark**
  (`_grade_is_released`); **a zero the instructor entered still counts**, so
  only a BARE zero is a placeholder and `_grade_needs_confirming` lists it.
- `NumberOfLowestToDrop` applies **only once every instance is marked**.
- A `PassFail`/`Text` item never becomes a percentage
  (`_grade_is_display_only`); `has_mark` is the one definition of "has been
  assessed". An LMS-excluded item is not averaged in, but the student's own
  mapping outranks that.
- **`_aggregate_component` chooses its rule by reading the gradebook**: parts of
  ONE assessment use the total (`_split_total_from_parts`); separate instances
  average their **percentages, unweighted** — Brightspace's item weight is
  Brightspace's scheme.
- Three required conditions for reading a total: the maxima sum, **no other item
  carries a weight of its own**, and the marks agree. The sum match is a
  precondition, never the decision. Points over points survives only inside one
  assessment. **An average is stored out of 100.**
- **`notes` is the student's own field** and must not carry a join key;
  `lms_uid` is the key.

### Which component a mark belongs to

Four tiers: **id** (`AssociatedTool.ToolItemId`), **name**, **category**, then
**a model**, then **the student, once**. `_match_assessment` is three tries
inside the name tier, strongest first, **and the order is the whole safety
argument** — a name that matches outright is never reinterpreted.

1. `_stems_match` — a **PREFIX on a token boundary, either direction**, never
   containment. A word in FRONT changes the assessment. `_same_token` tolerates
   a doubled final consonant (`quizz`/`quiz`) and `_ABBREVIATIONS`.
2. `_drop_aggregate_word` — a trailing `total`/`overall`/`combined` comes off.
3. `_belongs_to_family` — a NUMBERED item joins its family. `_instance_head` is
   whatever stands before the FIRST number. **The head must sit at one END of
   the component's name, never inside it.**

- **`_split_camel` inside `_assessment_stem`** splits before a capital that
  STARTS a word: `FinalExam` is two words, `MCQ` survives.
- **`_ABBREVIATIONS` is a closed LIST, never a prefix rule** (lab/laboratory,
  exam/examination, assign|assn/assignment, tut/tutorial), keyed both ways and
  reached only from `_same_token`, so no stored key passes through it.
- **`_numbers_agree` gates all three tiers**, not one. A component with **no
  index is a family or group** and takes any instance; where both carry an index
  they must be the **same**; a numbered component with an unnumbered item is a
  guess and stays uncovered.
- `_item_index` is the **first** free-standing number; `_component_index` is
  **exactly one number, standing last** — "Tests 1-4" and "Best 3 of 4" state a
  RULE. `_PRICED_PAREN` and `_CODE_LIKE` (four digits, ≤1 space) strip on the
  RAW string, before `_split_camel`.
- **`_frozen_stem` is frozen on purpose** — `_outline_date_uid` is the only
  place a stem reaches the database and its job is stability. **Never route a
  stored key through the matcher's normaliser again.**
- **A model proposes the rest; only the student's yes applies it**
  (`_model_maps_gradebook_items`, `_propose_grade_mappings`,
  `POST /api/course/<code>/synced-grades/propose`).
- The model chooses from the server's numbered list by NUMBER; an index out of
  range is refused, not clamped; every failure leaves the item where the string
  tiers left it.
- **`sure` is the licence to APPLY**; anything less goes to `suggested_to` with
  a Yes button and the figure does not move. `mapped_to` and `suggested_to` are
  two columns because they are two facts.
- **`sure` is the model's confidence in ITSELF, not permission** —
  `_outline_names_the_item` must also find the item or its category in the
  outline's own words (`_stems_match` over windows the width of the ITEM's
  name), read once per course. No outline text answers `""`.
- The select is **not** pre-selected to the proposal. `nofit` records that a
  model looked, so it is asked once whatever the answer. `ai_limit` is on
  propose and deliberately NOT on sync.
- **"Nothing fits" is never the last word about a big mark.**
  `_item_must_be_placed` (course weight ≥ `GRADE_ITEM_MUST_PLACE_WEIGHT`, 5,
  **or** named exam/midterm/final/test) records `unplaced` instead of `nofit`:
  a model looked, nothing fitted, and the STUDENT is asked. Carried to every
  screen as `must_place`; the Grades tab's `#markUnplaced` is where it is
  shown, because `#syncedBeforeOutline` is gone once there is an outline.
- **An unknown course weight is not a light one.** ECOR1034B's "Class
  Activity" rows carry `Weight: 10` and `course_weight` **None** — the 10 is
  category-relative and the category states no weight, so
  `_derive_course_weights` rightly invents nothing; reading the absence as
  small is the same guess in the other direction. A stated `lms_weight` with
  no derivable course weight ⇒ ask the student.
- **A weight stated as ZERO is an answer, not a gap** (`_item_is_weightless`,
  via `_item_is_a_formality`): None is "could not work out", 0 is the course
  saying this cannot move the grade by any amount, so it is never must-place,
  never blocking, never listed as uncovered, never proposed to a model and
  never matched by name or category. **The precondition is the whole of what
  makes it safe** — `_gradebook_prices_anything`: in a points-based book every
  item reads 0 and the number is a format, so a zero means zero only where
  some other item is a real number. Read off the whole gradebook, never one
  row; the default is False, which is the behaviour from before the rule.
  No `map_source` is forged. SYSC2310's `Pre-course Quiz_2026`.
- **Asking and withholding are two questions.** `_item_must_be_placed` decides
  whether to ASK; **`_item_blocks_a_grade` decides whether to withhold the
  figure, and reads COURSE weight only** (≥ the same threshold). **Points out
  of N never make an item heavy** — `_gradebook_points_total` is gone; a weight
  is never a max score, in this direction too. BIOL1103.
- **An orientation quiz is not part of the scheme**
  (`_looks_like_orientation_item`): no course weight **and** a name saying
  intro/orientation/plagiarism/integrity/syllabus/welcome/safety **and** not
  `_MAJOR_ASSESSMENT_RE`. Never must-place, never blocking, and **not matched
  by name or category either** — "Lab Plagiarism Quiz" is a prefix of "Labs"
  and was averaged into it. The id tier still runs; the model-apply path and
  `_suggestion_that_still_stands` refuse it as they refuse a buried name, and
  `_outline_names_the_item` is still the one way in. No `map_source` is
  forged: that value means the student decided.
- **A component's name BURIED inside an item's is not that item's component**
  (`_component_is_buried_in_item`) — a word in front *and* behind changes the
  assessment, `_stems_match` refuses it, and a model saying otherwise is
  overturning the rule, not adding evidence. Only `_outline_names_the_item`
  licenses it. Pre-Lab Quiz → Labs.
- **A stale proposal is a one-tap wrong answer**
  (`_suggestion_that_still_stands`) — `suggested_to` is re-checked against
  today's buried-name rule on READ, because a rule applied where a model
  ANSWERS never reaches the rows that answered before it. The GET writes
  nothing; the next sync clears the column so the audit scripts agree.
- **`nofit` is never permanent** — `_reopen_model_decided_mappings` clears
  `nofit`/`unplaced`/`unsure` when an analysis replaces the scheme the model
  was shown. Student answers are untouched.
- **A revert suggests nothing in its place** (`audit_model_mappings.revert_row`)
  — `suggested_to` is a one-tap Yes, so demoting a known-wrong mapping to a
  proposal re-offers it.
- **A model's answer survives a sync; a student's survives everything.**
  `_map_survives_a_sync` keeps `model`, `unsure`, `nofit`, `unplaced` — only
  while the component named still exists. `_MODEL_DECIDED_MAP` is separate from
  `_STUDENT_DECIDED_MAP`, which includes "not part of my scheme".
- **A better matcher only reaches rows synced after it** (`mapped_to` is written
  at sync time). Two roads back: `_import_grades` recomputes every unprotected
  row (pinned by a test), and `_remap_grade_items` +
  `scripts/remap_grade_items.py --plan|--apply`.
- The script re-decides from the STORED row, so `release=True` is safe there,
  and a mapping that MOVED must release what it left. **A released row gives up
  its DENOMINATOR too.** `_map_survives_a_sync` is used verbatim. `scheme:
  False` is stated, not inferred from counts. `--propose` needs `--apply` and is
  bounded by `--propose-max`.
- `scripts/explain_grade_mapping.py` answers **why** an item has nowhere to go,
  per item and per component, calling the real functions. No `--apply`.
  **`_map_survives_a_sync` is the SYNC's rule and must not decide what a
  DIAGNOSTIC skips** — it keeps `nofit`, so the explainer hid exactly the rows
  it was asked about and printed `0`. `--include-decided`, on by default with
  `--course`, and the row's stored state is printed beside the tiers.
- `remap_grade_items.py --reopen-nofit` relabels `nofit` → `unplaced` wherever
  `_item_must_be_placed` holds, for rows filed before that rule existed. A
  relabel only: nothing is mapped, no mark moves, `--plan` first.
- `scripts/find_unreadable_components.py` counts saved analyses carrying a name
  `_component_name_is_readable` refuses, options included, with how many marks
  are filed under it. Read-only, **no `--apply`** — the repair is a re-read.
- `scripts/reread_outline.py --user --course [--plan|--apply]` is that re-read,
  and **it refuses while a typed `GradeEntry` with a SCORE would be deleted**,
  naming each — an analysis's last act deletes them all, which is right for
  one a student pressed and never for one run from a shell. An empty row is
  not a mark. `--force` is the operator saying they are expendable; `--apply`
  analyses synchronously, `guessed=False` (an operator naming the document is
  a decision, and `auto` would refuse a policy already on file).
- `scripts/audit_model_mappings.py` lists every model-applied mapping and
  **reports, never decides**, two shapes: a possible double count (≥3 rows,
  maxima sum, `_split_total_from_parts` declined) and "not obviously graded" —
  **word list in the script, never in `app.py`**. `--revert
  user:course:item_uid` refuses `_STUDENT_DECIDED_MAP` and non-`model` rows,
  takes the mapping OFF leaving `unplaced`/`nofit` and **nothing suggested**,
  re-applies with `release=True`. It also lists every `unplaced` row.
- **`remap_grade_items.py`'s `gained` is the four STRING tiers only** — they run
  before anything is proposed, so model-applied rows are a separate count,
  stated beside it whenever `--propose` ran, zeros included.
- `_why_no_scheme`: no outline found, found but never analysed, or analysed
  stating no components. **Confirmation is not one of those** —
  `_component_catalogue` reads the analysis either way; confirmation blocks
  reporting a GRADE.
- **One event per posted mark** (`_announce_posted_marks`, `_mark_consequence`),
  keyed on the mark's VALUE so a re-sync says nothing and a regrade says it
  once. Only the sync path announces; a conflict is not a posting; the snapshot
  is taken after the commit and is wrapped.
- **Canvas takes the same road** — `_import_canvas_grades` calls
  `_import_grades` with the assignment group as the category; matching on
  `lms_uid` alone double-counted every weight.
- `_canvas_seed_components` seeds one row per group, **never when an outline has
  components**, `source=""`. `_canvas_clear_legacy_rows` runs BEFORE the
  catalogue is read and never touches `manual`.
- **`_synced_grade_panel` must not use the LMS's own weights** — a test fails if
  `course_weight` appears in that block. Once there IS an outline the card is
  gone. `source_label` comes off the rows (`_grade_source_label`).

## Outline analysis

- **`_outline_schema()` and `_outline_extraction_rules()` are module-level** —
  inside the prompt builder they are out of scope for the route.
  `tests/test_analysis_wiring.py` runs pyflakes over `app.py` to catch that.
- **`_outline_analysis_prompt()` is the single prompt builder**, called by the
  workspace and the standalone analyzer. The pipeline needs
  `_outline_extraction_rules()` in stage one AND in the auditor; a rule written
  into the prompt builder alone reaches only the standalone analyzer.
- **Run the corpus before and after touching the prompt**
  (`evals/run_outline_eval.py`); add a case when a new outline shape appears.
  **Never reintroduce a per-course branch.**
- **`multi_option_eligibility` is the canary for prompt length** — it fails on
  flash-lite with "selection_rules empty", so a failure may be telling you which
  model answered. **A long rule crowds out a short one.** Re-run before
  believing a failure.
- **The eval can overfit** — check the MECHANISM is represented, not that it
  took the shape you imagined. The runner applies `_scheme_is_uncorroborated`
  first.
- **An outline that states no weights must come back with none**
  (`_scheme_is_uncorroborated`): if not one extracted weight is found in the
  source, the scheme is refused, components and options emptied, an ambiguity
  says why, confidence capped at 40. **All-or-nothing**; **points count as
  corroboration** (any `part/whole*100` from numbers in the source). Runs on all
  three paths.
- **When the pipeline fails and the fallback is too thin, return 503 with an
  honest message** rather than a near-empty policy with a Confirm button.
  `_fallback_is_usable` draws the line; `_looks_like_quota_error` decides
  whether the student is told to wait or told something broke.
- **An analysis's last act deletes every `GradeEntry` for the course** — right
  for one someone PRESSED, never for an unprompted one. `auto` is checked
  SERVER-side.
- **`_local_outline_analysis` reads minimums with `NO_PCT` gaps** (a run
  containing no percentage), or "at least 50% overall AND at least 40% on the
  final" reads as a 50% final minimum.
  `tests/test_final_minimum_phrasing.py` pins six orderings.
- **`LETTER` uses lookarounds** (`\b` cannot sit between "-" and a space) and
  reads both word orders.
- **Analysis does not require a saved grading scale** — the scale only turns a
  LETTER rule into a number, and `_letter_requirement_result` answers
  `passed: None` when it cannot. No route returns `setup_required`, both copies
  of the client-side gate are gone, `scale_note` says what the scale decides.
- **A component name must NAME something** — `_component_name_is_readable`
  (an unmatched closing bracket, or only `_FUNCTION_WORDS`, or no letters) via
  `_flag_unreadable_component_names` in `_normalize_advanced_grading_model`,
  so every path is covered. It **flags and never fixes**: the weight is real,
  so dropping it loses marks and renaming it is a guess. Sets
  `unreadable_components`, quotes the fragment in an ambiguity, caps
  confidence at medium. `out of 12)` on PHYS1004.
- A **glued** code is a name (`A1`, `Q3`, `T-2`); `of 12` is two words of a
  sentence. **`_unreadable_component_names`/`_unreadable_names_sentence` are
  the one definition** — options walked, read FRESH everywhere, because the
  saved policies carrying `out of 12)` and `10` predate the check and one is
  CONFIRMED. `find_unreadable_components.py` calls them, never its own walk.
- **An unreadable name blocks `/outline/confirm`** (409, `needs_reread`) —
  confirming is one tap and students tap without reading.
- **A label with no letter in it is not a label** (`_looks_like_grading_label`).
  PHYS1004's quiz row states a count: `Weekly quizzes` / `10` / `15%` filed
  15% under a component named `10`, and `Quizzes 10 x 1.5% = 15%` added one
  named `=`. A digit or an operator can only ever qualify a name.
- **`_OUTLINE_MAX_WEIGHTS` (80) bounds `_local_outline_analysis`**, which is
  superlinear in grading-label-like lines.
- **Which model read an outline is never said to a student.** The log line,
  `/admin/health` and the confidence cap (85, "a smaller model than usual read
  it") carry it; **nothing goes into `ambiguities`**, which is the one list a
  student reads line by line and is about THEIR outline, not Nexora's quota.
- **Contacts: the model answers, the server checks the answer against the
  source** and fills what the model missed — a fabricated email address is the
  worst failure available here. **An address is a TOKEN and must be checked as
  one** (`value in source` passes `a.patel@` against `anita.patel@`).

### Where this course's outline is

`_outline_candidates`/`_best_outline_row`/`_outline_row_for` — one definition,
on the SERVER, because `content_type` is the EXTENSION's answer.

- **Two tiers and a safe default**: a title that can only be naming the outline
  is trusted alone; everything else, a bare "Outline" included, must be
  corroborated by the document (`_outline_body_looks_gradable` →
  `_fallback_is_usable`).
- **`confident` separates offering a document from reading one** — an unasked
  analysis WRITES a grading policy. Matched by IDENTITY, not position.
- **An announcement is never a candidate** (`_OUTLINE_NEVER_KINDS`), keyed on
  the LMS's content type, not on words. An announcement that changes the scheme
  is what `/outline/amend` is for.
- **The outline's BODY is fetched on sync, and the server says which
  document** — D2L's content API hands over a description and never the PDF,
  so the row arrived empty and the page asked the student to upload a file it
  could see the link to. `_outline_bodies_to_fetch` (finder `confident`, body
  under `_OUTLINE_BODY_MIN`, `_lms_link` allows it, one document per course)
  rides back on `/api/sync/content` as `fetch_bodies`; the extension calls
  `fetchAndProcessLecture` and **decides nothing**.
- **A model is a third thing that can vouch** (`_model_confirms_the_outline`),
  asked only when the finder was not confident, choosing from the server's
  numbered list. **A LONE candidate is still asked about**; a clear winner is
  never put to a model; every failure returns "could not say".
- **`auto` makes it a guess whatever uid came with it** — a page choosing is not
  a student choosing. Stated on the server. The refusal comes BEFORE the
  pipeline, worded differently for one document and for several.
- **Ranking is half the point** — the analyze route says which document it read
  (`source_title`, `source_guessed`).

### An outline nobody opened the course for

`POST /api/analysis/sweep`, behind `ai_limit`, asked for by the dashboard after
it paints — there is no scheduler, so the quota is spent on somebody there to
see the result.

- **`AnalysisJob` gained a `queued` state** rather than a table of its own.
  **`_import_content` queues and never starts.**
- **`started_at` has no column default** — SQLAlchemy applies one whenever the
  attribute is None at INSERT, so a waiting row was stamped started, held a slot
  and was declared lost.
- **`_ANALYSIS_LIVE_STATES` is `('running','queued')`, named once.** A job is
  live while it WAITS: `_prune_analysis_jobs` must not delete queued work, and
  `start_outline_analysis` must CLAIM a waiting job rather than create a second.
  The claim sits BELOW the in-flight cap and does not charge `SweepUsage`.
- **Two ceilings bounding two different things**: `ANALYSIS_JOB_MAX_RUNNING`
  bounds database connections, `SweepUsage` bounds quota — counted in its own
  table (not derived from the pruned `analysis_job`), charged when an analysis
  STARTS, never refunded.
- **`User.outline_sweep_at` is written before the work**; it still asks while
  something of theirs is WAITING.
- **`_outline_sweep_target` delegates to `_outline_analysis_target(auto=True)`**
  rather than restating the refusals, hand-entered marks included. It adds: a
  policy on file ends it, the finder must be `confident`, and it is **asked
  once**. `_queue_outline_analysis` is safe for ANY caller.
- **The exclusions are counted, not dropped** (`_sweep_courses_for`).
- `scripts/analyze_pending_outlines.py --plan/--apply` — **`--apply` QUEUES; it
  does not analyse.** `--start N` starts N for checking.

### An analysis that outlives the request that asked for it

- **The row is the only thing that remembers**, and the finished RESULT is
  stored on it in the shape the synchronous route returns, never recomputed.
- **The status route with no job id answers about the newest job for the
  course**, so a reloaded page finds its own analysis.
- **The cheap refusals stay on the request thread** (`_outline_analysis_target`).
- **`_analyze_outline_row` may not touch `current_user` or `request`**; a test
  reads its source to say so. Both roads call it exactly once.
- **One job per course** — the second ask joins the first.
- **`started_at` is what makes a LOST job detectable.** Past
  `ANALYSIS_JOB_TIMEOUT_SECONDS` it fails with reason `lost`, and the student is
  told the server stopped and nothing was saved — never that their outline could
  not be read.
- **`seen` is said-once**, cleared as the outcome is handed over.
- `NEXORA_ANALYSIS_BACKGROUND` is off for the suite;
  `tests/test_background_analysis.py` turns it on for its own module. **A
  fixture that turns it on must take `client`.** An inline dispatch runs in its
  own session, so `_dispatch_analysis_job` expires the row.

### Editing, amending and asking an outline

- **`/outline/revise`: the model reads the request, the server decides what it
  would do, nothing is written until the student says yes.** Apply sends back
  the EDITS, re-checked against the scheme.
- **Every revise warning is computed on the server** — a mark would stop
  counting, the weights would stop adding up, it contradicts the outline (**a
  line about a THRESHOLD is not a line about a weight**), something else refers
  to it.
- **`_apply_outline_edits`**: a removed component's row is preserved when it
  carries a score **and its weight is zeroed**; a weight edit must reach each
  option's own copy, but **only a copy still holding the OLD value**.
- **`/outline/amend`**: the model reads the addition, the server changes the
  scheme, through the same helper a student's own edit uses. An amount stated
  against part of the course is converted on the server (`weight_of`,
  `_scheme_part_weight`, group first). **The same marks must never count twice.**
- The addendum is kept twice and does not un-confirm a confirmed policy.
  flash-lite sometimes wraps its object in a one-element list; unwrap.
- **`/api/course/<code>/ask`: the model reads the question, the server does the
  arithmetic.** Every factual claim carries a verbatim quote and
  `_verify_quote_in_source` checks each.
- `_target_from_question` takes a percentage only where the sentence is ASKING
  for it, a letter against the student's OWN scale and uppercase-as-written,
  passing from the course's own `pass_mark`; a number glued to letters is a
  course code. `asked_about`, `asked_basis` and `numbers` are returned and shown.

### Confirming is one tap, not a review form

- `_policy_preview` + `previewLine`. The OUTCOME answers "is this right", not
  the chips. **No auto-confirming.**
- **`_standing_projection` is the contract** every screen reads, so a fourth
  cannot grow a fifth opinion.
- **Every branch of `previewLine` is conditional**, and nothing marked prints no
  figure at all.
- `policyKicker` is set by both paths; the accuracy notice lives INSIDE
  `policyDetail`; `unconfirmedNote` is one sentence and names no button;
  confirming RELOADS.
- **Ambiguities stay OUTSIDE the collapsed detail**, and so does the CARD: it
  sits above the marks, not inside `#outlineDetail`. An unconfirmed course
  reports no grade at all, so confirming is that course's only useful action
  and it cannot be one click inside a toggle labelled as an audit.
  "Something's wrong" opens the detail, because the chips it edits are there.
- **`_ambiguity_lines` is the one definition of "what the outline did not
  settle"** — the first `_AMBIGUITY_CARD_MAX` (4) in the card, with a count of
  the rest, the full list in the detail afterwards. One shape for a dict or a
  string. The moment a student decides is the moment that list is for.
- **An unreadable name offers the re-read in the card** rather than letting
  `/outline/confirm` answer a tap with a 409, and **the button is GONE on
  every page**: `_policy_preview` carries `needs_reread`/`reread_sentence`,
  read FRESH, so the workspace does not render `#confirmOutlinePolicy` and
  `grade_calculator.html` does not build its own. A gate enforced where it is
  written down instead of wherever a student can press is not a gate.
- **One fact, one place**: `_flag_unreadable_component_names` ALSO files its
  sentence as an ambiguity, so the card printed it twice in two voices.
  `_ambiguity_lines(analysis, skip_unreadable=True)` for the card,
  unfiltered (`detail_ambiguities`) for the collapsed record, matched by the
  sentence `_unreadable_names_sentence` produces, never by words in it.
- **`unconfirmedNote` points nowhere**: it renders in the grade panel, which
  is ABOVE the card, and said "confirm the grading policy above".

## Dates, times and zones

- **`local_date_iso(value, zone)`** turns a source timestamp into the calendar
  day it falls on for that student (`User.timezone`, `_user_zone`) — a
  Brightspace 11:59 PM Eastern deadline is `03:59Z the next day`.
- **A feed timestamp has three shapes and only one is UTC**: `...Z` and `;TZID=`
  are instants → convert; `...T003000` with no zone is **local wall clock** →
  take the day as written; `;VALUE=DATE:` is a calendar day → never convert. The
  `ics` library labels a zone-less DTSTART as UTC, so `_ics_floating_uids` reads
  the raw text once.
- **A bare date is never shifted. A timestamp with no offset is read as UTC. An
  unrecognised zone is refused, not stored** (`/api/timezone` 400s). The
  reporter is inside `{% if current_user.is_authenticated %}`.
- **`due_time` is populated on every path and shown on the calendar**, so a
  student can compare Nexora against Brightspace at a glance.
- **`_today_for_request()` is what day it is NOW** — the student's day, falling
  back to the server's outside a request (the `.ics` feed, the public reader).
  `date.today()` is already tomorrow from 8pm Eastern. `days_until(iso,
  today=None)` takes an explicit day.
- **`local_stamp` (Jinja `|local_stamp`) for every displayed datetime**; every
  datetime column holds UTC. **Never call `.strftime()` on a model datetime in a
  template.** Write with `datetime.utcnow()`, never `datetime.now()`.
- Existing rows keep whatever date they were imported with; a sync fixes them, a
  migration cannot.

## The calendar

- **An event is a `Task`**; `kind` separates `due`, `exam`, `event`, `reminder`.
  `build_grouped_cards`'s last branch takes any dated kind.
- **Delete acts on the GROUP, not the row**, and **deleting an import is
  `sync_state='dismissed'`** — both importers check it before re-adding.
- **The calendar draws the past, quietly.** The month grid is a RECORD, so
  `dleft < -7` must not drop it; completed deadlines appear
  (`build_grouped_cards(completed=True)`); the route measures from
  `_today_for_request()`.
- **Weight is the only thing that changes** — the course colour never moves,
  because the colour is what the legend promises.
- **`done` and `past` are two facts**: a decision is struck through, a day gone
  by only dimmed, a completed entry reads **Done**, never "Overdue". **A final
  that has been sat stops lighting its square** — cell marks come from entries
  neither past nor done.
- The dashboard's `view_filter` is deliberately NOT touched.
- **`_names_the_final(title)` is a positive signal** with two ways in: qualified
  (`final exam|examination|test|assessment`), or standing alone as the
  assessment once `COURSE_REGEX` takes the code off. It can only DOWNGRADE a
  tag, never drop a row.
- **A final is not a test with a different word on it** — `data-major` on the
  card, `hasfinal` on the cell, and everything that changes is WEIGHT, never
  hue. **A university's exam schedule names no activity**, so the image prompt
  titles those rows "Final Exam".
- **The `.ics` feed** is offered on the calendar page; visiting never mints a
  token (the address IS the credential).
- iCalendar fails silently: an unescaped comma ends a property early, lines are
  75 **octets** (fold without splitting a UTF-8 sequence), `DTEND` is exclusive.
  Use `content_type=`, not `mimetype=`. Google refreshes on its own schedule and
  only fetches https.
- **The "exams found in your course material" panel is gone** and must not come
  back without being current-term only, future-dated only and year-aware.
- **The dates an outline states go on the calendar by themselves**
  (`POST /api/calendar/outline-dates`), deliberately **not** behind `ai_limit`.
  The page asks after painting and the SERVER decides whether to do it. Only a
  CONFIRMED analysis.
- **The term question has three answers** — `_term_verdicts` returns True, False
  or absent; the preview OFFERS absent while the auto-add REFUSES it; a missing
  course row is not evidence of an old term.
- `_outline_date_title` keeps the outline's own words; `_outline_date_kind` says
  exam only when the outline does. The undo is the ordinary dismiss, so
  `_outline_date_uid` survives; that toast gets 45 seconds and `hideToast` hides
  the button with the offer.
- **A filter must never swallow what was just added** — `unhideForKinds(kinds)`
  clears the exams-only filter **only** when the new work would be hidden, and
  says so.
- **A week is not a day**: `names_a_week` + `weekday` + `_day_in_stated_week`,
  anchored on the week's **Monday**, run after `_anchor_undated_year`. The model
  reports and the server counts.
- **The year is never the model's to choose** — `year_printed` false →
  `_anchor_undated_year` takes the nearest occurrence to the student's today;
  where it cannot anchor it returns None and the model's date stands.
- **A picture and a sentence are one request** (`/api/calendar/from-image` takes
  an `instruction`); `understood` is returned and shown. **Every preview row
  carries a tick and the past ones start off**; apply sends only what is ticked,
  and the server re-checks regardless.
- **The calendar assistant: the model reads the request, the server decides
  every date, nothing is written until the preview is confirmed.** An
  unrecognised op must NOT hit a bare `continue` — it produces a note naming it
  and listing what the server can do.
- `recourse` resolves a course against the student's own codes
  (`_resolve_known_course`), moves the whole `group_id`, and re-resolves on
  apply. `_calendar_match` tests the raw string first, because
  `_normalize_course_code("")` is `"OTHER"` and OTHER is the one course a
  student asks about by name. The add label says which course.
- **The calendar's model tier was measured, not argued**: assistant `"quick"`,
  image reader `"fast"`; raising the tier changed no answer. Set
  `limiter.enabled = False` in any probe that hammers a route, and check what
  the app was asked before believing it got it wrong.
- **`_student_course_colours` applies the `CourseColour` override**, not any call
  site. An INDEX into the ramp is stored, never a hex value, per ACCOUNT.
  `--c0..--c7` live on `.cal`, not `:root`. An empty course string is not
  nothing.

## Deadlines and reminders

- **`_import_deadlines` runs in its own pass BEFORE the content loop**, which
  short-circuits an unchanged hash. It mirrors the feed importer: same
  `group_id`, same `dismissed` check, `source_uid` prefixed `ext:`.
- **The envelope's course is a fallback, on both paths.**
- **An assignment and the folder you upload it to are one deadline**
  (`_dropbox_stem`, `_stem_owns`, `_sibling_base_for`). The phrases are
  unmistakable and the bare word "submission" is not one; the prefix match is on
  a token boundary; an ambiguous stem is left alone; a companion with no stem
  folds into nothing. The payload is searched before the database, and both
  importers do it the same way.
- **`Task.source_link`** is filled by all three importers and gated by
  `_lms_link`. Deliberately **not** in `source_hash`, so an unchanged deadline
  picks one up on the first sync after it shipped. `_sessions_json(rows)`
  resolves a week's links in one query.
- **A reminder is a `Task` with `kind='reminder'`.**
  `POST /api/reminders/dispatch` is for an external cron;
  `REMINDER_DISPATCH_TOKEN` is the whole credential, and unset **or wrong** the
  route is a **404**. POST, not GET.
- **The moment is computed, never stored** (`_reminder_instant_utc` from
  `due_raw` + `due_time` + the zone), so correcting a timezone fixes every
  reminder. No time of its own → `REMINDER_DEFAULT_HOUR`, not midnight.
- **`reminded_at` and `reminder_state` are two columns because they are two
  facts.** The attempt is stamped **and committed before the message goes out**;
  a `failed` row is retried no oftener than `REMINDER_RETRY_MINUTES`.
- **Past `REMINDER_CATCHUP_HOURS` a reminder is never sent and never stamped as
  sent either.** The counts keep the split: `sent`, `failed`, `waiting`,
  **`blocked`**, `too_late`.
- **With no SMTP nothing is attempted and nothing is claimed** —
  `reminders_deliver` needs both halves.
- **The feed's `VALARM` is a second channel, not a substitute**, with a
  **relative** trigger because every `DTSTART` this feed writes is floating local
  time. Only reminders get one.
- The planner skips reminders on the **RAW** kind, before narrowing. The add
  sheet's kind whitelist must list every kind it can SAVE. `is_deadline=True`
  was hardcoded on both add paths and only one had been taught.
- `paintRemindNote` is a hoisted declaration that looks its own elements up — a
  captured `const` read from above is the temporal dead zone.

## Syncing and importing

- **Brightspace has no student-facing API** — hence the extension, and the
  scraper is generic (`location.origin` + `/d2l/api/le/`). **Canvas has a real
  API**, via an encrypted token (syncs with the browser closed) or the browser
  session (`/api/canvas/ingest`). `canvas_sync(user, fetch_list=None)` takes its
  fetcher as a parameter.
- **The Canvas syllabus only arrives if `syllabus_body` is in `include[]`**;
  stored as an ordinary `outline` content item, and under 200 characters ignored.
- Both LMSs write through `_import_courses` and `_import_content`; a third
  should extend those, not parallel them.
- **A course code is a label, not an identity.** `_import_courses` matches on
  `source_uid` only; a `course_code` fallback collapsed every offering into one
  row, and a course with no row is never scraped. `/api/sync/courses` returns
  **`found` and `stored`**; they may differ, but the student must see that they
  do.
- **`_newest_offering_per_code(rows)` is one definition**, called by the
  dashboard, the grade calculator and the study room. **A placeholder code is
  not printed** (`_display_code`); it stays as the join key.
- **Nexora imports every course in every term** — `getConfig()` returns
  `importScope: 'all'` unconditionally, because a remembered term meant current
  courses silently stopped arriving. `home()` opens on the current term, which
  is what makes it usable.
- **A training shell is not a course.** `_looks_non_academic(code, name)` is a
  **positive signal with a safe default**; the two failure modes are not
  symmetric. **strong** (about the LMS itself, or "training module") is safe with
  any code; **weak** (safety, compliance, service words) is trusted only where
  the org unit has **no course code of its own** — a precondition, never a
  signal on its own.
- It sets `is_hidden`, **not a tombstone**, **only when the row is CREATED**,
  and **the guess is printed** on the dashboard with a Put back button. Only
  rows Nexora hid itself are listed.
- **`COURSE_IMPORT_MAX`/`DASHBOARD_COURSE_LIMIT` are 400, and a payload past the
  cap returns `truncated`** — a limit a student cannot see is indistinguishable
  from a bug.
- **A feed that cannot succeed must back off.** `User.last_sync_attempt` is the
  last TRY, stamped and committed *before* the attempt; `last_sync` still means
  success. Compare with `datetime.utcnow()`.
- **A sync that fails twice in a row says something DIFFERENT the second
  time** — "sign in again" has by then been tried. `sync_fail_count`/
  `sync_fail_code`/`sync_fail_at`, `_SYNC_TROUBLE` + `_SYNC_TROUBLE_AGAIN`
  (two sentences each: what happened, one thing to do), `_sync_trouble` the
  one definition. **A different code resets the run**, only a success clears
  it, and **nothing is said on the first failure**. Shown in the rail on every
  page (context processor, `sync_seen`'s reason) in amber, never red.
- **The extension classifies, the server writes the sentence** — `troubleCode`
  maps the failure, `POST /api/sync/failed` (bearer) answers with what to say,
  so the wording is fixed on a deploy and not on a store review.
- **The dashboard never waits for the university.** `home()` computes
  `sync_due`; the page asks `POST /api/sync/auto` after painting. **The flag
  decides whether to ASK; the endpoint decides whether to DO.** POST, so a
  prefetch cannot spend it.
- **`ran` and `ok` are separate** — a failing feed answering `ran: false` reads
  as "not due". A sync that changed nothing says nothing; one that did offers a
  reload rather than taking one.
- **A row's link belongs to the university; Nexora's copy gets its own field**
  (`CourseContent.stored_url`) — Render's filesystem is ephemeral. In
  `scripts/repair_stored_urls.py` a row with no recoverable original is left
  alone, and only the exact JSON stub is cleared. **Check who calls a route
  before describing what it is doing to production.**
- **`content_href(url, file_ext)` runs the security gate FIRST** and the
  download rewrite over what the gate allowed. `_DOWNLOADABLE_EXT` is documents
  only (zero false positives across 210 real topics); `html` and video are
  excluded deliberately. Anything unrecognised is returned untouched: this can
  only ever ADD a download. **Do not make `_browsable_d2l` guess.**
- **An assignment deadline links where D2L itself links it**
  (`folder_submit_files.d2l`). The `/d2l/le/dropbox/<ou>/<db>/View` rewrite is
  withdrawn and `_d2l_repair_assignment_href` undoes it inside `content_href`,
  after `_lms_link`. Quizzes use `quiz_summary.d2l`. **A folder that accepts no
  file still answers Internal Error, and that stays.**
- **When the question is "what does their system actually return", drive their
  system** — an unauthenticated 200 proves nothing, and a probe that cannot
  distinguish a real route from an invented one has not answered the question.
- **`announce()` writes one `AcademicUpdate` row per item, not two**, reading the
  set already on file **once per sync**. `_import_content` deletes a course's
  rows under `replace_courses`, so the content row cannot be what remembers.
  **Fix at the writer, not the renderer.**
- `ACADEMIC_UPDATE_KEEP_DAYS` (45) prunes on each sync — it bounds a table that
  grows slowly, not one growing by 150,000 rows a day.
- **Every content cap sits ABOVE what any feature reads**
  (`_CONTENT_TEXT_CAP`): the only thing that makes Nexora re-fetch a body is it
  being shorter than ~120 characters. `_cap_content_text` MARKS a body it trims.
- `scripts/db_usage.py` reports real per-table row counts and removes duplicate
  update rows in committed batches. **Count the big tables for real** —
  `pg_stat_user_tables` read 4,758 against a real 2,581,147. A `DELETE` raises
  usage before it falls and space returns only after `VACUUM FULL`: delete
  first, vacuum second. **Render's storage increase is permanent.**

## Extension

- Injection is programmatic (`chrome.scripting.executeScript`).
- **The extension follows whoever is signed in on the site.**
  `GET /api/sync/extension-key` is offered on every signed-in page and never
  rotates; `NEXORA_PAIR` returns `unchanged` when nothing differs and, on a real
  switch, clears `detectedCourses`, `lastFullSync`, `lastSync` and the status.
- **`allFrames: true` is required** (My Courses is a widget iframe). Several
  frames answer, so **a frame that finds nothing stays silent** and only the top
  document reports failure.
- **Course discovery uses the enrolments API, not the DOM.**
- **The permission prompt destroys the popup** — write `pendingImport` *before*
  asking and let the worker's `permissions.onAdded` finish the job; whichever
  side gets there first removes the key.
- **A Manifest V3 worker is collected after ~30s without an event** —
  `holdWorkerAwake()`/`releaseWorker()` bracket long work.
- **`classifyContent` lives in `classify.js`, once.** The worker `importScripts`
  it, and **both** `executeScript` call sites (`background.js`, `popup.js`) must
  list it before `content.js`.
- **An empty array is TRUTHY** — walk all four child arrays (`Modules`,
  `Children`, `Topics`, `Content`), deduped by `source_uid`. Both copies of
  `flattenToc` had the bug.
- **The lecture rule wants the number on either side** ("01 SLIDES", "10. Gas
  NOTES"). `notes` is a keyword; `slides` is plural on purpose; a `.pptx` is
  lecture material whatever it is called.
- **Anything naming an assessment stops there and never falls through** — a
  supporting doc is a `resource`, and a rubric is not the assignment.
- **`fileInfoFromTopic` builds the download route only when D2L says
  `TypeIdentifier` is `File`**, and `classify_url` carries the extension-bearing
  URL alongside it. **An empty href is not a link** — `new URL('', base)`
  resolves to the base and is truthy.
- `extension/*-check.html` are browser-run checks, excluded from the package;
  serve the folder first (`python -m http.server 8777 --directory extension`).
  There is no node here; `new Function(src)` in the browser is how a whole file
  gets a syntax check. **`classify-check.html` cache-busts its own script tag.**
- **Replaying stored rows through the check page is not a faithful simulation** —
  the classifier is handed an extension-bearing URL, the row stores one without.
- The store package is **seven** files plus `icons/`; rebuild
  `store/nexora-sync.zip` on a version change and never include the check pages.
  The store is on 3.5.1; the unreleased package is 3.5.4+.

## Dashboard and course material

- **The grade on the dashboard card is the same grade.**
  `_dashboard_course_grades` decides in TWO queries who is worth asking about (a
  confirmed policy, at least one mark) and asks only about those. **It says
  nothing rather than saying nothing useful.** A failing rule puts FAIL there
  with the rule's own sentence as the title; a scheme that does not add up puts
  CHECK.
- **A stat and the list under it must count the same rows.** All three cells
  count `dashboard_cards` and reuse the buckets `status_for` assigned, which
  measures from `_today_for_request()`. **Overdue is not counted as due this
  week.**
- **"Recent updates" is recent by Brightspace's date** (`_recent_updates`), on
  the student's day, newest first, linked through `_lms_link`. Only reading
  material counts (`_UPDATE_CONTENT_TYPES`) — an assignment's `published_at` is
  its due date. A row with no date is not recent. **A date from another year
  shows the year.** The stat counts the last seven days.
- **Ticking a task off refills the list** (`settleQueue`), and
  `.task[hidden]{display:none}` is what makes the hiding real. **Verify
  visibility by computed `display`, never by `el.hidden`.** Send more than you
  show.
- **A completed task has a way back** — `build_grouped_cards(completed=True)`
  with Put back, which re-reads the page because order is the server's.
- **A task has two actions: tick it, or go and do it.** `div.task` +
  `button.box`, title as an anchor, and the row's handler returns early on a
  click inside an anchor. `aria-pressed` on the row, mirrored onto the box.
- **A course with work in it is never "Other courses".** `_term_from_dates`
  reads a term from the course's own deadlines: most common wins, a tie goes to
  the later term, no dates returns `""`, and **a stated term always outranks the
  guess**. Grouping only — it never edits `SyncedCourse.term`.
- **`_term_meta`, `_term_label`, `_term_sort_key`, `_current_term_label` are
  module-level**, one definition; the picker renders `<optgroup>`s.
- **A week is when a course happened; it does not say what a thing IS.**
  `_material_section` re-sections the Lectures tab from the title on the SERVER.
  **The section is decided on a POSITIVE signal and the default is `other`** —
  it can only MOVE a row, never hide one. A module may vouch only if it names
  the MATERIAL *and* the item is numbered or a real file.
- **The stat beside the tab counts what the tab SHOWS.**
- **`_flatten_thin_groups`** drops a sub-heading that is not organising anything
  (more groups than half the items).
- **`_organise_course_items` groups on the TOP of the breadcrumb**, not all of
  it. `_natural_key` sorts Topic 2 before Topic 10; `_strip_course_prefix` drops
  the repeated code.
- **A recording is not a lecture with a different word on it.**
  `_split_recordings` is a SERVER-side split; `_is_lecture_recording` is narrow
  — a video or audio **file extension**, and the word "video" is NOT matched.
  The stat counts both. An inner heading shows only with >1 group.

## One Grades experience

- **One Grades tab on the workspace**, with the intake as its last section
  (`#outlineSource`). `?tab=outline` lands on Grades; `?tab=overview` lands on
  Lectures.
- **The rail's Grades link is a TERM, not a picker.** `_grades_overview` returns
  one card per course and **computes nothing** — a projection through
  `_STANDING_FIELDS`, rendered by `window.NexoraStanding`. Term-scoping is what
  makes simply asking affordable.
- **A card with nothing to say says so, and never with a number.** Four states:
  `no_outline`, `unconfirmed`, `no_marks`, `unavailable`. One unknown outline
  shape costs its own row, never the page.
- It opens on the current term; opening an older course does not flip the term
  under it (an explicit `?term=` wins); a term that is not theirs falls back
  rather than emptying; `is_hidden` is excluded.
- **Every course says where it stands, with the reason and one next step**
  (`_course_status`, `_course_verdict`, `_COURSE_STATUS_RANK`): off_track (a
  rule has FAILED, or `course_high` is under the pass mark), at_risk (what is
  left must average more than what is achieved), on_track, unknown, **passed**
  — a course the engine has already decided says Passed, never "On track",
  which is a forecast about a course that is still being marked, and it sorts
  LAST because a finished course cannot be urgent. Every one
  is `_rule_verdict`'s own vocabulary — **no invented margin**, and
  exactly-reachable is not off track. `completed_weight`, not the standing,
  decides "nothing marked". A thin reading (`scheme_incomplete`) gets **no
  verdict at all**.
- **A verdict never rests on a mark the LMS has not posted**
  (`_posted_result_for_status` blanks every `provisional_component` through
  `_hypothetical_rows`), **and the card must then say why it differs from its
  own figure** — two true numbers and no explanation is the bug.
- **ONE number per course: the figure and the sentence under it come from one
  result.** `_result_as_reported` is that one place — the overview, the
  dashboard card and `/grade-outcomes` all read it, it re-sets
  `component_rows[].provisional` (the flag that draws "use mine", the only way
  a typed mark can ever count) and re-attaches `provisional_components`, and
  where the posted-only pass cannot be computed it answers **None**, never the
  unfiltered figure. **A what-if is never filtered through it.**
- **A next step has to be something to DO**: the overall minimum is never one
  (the figure already states the pass mark) and neither is a message with no
  digit in it. `_evaluate_pass_rules` carries each rule's `type` through so
  that is decided structurally, not off the wording.
- **Riskiest first, and the route sorts on the same key** (code as tie-break):
  its own `sort(key=code)` silently undid the ranking. The DASHBOARD grid is
  deliberately NOT reordered.
- **ONE compact Grades layout for a course, and it is the workspace tab.**
  `/grade-calculator?course=X` **redirects** to `/course/X?tab=grades` — the
  overview is this page's job, a single course is not, and the calculator's
  own course view was the same screen written a second time and longer.
  `what_if=1` is the one exception, because a hypothetical saves nothing and
  the workspace's rows save as you type; the workspace links in with it set.
  The cards and the picker both go to the workspace.
- **The picker hides a training shell read FRESH** (`_looks_non_academic`),
  never one carrying a policy or a mark — `is_hidden` is set only at CREATION,
  so every account imported before that rule still lists its EHS and AODA
  shells.
- **An outline with no course selected is a demonstration** and the generic
  analyzer is right; the hypothetical workbench (`pctOf`, `#whatIf`) is what
  the calculator keeps.
- **The page shows only what is actionable** (`applyStage()`), and **an analysis
  message renders beside the buttons that caused it** (`intakeStatus` →
  `#analysisMeta`).
- **The Grades tab is three tiers and the ORDER is the rule**: `#gradeHeadline`
  (grade, target, what is needed), then the marks with a source tag (`.gc-src`),
  then everything answering "how did Nexora read my outline" behind the one
  `#outlineDetail` toggle. **No red boxes; "read by a smaller model", the
  accuracy disclaimer and the verification count are gone for students.** One
  `.need-line` with an inline target `<select>`; compact `.gc-row`s, not
  cards; no eyebrows, no pass-mark box, no autosave hint, no Save button.
- **A note only where it decides something**: `scaleNoteHtml` prints the
  starter-scale sentence only when a letter or a letter rule is on screen —
  it was on every unconfigured account, beside a figure with no letter in it.
- **A typed mark beats a synced one, and the student must SEE the
  disagreement** — `#markConflicts` renders the server's `conflicts` projection
  and says nothing was changed. The synced panel is gone once there is an
  outline, so this is the only place it appears.
- **A button says what pressing it does, and how much**: "See the 3
  differences", "Choose where 4 marks go" — never "Review" or "Place them".
- **The fix offered is the fix for THAT reason.** `paintReread` takes its
  button from `scheme_incomplete.reason`: `unplaced` offers "Choose where they
  go" and opens that list; only a real outline problem offers "Read my outline
  again", which deletes every typed mark for the course.
- **Every Grades screen carries the trust strip**: the permanent line under the
  grade (never dismissible), the first-visit notice, and Report a mistake.
  `templates/_gradestrust.html` + `static/nexora-trust.{js,css}`, included by
  both screens — `_railnav.html`'s reason. **Calm, not red**: a warning colour
  is a claim about THIS course.
- **`GRADES_DISCLAIMER`/`GRADES_FIRST_NOTICE` are server constants quoted in
  four places** — both Grades screens, `/terms` and `store/LISTING.md`. Change
  one, change all four; `tests/test_grades_trust.py` is the teeth.
  **`_student_lms_label` names the LMS off the rows** — "Brightspace" to a
  Canvas student is the small wrongness that costs the sentence its
  credibility; nothing synced says "the marks you entered".
- **`User.grades_notice_done` is ONE flag for every Grades screen**, on the
  account for `tour_done`'s reason. `/api/grades-notice` POST/DELETE, no GET.
  `trust_has_grade=False` drops the calculated-by line where there is no
  outline; the report link stays.
- **A grade report's context is read on the SERVER** (`/api/grades/report`) —
  a page reporting its own state reports a stale render. Course, outline
  title, verdict, component rows and per-option standings; no screenshot, no
  marks. A failure to compute it is recorded, never fatal: the sentence is the
  report.
- **The standing panel defers to the official result** for its letter and
  pass/fail colour, and holds the last official verdict during the debounce.
- **`static/nexora-standing.js` is the display rule, loaded by both screens.**
  `standingLine` takes **no per-page wording**; a multi-option PASS names the
  scheme from `d.best_option`; `headlineHtml` formats the figure (two decimals);
  `weightsWarning` is the accessor for the server's sentence.
- **`current_on_completed` is 0, not None, when nothing has been marked**, so
  `completed_weight` decides whether there is anything to report.
- **A multi-option course gets a RANGE, never a pick.** Once there IS an
  official grade the standing says nothing.

## UI

- `static/nexora-app.css` + `templates/app_base.html` are the shared shell; a
  page sets `{% set nav_active = '<endpoint>' %}`. **Page-specific CSS belongs in
  that page's `{% block head %}`, never in the shared sheet.**
- `study_room.html` and `course_workspace.html` deliberately do not extend it.
- **The rail's LINKS are `_railnav.html`, once**, included by all three
  hand-written rails; `rail_extra` is the workspace's trailing item. **Add a
  rail item in one place.**
- **A CSS id selector immediately after `{` is a Jinja comment** (`{#tourRing`
  swallows the template). Put a space after the brace.
- Shared-sheet selectors use `:where()` so page rules can override; a chain of
  `:not()` raises specificity and silently out-ranks the page.
- **A class that sets `display` out-ranks `[hidden]`.** Where an element is
  toggled with `el.hidden`, never give it a class that sets `display`; where both
  must work, the id rule carries the display and `#id[hidden]` out-ranks it.
- **A grid whose last column holds a sentence renders one word per line** at
  container widths no media query sees. Give the sentence its own row.
- **Nominally smaller is not smaller**: 83% of a size reads as the same size.
- **Two empty states on one screen read as two broken things.**
- `.sheet input` is the full-width form field, and a checkbox is an input — undo
  width, padding, border and surface by hand on `.pick`.
- **A second `const` of the same name kills the whole page.** Read the console
  after touching `calendar.html`.
- **A `<label>` is a form caption in the design system** — reset it where it is
  not one.
- Cards must be visibly lighter than the page behind them; the palette is a
  single neutral ramp.
- **`GRADING_SCALE_PRESETS` reuses `DEFAULT_GRADING_SCALE`** rather than
  restating Carleton's table. What the preset buys is `configured`: the button
  FILLS the editor and does not save; the upload saves straight away.

## The first-run tour

Ten steps over the real dashboard. Add a step whenever a rail item earns one.

- **`tour_done` is on `User`, not in `localStorage`.** Skip and Finish hit the
  same endpoint. `/api/tour` is POST to dismiss and DELETE to re-arm; GET is
  deliberately not allowed.
- **Do not animate the spotlight's geometry** — the ring's used position would
  depend on the animation timeline advancing, which it does not in a throttled
  tab.
- Steps point at `data-tour="nav-*"` hooks, and **a step whose target is missing
  is dropped.**

## The study planner

`ClassBlock`, `StudyPreference`, `StudySession`. Times are **minutes from
midnight**.

- **The scheduling is arithmetic, not a model** — a plan must be the same plan
  twice, explain every block, and cost no quota to redraw.
  `/api/study-plan/ask` lets the model read the REQUEST and the arithmetic builds
  the week; an unknown course code is dropped and `understood` is shown. The
  buttons do the common case with no AI at all.
- **`_student_now`/`_student_today` everywhere.** **Today's window opens at the
  next quarter-hour after now** only when planning from the real clock
  (`from_now=(today is None)`).
- **A biweekly lab is ordinary.** `ClassBlock.repeat` + `anchor_date` (a date it
  DOES fall on, never "odd or even weeks"), compared Monday-to-Monday. **A
  biweekly block with no anchor runs every week.** The reader returns
  `repeat: "biweekly"` and does **not** guess which weeks; chips say "every
  other week".
- **`_close_off_yesterday` retires untouched past blocks to `missed`.**
  `skipped` is a decision; `missed` is a day that went by. `_catch_up_message`
  has no scolding in it, and a test asserts it contains none of "should have",
  "failed", "behind schedule".
- **Nexora measures what actually happened**: `actual_minutes` + `completed_at`
  → `_learned_effort`, keyed by (course, kind). Only real answers count, per
  ITEM not per block, the **median** not the mean,
  `LEARNED_EFFORT_MIN_SAMPLES` (3) before it trusts itself, capped at 8h.
- **Revision has stages** (`_EXAM_LADDER`, `_exam_stage(days_left)`),
  deterministic on the gap. `exam_gaps` spaces the sessions and keeps the last
  two days open. A focus line carries topics (WHAT), the outline's pointer
  (WHERE) and the rung (HOW) — all three.
- **`StudyPreference.focus` is `all` or `exams`**, plus `focus_courses`;
  planning everything lets twenty small deadlines outvote two exams.
  `_EXAM_KINDS` includes `test` deliberately.
- `_study_items` reads the outline's component weight, so priority is weight ÷
  days remaining. `_assessment_stem` is why "Unit 2 Test" finds "Unit tests".
- **Overdue work gets a three-day grace window** (`latest_day`). `_free_slots`
  leaves `buffer_min` either side of a class. Revision past
  `EXAM_REVISION_WINDOW` does not start now. `MAX_CONSECUTIVE_SAME` switches
  subjects after two blocks *while another item still has work*.
- **`_save_plan` replaces only `planned` sessions from today forward.**
- **The plan reads the student.** `_course_standing` gives a course under 50%
  1.6× priority and 40% more hours, above 85% 0.8×, capped both ways and ignored
  below 5% of marked weight. `_at_risk_courses` asks
  `_compute_official_result`. **A rule that is PENDING must not pull time.**
- **`_target_pressure` has three gates, none optional**: only a target the
  student SET, only while it is still REACHABLE, only on a gap worth acting on.
  A failing rule still owns the note.
- **`study_brief_json` is asked once, per course, and cached**, handed the exact
  assessment list, and anything outside it is dropped
  (`test_a_rebuild_never_reaches_gemini`).
- **The timetable card is promoted above the plan for a student with no
  timetable.** Gemini reads the timetable image and nothing else.
- Every session carries `focus` (a verb and an object) and `reason`.

## The study room

**PAUSED — do not change `templates/study_room.html` without being asked.**

- `window.__room` exposes the renderer, timer, ambience and sound.
  `tests/test_study_room.py` pins the data contract; rendering is verified in a
  browser.
- **Never call `setSize` on a pass the composer owns** — `EffectComposer.setSize`
  already resizes every pass at `w × h × pixelRatio`. Measure the actual buffers
  before touching the resolution, and call `composer.setPixelRatio` on a quality
  change (it caches `_pixelRatio` from its constructor).
- **Coplanar faces flicker**; `REST` is what anything resting on a surface is
  lifted by.
- **The room is lit by many small warm sources**, and every mood carries a
  `coolI` beside its warm values. Strips and orbs stay lit in every mood.
- **The monitor is a screen, not a picture of one** — `MeshBasicMaterial`,
  matte, rail clickable via `intersection.uv` → `railHit`, and a rail click does
  not open the drawer.
- Depth of field is **off by default**; quality tiers are 2.1/1.65/1.2.
- **The render loop pauses when the tab is hidden**, so a measurement taken
  while the pane is collapsed reads a stale frame.
- **The flat room** (`?flat=1`, or no WebGL2) skips the 3D half with a
  never-resolving top-level `await`; `textures` must be declared BEFORE that
  branch. A 15s watchdog offers it if three.js never loads.
- The window is on the back wall so the overview camera can see it; portrait
  widens the field of view rather than backing the camera up.

## Database and migrations

- **`db.create_all()` creates missing TABLES and never adds a column to a table
  that already exists.** `ensure_schema_columns()` is the migration. **A new
  column needs a line there or the deploy 500s** — every query against the model
  raises `UndefinedColumn`, and SQLite carries on locally, which is how it
  reaches production unnoticed.
- A new TABLE needs no entry; a new column **on** a new table still gets one,
  for the developer database that already has the table.
- **Verify by simulation, not by reading**: build an OLD-shaped table in a
  throwaway SQLite file, point `DATABASE_URL` at it by **absolute** path, import
  `app` in a second process, and look at the columns.
  `sqlite:///uni_helper.db` resolves against the instance folder and silently
  tests nothing.
- **Migrations are additive only** — new tables and columns, nothing dropped or
  renamed — and tell Bassem before deploying anything that touches existing data.
- Importing `app` runs `ensure_schema_columns()` and
  `grandfather_existing_accounts()`, which WRITE. No script is read-only all the
  way down; enforce it after the import with `default_transaction_read_only` on
  Postgres.

## Access and billing

- **`BILLING_ENABLED` is off by default and Nexora is free for everyone.** Off,
  `_entitlement` returns `{"active": True, "state": "free"}` before it looks at
  any date — which also reaches an already-expired account. The trial, the
  referral credit and the read-only expiry stay live underneath;
  `tests/test_access_and_referral.py` switches it on for its whole module.
- **`_entitlement(user)` is the only thing any gate consults.**
- A new signup gets `TRIAL_DAYS` (30) with **no card**. Expiry makes the account
  **read-only, not dark**: `requires_active` guards only what spends Gemini
  quota or reaches an LMS.
- The extension and Canvas paths check `_entitlement` inline beside the auth
  check, because they carry a token and not a session.
- **Every number is an environment variable**, and nothing quotes an amount
  until `PRICE_LABEL` is set. `grandfather_existing_accounts()` gives any
  pre-existing account a year.
- **Referrals pay on activation, never on signup** (`_credit_referrer`, from
  `_import_courses`), one-shot per referred account, capped at
  `REFERRAL_MONTHS_MAX`. `_grant_days` extends from whichever expiry is later.
- `/signup`, the landing page and the public reader still say "Free for
  {{ trial_days }} days", which understates what is on offer.

## The public outline reader

`/what-do-i-need` + `/api/public/analyze-outline`, unauthenticated, and
deliberately the **single-call** analyzer.

- **The cap is the important part** — a per-IP limit does not bound the bill.
  `PublicUsage` counts the day in the **database**, because in-memory counting
  gives every worker its own allowance and every redeploy a fresh one. A failed
  analysis spends nothing, and hitting the ceiling makes no Gemini call.
- `PUBLIC_CAP_MENTIONS_SIGNUP=0` makes the message say "try again tomorrow". A
  rate limit dressed as a sales pitch reads as manufactured scarcity.

## Gemini

Raw REST, no SDK. `_gemini_json()` is the single choke point for JSON calls;
`_gemini_model_candidates()` builds the fallback chain.

- **Verify a model ID exists before adding it** (`GET /v1beta/models?key=…`) — a
  404'ing candidate silently downgrades analysis to flash.
- **Flash models are thinking models.** Internal reasoning bills against
  `maxOutputTokens`, so a small budget yields `MAX_TOKENS` and unparseable JSON;
  `_gemini_json` retries with a doubled budget.
- **Keep `except ValueError` in the retry loop** — `JSONDecodeError` escaped it
  and killed every remaining retry and candidate.
- **The candidate list is ordered by measured availability on the live key, not
  by version number, and text and vision have separate orders.** Capability
  leads where it survives. **Re-probe before trusting the table in the history
  file**: `evals/probe_model_availability.py`.
- **`_gemini_json(mode=...)`**: `None` keeps the reasoning chain, `"fast"` starts
  from flash-lite (`_FAST_MODELS`), `"quick"` from 3.6-flash with
  `thinkingLevel = "low"` (`_QUICK_MODELS`). The level is sent only to models
  matching `_THINKING_LEVEL_MODELS` — `thinkingBudget: 0` is a 400 on this
  family, and a config the model rejects reads as the model failing.
- **Thinking is for the outline pipeline; everything else runs fast.** Study
  tools use `"fast"` with `_STUDY_TOOL_BRIEFS`; the tutor walks `_QUICK_MODELS`
  with low thinking, parks a failing model and moves on **without sleeping**.
- **A model answering 429 is parked ten minutes, 404 a day, 503 twice for
  `_OVERLOADED_COOLDOWN_SECONDS` (120s).** `_usable_gemini_models` falls back to
  the full list when everything is parked, so a wrong guess can never be why a
  student gets nothing.
- **Check which model answered before believing a corpus failure.**
- **A paid key is worth more than Pro-tier models** — most of the observed
  damage is unavailability. **Prompts are the weak point, not the model**; Pro is
  the last lever and the corpus is how to tell whether it bought anything.

## Email and operating it

SMTP comes entirely from the environment (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`,
`SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_USE_TLS`). With nothing configured,
`/forgot-password` says so plainly rather than accepting a request it cannot
fulfil.

`/admin/health` (gated on `ADMIN_EMAIL`) lists what is configured and what each
gap costs a student; the same findings are logged at startup. Nexora degrades
quietly by design, which is right for the student and invisible to whoever runs
it.

- **Feedback is SAVED, then emailed** (`_email_feedback`, both `/feedback` and
  `/api/grades/report`) — the row is committed first, so no mail server can
  cost a student their report, and the student is never shown an error about
  Nexora's own SMTP. A failure logs the exact error **and the row id**. With no
  SMTP nothing is attempted and the state is said out loud in the log.
  `scripts/list_feedback.py` reads the backlog (read-only, no `--apply`).

## Testing rules

- **Pin invariants, never measurements.** A row count, a request count, a date
  written into a fixture and a literal term label are all measurements.
- **A fixture dated in the past is a test with a timer on it.** Nexora stops
  carrying work far enough in the past, so anchor every fixture to
  `_today_for_request()` — the student's clock, not `date.today()` — and leave
  real headroom: `_SHIFT` is computed at IMPORT while the app measures at
  REQUEST. An expected value derived from the same inputs the code gets beats
  one written down.
- **A case that passes either way pins nothing.** Disable each rule in turn and
  watch exactly its own test go red. Tests here have passed against a
  deliberately wrong implementation because a category name happened to match,
  because `item_uid` was seeded in a shape the sync never produces, because the
  Flask test client tears its session down with a rollback, and because a plan
  ran in one app context and committed in another.
- **A "writes nothing" test needs a commit inside the same session**, plus a
  direct test of the mechanism (`db.session.dirty` empty, copies never attached).
- `tests/test_analysis_wiring.py` runs pyflakes over `app.py`; it skips without
  it installed.
- Known flaky: `tests/test_outlook_test_route.py::test_no_token_is_ever_put_in_the_session`.

## Conventions

- Match the surrounding style in `app.py` — dense and compact in places; do not
  reformat neighbouring code.
- **Never insert a helper directly above a `def` that has decorators on it** —
  it steals them, the route disappears and the helper becomes the view.
- Comments explain *why*, usually referencing the bug that motivated the line.
- New assessment logic gets a test in `tests/`.
- **One definition per fact.** Two screens disagreeing about a number is the bug
  this file is mostly a record of.
- **A new rule is ONE terse line here; its story and evidence go in
  `docs/NEXORA_HISTORY.md`.** Bassem's, 2026-12-05. **This file must never grow
  with history again** — ~65 KB with every rule intact is the floor, not a
  budget to spend.
