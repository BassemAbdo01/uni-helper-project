# Nexora roadmap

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

## The vision

Nexora is the app that knows your semester better than you do, and tells you
exactly what to do next. It doesn't just show a grade. It acts on it: when a
mark posts, Nexora recalculates under the course's real rules, tells the
student what changed and what it means, and reshapes their study plan around
what they now need.

**Every feature should serve that loop: know → explain → act.**

Read that as a test to apply to work already in the queue, not only to new
work. A feature that only *shows* something is half-built: the grade on the
dashboard card knows, the "what do I need on the final" line explains, and
nothing yet acts on either.

---

The live queue. Updated after a full production walkthrough on 2026-10-22.

**Calendar export and the study planner are built** and have been removed from
the roadmap. What replaces "study planner" is narrower: teach Study plan's
*Ask Nexora* box to order work ("SYSC 2004 for 2 days in reading week, then
ELEC 2501"), and draw study blocks and the class timetable on the Calendar.

---

# Grade engine — ten defects, one set of general rules

Reported 2026-12-03 from two real courses, with screenshots. Ten numbered
defects; the engine answered all ten with **seven general rules**, none of
which mentions a course, an item name or a number from either report:

| Rule | What it replaced |
|---|---|
| A zero with no grade released is PENDING; a zero with one is a MARK | every unwritten assessment counted as a real zero |
| Equal-weight instances average PERCENTAGES | points over points, so a lab out of 50 counted five times a lab out of 10 |
| Parts of one assessment use the TOTAL | parts added to the total that already contains them |
| A drop or best-of waits until every instance is in | the drop fired a month early, off placeholder zeroes |
| A weight is NEVER a max score | "0 / 55" pre-filled in the mark box for a final worth 55% |
| A requirement is answered only when the answer is PROVABLE | a lab requirement reported SATISFIED with no lab marks |
| An item the scheme does not cover is FLAGGED | silently counted, or silently dropped |

Two sub-causes under the sixth, both general and both live: a `Pre-Lab Quiz`
was mapped into `Labs` because the stem test was plain containment, and a
threshold the evaluator could not read became `or 0` -- a minimum of zero,
unfailable, reported as met.

The reasoning is in CLAUDE.md. `tests/golden/` pins the two real courses,
`tests/corpus/` pins the patterns, and they share one loader so a fix that
passes a course and fails its pattern is caught as the special case it is.
`GRADE_RULES=legacy` is the rollback; `scripts/shadow_grades.py` reports what
the two engines disagree about on real data before anyone has to choose.

**The shadow run has NOT been done against real data.** It needs the
production `DATABASE_URL` or a restored backup, which this machine does not
have; it has only been driven end to end against a seeded throwaway database,
where it correctly reported a student perfect on all written work going from
**FAIL / 41% / F** to an honest INCOMPLETE. Bassem reviews the real report
before the new engine is what students see, so until then `GRADE_RULES=legacy`
is the setting that reproduces today's behaviour exactly.

Still open from that report: the outline's own rules are extracted and not all
applied (a completed pre-course quiz satisfying its penalty, a solution-upload
multiplier), and an outline whose weight table does not survive text
extraction should be re-read as IMAGES before Nexora concludes it states no
weights -- with anything inferred only from a worked example marked
low-confidence and put to the student.

# Part 1 — Bugs, ahead of everything

**Part 1 is done: B1 to B7 have all shipped.** Their sections are kept below
as the record of what was wrong and why each fix took the shape it did; the
live reasoning is in CLAUDE.md.

Two things the last three turned up that the sections below do not say:

- **B6 does not use `HiddenCourse`,** which is what B6 below prescribes. A
  tombstone means the course row is never created, and with no row there is
  nothing for the student to restore -- the roadmap's own reason for letting
  it guess. `SyncedCourse.is_hidden` keeps the name, the term and the link,
  and the dashboard lists what was filed away with a Put back button.
- **B5 was three defects, not one.** Besides the `-7` cut it turned out that
  completed work had never been drawn on the calendar at all, and that the
  route measured today from `date.today()` -- the server's clock -- while
  every entry inside the grid was already on the student's.


Diagnosed before planning. Three of the seven were already findable in the
code; those read as fact below, and the rest say what still needs measuring.

## B1 — A conditional scheme wins without its condition · **correctness**

ELEC2501B reports **83%** from "Missed Midterm Scheme" with a midterm mark
entered. The standard scheme gives **82.2%**.

**Cause, from the code.** `_compute_official_result` picks the winner with:

```python
complete = [x for x in evaluated if x['complete'] and x['eligible']]
best = max(complete, key=lambda x: x['grade'])
```

Every eligible option competes and the **highest grade wins**. Eligibility has
exactly two shapes today, and neither can express this scheme's condition:

- `eligibility.requires_completed` + `from_components` — "you must HAVE sat N
  of these". It can require a mark's **presence**, never its **absence**.
- `scheme_policies` of type `scheme_gate` — gates one option on another
  option's **grade threshold**, not on whether a component has a mark.

A "Missed Midterm" scheme therefore carries no eligibility at all, so
`required = 0`, `completed >= 0` is always true, and it is always eligible.
Omitting the midterm redistributes its weight, which is exactly why it scores
*higher* — so `max()` prefers it every time. **The scheme that wins is the one
that should be impossible.**

**Fix, in two halves, because one of them must not depend on the model.**

1. A new eligibility shape — `requires_missing` / `only_if_absent`, naming the
   components that must have **no mark**. Schema addition, extraction rule,
   `_evaluate_option` enforcement.
2. **An arithmetic guard that works with no model help at all.** A scheme
   whose name says *missed / deferred / absent / did not write* and whose
   component list omits a component that **does** have a mark is refused. This
   is the `_scheme_is_uncorroborated` pattern: the failure mode is the model
   not emitting a rule, so the guard cannot be a prompt rule. Half 1 makes it
   right; half 2 makes it safe when half 1 is absent — including on every
   analysis already saved.

**The audit you asked for** has to be a script, not a reading: I cannot query
production. `scripts/audit_scheme_eligibility.py --plan` will list every saved
`grading_options` set where an option has no eligibility and omits a marked
component, per course, read-only.

**Risk if rushed:** this decides what a student thinks their grade is.
`tests/test_two_finals.py` is the model — every behavioural test confirmed
failing against the old code first.

## B2 — "0 due this week" with work due in one and three days · **confirmed**

```python
cards = view_filter(cards, view)      # view defaults to "today"
groups = group_for_ui(cards)
urgent = len(groups["overdue"]) + len(groups["today"]) + len(groups["panic"])
week = urgent + len(groups["soon"])
```

`view_filter(cards, "today")` keeps only `dleft is None or dleft <= 0`.
Everything due **tomorrow or later is removed before the week count is
computed**. The queue beneath it is built from a different list —
`view_filter(build_grouped_cards(raw_tasks), "all")`, hardcoded — so the page
lists five items the stat says do not exist.

Same class as "37 courses in the extension, 11 on the dashboard": two numbers
from two lists on one screen. **Fix:** compute the stat from the unfiltered
list the queue already uses, over an explicit 0–7 day window on the student's
clock (`_student_today`, never `date.today()`).

## B3 — "Week 7 Quiz … Final Subtopic Report …" tagged FINAL · **confirmed**

```python
("FINAL", re.compile(r"\bfinal(\s+(exam|examination|test|assessment))?\b", re.I))
```

The qualifier is **optional**, so a bare "Final" anywhere in a title matches —
including "Final Subtopic Report", "Final Submission", "Final Draft".
`_NOT_AN_EXAM` does not save it: that list is about *practice* and *review*.

Exactly the "Final Lab Exam" problem one screen over, where `_final_name_score`
already exists to score how final-exam-like a name is. **Fix:** require the
qualifier, or the word standing alone as the assessment — and reuse
`_final_name_score` rather than writing a third opinion about the word "final".
`test_finals_and_colours.py` already pins `"Practice final" -> ""`; this adds
the report/submission/draft cases.

## B4 — An assignment and its dropbox are two deadlines · **confirmed**

"Assignment 3: Gate-level implementation" and "Assignment 3: Place to upload
your solution" are two D2L items with two ids, so `_import_deadlines` makes two
`Task` rows with different `source_uid`s and different `group_id`s.

`make_group_id(course, base_title)` is what collapses duplicates today, and
`base_title` differs, so they never merge. **Fix:** a dropbox companion
("place to upload", "submission", "submit here") whose stem matches a sibling
in the same course folds into that sibling's group rather than creating its
own. The sibling keeps the link that actually opens the work.

**Care:** this must not merge two genuinely different assessments that share a
prefix. The test is the one that matters here.

## B5 — The calendar hides the past

`view_filter` drops `dleft < -7` and the calendar has its own filter. Past
work should render **muted**, completed ones included. Needs measuring before
I promise a one-line change: the month grid, the day cell classes and the
`hasmajor`/`hasfinal` marks all read the same list.

## B6 — Non-academic Brightspace "courses"

EHS, AODA, orientation and training shells are real org units and arrive like
any course. **`HiddenCourse` already exists** — this should set it, not invent
a parallel mechanism, so a wrong guess stays reversible from the UI.

Decided on a **positive signal with a safe default**, the Lectures lesson: a
short list of what *is* non-academic, everything else stays academic. A
blacklist that hides a real course is worse than a list that misses a training
shell. Grouping by term and cleaning display names reuses `_term_meta` and
`_display_code`, which already exist.

## B7 — "New lecture" and "Review recommended" are one event

`announce()` writes two `AcademicUpdate` rows per lecture: `new_content` and
`ai_recommendation`. **Fix at the writer, not the renderer** — one row, not two
merged at display. That table reached 786 MB; writing half as many rows for
lectures is the right direction regardless of the UI.

---

# Part 2 — Quick wins, after the bugs

**All three have shipped.** The live reasoning is in CLAUDE.md. What the
sections below do not say:

- The **Carleton preset** turned out to be `DEFAULT_GRADING_SCALE` exactly --
  checked against Carleton's own published table. Nexora's built-in default has
  always been Carleton's scale, so what the preset buys is `configured`, not
  the numbers.
- The **outline-date** gate needed three states, not two. "Current term" and
  "another term" are not the only answers: a student who pasted an outline into
  the grade calculator has no course row to place it by, and excluding that
  swallowed an outline they had just uploaded. The preview offers an
  unplaceable course; only the auto-add refuses it.

- ~~**Current grade + letter on each dashboard course card.**~~ Must call
  `_compute_official_result`, never a second copy of the pass-rule maths —
  that is how two screens come to disagree about a pass.
- ~~**Carleton grading-scale preset** in Settings.~~
- ~~**Outline dates auto-added to the calendar, with undo**~~, replacing the
  review banner. Note: the *old* "exams found in your course material" panel
  was deleted for offering year-less dates from first-year announcements. This
  is different — outline dates are current-term and dated — but it must stay
  current-term only and year-aware, or it repeats that.

---

# Part 3 — The queue

1. ~~Ephemeral-disk fix~~ — **live** since 2026-10-27. The `--plan` row
   count is still unrun, but it only reports; nothing waits on it.
2. ~~**Outline finder** + instructor / email / office-hours extraction~~ --
   **done.** Both are server-side, so they fix rows already in the database
   with no extension release. The live reasoning is in CLAUDE.md; what the
   line above did not anticipate:
   - the finder had to be made **67x faster** before it could ship, and the
     cost was density, not length -- `_local_outline_analysis` is superlinear
     in grading-label-like lines, not in characters;
   - five call sites answered "where is the outline" five ways, and two of
     them meant a student who picked their outline could not then ASK it
     anything;
   - the unprompted analysis could delete hand-entered marks, which was
     already true on the narrower candidate list.
3. **Brightspace grade sync.** The audit is **done** —
   `docs/BRIGHTSPACE_GRADES_AUDIT_V1.md`, measured 2026-12-02 against 39 real
   courses and 556 grade items. Four things in it change the plan:

   - **`AssociatedTool.ToolItemId` is the id Nexora already stores.** Half the
     items (278/556) map to a dropbox or quiz EXACTLY, with no name matching
     and no student input. Name matching and asking the student are the second
     and third tiers, not the first.
   - **Item `Weight` is category-relative.** A lab reading `Weight: 8.333` is
     worth 0.5% of the course. Reading it directly is 16x wrong.
   - **Brightspace's weights do not add up on 20 of 28 courses** (totals from
     21 to 220). So "flag it when Brightspace disagrees with the outline" has
     to be gated on Brightspace being self-consistent first, or it fires on
     three courses in four and gets ignored.
   - **`ReleasedDate` is empty on all 482 values**; `LastModified` is the
     posted time. And the **final calculated grade is unusable** — 404 on 34
     of 39, wrong where it answers.

   **Phase B is done.** Synced marks reach `GradeEntry` with provenance and a
   posted time, mapped id-first; a typed mark is never silently replaced; the
   weight flag is gated on Brightspace agreeing with itself. The live
   reasoning is in CLAUDE.md. Three things the audit did not anticipate:

   - **the audit's own weight formula was wrong**, and re-driving the API is
     what found it: the divisor is the category's real inner sum, not 100.
     ECOR1032B's 26 items derive to exactly 100.00 with the fix and were
     thrown away entirely without it.
   - **`notes` was carrying Canvas's join key**, in a field the student reads
     and edits. Moved to `lms_uid`, legacy values migrated.
   - **only the student may clear a mark.** A sync that cleared on absence
     would erase a course the first time `myGradeValues` failed.

   It needs the extension released: **3.5.5**, and the store is still on
   3.5.1. Nothing arrives until that ships.

   **Phase C is done.** `CourseTarget` saves what a course is aimed at;
   `_compute_official_result(target=None)` resolves it, so the dashboard
   card, the planner and Ask all measure against it instead of against a bare
   pass. A posted mark writes one `AcademicUpdate` saying what it changed, and
   `_target_pressure` pulls study hours toward a target that is going to be
   missed. The live reasoning is in CLAUDE.md. Three things worth recording:

   - **the default target was the whole bug.** `_compute_official_result` had
     taken a target since it was written and defaulted to 50, so every screen
     but one box answered "what do I need to PASS". Measured on a real course:
     17.17% needed on the final to pass, 87.17% to reach the 85 the student
     wanted.
   - **identity-only dedupe silences a regrade.** Keying the event on the
     mark's VALUE bounds the table by distinct marks and still announces a
     correction. Confirmed by weakening the key and watching the two regrade
     tests fail -- a test that passes either way pins nothing.
   - **a target nobody set must not pull hours.** The fallback is a bare pass,
     so treating it as a goal would have reshaped every plan the day this
     shipped.

   What is NOT built: the roadmap also wanted these events "structured for
   later push notifications". They are ordinary `AcademicUpdate` rows, which
   is what every consumer already reads -- a delivery channel is the reminder
   dispatcher's problem and is still blocked on SMTP.

   **Phase D, unplanned: Canvas was on its own road.** Asked whether Canvas
   grade sync worked the same way, and it did not -- `_import_canvas_grades`
   wrote `GradeEntry` directly, so none of Phase B or C reached a Canvas
   student: no conflicts, no mapping tiers, no remembered choices, no posted-
   mark events. It also **double-counted every weight**, reproduced at 240
   instead of 100, because Canvas publishes one row per assignment and an
   outline names a group. It goes through `_import_grades` with origin
   `canvas` now. Two things found building it:

   - **a hole on both sides**, and nobody had noticed it in Phase B: a hand
     edit left `source` as the LMS's, so the next sync restored the LMS's
     number without asking. Worse on Canvas, which has no conflict panel and
     refreshes on a page load. The claim rule is in the save route, so it
     covers both; eight tests fail without it, four per LMS.
   - **"seed only when the catalogue is empty" was my own bug**, and the
     existing test passed anyway because it asserted the wrong thing: one
     hand-typed row would have left a Canvas student with no marks at all.
4. **Job system** — heartbeat, 3-attempt cap, idempotency, startup requeue, env flag off
5. **Ask Nexora ordering** + study blocks and timetable on the Calendar
6. **Export + archive** — transient storage, expiring link is the policy
7. **Email my prof** — v1 is the "mark as hard" toggle only

## Settled, so it is not re-litigated

- Analysis cache is **cross-user**, keyed on text hash + scale + prompt version;
  only validated, non-low-confidence raw AI analyses; user corrections never
  enter it.
- **No stored course files.** Export collects via the extension in the
  foreground; the archive keeps the extracted text.
- **Tutor history stays in `localStorage`.** Storing students' questions
  server-side is a privacy decision not yet made.
- **Grade → lecture mapping deferred** until Brightspace grade sync lands.
- If Microsoft blocks Outlook consent, **ask Carleton IT** rather than routing
  around them with the extension.

## Still blocking

- **`--plan` row count from production** before the ephemeral-disk fix pushes.
- **`AcademicUpdate` `happened_at`** — add the column, or join to the content
  row's `published_at`? Gates Phase 2a.
