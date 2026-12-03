"""Brightspace marks arriving on the student's own grade sheet.

Three things decide whether this feature is worth having, and all three are
about restraint rather than about reading an API:

- **a mark the student typed is never silently replaced.** A grade sheet that
  changes under someone because a sync ran is the same class of failure as two
  screens disagreeing about a pass, except that here one of the two numbers is
  the student's own work.
- **a weight is stored only when it can be derived honestly.** Brightspace's
  item weights are category-relative, and on most courses its own totals do
  not add up, so "the LMS disagrees with your outline" may only be said where
  the LMS agrees with itself.
- **a mapping the student gave is asked for once.**

The payload shapes in this file are not invented. They replicate four real
Brightspace category shapes measured in a signed-in session against two
Carleton courses -- a category whose item weights sum to its own weight
(10 x 1 inside a category weighted 10), one whose items sum to 100 (twelve
labs at 8.333 inside a category weighted 6), one whose items sum to 110, and
a points-based category with no weight at all. The marks are invented; the
structures are what D2L actually returns.
"""

import os
import sys
from datetime import datetime
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASSWORD = "correct-horse-battery"
COURSE = "SYSC2004A"


# ------------------------------------------------------------------ helpers

def signup(client, email="grades@carleton.ca"):
    return client.post("/signup", data={
        "name": "Grade Student", "email": email, "password": PASSWORD})


def token_for(client):
    return client.post("/api/sync/extension-key").get_json()["token"]


def definition(gid, name, *, category=0, weight=None, max_points=10.0,
               bonus=False, excluded=False, kind="Numeric", tool_item=None):
    return {
        "Id": gid, "Name": name, "CategoryId": category, "GradeType": kind,
        "MaxPoints": max_points, "Weight": weight, "IsBonus": bonus,
        "ExcludeFromFinalGradeCalculation": excluded,
        "AssociatedTool": ({"ToolId": 51000, "ToolItemId": tool_item}
                           if tool_item else None),
    }


def value(gid, points, out_of=10.0, *, displayed=None, modified="2026-11-02T18:30:00.000Z"):
    # `displayed=None` means "whatever the LMS would show", which is the mark
    # written out. An explicit `displayed=""` is the OTHER shape, and the one
    # that matters: a row the LMS created with the grade item and has never
    # marked. See `_grade_is_released`.
    if displayed is None:
        displayed = f"{points} / {out_of}" if points is not None else ""
    return {
        "GradeObjectIdentifier": gid,
        "PointsNumerator": points,
        "PointsDenominator": out_of,
        "DisplayedGrade": displayed,
        "Comments": {"Text": "", "Html": ""},
        # Empty on all 482 values measured, in every course. The importer has
        # to fall back to LastModified, and this pins that it does.
        "ReleasedDate": None,
        "LastModified": modified,
    }


def category(cid, name, weight, *, drop=0, excluded=False, distribution=1):
    return {"Id": cid, "Name": name, "Weight": weight, "MaxPoints": None,
            "NumberOfLowestToDrop": drop, "NumberOfHighestToDrop": 0,
            "ExcludeFromFinalGrade": excluded,
            "WeightDistributionType": distribution}


def post_grades(client, definitions, values, categories=(), course=COURSE):
    return client.post("/api/sync/grades", json={
        "course": course, "definitions": list(definitions),
        "values": list(values), "categories": list(categories),
    }, headers={"Authorization": "Bearer " + token_for(client)})


def add_component(name, weight, *, score=None, max_score=100.0, source="",
                  email="grades@carleton.ca"):
    import app as nexora
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email=email).first()
        nexora.db.session.add(nexora.GradeEntry(
            id=uuid4().hex, user_id=user.id, course_full=COURSE, name=name,
            weight=weight, score=score, max_score=max_score, source=source))
        nexora.db.session.commit()


def entry(name, email="grades@carleton.ca"):
    import app as nexora
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email=email).first()
        for row in nexora.GradeEntry.query.filter_by(user_id=user.id, course_full=COURSE):
            if nexora._grade_key(row.name) == nexora._grade_key(name):
                return row
    return None


def synced(email="grades@carleton.ca"):
    import app as nexora
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email=email).first()
        return {r.item_uid: r for r in
                nexora.SyncedGrade.query.filter_by(user_id=user.id, course_full=COURSE)}


# ------------------------------------------------- the weight derivation
#
# No database and no account: this is arithmetic over a payload, and it is the
# part that was wrong in the audit that planned this phase.

def rows_for(definitions, categories):
    import app as nexora
    return nexora._brightspace_grade_rows(definitions, [], categories)


def test_a_category_whose_items_sum_to_its_own_weight_is_read_correctly():
    """ECOR1032B's shape, and the one the audit's formula got wrong.

    "Pre-lab Quizzes" is weighted 10 and holds ten items each weighted 1 -- an
    inner sum of 10, not 100. Dividing by 100 gives every quiz 0.1% instead of
    1%, so a student would be told their 10% of pre-lab work was worth 1%.
    """
    defs = [definition(700 + i, f"Lab {i} Pre-lab quiz", category=50, weight=1)
            for i in range(10)]
    rows = rows_for(defs, [category(50, "Pre-lab Quizzes", 10, drop=1)])
    assert [r["course_weight"] for r in rows] == [1.0] * 10
    assert round(sum(r["course_weight"] for r in rows), 2) == 10.0


def test_a_category_whose_items_sum_to_a_hundred_is_also_read_correctly():
    """SYSC2004A's Labs: twelve items at 8.333 inside a category weighted 6.

    The special case the audit generalised from. Both shapes have to work from
    one formula, or the fix for either is the bug for the other.
    """
    defs = [definition(800 + i, f"Lab {i + 1}", category=60, weight=8.333)
            for i in range(12)]
    rows = rows_for(defs, [category(60, "Labs", 6)])
    assert [round(r["course_weight"], 3) for r in rows] == [0.5] * 12
    assert round(sum(r["course_weight"] for r in rows), 2) == 6.0


def test_a_category_whose_items_sum_to_a_hundred_and_ten_still_totals_its_weight():
    """SYSC2004A's Assignments really do sum to 110 inside the category.

    Normalising by the real sum is what makes that harmless: five assignments
    still add up to the 9% the category is worth, whatever D2L's inner numbers
    read. The audit treated this course as unusable and it is not.
    """
    defs = [definition(900 + i, f"Assignment {i + 1}", category=70, weight=22)
            for i in range(5)]
    rows = rows_for(defs, [category(70, "Assignments", 9)])
    assert round(sum(r["course_weight"] for r in rows), 2) == 9.0


def test_a_points_based_category_states_no_weight_rather_than_a_wrong_one():
    """ECOR1034D has three categories with `Weight: null` over sixteen items.

    There is no percentage to be had: the grade book is in points. Inventing
    one is how Nexora would come to argue with an outline on evidence it does
    not have.
    """
    defs = [definition(1000 + i, f"Assignment {i + 1}", category=80, weight=10)
            for i in range(4)]
    rows = rows_for(defs, [category(80, "Assignments", None, distribution=None)])
    assert all(r["course_weight"] is None for r in rows)


def test_an_uncategorised_items_weight_is_already_the_course_weight():
    """CategoryId is 0 -- not null -- for these, which is the trap."""
    rows = rows_for([definition(1100, "Midterm 1", category=0, weight=20,
                                max_points=400)], [])
    assert rows[0]["course_weight"] == 20.0


def test_a_bonus_item_is_not_part_of_the_share_its_category_divides():
    """`_check_total` already excludes bonus weight from a scheme total, and a
    bonus inside a weighted category has to be excluded from the divisor for
    the same reason: it is additive, so counting it would shrink everything
    that is not."""
    defs = [definition(1200, "Midterm", category=90, weight=100),
            definition(1201, "Midterm bonus", category=90, weight=5, bonus=True)]
    rows = rows_for(defs, [category(90, "Midterm Exam", 30)])
    assert rows[0]["course_weight"] == 30.0
    assert rows[1]["course_weight"] > 0        # recorded, never dropped


def test_a_category_weighted_zero_gives_its_items_no_weight_not_no_answer():
    """SYSC2004A has a real "Midterm MCQ answers" category weighted 0. The
    instructor made it worth nothing, which is a statement, not a gap."""
    rows = rows_for([definition(1300, "MCQ 1", category=95, weight=10)],
                    [category(95, "Midterm MCQ answers", 0)])
    assert rows[0]["course_weight"] == 0.0


def test_the_posted_time_falls_back_to_last_modified():
    import app as nexora
    rows = nexora._brightspace_grade_rows(
        [definition(1400, "Quiz 1", weight=5)],
        [value(1400, 8.0)], [])
    assert rows[0]["posted_at"] == datetime(2026, 11, 2, 18, 30)


# --------------------------------------------------------- self-consistency

def consistency(definitions, categories):
    """What `_grade_weights_are_consistent` says about a whole course."""
    import app as nexora

    class Row:                                                # noqa: D401
        def __init__(self, item):
            self.course_weight = item["course_weight"]
            self.is_bonus = item["is_bonus"]
            self.excluded = item["excluded"]

    rows = [Row(x) for x in rows_for(definitions, categories)]
    return nexora._grade_weights_are_consistent(rows)


def test_a_course_whose_weights_add_up_may_be_compared():
    defs = ([definition(1500 + i, f"Lab {i}", category=50, weight=1) for i in range(10)]
            + [definition(1600, "Final", category=0, weight=90)])
    sane, total = consistency(defs, [category(50, "Labs", 10)])
    assert sane and total == 100.0


def test_a_course_whose_weights_do_not_add_up_may_not_be():
    """Measured totals across 28 real courses: 0, 21, 30, 30, 40, 40, 50, 54,
    60, 60, 60, 68, 75, 85, 90, 99.99 and then the hundreds -- 110, 110, 110,
    130, 220. Only eight land near 100. A flag that fired on the rest would
    cry wolf on three courses in four."""
    sane, total = consistency([definition(1700, "Participation", weight=30)], [])
    assert not sane and total == 30.0


def test_a_course_with_no_derivable_weights_fails_the_check_closed():
    """Not "they agree" and not "they disagree" -- cannot say."""
    sane, _total = consistency(
        [definition(1800, "Assignment 1", category=80, weight=10)],
        [category(80, "Assignments", None)])
    assert not sane


# -------------------------------------------------------------- the mapping

def test_a_tool_item_id_maps_a_grade_item_to_the_work_nexora_scraped(client):
    """The exact tier, and the one that needs nothing from the student.

    Verified against the live API in two courses: the grade item "Lab 0
    Pre-lab quiz" carries `ToolItemId: 179412` and the quiz list's own
    `QuizId` for that quiz is 179412 -- which is the id already sitting inside
    the link Nexora scraped.
    """
    import app as nexora
    signup(client)
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="grades@carleton.ca").first()
        nexora.db.session.add(nexora.Task(
            id=uuid4().hex, user_id=user.id, group_id="g1",
            title="Pre-lab quiz 0", base_title="Pre-lab quiz 0",
            course_full=COURSE, due_raw="2026-11-01", source_uid="ext:q179412",
            source_link="https://brightspace.carleton.ca/d2l/lms/quizzing/user/"
                        "quiz_summary.d2l?qi=179412&ou=369641"))
        nexora.db.session.commit()
    add_component("Pre-lab quizzes", 10)

    post_grades(client,
                [definition(2000, "Totally different wording", category=0,
                            weight=10, tool_item=179412)],
                [value(2000, 9.0)])
    row = synced()["bs:2000"]
    assert row.map_source == "id", "the tool id should have settled this"
    assert row.mapped_to == "Pre-lab quizzes"
    assert row.task_uid == "ext:q179412"


def test_a_numbered_instance_finds_the_group_the_outline_named(client):
    """"Unit 2 Test" finds "Unit tests" -- `_assessment_stem`, reused rather
    than given a second opinion."""
    signup(client)
    add_component("Unit tests", 30)
    post_grades(client, [definition(2100, "Unit 2 Test", weight=10)],
                [value(2100, 7.0)])
    assert synced()["bs:2100"].map_source == "name"
    assert synced()["bs:2100"].mapped_to == "Unit tests"


def test_the_category_name_is_how_twelve_labs_meet_one_outline_component(client):
    """An outline says "Labs 6%". Brightspace has Lab 1 to Lab 12 inside a
    category called Labs. The item name gets there too in this case, which is
    why the test uses a name that cannot."""
    signup(client)
    add_component("Laboratory work", 6)
    defs = [definition(2200 + i, f"Week {i + 1} exercise", category=60, weight=8.333)
            for i in range(3)]
    post_grades(client, defs, [value(2200 + i, 8.0) for i in range(3)],
                [category(60, "Laboratory work", 6)])
    rows = synced()
    assert {r.map_source for r in rows.values()} == {"category"}


def test_an_item_nothing_matches_is_left_for_the_student(client):
    signup(client)
    add_component("Midterm", 30)
    post_grades(client, [definition(2300, "Lecture Attendance", weight=5)],
                [value(2300, 4.0)])
    assert synced()["bs:2300"].map_source == "none"
    assert synced()["bs:2300"].mapped_to == ""


def test_a_mapping_the_student_gave_survives_every_later_sync(client):
    """Being asked the same question every half hour is not a feature."""
    signup(client)
    add_component("Participation", 5)
    post_grades(client, [definition(2400, "Lecture Attendance", weight=5)],
                [value(2400, 4.0)])
    assert synced()["bs:2400"].map_source == "none"

    told = client.post(f"/api/course/{COURSE}/synced-grades/map",
                       json={"item_uid": "bs:2400", "component": "Participation"})
    assert told.status_code == 200
    assert synced()["bs:2400"].map_source == "student"

    post_grades(client, [definition(2400, "Lecture Attendance", weight=5)],
                [value(2400, 5.0)])
    row = synced()["bs:2400"]
    assert row.map_source == "student", "the sync re-asked a settled question"
    assert row.mapped_to == "Participation"
    assert entry("Participation").score == 5.0


def test_not_part_of_my_scheme_is_remembered_too(client):
    signup(client)
    add_component("Midterm", 30)
    post_grades(client, [definition(2500, "Midterm", weight=30)], [value(2500, 20.0)])
    client.post(f"/api/course/{COURSE}/synced-grades/map",
                json={"item_uid": "bs:2500", "component": ""})
    assert synced()["bs:2500"].map_source == "skip"
    post_grades(client, [definition(2500, "Midterm", weight=30)], [value(2500, 25.0)])
    assert synced()["bs:2500"].map_source == "skip"
    assert entry("Midterm").score is None, "a skipped item was applied anyway"


def test_a_component_the_course_does_not_have_is_refused(client):
    """A name typed or sent by an older client must not create a component --
    a mark filed under a component no scheme holds counts toward nothing."""
    signup(client)
    add_component("Midterm", 30)
    post_grades(client, [definition(2600, "Lecture Attendance", weight=5)],
                [value(2600, 4.0)])
    bad = client.post(f"/api/course/{COURSE}/synced-grades/map",
                      json={"item_uid": "bs:2600", "component": "Viva Voce"})
    assert bad.status_code == 400


# ------------------------------------------------------------ what is applied

def test_a_synced_mark_lands_on_the_sheet_with_its_provenance(client):
    signup(client)
    add_component("Midterm", 30)
    result = post_grades(client, [definition(2700, "Midterm", weight=30, max_points=50)],
                         [value(2700, 38.0, 50.0)])
    assert result.status_code == 200
    body = result.get_json()
    assert body["applied"] == 1
    row = entry("Midterm")
    assert (row.score, row.max_score) == (38.0, 50.0)
    assert row.source == "brightspace"
    assert row.lms_uid == "bs:2700"
    assert row.posted_at == datetime(2026, 11, 2, 18, 30)
    # The weight is the outline's, never the LMS's.
    assert row.weight == 30


def test_several_items_mapped_to_one_component_average_their_percentages(client):
    """Equally-weighted instances average PERCENTAGES, not points.

    This test used to assert the opposite, and the opposite is wrong: summing
    points makes a lab out of 15 count half again as much as a lab out of 10,
    when the category says all three are worth the same. 80%, 80% and 50% is
    70%; points over points reports 71.43 and would drift further the more
    unevenly the instances happen to be priced.

    Points over points survives only INSIDE one assessment, where it is the
    only meaning there is -- see the parts-and-total test below.
    """
    signup(client)
    add_component("Labs", 6)
    defs = [definition(2800 + i, f"Lab {i + 1}", category=60, weight=8.333)
            for i in range(3)]
    vals = [value(2800, 8.0, 10.0), value(2801, 12.0, 15.0), value(2802, 5.0, 10.0)]
    post_grades(client, defs, vals, [category(60, "Labs", 6)])
    row = entry("Labs")
    # An average has no "out of" of its own, so it is stored out of 100 --
    # never out of the component's WEIGHT, which is what put "0 / 55" on a
    # final worth 55%.
    assert (round(row.score, 2), row.max_score) == (70.0, 100.0)


def test_an_unmarked_item_is_not_a_zero(client):
    signup(client)
    add_component("Labs", 6)
    defs = [definition(2900, "Lab 1", category=60, weight=50),
            definition(2901, "Lab 2", category=60, weight=50)]
    post_grades(client, defs,
                [value(2900, 8.0, 10.0), value(2901, None, 10.0)],
                [category(60, "Labs", 6)])
    row = entry("Labs")
    assert (row.score, row.max_score) == (80.0, 100.0), "an unmarked lab was counted"


def test_a_zero_with_no_grade_released_is_not_a_mark(client):
    """The defect behind every wrong figure in the report that prompted this.

    An unwritten assessment is published as `0 / max`, so a final nobody has
    sat arrives looking exactly like a final somebody failed. What separates
    them is the DISPLAYED grade: the LMS writes one when it has marked
    something. A real zero therefore still counts -- which is the half that
    matters, because leaving a missed assignment out overstates a grade.
    """
    signup(client)
    add_component("Labs", 6)
    defs = [definition(2950, "Lab 1", category=60, weight=50),
            definition(2951, "Lab 2", category=60, weight=50)]
    post_grades(client, defs,
                [value(2950, 10.0, 10.0), value(2951, 0.0, 10.0, displayed="")],
                [category(60, "Labs", 6)])
    assert (entry("Labs").score, entry("Labs").max_score) == (100.0, 100.0), \
        "a placeholder zero was counted as a mark"

    post_grades(client, defs,
                [value(2950, 10.0, 10.0), value(2951, 0.0, 10.0, displayed="0 / 10")],
                [category(60, "Labs", 6)])
    assert (entry("Labs").score, entry("Labs").max_score) == (50.0, 100.0), \
        "a zero the instructor released was not counted"


def test_parts_of_one_assessment_do_not_get_added_to_their_own_total(client):
    """A midterm published as two parts AND a total is one mark, not three.

    Adding all three gave 174/180 for a student whose midterm was 87/90 -- the
    same marks counted twice, which is right by accident until a part has not
    been marked while the total has. The signal is arithmetic: one item's
    maximum equals the sum of the others'.
    """
    signup(client)
    add_component("Midterm", 20)
    defs = [definition(3100, "Midterm part A", category=70, weight=0, max_points=60.0),
            definition(3101, "Midterm part B", category=70, weight=0, max_points=30.0),
            definition(3102, "Midterm total", category=70, weight=None, max_points=90.0)]
    post_grades(client, defs,
                [value(3100, 57.0, 60.0), value(3101, 30.0, 30.0),
                 value(3102, 87.0, 90.0)],
                [category(70, "Midterm", 20)])
    row = entry("Midterm")
    assert (row.score, row.max_score) == (87.0, 90.0), \
        "the parts were added to the total that already contains them"


def test_a_drop_lowest_rule_waits_until_every_instance_is_marked(client):
    """`NumberOfLowestToDrop` is set on twelve of the categories measured, so
    this is not hypothetical. Dropping the lowest of the three labs that have
    happened, out of ten, flatters a grade the student is about to be judged
    on; not dropping it at the end understates one."""
    signup(client)
    add_component("Labs", 6)
    defs = [definition(3000 + i, f"Lab {i + 1}", category=60, weight=33.33)
            for i in range(3)]
    part = [value(3000, 10.0, 10.0), value(3001, 2.0, 10.0), value(3002, None, 10.0)]
    post_grades(client, defs, part, [category(60, "Labs", 6, drop=1)])
    # (100 + 20) / 2. Dropping the lower of the two that have happened would
    # report 100 for a student whose average is 60.
    assert (entry("Labs").score, entry("Labs").max_score) == (60.0, 100.0), \
        "the drop fired while a lab was still unmarked"

    whole = [value(3000, 10.0, 10.0), value(3001, 2.0, 10.0), value(3002, 9.0, 10.0)]
    post_grades(client, defs, whole, [category(60, "Labs", 6, drop=1)])
    # All three in, so the 20 comes off: (100 + 90) / 2.
    assert (entry("Labs").score, entry("Labs").max_score) == (95.0, 100.0), \
        "the lowest lab was not dropped once they were all in"


def test_a_pass_fail_item_never_becomes_a_percentage(client):
    """`PassFail` has points and a percentage of them means nothing; `Text`
    has no points at all. 65 of 556 items measured are one or the other."""
    signup(client)
    add_component("Safety training", 0)
    post_grades(client,
                [definition(3100, "Safety training", weight=0, kind="PassFail")],
                [value(3100, 1.0, 1.0, displayed="Pass")])
    assert entry("Safety training").score is None
    assert synced()["bs:3100"].displayed == "Pass"


def test_an_item_brightspace_excludes_from_the_grade_is_not_averaged_in(client):
    """A practice quiz folded into a Quizzes average understates a real mark.
    Unlike every weight Brightspace states, this one is a boolean rather than
    a number, so it does not rest on arithmetic that is often broken."""
    signup(client)
    add_component("Quizzes", 10)
    defs = [definition(3200, "Quiz 1", category=65, weight=50),
            definition(3201, "Practice quiz", category=65, weight=50, excluded=True)]
    post_grades(client, defs,
                [value(3200, 8.0, 10.0), value(3201, 1.0, 10.0)],
                [category(65, "Quizzes", 10)])
    assert (entry("Quizzes").score, entry("Quizzes").max_score) == (8.0, 10.0)


def test_a_student_who_maps_an_excluded_item_by_hand_outranks_that(client):
    """The outline decides what counts, and they have read it."""
    signup(client)
    add_component("Quizzes", 10)
    post_grades(client,
                [definition(3300, "Quiz 1", weight=10, excluded=True)],
                [value(3300, 8.0, 10.0)])
    assert entry("Quizzes").score is None
    client.post(f"/api/course/{COURSE}/synced-grades/map",
                json={"item_uid": "bs:3300", "component": "Quizzes"})
    assert entry("Quizzes").score == 8.0


def test_a_component_with_no_row_and_no_outline_is_never_invented(client):
    """A mark filed under a component nothing holds counts toward nothing, and
    would read on the sheet as an assessment the student does not have."""
    signup(client)
    post_grades(client, [definition(3400, "Midterm", weight=30)], [value(3400, 20.0)])
    assert entry("Midterm") is None


# --------------------------------------------------------------- conflicts

def test_a_mark_the_student_typed_is_never_silently_replaced(client):
    signup(client)
    add_component("Midterm", 30, score=18.0, max_score=20.0)
    result = post_grades(client, [definition(3500, "Midterm", weight=30)],
                         [value(3500, 16.0, 20.0)])
    assert result.get_json()["conflicts"] == 1
    row = entry("Midterm")
    assert (row.score, row.max_score) == (18.0, 20.0), "the typed mark was overwritten"
    assert row.source == ""
    assert synced()["bs:3500"].conflict == "typed"


def test_the_conflict_is_shown_with_both_numbers_in_it(client):
    signup(client)
    add_component("Midterm", 30, score=18.0, max_score=20.0)
    post_grades(client, [definition(3600, "Midterm", weight=30)],
                [value(3600, 16.0, 20.0)])
    panel = client.get(f"/api/course/{COURSE}/synced-grades").get_json()
    assert len(panel["conflicts"]) == 1
    clash = panel["conflicts"][0]
    assert clash["component"] == "Midterm"
    assert clash["mine"] == "18/20"
    assert clash["theirs"] == "16/20"


def test_use_brightspace_hands_the_row_over(client):
    signup(client)
    add_component("Midterm", 30, score=18.0, max_score=20.0)
    post_grades(client, [definition(3700, "Midterm", weight=30)],
                [value(3700, 16.0, 20.0)])
    client.post(f"/api/course/{COURSE}/synced-grades/resolve",
                json={"component": "Midterm", "choice": "lms"})
    row = entry("Midterm")
    assert (row.score, row.source) == (16.0, "brightspace")
    assert synced()["bs:3700"].conflict == ""


def test_keep_mine_is_a_decision_and_stops_the_question_coming_back(client):
    """'manual' is the student having been ASKED and having said no, which is
    a different fact from the '' that means nobody ever recorded where the
    mark came from. `_evaluate_pass_rules` again."""
    signup(client)
    add_component("Midterm", 30, score=18.0, max_score=20.0)
    post_grades(client, [definition(3800, "Midterm", weight=30)],
                [value(3800, 16.0, 20.0)])
    client.post(f"/api/course/{COURSE}/synced-grades/resolve",
                json={"component": "Midterm", "choice": "mine"})
    assert entry("Midterm").source == "manual"

    post_grades(client, [definition(3800, "Midterm", weight=30)],
                [value(3800, 16.0, 20.0)])
    row = entry("Midterm")
    assert row.score == 18.0
    assert row.source == "manual"
    panel = client.get(f"/api/course/{COURSE}/synced-grades").get_json()
    assert panel["conflicts"] == [], "the student was asked twice"


def test_a_row_the_lms_already_owns_is_rewritten_without_asking(client):
    """It is the LMS's row. Asking every time a mark is regraded would make
    the feature unusable."""
    signup(client)
    add_component("Midterm", 30)
    post_grades(client, [definition(3900, "Midterm", weight=30)], [value(3900, 16.0, 20.0)])
    assert entry("Midterm").score == 16.0
    result = post_grades(client, [definition(3900, "Midterm", weight=30)],
                         [value(3900, 18.0, 20.0)])
    assert result.get_json()["conflicts"] == 0
    assert entry("Midterm").score == 18.0


def test_an_empty_typed_row_is_filled_rather_than_treated_as_a_clash(client):
    """A scheme is usually confirmed before a single mark exists, so almost
    every row the first sync meets is one of these. There is nothing there to
    overwrite."""
    signup(client)
    add_component("Midterm", 30)
    result = post_grades(client, [definition(4000, "Midterm", weight=30)],
                         [value(4000, 16.0, 20.0)])
    assert result.get_json()["conflicts"] == 0
    assert entry("Midterm").score == 16.0
    assert entry("Midterm").source == "brightspace"


# ------------------------------------------------------- weight disagreements

def test_a_disagreement_is_reported_where_brightspace_adds_up(client):
    signup(client)
    add_component("Midterm", 20)
    add_component("Final", 80)
    post_grades(client,
                [definition(4100, "Midterm", weight=25),
                 definition(4101, "Final", weight=75)],
                [value(4100, 16.0, 20.0), value(4101, None)])
    panel = client.get(f"/api/course/{COURSE}/synced-grades").get_json()
    assert panel["weights"]["compared"] is True
    messages = {d["component"]: d for d in panel["disagreements"]}
    assert messages["Midterm"]["lms_weight"] == 25
    assert messages["Midterm"]["outline_weight"] == 20
    assert "using the outline" in messages["Midterm"]["message"]


def test_nothing_is_said_where_brightspace_disagrees_with_itself(client):
    """Twenty of twenty-eight real courses are in this state."""
    signup(client)
    add_component("Midterm", 20)
    post_grades(client, [definition(4200, "Midterm", weight=55)], [value(4200, 16.0, 20.0)])
    panel = client.get(f"/api/course/{COURSE}/synced-grades").get_json()
    assert panel["weights"]["compared"] is False
    assert panel["disagreements"] == []


def test_two_weights_a_rounding_apart_are_not_a_disagreement(client):
    signup(client)
    add_component("Midterm", 20)
    add_component("Final", 80)
    post_grades(client,
                [definition(4300, "Midterm", weight=20.5),
                 definition(4301, "Final", weight=79.5)],
                [value(4300, 16.0, 20.0), value(4301, None)])
    panel = client.get(f"/api/course/{COURSE}/synced-grades").get_json()
    assert panel["disagreements"] == []


def test_the_synced_weight_is_never_written_onto_the_component(client):
    """The outline is the source of truth for what a thing is worth. The only
    thing a derived weight is used for is this sentence."""
    signup(client)
    add_component("Midterm", 20)
    add_component("Final", 80)
    post_grades(client,
                [definition(4400, "Midterm", weight=25),
                 definition(4401, "Final", weight=75)],
                [value(4400, 16.0, 20.0), value(4401, None)])
    assert entry("Midterm").weight == 20


# -------------------------------------------------------------- the envelope

def test_a_grade_with_no_course_is_refused(client):
    """Unlike content, this cannot be filed under OTHER and sorted out later:
    it would join to no outline, no component and no scheme."""
    signup(client)
    result = client.post("/api/sync/grades", json={
        "course": "", "definitions": [definition(4500, "Midterm", weight=30)],
        "values": [value(4500, 16.0)]},
        headers={"Authorization": "Bearer " + token_for(client)})
    assert result.status_code == 400


def test_the_endpoint_needs_the_extension_token(client):
    signup(client)
    assert client.post("/api/sync/grades", json={"course": COURSE}).status_code == 401


def test_the_values_endpoint_failing_does_not_lose_the_structure(client):
    """The extension sends the definitions even when `myGradeValues` fails:
    they carry the weights and the tool ids, and a grade book with no marks in
    it yet is the normal state in September."""
    signup(client)
    add_component("Midterm", 30)
    result = post_grades(client, [definition(4600, "Midterm", weight=30)], [])
    assert result.status_code == 200
    assert result.get_json()["items"] == 1
    assert entry("Midterm").score is None


def test_a_grade_item_that_disappears_keeps_its_row(client):
    """Deleting it would remove a mark the student can still see in the LMS."""
    signup(client)
    add_component("Midterm", 30)
    post_grades(client, [definition(4700, "Midterm", weight=30)], [value(4700, 16.0, 20.0)])
    post_grades(client, [definition(4701, "Final", weight=70)], [value(4701, None)])
    assert "bs:4700" in synced()
    assert entry("Midterm").score == 16.0


# ---------------------------------------------- releasing a row, and not

def test_declining_an_item_clears_the_mark_it_had_already_written(client):
    """The student says this is not part of their scheme, and the mark it put
    on their sheet goes with it. Safe because the row is one Nexora wrote, so
    this is undoing our own edit -- and it releases the row rather than
    claiming it, so typing a mark there later argues with nothing."""
    signup(client)
    add_component("Midterm", 30)
    post_grades(client, [definition(4800, "Midterm", weight=30)], [value(4800, 20.0)])
    assert entry("Midterm").score == 20.0
    client.post(f"/api/course/{COURSE}/synced-grades/map",
                json={"item_uid": "bs:4800", "component": ""})
    row = entry("Midterm")
    assert row.score is None
    assert row.source == ""
    assert row.weight == 30, "the component itself is still part of the scheme"


def test_a_failed_values_fetch_never_clears_marks_that_are_already_there(client):
    """The one that would be catastrophic and silent.

    `myGradeValues` can fail while `grades/` succeeds, and the extension
    deliberately still sends the definitions. If the sync cleared a row
    because nothing fed it this time, one bad request would erase a whole
    course of marks. "Nothing arrived" and "it is not mine any more" are
    different facts, which is why only the two routes where the student just
    said so ever release a row.
    """
    signup(client)
    add_component("Midterm", 30)
    post_grades(client, [definition(4900, "Midterm", weight=30)], [value(4900, 16.0, 20.0)])
    assert entry("Midterm").score == 16.0
    post_grades(client, [definition(4900, "Midterm", weight=30)], [])
    row = entry("Midterm")
    assert row.score == 16.0, "a sync with no values wiped the mark"
    assert row.source == "brightspace"


# ----------------------------------------------- Canvas, through one definition

CANVAS_ROW = {
    "course": COURSE, "item_uid": "canvas:5512", "name": "Essay",
    "category_name": "Assignments", "grade_type": "Numeric",
    "points": 17.0, "max_points": 20.0, "course_weight": 20.0,
    "group_weight": 20.0,
}


def test_canvas_does_not_leave_its_old_row_behind_to_double_count(client):
    """A row written before Phase B carries the join key in `notes`, and the
    rewire has to find it there.

    Two things go wrong if it does not. It keeps its own weight beside the
    component the mark now maps onto, so the scheme is marked out of twice
    what it should be -- the bug the rewire exists to fix, surviving the fix.
    And `notes` is a field the student reads and edits on their own grade
    sheet, so they go on reading "canvas:5512" where a sentence belongs."""
    import app as nexora
    signup(client)
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="grades@carleton.ca").first()
        nexora.db.session.add(nexora.GradeEntry(
            id=uuid4().hex, user_id=user.id, course_full=COURSE, name="Essay",
            weight=20, score=14.0, max_score=20.0, notes="canvas:5512"))
        nexora.db.session.commit()
        nexora._import_canvas_grades(user, [dict(
            CANVAS_ROW, posted_at=datetime(2026, 11, 2, 18, 30))])

        rows = nexora.GradeEntry.query.filter_by(user_id=user.id, course_full=COURSE).all()
        assert "canvas:5512" not in {str(r.notes or "").strip() for r in rows}
        assert sum(float(r.weight or 0) for r in rows) == pytest.approx(20.0), (
            "the old per-assignment row kept its weight alongside the "
            "component: %s" % sorted((r.name, r.weight) for r in rows))
        marked = [r for r in rows if r.score is not None]
        assert len(marked) == 1 and marked[0].score == pytest.approx(17.0)
        assert marked[0].source == "canvas"
        assert marked[0].posted_at == datetime(2026, 11, 2, 18, 30)


def test_canvas_leaves_a_mark_the_student_insisted_on_alone(client):
    """`manual` is the student having been asked and having kept their own
    figure, so neither the cleanup nor the mark may touch that row."""
    import app as nexora
    signup(client)
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="grades@carleton.ca").first()
        nexora.db.session.add(nexora.GradeEntry(
            id=uuid4().hex, user_id=user.id, course_full=COURSE, name="Essay",
            weight=20, score=14.0, max_score=20.0, source="manual",
            lms_uid="canvas:5512"))
        nexora.db.session.commit()
        nexora._import_canvas_grades(user, [dict(CANVAS_ROW)])

        row = nexora.GradeEntry.query.filter_by(
            user_id=user.id, name="Essay").first()
        assert row is not None, "a claimed row was deleted by the cleanup"
        assert row.score == 14.0
        assert row.source == "manual"


def test_canvas_also_leaves_a_claimed_legacy_row_alone(client):
    """The same row, keyed the old way. The `notes` lookup must not become a
    back door around `manual` -- it is a wider net than the `lms_uid` one and
    so needs the guard more, not less."""
    import app as nexora
    signup(client)
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="grades@carleton.ca").first()
        nexora.db.session.add(nexora.GradeEntry(
            id=uuid4().hex, user_id=user.id, course_full=COURSE, name="Essay",
            weight=20, score=14.0, max_score=20.0, source="manual",
            notes="canvas:5512"))
        nexora.db.session.commit()
        nexora._import_canvas_grades(user, [dict(CANVAS_ROW)])

        row = nexora.GradeEntry.query.filter_by(
            user_id=user.id, name="Essay").first()
        assert row is not None, "a claimed row was deleted by the cleanup"
        assert row.score == 14.0
