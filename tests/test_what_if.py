"""Trying a mark without being stuck with it.

Every mark box on the grade calculator saves as you type -- deliberately, so
nobody loses a mark to a forgotten button. The cost was that there was no way
to ASK a question. A student wondering "what happens if I get 62 on the final"
had to type 62, read the answer, and remember to clear it; if they did not,
Nexora went on reporting a grade built on work they have not done, on the
dashboard card and in the study planner as well as here, for the rest of term.

So the rule this file exists to pin is a negative one: **a what-if writes
nothing.** The obvious implementation -- set `row.score`, compute, roll back
-- is the one that cannot be used. `_compute_official_result` runs several
queries and every one of them autoflushes, so a mutated persistent row is
written before the rollback is reached. `_hypothetical_rows` makes transient
copies instead, and `test_a_what_if_writes_nothing_at_all` is the test that
would catch a return to the obvious version.

The second rule is that it is the SAME engine. A hypothetical answer produced
by a second copy of the arithmetic could disagree with the real one, and then
the student has two numbers again -- which is what most of CLAUDE.md is about.
`test_a_what_if_that_changes_nothing_matches_the_real_result` pins that from
the outside: override a mark with the value it already has, and the whole
result must be identical.
"""

import json
import os
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASSWORD = "correct-horse-battery"
EMAIL = "whatif@carleton.ca"
COURSE = "SYSC2100A"

SCHEME = [
    {"name": "Quizzes", "weight": 10, "category": "quiz"},
    {"name": "Labs", "weight": 15, "category": "lab"},
    {"name": "Assignments", "weight": 15, "category": "assignment"},
    {"name": "Midterm", "weight": 20, "category": "exam"},
    {"name": "Final Exam", "weight": 40, "category": "exam"},
]
# 45% of the course marked, which is the state a student asks this question in.
MARKS = {"Quizzes": (17.0, 20.0), "Labs": (42.0, 50.0), "Midterm": (51.0, 60.0)}


# ------------------------------------------------------------------ helpers

def signup(client):
    return client.post("/signup", data={
        "name": "What If", "email": EMAIL, "password": PASSWORD})


def seed(confirmed=True, scheme=None, marks=None, pass_rules=None):
    import app as nexora
    scheme = SCHEME if scheme is None else scheme
    marks = MARKS if marks is None else marks
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email=EMAIL).first()
        nexora.db.session.add(nexora.CourseOutlineProfile(
            id=uuid4().hex, user_id=user.id, course_full=COURSE, pass_mark=50,
            grading_json=json.dumps({
                "components": scheme, "input_components": scheme,
                "pass_mark": 50, "confirmed": confirmed,
                "pass_rules": pass_rules or [], "grading_options": []})))
        for comp in scheme:
            score, out_of = marks.get(comp["name"], (None, 100.0))
            nexora.db.session.add(nexora.GradeEntry(
                id=uuid4().hex, user_id=user.id, course_full=COURSE,
                name=comp["name"], weight=comp["weight"], score=score,
                max_score=out_of, category=comp["category"]))
        nexora.db.session.commit()
        return user.id


def sheet(user_id):
    """Read the marks back in a FRESH session, so nothing cached can lie."""
    import app as nexora
    with nexora.app.app_context():
        nexora.db.session.expire_all()
        return {r.name: (r.score, r.max_score, bool(r.missed), r.source)
                for r in nexora.GradeEntry.query.filter_by(
                    user_id=user_id, course_full=COURSE)}


def what_if(client, marks, target=None):
    body = {"marks": marks}
    if target is not None:
        body["target"] = target
    return client.post(f"/api/course/{COURSE}/what-if", json=body)


def real(client, target=None):
    return client.post(f"/api/course/{COURSE}/grade-outcomes",
                       json={} if target is None else {"target": target})


@pytest.fixture
def student(client):
    signup(client)
    return client


# ----------------------------------------------------- it must write NOTHING

def test_a_what_if_writes_nothing_at_all(student):
    """The rule the whole feature rests on.

    Read back in a fresh session, because a value sitting in the identity map
    would make a written row look untouched -- the inline-dispatch trap in
    `_dispatch_analysis_job`, one feature over.
    """
    uid = seed()
    before = sheet(uid)
    r = what_if(student, [{"name": "Final Exam", "score": 62, "max": 100},
                          {"name": "Assignments", "score": 90, "max": 100}])
    assert r.status_code == 200
    assert sheet(uid) == before


def test_a_what_if_leaves_nothing_for_a_later_commit_to_write(student):
    """The test above is not enough on its own, and finding that out is the
    point of checking a test has teeth.

    Run against a deliberately-wrong `_hypothetical_rows` that mutates the
    real rows, it still PASSED: the test client tears its session down with a
    rollback, so an uncommitted mutation never reaches the file. Production
    is not that tidy. The engine's own queries autoflush the change into the
    transaction, and anything committing later in the same request -- a sync,
    a counter, a schema touch -- carries it to disk.

    So this is the faithful simulation: one session, the engine, then a
    commit. It goes red against the mutating version, which is what makes it
    worth having.
    """
    import app as nexora
    uid = seed()
    before = sheet(uid)
    with nexora.app.app_context():
        result, error = nexora._compute_official_result(
            uid, COURSE, hypothetical={"final exam": {"score": 62.0}})
        assert error is None
        assert result is not None
        nexora.db.session.commit()
    assert sheet(uid) == before


def test_asking_twice_does_not_accumulate(student):
    """Each question is asked of the real marks, not of the last answer."""
    seed()
    first = what_if(student, [{"name": "Final Exam", "score": 100, "max": 100}])
    what_if(student, [{"name": "Final Exam", "score": 0, "max": 100}])
    again = what_if(student, [{"name": "Final Exam", "score": 100, "max": 100}])
    assert again.get_json()["official_grade"] == first.get_json()["official_grade"]


def test_the_real_result_is_unchanged_afterwards(student):
    """The panel beside it must not have moved."""
    seed()
    before = real(student).get_json()
    what_if(student, [{"name": "Final Exam", "score": 31, "max": 100}])
    assert real(student).get_json()["official_grade"] == before["official_grade"]
    assert real(student).get_json()["official_status"] == before["official_status"]


# ------------------------------------------------------- it is the SAME engine

def test_a_what_if_that_changes_nothing_matches_the_real_result(student):
    """Override a mark with the value it already has: nothing may differ.

    This is the invariant rather than a measurement -- it holds for any
    course, any scheme and any marks, which is exactly what a second copy of
    the arithmetic would break.
    """
    seed()
    before = real(student).get_json()
    same = what_if(student, [{"name": "Midterm", "score": 51, "max": 60}]).get_json()
    for key in ("official_grade", "official_status", "current_on_completed",
                "completed_weight", "remaining_weight", "letter_grade"):
        assert same.get(key) == before.get(key), key


def test_a_full_set_of_marks_decides_the_course(student):
    seed()
    done = what_if(student, [{"name": "Assignments", "score": 15, "max": 15},
                             {"name": "Final Exam", "score": 40, "max": 40}]).get_json()
    assert done["official_status"] == "PASS"
    assert done["official_grade"] is not None


def test_a_hypothetical_failure_is_reported_as_one(student):
    """The answer a student is really asking for, and the uncomfortable one."""
    seed(pass_rules=[{"type": "overall_minimum", "minimum_percent": 50,
                      "message": "A 50% overall average is required."}])
    out = what_if(student, [{"name": "Assignments", "score": 0, "max": 15},
                            {"name": "Final Exam", "score": 0, "max": 40}]).get_json()
    assert out["official_status"] == "FAIL"


def test_the_breakdown_follows_the_hypothetical_mark(student):
    """Not only the headline.

    A per-component breakdown still showing the real mark beside a headline
    built on the imagined one is two answers on one screen.
    """
    seed()
    out = what_if(student, [{"name": "Final Exam", "score": 80, "max": 100}]).get_json()
    row = next(r for r in out["component_rows"]
               if r["name"].lower().startswith("final"))
    assert row["pending"] is False
    assert round(float(row["percent"]), 2) == 80.0


# ---------------------------------------------------- what it says it assumed

def test_it_reports_what_it_assumed(student):
    """A misread input looks exactly like a surprising answer otherwise."""
    seed()
    out = what_if(student, [{"name": "Final Exam", "score": 62, "max": 100}]).get_json()
    assert out["hypothetical"] is True
    assert out["assumed"] == [{"component": "Final Exam", "score": 62.0,
                               "max": 100.0, "missed": None}]


def test_it_names_the_assessment_the_way_the_student_wrote_it(student):
    """The match key is lowercased; what is SAID back must not be.

    "Assuming final exam 62/100" reads as Nexora having matched something
    other than the row the student typed beside -- on the one line whose
    whole job is proving that it did not.
    """
    seed()
    out = what_if(student, [{"name": "  FINAL   exam ", "score": 62}]).get_json()
    assert out["assumed"][0]["component"] == "FINAL   exam"
    # and it still matched, loose spelling and all
    assert out["current_on_completed"] is not None


def test_a_mark_it_cannot_read_is_refused_rather_than_dropped(student):
    """An ignored input gives the right answer to a different question."""
    seed()
    r = what_if(student, [{"name": "Final Exam", "score": "pretty good"}])
    assert r.status_code == 400
    assert "Final Exam" in r.get_json()["error"]


def test_an_unnamed_mark_is_refused(student):
    seed()
    assert what_if(student, [{"score": 70}]).status_code == 400


def test_an_impossible_maximum_is_refused(student):
    seed()
    r = what_if(student, [{"name": "Final Exam", "score": 70, "max": 0}])
    assert r.status_code == 400


def test_asking_nothing_is_refused(student):
    seed()
    assert what_if(student, []).status_code == 400


def test_more_marks_than_any_course_has_is_refused(student):
    seed()
    many = [{"name": f"Thing {i}", "score": 50} for i in range(200)]
    assert what_if(student, many).status_code == 400


# --------------------------------------------------- the distinctions it keeps

def test_a_blank_score_means_not_marked_not_missed(student):
    """"Suppose this were not marked" and "I did not write it" differ.

    `missed` opens a missed-assessment scheme, and an unmarked assessment
    must never do that -- it would report a grade assuming the student skips
    something they have not sat. `_evaluate_pass_rules` one layer out.
    """
    uid = seed()
    out = what_if(student, [{"name": "Midterm", "score": None}]).get_json()
    assert out["assumed"][0]["score"] is None
    assert out["assumed"][0]["missed"] is None
    row = next(r for r in out["component_rows"] if r["name"] == "Midterm")
    assert row["pending"] is True
    assert sheet(uid)["Midterm"][2] is False


def test_missing_an_assessment_can_be_tried_too(student):
    uid = seed()
    out = what_if(student, [{"name": "Midterm", "score": None,
                             "missed": True}]).get_json()
    assert out["assumed"][0]["missed"] is True
    # And it did not stick: `missed` is a statement about reality.
    assert sheet(uid)["Midterm"][2] is False


def test_an_unconfirmed_policy_refuses_a_what_if_too(student):
    """`_compute_official_result` will not report a grade from one, and a
    hypothetical grade from an unconfirmed reading is the same claim."""
    seed(confirmed=False)
    r = what_if(student, [{"name": "Final Exam", "score": 70}])
    assert r.status_code == 409


def test_a_component_the_course_does_not_have_changes_nothing(student):
    """Not an error: the sheet can be edited between opening the page and
    asking. It simply matches no row, and the answer is the real one."""
    seed()
    out = what_if(student, [{"name": "Viva Voce", "score": 90}]).get_json()
    assert out["official_grade"] == real(student).get_json()["official_grade"]


def test_another_students_course_is_not_readable(client):
    uid = None
    signup(client)
    uid = seed()
    client.get("/logout")
    client.post("/signup", data={"name": "Other", "email": "other-whatif@carleton.ca",
                                 "password": PASSWORD})
    r = what_if(client, [{"name": "Final Exam", "score": 90}])
    # No outline of their own, so nothing to compute -- and certainly not the
    # first student's scheme.
    assert r.status_code != 200 or r.get_json().get("official_grade") is None
    assert uid is not None


def test_it_is_post_only(student):
    seed()
    assert student.get(f"/api/course/{COURSE}/what-if").status_code == 405


# ----------------------------------------------------- the copies themselves

def test_the_copies_are_never_attached_to_a_session():
    """Pinned directly, because this is what makes the write impossible.

    A persistent row mutated here is written by the next autoflush, long
    before any rollback could undo it.
    """
    import app as nexora
    with nexora.app.app_context():
        row = nexora.GradeEntry(id="x", user_id=1, course_full=COURSE,
                                name="Final Exam", weight=40.0, score=10.0,
                                max_score=100.0, source="brightspace")
        copies = nexora._hypothetical_rows([row], {"final exam": {"score": 90.0}})
        assert copies[0] is not row
        assert row.score == 10.0
        assert copies[0].score == 90.0
        assert copies[0] not in nexora.db.session


def test_an_overridden_row_stops_being_lms_owned():
    """`_component_records` reads an LMS-owned row's figure from the SYNCED
    items, so without this the breakdown would answer from the real mark
    while the options answered from the imagined one."""
    import app as nexora
    with nexora.app.app_context():
        kept = nexora.GradeEntry(id="a", user_id=1, course_full=COURSE,
                                 name="Labs", weight=15.0, score=42.0,
                                 max_score=50.0, source="brightspace")
        changed = nexora.GradeEntry(id="b", user_id=1, course_full=COURSE,
                                    name="Final Exam", weight=40.0, score=None,
                                    max_score=100.0, source="brightspace")
        out = nexora._hypothetical_rows([kept, changed],
                                        {"final exam": {"score": 70.0}})
        assert out[0].source == "brightspace", "an untouched row keeps its owner"
        assert out[1].source == ""


# --------------------------------------------- the panel the student presses

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CALCULATOR = os.path.join(ROOT, "templates", "grade_calculator.html")


def calculator():
    with open(CALCULATOR, encoding="utf-8") as fh:
        return fh.read()


def test_the_panel_can_ask_the_missed_question_at_all():
    """The server has always taken `missed` and the tests above pin it.

    A capability with no control that reaches it is dead code, and this is
    the one question a conditional "missed assessment" scheme exists to
    answer -- the ELEC2501B case, asked before the midterm rather than
    after it.
    """
    page = calculator()
    assert "missed: true" in page
    assert "aria-pressed" in page.split("function whatIfPayload")[0].split(
        "function whatIfRows")[1]


def test_an_empty_box_is_not_a_missed_assessment():
    """Only the flag opens the scheme. An empty box means "suppose this were
    not marked yet", which is a different question, and conflating them would
    report a grade that assumes the student skips something they have not
    sat."""
    page = calculator()
    body = page.split("function whatIfPayload")[1].split("async function")[0]
    # the skip branch is the only place `missed` is sent
    assert body.count("missed") == 1
    assert "score: null, missed: true" in body
    # and a blank box with no flag is skipped entirely
    assert "if (value === '') continue;" in body


def test_a_skipped_row_is_not_described_as_unmarked():
    """"not written" and "not marked" are different claims; only the first
    opens the scheme, so the sentence saying what Nexora assumed has to
    separate them too."""
    page = calculator()
    body = page.split("const assumed = (data.assumed")[1].split("});")[0]
    assert "a.missed ? 'not written at all'" in body
    assert "'not marked'" in body


def test_a_missed_hypothetical_says_so_rather_than_sending_a_score(student):
    """Pinned end to end, because the UI cannot send both."""
    seed()
    out = what_if(student, [{"name": "Midterm", "score": None,
                             "missed": True}]).get_json()
    assert out["assumed"] == [{"component": "Midterm", "score": None,
                               "max": None, "missed": True}]
