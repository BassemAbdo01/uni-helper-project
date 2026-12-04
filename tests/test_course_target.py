"""The mark a course is aimed at, and the event a posted mark earns.

`_compute_official_result` has always taken a `target` and computed
`needed_average` and `required_final` from it -- and it defaulted to 50, so
every screen except the one box on the grade calculator answered "what do I
need to PASS". A student holding a B+ was being given the right answer to a
question they had not asked.

What this file pins is mostly restraint, because the dangerous half of a
target is everywhere it must NOT reach:

- A target the student never set is Nexora guessing, and a guess must not be
  presented as a goal, pull study hours, or be quoted back as "your target".
- A target must never be able to move PASS/FAIL. It feeds what is still
  needed; whether a course was passed is decided by its pass rules, and a
  student aiming at an A must never be told they failed a course they passed.
- A mark announces itself once. `AcademicUpdate` reached 786 MB and 96% of the
  database by writing a row per item per sync, so the dedupe is keyed on the
  mark's VALUE -- silent on a re-sync, and audible exactly once when a mark is
  corrected.
"""

import json
import os
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASSWORD = "correct-horse-battery"
COURSE = "SYSC2004A"
EMAIL = "target@carleton.ca"

# A plain scheme with a final in it, so required_final has something to solve
# against. Half the course is marked, which is the ordinary mid-term state and
# the only one where "what do I still need" is a real question.
SCHEME = {
    "confirmed": True,
    "total_weight": 100,
    "pass_mark": 50,
    "components": [
        {"name": "Assignments", "weight": 20, "category": "assignment"},
        {"name": "Midterm", "weight": 30, "category": "exam"},
        {"name": "Final Exam", "weight": 50, "category": "exam"},
    ],
}


def seed(client, marks, *, scheme=SCHEME, email=EMAIL):
    """An account with a confirmed scheme and some marks entered."""
    import app as nexora
    client.post("/signup", data={"name": "S", "email": email, "password": PASSWORD})
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email=email).first()
        nexora.db.session.add(nexora.CourseOutlineProfile(
            id=uuid4().hex, user_id=user.id, course_full=COURSE,
            grading_json=json.dumps(scheme), pass_mark=50))
        for comp in scheme["components"]:
            nexora.db.session.add(nexora.GradeEntry(
                id=uuid4().hex, user_id=user.id, course_full=COURSE,
                name=comp["name"], weight=comp["weight"], category=comp["category"],
                score=marks.get(comp["name"]), max_score=100))
        nexora.db.session.commit()
        return user.id


def result(user_id, course=COURSE, **kwargs):
    import app as nexora
    with nexora.app.app_context():
        out, error = nexora._compute_official_result(user_id, course, **kwargs)
        assert error is None, error
        return out


def entry_named(nexora, user_id, name):
    with nexora.app.app_context():
        return nexora.GradeEntry.query.filter_by(
            user_id=user_id, course_full=COURSE, name=name).first()


def updates(user_id):
    import app as nexora
    with nexora.app.app_context():
        return nexora.AcademicUpdate.query.filter_by(
            user_id=user_id, update_type="grade_posted").all()


# --------------------------------------------- what a target is, and is not

def test_with_no_target_set_the_course_is_aimed_at_a_bare_pass(client):
    """The fallback has to exist -- every figure on the page is measured
    against something -- but it is Nexora's, not the student's."""
    import app as nexora
    user_id = seed(client, {"Assignments": 80, "Midterm": 70})
    with nexora.app.app_context():
        aim = nexora._course_target(user_id, COURSE)
    assert aim["target"] == 50.0
    assert aim["saved"] is False, "a fallback must never read as a saved answer"
    assert aim["letter"] == ""


def test_a_saved_target_is_what_the_arithmetic_measures_against(client):
    """The whole feature: set 80, and `needed_average` answers 80."""
    user_id = seed(client, {"Assignments": 80, "Midterm": 70})
    client.post(f"/api/course/{COURSE}/target", json={"target": 80})

    aimed = result(user_id)
    assert aimed["target"] == 80.0
    assert aimed["target_saved"] is True

    # The same question asked against a bare pass is a different number, which
    # is the point: before this, the pass figure was the only answer available.
    passing = result(user_id, target=50)
    assert aimed["needed_average"] > passing["needed_average"]


def test_an_explicit_target_from_a_caller_still_wins(client):
    """The calculator's own box, and a question naming a mark, are unaffected
    by what is saved -- a hypothetical has to stay hypothetical."""
    user_id = seed(client, {"Assignments": 80, "Midterm": 70})
    client.post(f"/api/course/{COURSE}/target", json={"target": 80})
    asked = result(user_id, target=65)
    assert asked["target"] == 65.0
    assert asked["target_saved"] is False, \
        "a one-off target must not be reported as the course's saved aim"


def test_a_letter_is_resolved_against_the_students_own_scale(client):
    """A university whose A- starts at 80 must not have its students aimed at
    someone else's 85. `_target_from_question`'s rule, and the reason the
    grading-scale preset reuses DEFAULT_GRADING_SCALE rather than restating
    it."""
    import app as nexora
    seed(client, {"Assignments": 80})
    body = client.post(f"/api/course/{COURSE}/target", json={"letter": "A-"}).get_json()
    with nexora.app.app_context():
        expected = next(b["minimum"] for b in
                        nexora.DEFAULT_GRADING_SCALE if b["letter"] == "A-")
    assert body["target"] == float(expected)
    assert body["letter"] == "A-"
    assert body["label"] == f"A- ({expected:g}%)"


def test_a_letter_that_is_not_on_the_scale_is_refused(client):
    """Storing it would aim the course at a number nobody can name."""
    seed(client, {"Assignments": 80})
    response = client.post(f"/api/course/{COURSE}/target", json={"letter": "A++"})
    assert response.status_code == 400


def test_the_percentage_is_stored_so_editing_the_scale_cannot_move_it(client):
    """`letter` is how the target was CHOSEN, not what it means. Re-resolving
    a letter later would move every target a student had set without them
    touching one."""
    import app as nexora
    user_id = seed(client, {"Assignments": 80})
    client.post(f"/api/course/{COURSE}/target", json={"letter": "A-"})
    before = result(user_id)["target"]

    # The student rebands their scale; A- now starts somewhere else entirely.
    moved = [dict(b) for b in nexora.DEFAULT_GRADING_SCALE]
    for band in moved:
        if band["letter"] == "A-":
            band["minimum"] = 70
    client.post("/api/grading-scale", json={"scale": moved})

    assert result(user_id)["target"] == before


@pytest.mark.parametrize("payload", [{"target": 140}, {"target": -5},
                                     {"target": "nearly all of it"}, {}])
def test_a_target_that_is_not_a_mark_is_refused(client, payload):
    seed(client, {"Assignments": 80})
    assert client.post(f"/api/course/{COURSE}/target",
                       json=payload).status_code == 400


def test_clearing_a_target_returns_the_course_to_a_bare_pass(client):
    user_id = seed(client, {"Assignments": 80, "Midterm": 70})
    client.post(f"/api/course/{COURSE}/target", json={"target": 80})
    assert result(user_id)["target_saved"] is True
    client.delete(f"/api/course/{COURSE}/target")
    after = result(user_id)
    assert after["target"] == 50.0
    assert after["target_saved"] is False


def test_a_target_is_private_to_the_account(client):
    """One row per (account, course), and nobody else's."""
    seed(client, {"Assignments": 80})
    client.post(f"/api/course/{COURSE}/target", json={"target": 90})
    client.post("/logout")
    other = seed(client, {"Assignments": 40}, email="other-target@carleton.ca")
    assert result(other)["target_saved"] is False


# ------------------------------- the property that makes a target safe at all

def test_a_target_can_never_turn_a_pass_into_a_fail(client):
    """The one thing a target must not be able to do. `official_status` is
    decided by the pass rules and the official grade; the target only feeds
    what is still needed. A student aiming at an A who is told they failed a
    course they passed is the worst thing this app can do to someone, and it
    would arrive through a box they typed a number into."""
    scheme = dict(SCHEME, components=[
        {"name": "Assignments", "weight": 50, "category": "assignment"},
        {"name": "Final Exam", "weight": 50, "category": "exam"},
    ])
    user_id = seed(client, {"Assignments": 65, "Final Exam": 60}, scheme=scheme)

    passing = result(user_id, target=50)
    assert passing["official_status"] == "PASS"
    assert passing["official_grade"] is not None

    client.post(f"/api/course/{COURSE}/target", json={"target": 95})
    aimed = result(user_id)
    assert aimed["official_status"] == "PASS", \
        "aiming high must not restate a passed course as failed"
    assert aimed["official_grade"] == passing["official_grade"]
    assert aimed["letter_grade"] == passing["letter_grade"]


def test_an_unreachable_target_is_reported_as_unreachable_not_as_a_number(client):
    """"You need 158.33% on the final exam" was reported as the page being
    broken, and it was the right answer to the wrong question."""
    user_id = seed(client, {"Assignments": 10, "Midterm": 10})
    client.post(f"/api/course/{COURSE}/target", json={"target": 95})
    out = result(user_id)
    assert out["max_with_perfect_final"] < 95
    assert out["required_final"] > 100, \
        "the raw figure stays available; it is the UI's job to say it is out of reach"


# ---------------------------------- the event a posted mark earns

def post_mark(client, points, out_of=20.0, *, gid=901, name="Lab 9"):
    from test_grade_sync import definition, value, category, token_for
    return client.post("/api/sync/grades", json={
        "course": COURSE,
        "definitions": [definition(gid, name, category=10, weight=10,
                                   max_points=out_of)],
        "values": [value(gid, points, out_of)],
        "categories": [category(10, "Assignments", 20)],
    }, headers={"Authorization": "Bearer " + token_for(client)})


def test_a_posted_mark_announces_itself_once(client):
    user_id = seed(client, {"Midterm": 70})
    post_mark(client, 19)
    rows = updates(user_id)
    assert len(rows) == 1
    assert "Lab 9" in rows[0].title
    assert "19/20" in rows[0].detail


def test_the_same_mark_arriving_again_says_nothing(client):
    """`AcademicUpdate` reached 2,581,147 rows -- 96% of the database -- by
    writing one per item per sync. A grade book is re-read on every sync, so
    this is the same failure one table over."""
    user_id = seed(client, {"Midterm": 70})
    post_mark(client, 19)
    post_mark(client, 19)
    post_mark(client, 19)
    assert len(updates(user_id)) == 1


def test_a_corrected_mark_announces_again(client):
    """Keyed on the VALUE, not just the identity. A regrade is real news, and
    keying on identity alone would have silenced it -- the `source_hash`
    rule."""
    user_id = seed(client, {"Midterm": 70})
    post_mark(client, 14)
    post_mark(client, 19)
    rows = sorted(updates(user_id), key=lambda r: r.created_at)
    assert len(rows) == 2
    assert "14/20" in rows[0].detail
    assert "19/20" in rows[1].detail


def test_the_event_says_what_the_mark_changed(client):
    """The point of announcing at all. "Lab 9: 19/20" is something the student
    can already read in Brightspace; what it did to the final they still have
    to sit is what only Nexora knows."""
    user_id = seed(client, {"Midterm": 70})
    client.post(f"/api/course/{COURSE}/target", json={"letter": "A-"})
    post_mark(client, 19)
    detail = updates(user_id)[0].detail
    assert "need" in detail.lower()
    assert "Final Exam" in detail, "it has to name the assessment it is about"
    assert "A-" in detail, "measured against the target the student set"


def test_the_event_measures_against_a_pass_when_no_target_was_set(client):
    """Nexora's fallback must not be quoted back as the student's goal."""
    user_id = seed(client, {"Midterm": 70})
    post_mark(client, 19)
    detail = updates(user_id)[0].detail
    assert "to pass" in detail
    # And specifically NOT "to reach 50%", which would be Nexora's own
    # fallback quoted back to the student as though they had chosen it.
    assert "to reach" not in detail
    assert "50%" not in detail


def test_the_event_says_which_way_the_requirement_moved(client):
    """The roadmap's own example: "you now need 58% on the final to keep your
    B". A figure with no direction on it is a number; with one it is news."""
    user_id = seed(client, {"Midterm": 70})
    post_mark(client, 4)          # a poor mark lands first
    post_mark(client, 20)         # then it is corrected upward
    rows = sorted(updates(user_id), key=lambda r: r.created_at)
    assert "down from" in rows[1].detail, rows[1].detail


def test_a_target_already_secured_is_not_reported_as_needing_zero(client):
    """"You now need 0% on the final" is arithmetically right and reads as the
    page being broken -- the same complaint "you need 158.33%" earned at the
    other end of the same scale."""
    user_id = seed(client, {"Midterm": 100})
    post_mark(client, 20)
    detail = updates(user_id)[0].detail
    assert "need 0%" not in detail, detail
    assert "secured" in detail, detail


def test_a_mark_the_student_typed_is_never_announced_as_news(client):
    """It is a conflict, not a posting: the row is left exactly as it was, so
    nothing changed and there is nothing to report. An event saying a mark
    arrived, beside a sheet that still shows the student's own, would be the
    app disagreeing with itself."""
    import app as nexora
    user_id = seed(client, {"Midterm": 70})
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email=EMAIL).first()
        nexora.db.session.add(nexora.GradeEntry(
            id=uuid4().hex, user_id=user.id, course_full=COURSE,
            name="Lab 9", weight=10, score=15, max_score=20, source=""))
        nexora.db.session.commit()
    post_mark(client, 19)
    assert updates(user_id) == []
    assert nexora is not None


def test_mapping_an_item_by_hand_is_not_announced(client):
    """The student is looking straight at it. The event exists for a mark that
    landed while they were reading something else -- the `/api/sync/auto`
    distinction between asking and doing."""
    import app as nexora
    user_id = seed(client, {"Midterm": 70})
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email=EMAIL).first()
        before = nexora.AcademicUpdate.query.filter_by(user_id=user.id).count()
        nexora._apply_synced_grades(user.id, COURSE)
        after = nexora.AcademicUpdate.query.filter_by(user_id=user.id).count()
    assert before == after
    assert updates(user_id) == []


def test_an_outline_it_cannot_read_still_lets_the_mark_land(client):
    """The marks arriving is the job; the sentence about them is decoration
    beside it. A course with no confirmed policy has no figures to quote, and
    that must not cost the student their mark."""
    import app as nexora
    client.post("/signup", data={"name": "S", "email": "nopolicy@carleton.ca",
                                 "password": PASSWORD})
    assert post_mark(client, 19).status_code == 200
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="nopolicy@carleton.ca").first()
        rows = nexora.SyncedGrade.query.filter_by(user_id=user.id).all()
    assert len(rows) == 1 and rows[0].points == 19


# ------------------------------------ the planner, and what may pull an hour

def test_a_target_the_student_never_set_pulls_no_study_hours(client):
    """The gate that makes this shippable. `_course_target` falls back to a
    pass, and treating that as a goal would have every course with a confirmed
    outline start pulling hours the moment this shipped -- reshaping a plan
    nobody asked to reshape."""
    import app as nexora
    user_id = seed(client, {"Assignments": 30, "Midterm": 30})
    with nexora.app.app_context():
        assert nexora._target_pressure(user_id) == {}


def test_falling_short_of_a_target_that_was_set_pulls_hours(client):
    """`_at_risk_courses` answers "is this failing", which is the floor. A
    student holding a B+ and aiming at an A- is not at risk and is still the
    course that needs the evening."""
    import app as nexora
    user_id = seed(client, {"Assignments": 60, "Midterm": 60})
    # 75, not 85: averaging 60 with a 50%-weighted final left means the course
    # tops out at 80, so 85 is already gone and is correctly left alone by the
    # reachability gate below. The case this test is about is a target that is
    # still winnable and is going to be missed on the current trajectory.
    client.post(f"/api/course/{COURSE}/target", json={"target": 75})
    with nexora.app.app_context():
        out, _ = nexora._compute_official_result(user_id, COURSE)
        assert out["max_with_perfect_final"] >= 75, "fixture must be reachable"
        pressure = nexora._target_pressure(user_id)
    assert COURSE in pressure
    multiplier, note = pressure[COURSE]
    assert multiplier > 1
    assert "75" in note


def test_a_target_already_being_met_pulls_nothing(client):
    import app as nexora
    user_id = seed(client, {"Assignments": 95, "Midterm": 95})
    client.post(f"/api/course/{COURSE}/target", json={"target": 60})
    with nexora.app.app_context():
        assert nexora._target_pressure(user_id) == {}


def test_a_target_that_is_gone_pulls_nothing(client):
    """Revision cannot buy an arithmetically settled target, and spending a
    student's evenings on one is worse than saying nothing. A course that is
    also failing is still caught by `_at_risk_courses`, which is the signal
    that matters then."""
    import app as nexora
    user_id = seed(client, {"Assignments": 2, "Midterm": 2})
    client.post(f"/api/course/{COURSE}/target", json={"target": 90})
    with nexora.app.app_context():
        out, _ = nexora._compute_official_result(user_id, COURSE)
        assert out["max_with_perfect_final"] < 90, "fixture must be unreachable"
        assert nexora._target_pressure(user_id) == {}


def test_a_course_with_nothing_marked_pulls_nothing(client):
    """One 2% quiz is not evidence about a course, and no marks at all is
    less. `_course_standing` already declines below 5% of marked weight."""
    import app as nexora
    user_id = seed(client, {})
    client.post(f"/api/course/{COURSE}/target", json={"target": 85})
    with nexora.app.app_context():
        assert nexora._target_pressure(user_id) == {}


# ------------------- a mark you typed over a synced one is YOURS
#
# The hole that was open on both sides. `source` stayed 'brightspace' or
# 'canvas' after a hand edit, so the next sync saw a value it had not written
# and put its own back without asking. Only the Brightspace conflict panel
# could ever set 'manual', and Canvas had no panel at all -- so there a typed
# correction could not survive half an hour.

def test_editing_a_synced_mark_makes_it_yours(client):
    import app as nexora
    user_id = seed(client, {"Midterm": 70})
    post_mark(client, 14)                       # Brightspace posts 14/20
    row = entry_named(nexora, user_id, "Assignments")
    assert row.source == "brightspace"

    client.post(f"/api/course/{COURSE}/grades",
                json={"id": row.id, "name": "Assignments", "weight": 10,
                      "score": "18/20", "max_score": 20})
    assert entry_named(nexora, user_id, "Assignments").source == "manual"


def test_a_sync_never_puts_its_own_number_back_over_yours(client):
    """The failure this prevents: the student corrects a mark, walks away, and
    the next sync silently restores the LMS's figure."""
    import app as nexora
    user_id = seed(client, {"Midterm": 70})
    post_mark(client, 14)
    row = entry_named(nexora, user_id, "Assignments")
    client.post(f"/api/course/{COURSE}/grades",
                json={"id": row.id, "name": "Assignments", "weight": 10,
                      "score": "18/20", "max_score": 20})

    post_mark(client, 14)                       # the LMS insists
    after = entry_named(nexora, user_id, "Assignments")
    assert after.score == 18, "the student's own mark was overwritten"
    assert after.source == "manual"


def test_the_conflict_is_shown_rather_than_settled_silently(client):
    """Keeping their figure is not the end of it -- the disagreement has to be
    visible, or the student cannot tell Nexora is ignoring the LMS."""
    import app as nexora
    user_id = seed(client, {"Midterm": 70})
    post_mark(client, 14)
    row = entry_named(nexora, user_id, "Assignments")
    client.post(f"/api/course/{COURSE}/grades",
                json={"id": row.id, "name": "Assignments", "weight": 10,
                      "score": "18/20", "max_score": 20})
    post_mark(client, 14)
    with nexora.app.app_context():
        flags = {r.conflict for r in nexora.SyncedGrade.query.filter_by(
            user_id=user_id, course_full=COURSE).all()}
    assert "kept_mine" in flags


def test_renaming_a_synced_row_does_not_claim_it(client):
    """The grade sheet autosaves. If any touch claimed the row, every synced
    mark would detach from its LMS the first time the page was opened.

    The mark is re-posted UNCHANGED here, in the "14/20" form the page
    actually sends. Written with a bare 14 this test failed, and correctly:
    `_parse_mark_entry` reads a bare number as a percentage, so 14 meant 14%
    and the row really had been changed. Same trap that once stored 4 out of
    20 as 4%."""
    import app as nexora
    user_id = seed(client, {"Midterm": 70})
    post_mark(client, 14)
    row = entry_named(nexora, user_id, "Assignments")
    client.post(f"/api/course/{COURSE}/grades",
                json={"id": row.id, "name": "Assignments (week 9)", "weight": 12,
                      "score": "14/20", "max_score": 20})
    after = entry_named(nexora, user_id, "Assignments (week 9)")
    assert after.source == "brightspace", "a rename is bookkeeping, not a mark"
    assert after.weight == 12


def test_clearing_a_synced_mark_claims_it_too(client):
    """"I did not get that" is a statement about the mark, and a sync putting
    the number back would be the same overwrite by another road."""
    import app as nexora
    user_id = seed(client, {"Midterm": 70})
    post_mark(client, 14)
    row = entry_named(nexora, user_id, "Assignments")
    client.post(f"/api/course/{COURSE}/grades",
                json={"id": row.id, "name": "Assignments", "weight": 10,
                      "score": "", "max_score": 20})
    after = entry_named(nexora, user_id, "Assignments")
    assert after.score is None
    assert after.source == "manual"


def test_a_row_nobody_synced_is_not_relabelled(client):
    """A hand-entered row is already the student's. Marking it 'manual' would
    claim they had been ASKED and declined, which is a different fact --
    `_evaluate_pass_rules` once more."""
    import app as nexora
    user_id = seed(client, {"Midterm": 70})
    row = entry_named(nexora, user_id, "Midterm")
    client.post(f"/api/course/{COURSE}/grades",
                json={"id": row.id, "name": "Midterm", "weight": 30,
                      "score": "81/100", "max_score": 100})
    assert entry_named(nexora, user_id, "Midterm").source == ""
