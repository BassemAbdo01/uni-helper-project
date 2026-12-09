"""The Grades overview: where a whole term stands, on one screen.

`/grade-calculator` opened on a course picker and nothing else, so answering
"where does my term stand" meant choosing a course, reading it, choosing the
next and remembering the last -- five navigations for one question, on the
page the rail calls Grades.

What these tests pin is the shape of the answer, never a number:

- every figure comes from `_compute_official_result`, so a third screen can
  never disagree with the two that already read it
- a course with nothing to say says so, and never says it with a number
- the overview is ONE term, because the engine is asked per course
- a training shell Nexora filed as non-academic is not a course
"""

import json
import os
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as nexora  # noqa: E402

PASSWORD = "correct-horse-battery"
SCHEME = [
    {"name": "Assignments", "weight": 20, "category": "assignment"},
    {"name": "Midterm", "weight": 30, "category": "exam"},
    {"name": "Final Exam", "weight": 50, "category": "exam"},
]


@pytest.fixture()
def student(client):
    email = f"ov{uuid4().hex[:6]}@carleton.ca"
    client.post("/signup", data={"name": "O", "email": email, "password": PASSWORD})
    with nexora.app.app_context():
        return nexora.User.query.filter_by(email=email).first().id


def course(user_id, code, name="", term="Fall 2026", hidden=False):
    with nexora.app.app_context():
        nexora.db.session.add(nexora.SyncedCourse(
            id=uuid4().hex, user_id=user_id, source_uid="ou:" + code,
            course_code=code, course_name=name or code, term=term,
            is_hidden=hidden))
        nexora.db.session.commit()


def policy(user_id, code, confirmed=True, scheme=SCHEME):
    with nexora.app.app_context():
        nexora.db.session.add(nexora.CourseOutlineProfile(
            id=uuid4().hex, user_id=user_id, course_full=code, pass_mark=50,
            grading_json=json.dumps({"components": scheme, "input_components": scheme,
                                     "pass_mark": 50, "confirmed": confirmed})))
        nexora.db.session.commit()


def marks(user_id, code, entered, scheme=SCHEME):
    with nexora.app.app_context():
        for c in scheme:
            score, out_of = entered.get(c["name"], (None, 100))
            nexora.db.session.add(nexora.GradeEntry(
                id=uuid4().hex, user_id=user_id, course_full=code, name=c["name"],
                weight=c["weight"], score=score, max_score=out_of,
                category=c["category"]))
        nexora.db.session.commit()


def overview(client, query=""):
    """The list the page is handed, read back out of the rendered JSON."""
    import re
    body = client.get("/grade-calculator" + query).get_data(as_text=True)
    found = re.search(r"const OVERVIEW = (\[.*?\]);\n", body, re.S)
    assert found, "the page did not render an overview at all"
    return json.loads(found.group(1))


def by_code(cards):
    return {c["code"]: c for c in cards}


# --------------------------------------------------------------------------
# it never works a grade out for itself
# --------------------------------------------------------------------------

def test_the_overview_reports_what_the_engine_reports(client, student):
    """`_compute_official_result` is THE definition, and this is a projection
    of it. The workspace and the calculator once printed "84.67% so far" and
    "—" for the same student in the same minute; a third screen deciding for
    itself would be that bug with one more place to look."""
    course(student, "SYSC2004", "Object-Oriented Software Development")
    policy(student, "SYSC2004")
    marks(student, "SYSC2004", {"Assignments": (17, 20), "Midterm": (38, 50)})

    card = by_code(overview(client))["SYSC2004"]
    assert card["state"] == "ok"
    with nexora.app.app_context():
        result, error = nexora._compute_official_result(student, "SYSC2004")
    assert not error
    for field in nexora._STANDING_FIELDS:
        assert card["result"][field] == result.get(field), field


def test_a_failing_rule_carries_its_own_sentence(client, student):
    """FAIL is a real answer and a card has to be able to say it -- a card
    that could only print numbers would have to round a failure to one."""
    scheme = [{"name": "Lab", "weight": 100, "category": "lab",
               "minimum_percent": 60}]
    course(student, "BIOL1103")
    with nexora.app.app_context():
        nexora.db.session.add(nexora.CourseOutlineProfile(
            id=uuid4().hex, user_id=student, course_full="BIOL1103", pass_mark=50,
            grading_json=json.dumps({
                "components": scheme, "input_components": scheme, "pass_mark": 50,
                "confirmed": True,
                "pass_rules": [{"type": "component_minimum", "component": "Lab",
                                "minimum_percent": 60,
                                "message": "You must get at least 60% on the lab."}]})))
        nexora.db.session.commit()
    marks(student, "BIOL1103", {"Lab": (40, 100)}, scheme=scheme)

    card = by_code(overview(client))["BIOL1103"]
    assert card["result"]["official_status"] == "FAIL"
    assert "60%" in card["failed_rule"]


# --------------------------------------------------------------------------
# a course with nothing to say says so, never with a number
# --------------------------------------------------------------------------

def test_a_course_with_no_outline_is_not_given_a_figure(client, student):
    course(student, "ECOR1032", "Fundamentals of Engineering")

    card = by_code(overview(client))["ECOR1032"]
    assert card["state"] == "no_outline"
    assert card["result"] is None


def test_a_policy_nobody_confirmed_is_not_a_grade(client, student):
    """A reading nobody checked. `_compute_official_result` refuses it with a
    409 anyway, and the honest answer is the action that unlocks the rest."""
    course(student, "MATH1004")
    policy(student, "MATH1004", confirmed=False)
    marks(student, "MATH1004", {"Assignments": (17, 20)})

    card = by_code(overview(client))["MATH1004"]
    assert card["state"] == "unconfirmed"
    assert card["result"] is None


def test_a_course_nobody_has_marked_says_so_rather_than_zero(client, student):
    """The `current_on_completed` trap one level up: that field is 0 rather
    than null when nothing has been marked, so a card that reported the figure
    would print 0.00% for a course nobody has been graded in -- which reads as
    a catastrophic grade and is worse than saying nothing."""
    course(student, "CHEM1101")
    policy(student, "CHEM1101")
    marks(student, "CHEM1101", {})          # the scheme, with no scores in it

    card = by_code(overview(client))["CHEM1101"]
    assert card["state"] == "no_marks"
    assert card["result"] is None


def test_an_outline_shape_it_cannot_read_costs_only_its_own_row(client, student):
    """A row in an overview is not worth taking the page down for."""
    course(student, "SYSC2004")
    course(student, "MATH1004")
    policy(student, "SYSC2004")
    policy(student, "MATH1004")
    marks(student, "SYSC2004", {"Assignments": (17, 20)})
    marks(student, "MATH1004", {"Assignments": (17, 20)})

    real = nexora._compute_official_result

    def explode(user_id, code, *args, **kwargs):
        if code == "MATH1004":
            raise RuntimeError("an outline shape this has never met")
        return real(user_id, code, *args, **kwargs)

    nexora._compute_official_result = explode
    try:
        cards = by_code(overview(client))
    finally:
        nexora._compute_official_result = real
    assert cards["MATH1004"]["state"] == "unavailable"
    assert cards["SYSC2004"]["state"] == "ok"


# --------------------------------------------------------------------------
# one term, and a switcher
# --------------------------------------------------------------------------

def test_it_opens_on_the_term_the_student_is_in(client, student):
    course(student, "SYSC2004", term=nexora._current_term_label())
    course(student, "ECOR1031", term="Fall 2019")

    codes = {c["code"] for c in overview(client)}
    assert "SYSC2004" in codes
    assert "ECOR1031" not in codes


def test_the_engine_is_asked_only_about_the_term_on_screen(client, student):
    """This is the whole reason the overview is term-scoped rather than a
    default that happens to be small. `_compute_official_result` is two
    queries a course and `DASHBOARD_COURSE_LIMIT` is 400; a term is five or
    six, which is what makes simply asking affordable."""
    for code in ("SYSC2004", "MATH1004"):
        course(student, code, term=nexora._current_term_label())
        policy(student, code)
        marks(student, code, {"Assignments": (17, 20)})
    for code in ("ECOR1031", "CHEM1001"):
        course(student, code, term="Fall 2019")
        policy(student, code)
        marks(student, code, {"Assignments": (17, 20)})

    real, asked = nexora._compute_official_result, []

    def counted(user_id, code, *args, **kwargs):
        asked.append(code)
        return real(user_id, code, *args, **kwargs)

    nexora._compute_official_result = counted
    try:
        overview(client)
    finally:
        nexora._compute_official_result = real
    assert sorted(asked) == ["MATH1004", "SYSC2004"]


def test_a_term_can_be_switched_to(client, student):
    course(student, "SYSC2004", term=nexora._current_term_label())
    course(student, "ECOR1031", term="Fall 2019")

    codes = {c["code"] for c in overview(client, "?term=Fall+2019")}
    assert codes == {"ECOR1031"}


def test_a_term_that_is_not_theirs_falls_back_rather_than_emptying(client, student):
    """An address somebody typed, or a term whose last course was removed. An
    empty grid reads as the feature being broken."""
    course(student, "SYSC2004", term=nexora._current_term_label())

    assert {c["code"] for c in overview(client, "?term=Summer+1999")} == {"SYSC2004"}


def test_opening_a_course_goes_to_the_one_grades_layout(client, student):
    """2026-12-09: a course on this page is a redirect, not a second
    calculator.

    Clicking a card used to render this page's own course view -- Step 1/2/3,
    the upload box, "Fix this scheme" -- which is the workspace's Grades tab
    written a second time, and longer. One screen, one implementation.
    """
    course(student, "SYSC2004", term=nexora._current_term_label())
    res = client.get("/grade-calculator?course=SYSC2004")
    assert res.status_code in (301, 302)
    assert res.headers["Location"].endswith("/course/SYSC2004?tab=grades")


def test_opening_an_older_course_does_not_flip_the_term_under_it(client, student):
    """The card the student just clicked would vanish from the grid they
    clicked it in. Asked on the what-if path, which is the one that still
    renders a course on this page."""
    course(student, "SYSC2004", term=nexora._current_term_label())
    course(student, "ECOR1031", term="Fall 2019")

    codes = {c["code"] for c in overview(client, "?course=ECOR1031&what_if=1")}
    assert codes == {"ECOR1031"}


def test_an_explicit_term_still_wins_over_the_opened_course(client, student):
    course(student, "SYSC2004", term=nexora._current_term_label())
    course(student, "ECOR1031", term="Fall 2019")

    codes = {c["code"] for c in overview(
        client, "?course=ECOR1031&what_if=1&term="
        + nexora._current_term_label().replace(" ", "+"))}
    assert codes == {"SYSC2004"}


# --------------------------------------------------------------------------
# a training shell is not a course
# --------------------------------------------------------------------------

def test_a_course_nexora_filed_as_non_academic_is_not_on_the_overview(client, student):
    """`_looks_non_academic` sets `is_hidden`, and the dashboard already lists
    what it hid with a Put back button. An EHS module on the Grades screen is
    the "37 courses in the extension, 11 on the dashboard" complaint facing
    the other way -- noise in the place a student checks their marks."""
    course(student, "SYSC2004", term=nexora._current_term_label())
    course(student, "COURSE99881", name="EHS Lab Safety Training",
           term=nexora._current_term_label(), hidden=True)

    assert {c["code"] for c in overview(client)} == {"SYSC2004"}


def picker(client):
    """The codes offered in the course dropdown, which is a different list
    from the overview: the overview is one term, the picker is all of them."""
    import re
    body = client.get("/grade-calculator").get_data(as_text=True)
    found = re.search(r"const COURSES = (\[.*?\]);\n", body, re.S)
    assert found, "the page did not render a course list at all"
    return {c["code"] for c in json.loads(found.group(1))}


def test_a_training_shell_is_kept_out_of_the_picker_too(client, student):
    """`is_hidden` is set only when a row is CREATED, so every account
    imported before that rule shipped still carries its EHS and AODA shells.
    Read fresh here, the same way `_weights_do_not_total` is."""
    course(student, "SYSC2004", term=nexora._current_term_label())
    course(student, "COURSE99882", name="AODA Accessibility Awareness",
           term=nexora._current_term_label(), hidden=False)
    course(student, "COURSE99883", name="Brightspace Orientation",
           term=nexora._current_term_label(), hidden=False)

    assert picker(client) == {"SYSC2004"}


def test_a_shell_the_student_is_actually_using_is_never_hidden(client, student):
    """The two failure modes are not symmetric: hiding a course with marks in
    it loses a student their grades, and nothing here may do that."""
    course(student, "COURSE99884", name="EHS Lab Safety Training",
           term=nexora._current_term_label(), hidden=False)
    policy(student, "COURSE99884")

    assert "COURSE99884" in picker(client)
