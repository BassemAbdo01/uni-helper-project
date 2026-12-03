# Phase A — what Brightspace will actually give us about grades

Measured **2026-12-02** against Bassem's own Carleton account, signed in, over
**39 course offerings / 28 with grade items / 556 grade items / 482 grade
values**. No code was changed. Every number below came from a request, not
from reading D2L's documentation.

API versions this tenant serves: **LE 1.100**, LP 1.64.

The four endpoints, and how they answered across all 39 courses:

| Endpoint | Result |
|---|---|
| `/d2l/api/le/1.100/<ou>/grades/` (definitions) | **200 on 39/39** |
| `/d2l/api/le/1.100/<ou>/grades/values/myGradeValues/` | **200 on 39/39** |
| `/d2l/api/le/1.100/<ou>/grades/categories/` | **200 on 39/39** |
| `/d2l/api/le/1.100/<ou>/grades/final/values/myGradeValue` | **404 on 34/39** |

## Reliable

- **Per-item scores.** `PointsNumerator` / `PointsDenominator` on **454 of 482**
  values. The 28 without are items with no mark yet.
- **Max points.** `MaxPoints` on **523 of 556** definitions. The 33 without are
  `Text` and `Formula` items, which have no points by nature.
- **Categories.** `CategoryId` on **556 of 556**. Category objects carry
  `Name`, `Weight`, `MaxPoints`, `WeightDistributionType`, `CanExceedMax`,
  `ExcludeFromFinalGrade`.
- **Dropped items.** `NumberOfLowestToDrop` / `NumberOfHighestToDrop` are real
  fields and are set on **12 categories**. This is the drop-lowest rule
  `selection_rules` already models, arriving as data instead of prose.
- **Bonus and excluded items**, which Nexora already has opinions about:
  `IsBonus` on **12** items, `ExcludeFromFinalGradeCalculation` on **56**.
- **A posted time**, via `LastModified` — **482 of 482**.
- **`AssociatedTool.ToolItemId` is the id Nexora already stores.** See below;
  this is the most valuable thing in the audit.

## Missing

- **`ReleasedDate` is never populated — 0 of 482.** It is the obvious field for
  "when was this posted to the student" and it is empty on every single value
  in every course. **Use `LastModified`**, which is always set. (It is the last
  *edit*, not the release, so a regrade moves it. For "what changed since we
  last looked" that is the right behaviour anyway.)
- **The final calculated grade is not usable.** 404 on 34 of 39 courses, and
  where it does answer it is wrong: one returned `PointsNumerator: 0`,
  `PointsDenominator: 110`, `DisplayedGrade: "0 %"` for a course with marks in
  it. Nexora must keep computing the grade itself from
  `_compute_official_result`. That was already the rule; this is the evidence
  for it.
- **Instructor feedback is rare.** Non-empty `Comments` on **28 of 482** (6%).
  Worth showing when present, not worth building a feature around.
  `PrivateComments` was empty on all 482.

## Varies by course — and this is where the danger is

### 1. Item `Weight` is **category-relative**, not course-relative

SYSC2004A's "Lab 1" carries `Weight: 8.333`. The lab is worth **0.5% of the
course**: the Labs *category* is weighted 6, and 8.333 is this lab's share
*within* that category (12 labs → 100/12).

**Reading `Weight` as a course weight would be 16x wrong on every lab in that
course.** The conversion is

    course weight = category.Weight x (item.Weight / sum of item weights in that category)

and it only holds when that sum is sane, which brings us to the real problem.

### 2. Brightspace's own weights do not add up, on most courses

Summing every category weight plus every uncategorised item's weight, per
course, across the 28 courses that have grade items:

```
21  30  30  40  44  50  54  60  60  61  68  78  85  90
100 100 100 100 100 101 101 102 110 110 110 130 160 220
```

**Only 8 of 28 land within 5 points of 100.** Within a single course the
categories misbehave too — SYSC2004A's items sum to 100.0 inside Labs, **110
inside Assignments and 128.3 inside Midterm Exam**.

Three further wrinkles: **13 of 28 courses have no categories at all**;
`WeightDistributionType` takes three different values across 55 categories
(0: 21, 1: 23, 2: 11), which changes what a weight even means; and
uncategorised items carry their own course-level weights alongside.

**So Brightspace is not a second opinion about the grading scheme.** The
outline stays the source of truth. This directly shapes the roadmap's "flag it
when Brightspace disagrees with the outline": on 20 of 28 courses Brightspace
disagrees *with itself*, and a flag that fires there would cry wolf on three
courses in four until the student stopped reading it.

### 3. Half the items can be mapped exactly; the other half cannot

`AssociatedTool.ToolItemId` is present on **278 of 556** items, and — verified
against SYSC2004A — **it is the same id Nexora already stores in the
assignment link**. The grade item "Lab 9" carries `ToolItemId: 304803`, and
Nexora's deadline for Lab 09 links to `folder_submit_files.d2l?db=304803`.
Tool ids seen: `2000` (Assignments/dropbox, 88 items), `51000` (Quizzes, 154),
`390000` (36).

The remaining **278 items have no associated tool** — hand-entered grade items
like "Lecture Attendance" or "Midterm MCQ answers". Those need name matching
or the student.

### 4. Grade types are not all numbers

`Numeric` 486, `PassFail` 37, `Text` 28, `Formula` 5. A `Text` item has no
points at all. `PassFail` has points but a percentage is meaningless.
`DisplayedGrade` is populated on 472 of 482 and is the only sensible thing to
show for the non-numeric ones.

## What this means for Phase B

1. **Map by id first.** `ToolItemId` → the `db`/`qi` already on
   `Task.source_link` and `CourseContent.source_uid`. That is exact, needs no
   model and no student input, and covers half the items. Fall back to
   `_assessment_stem` name matching, then ask the student once and remember —
   which is the order the roadmap already asks for, now with a free exact tier
   in front of it.
2. **Store the course weight only when it can be derived honestly.** Compute it
   from the category as above, and where the category's items do not sum
   sanely, store **no** weight rather than a wrong one. The outline's weight is
   what the calculator uses either way.
3. **Gate the weight-mismatch flag on Brightspace being self-consistent.** Only
   compare when that course's own totals land near 100 (8 of 28 today).
   Otherwise say nothing: `_evaluate_pass_rules`' rule again — "cannot say" is
   not "they disagree".
4. **`LastModified` is the posted time.** There is no other candidate.
5. **Never read the final calculated grade.** 404 mostly, wrong when present.
6. **Non-numeric items record `DisplayedGrade` and no percentage**, the same
   way an unmarked row is not a zero.
7. Drop rules and `IsBonus` arrive as data and should feed the machinery that
   already exists (`selection_rules`, `_is_bonus_row`) rather than a new one.

## How to re-run this

It is a read-only sweep in the student's own signed-in browser; no key, no
scraping, no writes. Fetch `/d2l/api/lp/1.64/enrollments/myenrollments/`
(paged; the type code is **`Course Offering`**, not `Course` — that cost a
wrong "0 courses" answer on the first pass), then the four endpoints above per
org unit.
