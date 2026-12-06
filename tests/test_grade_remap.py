"""Repairing a mapping that was decided by an older matcher.

`SyncedGrade.mapped_to` is written at SYNC time, so improving the matcher only
ever helps what is scraped afterwards -- the `file_ext` and deadline-date trap,
one table over. There are two roads back, and this file pins both:

- **the next sync**, which costs nothing and reaches everybody who syncs. It
  was already true of `_import_grades` before the re-map existed, and an
  untested invariant is one a refactor is free to remove.
- **`_remap_grade_items`**, for a student who does not sync for a month, and
  the script that runs it over every course.

And the three things neither road may ever do, which is most of the file: move
a mapping the student settled, move one a model is still being asked about, or
touch a mark the student typed.
"""

import json
import os
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as nexora  # noqa: E402

PASSWORD = "correct-horse-battery"
COURSE = "SYSC2310"
# `FinalExam` is the shape the whole file turns on: it is one word to any
# matcher without the case split, and two to the current one. So a row stored
# before the split carries the answer the OLD matcher gave, which is what a
# real row on a real account looks like.
SCHEME = [{"name": "Final Exam", "weight": 60, "category": "exam"},
          {"name": "Term Work", "weight": 40, "category": "assessment"}]


@pytest.fixture()
def student(client):
    email = f"remap{uuid4().hex[:6]}@carleton.ca"
    client.post("/signup", data={"name": "R", "email": email, "password": PASSWORD})
    with nexora.app.app_context():
        return nexora.User.query.filter_by(email=email).first().id


def policy(user_id, scheme=SCHEME, course=COURSE):
    with nexora.app.app_context():
        nexora.db.session.add(nexora.CourseOutlineProfile(
            id=uuid4().hex, user_id=user_id, course_full=course, pass_mark=50,
            grading_json=json.dumps({"components": scheme, "input_components": scheme,
                                     "pass_mark": 50, "confirmed": True})))
        for comp in scheme:
            nexora.db.session.add(nexora.GradeEntry(
                id=uuid4().hex, user_id=user_id, course_full=course,
                name=comp["name"], weight=comp["weight"],
                category=comp["category"], score=None, max_score=None))
        nexora.db.session.commit()


def item(user_id, name, *, uid="bs:1", mapped="", source="none", category="",
         points=8.0, out_of=10.0, course=COURSE):
    """A row as an EARLIER sync left it, mapping and all."""
    with nexora.app.app_context():
        nexora.db.session.add(nexora.SyncedGrade(
            id=uuid4().hex, user_id=user_id, course_full=course, origin="brightspace",
            item_uid=uid, name=name, category_name=category, grade_type="Numeric",
            points=points, max_points=out_of, displayed="%g / %g" % (points, out_of),
            mapped_to=mapped, map_source=source))
        nexora.db.session.commit()
    return uid


def stored(user_id, uid="bs:1", course=COURSE):
    with nexora.app.app_context():
        found = nexora.SyncedGrade.query.filter_by(
            user_id=user_id, course_full=course, item_uid=uid).first()
        return (found.mapped_to, found.map_source)


def sheet(user_id, name, course=COURSE):
    with nexora.app.app_context():
        found = nexora.GradeEntry.query.filter_by(
            user_id=user_id, course_full=course, name=name).first()
        return (found.score, found.max_score, found.source)


def remap(user_id, write, course=COURSE):
    with nexora.app.app_context():
        return nexora._remap_grade_items(user_id, course, write=write)


def resync(client, names, course=COURSE):
    """What the extension posts, so the automatic road is driven and not faked."""
    token = client.post("/api/sync/extension-key").get_json()["token"]
    return client.post("/api/sync/grades", json={
        "course": course,
        "definitions": [{"Id": i + 1, "Name": name, "CategoryId": 0,
                         "GradeType": "Numeric", "MaxPoints": 10.0, "Weight": None,
                         "IsBonus": False,
                         "ExcludeFromFinalGradeCalculation": False,
                         "AssociatedTool": None}
                        for i, name in enumerate(names)],
        "values": [{"GradeObjectIdentifier": i + 1, "PointsNumerator": 8.0,
                    "PointsDenominator": 10.0, "DisplayedGrade": "8 / 10",
                    "Comments": {"Text": "", "Html": ""}, "ReleasedDate": None,
                    "LastModified": "2026-11-02T18:30:00.000Z"}
                   for i, name in enumerate(names)],
        "categories": [],
    }, headers={"Authorization": "Bearer " + token})


# --------------------------------------------------------------------------
# the road that costs nothing: the next sync
# --------------------------------------------------------------------------

def test_the_next_sync_repairs_a_row_the_old_matcher_could_not_place(client, student):
    """The cheapest road back, and the one most students take. `_import_grades`
    recomputes every mapping `_map_survives_a_sync` does not protect, so a row
    stored as "not covered" is re-decided the next time the student opens
    Brightspace -- with no script, and nothing for them to do."""
    policy(student)
    item(student, "FinalExam", mapped="", source="none")

    assert resync(client, ["FinalExam"]).status_code == 200
    assert stored(student) == ("Final Exam", "name")
    assert sheet(student, "Final Exam") == (8.0, 10.0, "brightspace")


def test_the_next_sync_leaves_a_mapping_the_student_settled(client, student):
    """The reason the road above is safe to take automatically."""
    policy(student)
    item(student, "FinalExam", mapped="Term Work", source="student")

    assert resync(client, ["FinalExam"]).status_code == 200
    assert stored(student) == ("Term Work", "student")


# --------------------------------------------------------------------------
# the road for a student who is not syncing: --plan and --apply
# --------------------------------------------------------------------------

def test_a_plan_leaves_nothing_for_a_later_commit_to_write(client, student):
    """What `--plan` reports from. It has to say what WOULD move without
    moving it, or the first run of the script is the decision.

    **The commit has to happen in the SAME session the plan ran in.** Written
    the obvious way -- plan in one app context, commit in another -- this test
    passed against a deliberately-writing version, because Flask-SQLAlchemy
    removes a session on context teardown and that rollback undid exactly the
    assignment the test exists to catch. The suite was undoing the defect it
    was meant to find, which is the `test_a_what_if_writes_nothing_at_all`
    lesson arriving one feature over.
    """
    policy(student)
    item(student, "FinalExam")

    with nexora.app.app_context():
        out = nexora._remap_grade_items(student, COURSE, write=False)
        assert not nexora.db.session.dirty, "a plan assigned to a live row"
        nexora.db.session.commit()
    assert out["gained"] == 1
    assert out["moves"] == [{"item": "FinalExam", "was": "", "now": "Final Exam",
                             "how": "name"}]
    assert stored(student) == ("", "none")
    # The score and the owner, not the denominator: `max_score` carries a
    # model default of 100, so asserting on it here would be pinning the
    # fixture's own insert rather than anything the plan did.
    score, _max, source = sheet(student, "Final Exam")
    assert (score, source) == (None, "")


def test_an_apply_places_it_and_the_mark_reaches_the_sheet(client, student):
    policy(student)
    item(student, "FinalExam")

    out = remap(student, write=True)
    assert (out["gained"], out["changed"], out["cleared"]) == (1, 0, 0)
    assert stored(student) == ("Final Exam", "name")
    assert sheet(student, "Final Exam") == (8.0, 10.0, "brightspace")


def test_a_plan_says_exactly_what_the_apply_then_does(client, student):
    """Two answers to one question is the failure this whole area keeps paying
    for, and here it would be the report Bassem reads disagreeing with the run
    he authorises from it."""
    policy(student)
    item(student, "FinalExam")

    planned = remap(student, write=False)
    applied = remap(student, write=True)
    assert planned["moves"] == applied["moves"]
    assert planned["gained"] == applied["gained"] == 1


def test_running_it_twice_moves_nothing_the_second_time(client, student):
    policy(student)
    item(student, "FinalExam")

    remap(student, write=True)
    again = remap(student, write=True)
    assert again["moves"] == []
    assert (again["gained"], again["changed"], again["cleared"]) == (0, 0, 0)


# --------------------------------------------------------------------------
# a mapping that MOVES has to release the component it left
# --------------------------------------------------------------------------

def test_a_mapping_that_moves_takes_its_mark_with_it(client, student):
    """The realistic move, and the one that needs `release`. An older matcher
    could not read `FinalExam` as two words, so the CATEGORY tier answered and
    the mark was filed under Term Work. Repairing the mapping without clearing
    what it left behind leaves a figure under a component nothing feeds -- a
    mark with nothing behind it, on the page whose whole job is being right
    about marks."""
    policy(student)
    item(student, "FinalExam", mapped="Term Work", source="category",
         category="Term Work")
    # As the earlier sync wrote it.
    with nexora.app.app_context():
        entry = nexora.GradeEntry.query.filter_by(
            user_id=student, course_full=COURSE, name="Term Work").first()
        entry.score, entry.max_score = 8.0, 10.0
        entry.source, entry.lms_uid = "brightspace", "bs:1"
        nexora.db.session.commit()

    out = remap(student, write=True)
    assert (out["gained"], out["changed"], out["cleared"]) == (0, 1, 0)
    assert stored(student) == ("Final Exam", "name")
    assert sheet(student, "Final Exam") == (8.0, 10.0, "brightspace")
    # Released, and back to unclaimed rather than to 'manual': the student
    # never stated a mark of their own here. The DENOMINATOR goes too -- an
    # unmarked component has no maximum, and a remnant `/ 10` is the
    # pre-filled "out of" trap on a component nothing feeds.
    assert sheet(student, "Term Work") == (None, None, "")


# --------------------------------------------------------------------------
# the three things it may never do
# --------------------------------------------------------------------------

def test_a_mark_the_student_typed_is_left_exactly_as_it_was(client, student):
    """Bassem's own constraint on this script, and it is not the re-map's own
    rule: the mapping decides which component a synced mark is FILED under,
    and `_apply_synced_grades` still decides whether it may be WRITTEN. A
    typed mark is a conflict, surfaced, and never overwritten."""
    policy(student)
    item(student, "FinalExam", points=8.0, out_of=10.0)
    with nexora.app.app_context():
        entry = nexora.GradeEntry.query.filter_by(
            user_id=student, course_full=COURSE, name="Final Exam").first()
        entry.score, entry.max_score, entry.source = 45.0, 50.0, ""
        nexora.db.session.commit()

    remap(student, write=True)
    assert stored(student) == ("Final Exam", "name")
    assert sheet(student, "Final Exam") == (45.0, 50.0, "")
    with nexora.app.app_context():
        found = nexora.SyncedGrade.query.filter_by(
            user_id=student, item_uid="bs:1").first()
        assert found.conflict == "typed"


def test_a_mark_the_student_insisted_on_is_left_exactly_as_it_was(client, student):
    """`manual` is the student having been ASKED and having said no, which is
    why they are not asked again."""
    policy(student)
    item(student, "FinalExam")
    with nexora.app.app_context():
        entry = nexora.GradeEntry.query.filter_by(
            user_id=student, course_full=COURSE, name="Final Exam").first()
        entry.score, entry.max_score, entry.source = 45.0, 50.0, "manual"
        nexora.db.session.commit()

    remap(student, write=True)
    assert sheet(student, "Final Exam") == (45.0, 50.0, "manual")


def test_a_mapping_the_student_settled_is_never_re_decided(client, student):
    """Even though the matcher now has a better answer. They were asked, they
    answered, and re-deciding it is asking again on every run."""
    policy(student)
    item(student, "FinalExam", mapped="Term Work", source="student")

    out = remap(student, write=True)
    assert (out["kept"], out["moves"]) == (1, [])
    assert stored(student) == ("Term Work", "student")


def test_an_item_the_student_declined_is_never_re_decided(client, student):
    """"Not part of my scheme" is an answer too -- the `sync_state='dismissed'`
    rule, and the one the first version of the sync's own guard got wrong."""
    policy(student)
    item(student, "FinalExam", mapped="", source="skip")

    out = remap(student, write=True)
    assert out["kept"] == 1
    assert stored(student) == ("", "skip")


def test_a_proposal_the_student_has_not_answered_is_left_on_screen(client, student):
    """A model's answer survives while the component it named still exists, and
    an `unsure` row is a QUESTION the student is looking at. Replacing it with
    an answer would withdraw the question mid-sentence; `_map_survives_a_sync`
    is the sync's rule and this uses it verbatim, so the two roads cannot
    disagree about where a mark goes."""
    policy(student)
    with nexora.app.app_context():
        nexora.db.session.add(nexora.SyncedGrade(
            id=uuid4().hex, user_id=student, course_full=COURSE,
            origin="brightspace", item_uid="bs:1", name="FinalExam",
            grade_type="Numeric", points=8.0, max_points=10.0, displayed="8 / 10",
            mapped_to="", suggested_to="Term Work", map_source="unsure"))
        nexora.db.session.commit()

    out = remap(student, write=True)
    assert out["kept"] == 1
    assert stored(student) == ("", "unsure")


def test_a_proposal_for_a_component_that_has_gone_is_decided_again(client, student):
    """The other half of that rule: a proposal pointing at a component a
    re-analysed outline has dropped is worse than none, because the string
    tiers now have a different answer and would never get to give it."""
    policy(student)
    with nexora.app.app_context():
        nexora.db.session.add(nexora.SyncedGrade(
            id=uuid4().hex, user_id=student, course_full=COURSE,
            origin="brightspace", item_uid="bs:1", name="FinalExam",
            grade_type="Numeric", points=8.0, max_points=10.0, displayed="8 / 10",
            mapped_to="", suggested_to="Participation", map_source="unsure"))
        nexora.db.session.commit()

    out = remap(student, write=True)
    assert out["kept"] == 0
    assert stored(student) == ("Final Exam", "name")


# --------------------------------------------------------------------------
# what it reports, because the script's own counts are read by a person
# --------------------------------------------------------------------------

def test_a_course_with_no_scheme_says_so_rather_than_reading_as_clean(client, student):
    """A grade book is stored whether or not the course has an outline, and
    only the MAPPING needs one. "Nothing to repair" and "nothing Nexora CAN
    do" are different facts, and a script left to infer it from the counts
    folds them together. The `_evaluate_pass_rules` split."""
    item(student, "FinalExam")

    out = remap(student, write=True)
    assert out["scheme"] is False
    assert (out["rows"], out["unmapped"], out["moves"]) == (1, 1, [])
    assert stored(student) == ("", "none")


def test_an_item_nothing_can_place_is_counted_and_not_cleared(client, student):
    """It keeps its row and stays listed for the student to place. An item with
    nowhere to go must never be quietly dropped -- the silence is what let
    "Labs 16/16" happen."""
    policy(student)
    item(student, "FED Student Health and Safety Awareness Training Quiz")

    out = remap(student, write=True)
    assert (out["unmapped"], out["cleared"], out["moves"]) == (1, 0, [])
    assert stored(student) == ("", "none")


def test_a_canvas_course_is_repaired_the_same_way(client, student):
    """Nexora is for every student at every university, and Canvas takes the
    same road: `_import_grades` is one definition and so is this. A re-map
    that only reached Brightspace would be the parallel-path bug the Canvas
    rewire exists to have removed."""
    policy(student)
    with nexora.app.app_context():
        nexora.db.session.add(nexora.SyncedGrade(
            id=uuid4().hex, user_id=student, course_full=COURSE, origin="canvas",
            item_uid="cv:1", name="FinalExam", grade_type="Numeric",
            points=8.0, max_points=10.0, displayed="8 / 10",
            mapped_to="", map_source="none"))
        nexora.db.session.commit()

    out = remap(student, write=True)
    assert out["gained"] == 1
    assert stored(student, "cv:1") == ("Final Exam", "name")
    # The owner is Canvas, not the brightspace default: a component labelled
    # with the wrong LMS says "Brightspace says something different" to a
    # Canvas student over their own mark.
    assert sheet(student, "Final Exam") == (8.0, 10.0, "canvas")


def test_the_legacy_rules_roll_the_MATCHER_back_too(client, student):
    """Why `scripts/remap_grade_items.py` refuses to `--apply` under
    `GRADE_RULES=legacy`, and it is not obvious from the flag's name.

    `_match_assessment` has a legacy branch, so under the rollback this
    re-decides every row with the OLD matcher and writes those answers over
    the new ones -- a regression, committed, on the one path whose whole
    purpose is repair. And the rollback flag being set is exactly the state
    someone would reach for this script in. Measured on a copy of the dev
    database: the legacy plan would have taken THREE mappings off rows that
    have them.

    CLAUDE.md's own line about this switch is that one nobody tests is one
    that does not work at the moment it is needed. The script's refusal rests
    on this behaviour, so the behaviour is what gets pinned.

    **It is the AGGREGATE and FAMILY tiers that go, not the case split.**
    `_assessment_stem` applies `_split_camel` whatever the flag says, so
    `FinalExam` is placed either way and a test built on it pins nothing --
    which is how this one was written first. What legacy loses is the
    comparison (`_stems_match` becomes plain containment) and the two tiers
    that run after it, so `Midterm_Total` is the shape that regresses.
    """
    scheme = [{"name": "Midterm Exam", "weight": 100, "category": "exam"}]
    policy(student, scheme=scheme)
    # A row the CURRENT matcher placed, which is what a repaired database
    # looks like -- so the legacy run is measured where it does damage.
    item(student, "Midterm_Total", mapped="Midterm Exam", source="name")

    was = nexora.GRADE_RULES_LEGACY
    try:
        nexora.GRADE_RULES_LEGACY = True
        legacy = remap(student, write=False)
    finally:
        nexora.GRADE_RULES_LEGACY = was
    fresh = remap(student, write=False)

    assert legacy["cleared"] == 1, "legacy would take the mapping off"
    assert fresh["moves"] == [], "the current matcher leaves it where it is"


def test_a_course_with_no_synced_grades_is_not_a_course_it_asks_about(client, student):
    policy(student)
    out = remap(student, write=True)
    assert out == {"rows": 0, "gained": 0, "changed": 0, "cleared": 0,
                   "kept": 0, "unmapped": 0, "scheme": True, "moves": []}


def test_the_remap_never_reaches_a_model(student, monkeypatch):
    """The string tiers are the re-map, and the model tier is not.

    CLAUDE.md's rule is that the question is never "does this call Gemini" but
    "can anything it calls reach Gemini", and the answer here has to stay no:
    the re-map runs over every course a student has ever taken, so a model
    call inside it is a call per course on the path whose whole purpose is to
    be cheap enough to run unasked. `--propose` on the script is the opt-in
    road, and it is bounded.
    """
    policy(student)
    item(student, "FinalExam", uid="bs:1", mapped="", source="none")

    def explode(*args, **kwargs):
        raise AssertionError("the re-map reached Gemini")
    monkeypatch.setattr(nexora, "_gemini_json", explode)
    monkeypatch.setattr(nexora, "_model_maps_gradebook_items", explode)
    with nexora.app.app_context():
        nexora._remap_grade_items(student, COURSE, write=True)
    assert stored(student)[0] == "Final Exam"


def test_an_abbreviated_item_is_repaired_by_the_remap(student):
    """The reported BIOL1103 shape, reaching a row that already exists.

    The matcher fix only helps what is scraped after it ships -- the whole
    reason this file exists -- so the road back has to carry it too.
    """
    policy(student, scheme=[{"name": "Laboratory", "weight": 40, "category": "lab"},
                            {"name": "Final Exam", "weight": 60, "category": "exam"}])
    item(student, "Lab 1 Assignment", uid="bs:lab1", mapped="", source="none")
    with nexora.app.app_context():
        nexora._remap_grade_items(student, COURSE, write=True)
    assert stored(student, "bs:lab1") == ("Laboratory", "name")
