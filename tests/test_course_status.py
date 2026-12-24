"""On track / At risk / Off track, and what Nexora is allowed to mean by it.

Bassem asked for a verdict on every Grades card and every dashboard card,
always with the reason and one next step, riskiest first, and **never based on
typed marks the LMS has not posted**.

The vocabulary is `_rule_verdict`'s rather than a mood, and that is the whole
design:

  * **Off track** means something can no longer be met -- a pass rule already
    False, or a ceiling below the pass mark. Nothing softer may borrow the
    word, because a student who reads it has been told their course is lost.
  * **At risk** compares two real numbers: what the rest of the course has to
    average against what they have been averaging. No invented margin, no
    "close to the line" -- a threshold nobody can point to is a guess with a
    confident face on it.
  * **Waiting** is the absence of an answer, and it prints no figure.

The last rule is the one with teeth: a course whose final exam mark the
student typed in to see what they needed must not come back "On track" on the
strength of it. `_posted_result_for_status` takes those marks back out and
asks the engine again -- the figure on the card stays theirs, the verdict is
the gradebook's.
"""
import json
import os
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as nexora  # noqa: E402

PASSWORD = "correct-horse-battery"
COURSE = "STAT2001A"
SCHEME = [{"name": "Labs", "weight": 30, "category": "lab"},
          {"name": "Midterm", "weight": 20, "category": "exam"},
          {"name": "Final Exam", "weight": 50, "category": "exam"}]


@pytest.fixture()
def student(client):
    email = "status%s@carleton.ca" % uuid4().hex[:6]
    client.post("/signup", data={"name": "S", "email": email,
                                 "password": PASSWORD})
    with nexora.app.app_context():
        return nexora.User.query.filter_by(email=email).first().id


def policy(user_id, marks=(), rules=(), scheme=SCHEME, course=COURSE):
    """A confirmed scheme and whatever marks the case is about."""
    analysis = {"confirmed": True, "pass_mark": 50, "total_weight": 100,
                "components": scheme, "input_components": scheme,
                "grading_options": [], "pass_rules": list(rules),
                "ambiguities": []}
    with nexora.app.app_context():
        nexora.db.session.add(nexora.CourseOutlineProfile(
            id=uuid4().hex, user_id=user_id, course_full=course, pass_mark=50,
            grading_json=json.dumps(analysis)))
        for comp in scheme:
            score = dict(marks).get(comp["name"])
            nexora.db.session.add(nexora.GradeEntry(
                id=uuid4().hex, user_id=user_id, course_full=course,
                name=comp["name"], weight=comp["weight"],
                category=comp["category"],
                score=score, max_score=None if score is None else 100.0,
                source=""))
        nexora.db.session.commit()


def verdict(user_id, course=COURSE):
    with nexora.app.app_context():
        result, error = nexora._compute_official_result(user_id, course)
        assert not error, error
        posted = nexora._posted_result_for_status(user_id, course, result)
        return nexora._course_status(posted, result.get("lms_label") or "")


def synced(user_id, name, *, points, out_of, released="2026-11-02T18:30:00.000Z",
           course=COURSE, mapped=""):
    """One row in the gradebook, which is what "the LMS has posted" means."""
    with nexora.app.app_context():
        nexora.db.session.add(nexora.SyncedGrade(
            id=uuid4().hex, user_id=user_id, course_full=course,
            origin="brightspace", item_uid="bs:" + name, name=name,
            grade_type="Numeric", points=points, max_points=out_of,
            displayed="" if released is None else "%g / %g" % (points, out_of),
            posted_at=None, mapped_to=mapped or name, map_source="name"))
        nexora.db.session.commit()


# --------------------------------------------------------------------------
# off track means it can no longer be met
# --------------------------------------------------------------------------

def test_a_rule_that_can_no_longer_be_met_is_off_track(client, student):
    """`_rule_verdict` only answers False where the requirement cannot be met
    whatever is outstanding, so the word is earned by arithmetic. The rule's
    own sentence is the reason -- the server already writes it, and a second
    wording of it here would be a second opinion."""
    rule = {"type": "component_minimum", "component": "Midterm", "minimum": 50,
            "message": "At least 50% on the midterm is required to pass."}
    policy(student, marks=(("Midterm", 20.0),), rules=(rule,))

    out = verdict(student)
    assert out["state"] == "off_track"
    assert out["label"] == "Off track"
    assert out["reason"] == rule["message"]
    assert out["next"]


def test_a_ceiling_under_the_pass_mark_is_off_track(client, student):
    """Full marks on everything left still finishes below the line. Nothing
    has 'failed' in the rules, and the course is over all the same.

    Zero on the labs and the final, with only the 20% midterm outstanding:
    the ceiling is 20 against a pass mark of 50. The boundary is deliberately
    not this case -- a student who can still reach exactly the pass mark is
    not off track, and `>=` either way is the difference between telling
    someone their course is lost and telling them it is not."""
    policy(student, marks=(("Labs", 0.0), ("Final Exam", 0.0)))

    out = verdict(student)
    assert out["state"] == "off_track"
    # The reason is the arithmetic, not a vibe: where it finishes, and what
    # it needed.
    assert "20%" in out["reason"] and "50%" in out["reason"]


def test_a_course_that_can_still_reach_the_pass_mark_exactly_is_not_off_track(
        client, student):
    """Zero on the labs and the midterm leaves a 50% final against a 50%
    pass mark. It is the worst position a course can be in and still be
    winnable, and calling it Off track would be Nexora writing a student
    off for a term they can still finish."""
    policy(student, marks=(("Labs", 0.0), ("Midterm", 0.0)))

    assert verdict(student)["state"] == "at_risk"


# --------------------------------------------------------------------------
# at risk compares two real numbers
# --------------------------------------------------------------------------

def test_at_risk_is_needing_better_than_you_have_been_getting(client, student):
    """40% over the half of the course that is marked, needing 60% on the
    rest. Both numbers are real and the sentence says both: a student can
    check it, which is the whole difference between a verdict and a label."""
    policy(student, marks=(("Labs", 40.0), ("Midterm", 40.0)))

    out = verdict(student)
    assert out["state"] == "at_risk"
    assert out["label"] == "At risk"
    assert "40%" in out["reason"]
    assert out["next"]


def test_on_track_is_not_claiming_the_future(client, student):
    """Above the line on what is marked. The reason says what it rests on --
    the share of the course that has been marked -- because "you will pass"
    is a claim about marks nobody has given yet."""
    policy(student, marks=(("Labs", 80.0), ("Midterm", 75.0)))

    out = verdict(student)
    assert out["state"] == "on_track"
    assert "50%" in out["reason"]          # the weight that has been marked
    assert "marked" in out["reason"]


def test_nothing_marked_says_so_and_prints_no_figure(client, student):
    """`current_on_completed` is 0 with nothing marked, and 0% is also a real
    and alarming standing. The two must not share an answer."""
    policy(student)

    out = verdict(student)
    assert out["state"] == "unknown"
    assert out["label"] == "Waiting"


# --------------------------------------------------------------------------
# never based on a mark the LMS has not posted
# --------------------------------------------------------------------------

def test_a_typed_mark_the_lms_has_not_posted_does_not_decide_the_verdict(
        client, student):
    """The SYSC2310 shape. A student types a final exam mark to see what they
    need; the gradebook has the item and has released nothing. The figure on
    the card is still theirs, and the verdict is answered without it."""
    policy(student, marks=(("Labs", 40.0), ("Midterm", 40.0),
                           ("Final Exam", 95.0)))
    # The gradebook HAS the final exam, with nothing released against it.
    synced(student, "Final Exam", points=0.0, out_of=100.0, released=None)

    with nexora.app.app_context():
        result, _error = nexora._compute_official_result(student, COURSE)
    assert result["provisional_components"] == ["Final Exam"]
    # Counting the typed 95 would put the course at 67.5% and comfortably on
    # track. Without it, the student is at 40% and needs 60% on the rest.
    assert result["current_on_completed"] > 50

    out = verdict(student)
    assert out["state"] == "at_risk"
    assert "40%" in out["reason"]


def test_a_mark_the_student_settled_is_theirs_and_does_decide(client, student):
    """`source='manual'` is the student having been asked and having said the
    mark is theirs -- the one thing standing between a course whose
    instructor never posts and a permanent INCOMPLETE. It is not a guess, so
    it is not taken back out."""
    policy(student, marks=(("Labs", 40.0), ("Midterm", 40.0),
                           ("Final Exam", 95.0)))
    synced(student, "Final Exam", points=0.0, out_of=100.0, released=None)
    with nexora.app.app_context():
        row = nexora.GradeEntry.query.filter_by(
            user_id=student, course_full=COURSE, name="Final Exam").first()
        row.source = "manual"
        nexora.db.session.commit()

    out = verdict(student)
    # "passed", not "on_track": every mark is in and the course is over. The
    # point of this case is that the settled mark DECIDES -- were it taken
    # back out there would be no result to pass with. See
    # `_COURSE_STATUS_LABEL`.
    assert out["state"] == "passed"


def test_a_finished_course_does_not_say_on_track(client, student):
    """**A course that is OVER has nothing to be on track for.** Every mark
    in, every rule met, and the card read "On track" with a next step under
    it -- a verdict about a future the course no longer has. Bassem's,
    2026-12-24, from production."""
    policy(student, marks=(("Labs", 88.0), ("Midterm", 91.0),
                           ("Final Exam", 90.0)))

    with nexora.app.app_context():
        result, error = nexora._compute_official_result(student, COURSE)
    assert not error
    assert result["official_status"] == "PASS"

    out = nexora._course_status(result)
    assert out["state"] == "passed"
    assert nexora._COURSE_STATUS_LABEL["passed"] == "Passed"
    # It sorts last: a finished course cannot be the most urgent thing on a
    # page ranked riskiest first.
    assert (nexora._COURSE_STATUS_RANK["passed"]
            > nexora._COURSE_STATUS_RANK["on_track"])


# --------------------------------------------------------------------------
# where it cannot say, it says nothing rather than nothing useful
# --------------------------------------------------------------------------

def test_a_reading_too_thin_to_report_gets_no_verdict(client, student):
    """`_scheme_looks_incomplete` already replaces the figure with CHECK. A
    verdict computed over a scheme Nexora could only read a quarter of is the
    same wrong number with a word in front of it."""
    thin = [{"name": "Labs", "weight": 20, "category": "lab"}]
    policy(student, marks=(("Labs", 80.0),), scheme=thin, course="THIN3001A")

    with nexora.app.app_context():
        result, _error = nexora._compute_official_result(student, "THIN3001A")
    assert result["scheme_incomplete"]
    assert nexora._course_status(result) is None


def test_the_riskiest_course_is_first(client, student):
    """The page's whole job is where every course stands, so the one in
    trouble cannot be third. Stable within a rank, so a course keeps its
    place between visits, and a card with nothing to say sorts last."""
    ranks = nexora._COURSE_STATUS_RANK
    assert ranks["off_track"] < ranks["at_risk"] < ranks["unknown"] < ranks["on_track"]


def test_the_card_never_contradicts_its_own_figure(client, student):
    """The figure above the verdict is the student's own running standing,
    typed marks included; the verdict is computed without them. SYSC2310
    read "79.29-80.82% so far" beside "you are averaging 96.3%", which is
    one student and two numbers. The clause names the mark and whose answer
    is missing."""
    policy(student, marks=(("Labs", 70.0), ("Midterm", 80.0),
                           ("Final Exam", 95.0)))
    synced(student, "Final Exam", points=0.0, out_of=100.0, released=None)

    with nexora.app.app_context():
        result, _error = nexora._compute_official_result(student, COURSE)
        posted = nexora._posted_result_for_status(student, COURSE, result)
        out = nexora._course_status(posted, "Brightspace",
                                    result["provisional_components"])
    assert "Final Exam" in out["reason"]
    assert "Brightspace has not posted it yet" in out["reason"]


def test_a_rule_label_is_not_a_next_step(client, student):
    """"Overall course minimum" was the one thing Nexora had to say about a
    course going fine. The overall minimum is what the reason already states
    in full, and a message with no threshold in it is a label."""
    rules = ({"type": "overall_minimum", "minimum": 50,
              "message": "Overall course minimum"},
             {"type": "component_minimum", "component": "Final Exam",
              "minimum": 40,
              "message": "At least 40% on the final exam is required."})
    policy(student, marks=(("Labs", 80.0), ("Midterm", 75.0)), rules=rules)

    out = verdict(student)
    assert out["state"] == "on_track"
    assert out["next"] == "At least 40% on the final exam is required."


def test_the_overview_puts_the_course_in_trouble_first(client):
    """The page's whole job is where every course stands. The order is the
    server's, and a second sort downstream is how the first one came to be
    undone -- the route re-sorted by code after `_grades_overview` had
    already ranked them."""
    email = "order%s@carleton.ca" % uuid4().hex[:6]
    client.post("/signup", data={"name": "O", "email": email,
                                 "password": PASSWORD})
    with nexora.app.app_context():
        uid = nexora.User.query.filter_by(email=email).first().id
        for code, labs in (("AAAA1000A", 90.0), ("ZZZZ9000A", 10.0)):
            policy(uid, marks=(("Labs", labs), ("Midterm", labs)), course=code)
        cards = nexora._grades_overview(
            uid, [{"code": "AAAA1000A", "name": "", "term": ""},
                  {"code": "ZZZZ9000A", "name": "", "term": ""}])

    states = [(c["code"], (c["status"] or {})["state"]) for c in cards]
    assert states[0] == ("ZZZZ9000A", "at_risk"), states
    assert states[1][1] == "on_track"
