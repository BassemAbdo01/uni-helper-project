"""What a model is allowed to decide on its own, and what the engine does with it.

`--propose` put a model behind the re-map, and it applied 54 mappings on real
accounts. Two questions follow, and they are different questions:

- **does the arithmetic still hold when a MODEL chose the mapping?** The
  parts-beside-a-total rule is the one that matters, because getting it wrong
  counts a midterm twice. `tests/golden/parts_totals_and_two_schemes.py`
  already pins the shape, but it arrives there through the STRING tiers. The
  engine reads `mapped_to` and not how it was written, and that is exactly the
  kind of thing which is true until someone adds a shortcut.
- **may a model file an item the outline never mentions?** The engine cannot
  help here: an item mapped into a component is averaged into it, whoever
  mapped it. So the gate on auto-applying is the ONLY protection, and
  SYSC2310's "Pre-Lab Quiz" -- which shares a word with "Labs" and is not a
  lab -- is the shape that shows why.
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

# The real course's shape, trimmed to what these tests turn on.
SCHEME = [{"name": "Midterm", "weight": 20, "category": "exam"},
          {"name": "Labs", "weight": 15, "category": "assessment"},
          {"name": "Final Exam", "weight": 65, "category": "exam"}]


@pytest.fixture()
def student(client):
    email = f"mms{uuid4().hex[:6]}@carleton.ca"
    client.post("/signup", data={"name": "M", "email": email, "password": PASSWORD})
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


def item(user_id, name, *, uid, points, out_of, mapped="", source="none",
         weight=None, category="", course=COURSE):
    with nexora.app.app_context():
        nexora.db.session.add(nexora.SyncedGrade(
            id=uuid4().hex, user_id=user_id, course_full=course,
            origin="brightspace", item_uid=uid, name=name,
            category_name=category, grade_type="Numeric", points=points,
            max_points=out_of, displayed="%g / %g" % (points, out_of),
            lms_weight=weight, mapped_to=mapped, map_source=source))
        nexora.db.session.commit()
    return uid


def apply_and_read(user_id, name, course=COURSE):
    """Drive the real applier, then read the sheet it wrote."""
    with nexora.app.app_context():
        nexora._apply_synced_grades(user_id, course, "brightspace", release=True)
        found = nexora.GradeEntry.query.filter_by(
            user_id=user_id, course_full=course, name=name).first()
        return (found.score, found.max_score)


def midterm_in_three_rows(user_id, *, map_source, part_weight=None):
    """`Mid_MCQ` 57/60 and `Mid_Last_Question` 30/30 beside `Midterm_Total` 87/90.

    All three pointed at one component, as a model that was sure would leave
    them. 57 + 30 = 87 and 60 + 30 = 90, so adding all three gives 174/180 --
    the same 96.67% by accident, and the wrong answer the moment one part is
    outstanding.
    """
    item(user_id, "Mid_MCQ", uid="bs:230", points=57.0, out_of=60.0,
         weight=part_weight, mapped="Midterm", source=map_source)
    item(user_id, "Mid_Last_Question", uid="bs:231", points=30.0, out_of=30.0,
         weight=part_weight, mapped="Midterm", source=map_source)
    item(user_id, "Midterm_Total", uid="bs:232", points=87.0, out_of=90.0,
         mapped="Midterm", source=map_source)


def test_the_total_still_wins_when_a_model_mapped_the_parts(student):
    """The engine reads `mapped_to`, never who wrote it.

    This is the double-count Bassem asked about: the model filed Mid_MCQ and
    Mid_Last_Question into Midterm alongside Midterm_Total. The figure must be
    the total's, and the rows the model touched must not change that.
    """
    policy(student)
    midterm_in_three_rows(student, map_source="model")
    score, out_of = apply_and_read(student, "Midterm")
    assert (score, out_of) == (87.0, 90.0), (
        "the parts were added to the total: %r / %r" % (score, out_of))


def test_a_student_decided_mapping_reaches_the_same_arithmetic(student):
    """Same rows, settled by the student instead. One rule, not two."""
    policy(student)
    midterm_in_three_rows(student, map_source="student")
    assert apply_and_read(student, "Midterm") == (87.0, 90.0)


def test_the_split_names_the_row_it_treated_as_the_total(student):
    """A guess nobody is told about is what makes a wrong number a trust problem."""
    policy(student)
    midterm_in_three_rows(student, map_source="model")
    with nexora.app.app_context():
        nexora._apply_synced_grades(student, COURSE, "brightspace", release=True)
        result = nexora._compute_official_result(student, COURSE)

    def totals_named(node):
        """Every `total_name` anywhere in what the engine returned."""
        if isinstance(node, dict):
            found = [node["total_name"]] if node.get("total_name") else []
            for value in node.values():
                found += totals_named(value)
            return found
        if isinstance(node, (list, tuple)):
            return [n for value in node for n in totals_named(value)]
        return []

    assert "Midterm_Total" in totals_named(result), (
        "the engine does not say which row it read as the total; a student "
        "shown 87/90 cannot tell it ignored two rows on purpose")


def test_a_part_carrying_its_own_weight_refuses_the_split(student):
    """The teeth of condition 2, and the real risk on a live gradebook.

    The protection is not "the names look like parts" -- it is that a part of
    an assessment is not priced by the gradebook. Where Brightspace DOES price
    the parts, they are instances of a group and the split must stand down, so
    a model filing all three into one component can no longer be saved by the
    arithmetic. That is a reason to gate the model, not to loosen this.
    """
    policy(student)
    midterm_in_three_rows(student, map_source="model", part_weight=5.0)
    score, out_of = apply_and_read(student, "Midterm")
    assert (score, out_of) != (87.0, 90.0), (
        "the split fired even though the parts carry their own weight")


def test_the_engine_cannot_save_an_item_the_outline_never_names(student):
    """Why the gate has to be on applying, not on the arithmetic.

    "Pre-Lab Quiz" shares a word with "Labs" and is not a lab. Once something
    maps it into Labs, it is averaged into Labs -- there is no second check
    downstream. This test states that plainly so nobody looks for one.
    """
    policy(student)
    item(student, "Labs", uid="bs:101", points=14.0, out_of=15.0, mapped="Labs",
         source="brightspace")
    item(student, "Pre-Lab Quiz", uid="bs:220", points=4.0, out_of=16.0,
         mapped="Labs", source="model")
    score, _out_of = apply_and_read(student, "Labs")
    assert score is not None
    assert score < 93.0, (
        "the quiz was not averaged in, so something downstream is filtering "
        "it and this test no longer says what it claims")
