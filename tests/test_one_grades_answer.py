"""Two screens, one course, one answer.

Reported with screenshots: the same student, the same course, the same minute.

    Course workspace -> Grade Intelligence   OFFICIAL RESULT - INCOMPLETE - -
    Grade calculator                         80.00% - A- - your average across
                                             the 60% marked so far

Neither was wrong about the OFFICIAL grade: it genuinely is undecided until the
final is marked, and both said so. But one of them said it usefully and the
other said nothing at all, so a student holding 85, 80 and 76 across 60% of
the course opened the workspace and concluded Nexora could not tell them
anything.

The engine already knew. `_compute_official_result` has always returned
`current_on_completed` and the weight it was divided by; the workspace simply
never read either. So this is a display fix, and the tests below are mostly
about the two screens agreeing -- which is the same class of invariant as the
pass-rule tri-state, one layer up.

The dangerous direction is the other one: `current_on_completed` is **0**
rather than None when nothing has been marked, so a careless fix prints
"0.00% so far" on a course nobody has been graded in yet. That is a
confidently wrong number, which is worse than the dash it replaced, and it
gets its own test.
"""

import json
import os
import re
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

HERE = os.path.dirname(os.path.abspath(__file__))
WORKSPACE = os.path.join(os.path.dirname(HERE), "templates", "course_workspace.html")

COURSE = "SYSC2004"
# 60% of the course marked at 85 / 80 / 76, which is the reported case.
SCHEME = [
    {"name": "Assignments", "weight": 20, "category": "assignment"},
    {"name": "Labs", "weight": 15, "category": "lab"},
    {"name": "Midterm", "weight": 25, "category": "midterm"},
    {"name": "Final Exam", "weight": 40, "category": "final"},
]
MARKS = {"Assignments": (17, 20), "Labs": (12, 15), "Midterm": (38, 50)}


def workspace_source():
    with open(WORKSPACE, encoding="utf-8") as handle:
        return handle.read()


def signup(client, email="onegrade@carleton.ca"):
    return client.post("/signup", data={"name": "One Answer", "email": email,
                                        "password": "correct-horse-battery"},
                       follow_redirects=False)


def seed(client, marks=MARKS, scheme=SCHEME, course=COURSE, confirmed=True):
    import app as nexora
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="onegrade@carleton.ca").first()
        nexora.db.session.add(nexora.SyncedCourse(
            id=uuid4().hex, user_id=user.id, course_code=course,
            course_name="Object-Oriented Software Development", term="Fall 2026"))
        nexora.db.session.add(nexora.CourseOutlineProfile(
            id=uuid4().hex, user_id=user.id, course_full=course,
            grading_json=json.dumps({"components": scheme, "input_components": scheme,
                                     "pass_mark": 50, "confirmed": confirmed}),
            pass_mark=50))
        for c in scheme:
            score, out_of = marks.get(c["name"], (None, 100))
            nexora.db.session.add(nexora.GradeEntry(
                id=uuid4().hex, user_id=user.id, course_full=course,
                name=c["name"], weight=c["weight"], score=score,
                max_score=out_of, category=c["category"]))
        nexora.db.session.commit()
        return user.id


@pytest.fixture()
def student(client):
    signup(client)
    seed(client)
    return client


def result_for(client, course=COURSE):
    import app as nexora
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="onegrade@carleton.ca").first()
        result, error = nexora._compute_official_result(user.id, course)
        assert error is None, error
        return result


# --------------------------------------------------- what the engine knows

def test_the_engine_has_a_standing_even_with_no_official_grade(student):
    """The number the workspace was throwing away.

    This is the reported case exactly: three of four components marked, the
    final outstanding, so the official grade cannot be stated and the running
    average can.
    """
    r = result_for(student)
    assert r["official_grade"] is None
    assert r["official_status"] == "INCOMPLETE"
    assert r["current_on_completed"] == 80.0
    assert r["completed_weight"] == 60
    assert r["remaining_weight"] == 40


def test_nothing_marked_reports_a_weight_of_zero_not_a_grade_of_zero(client):
    """The trap that makes a careless version of this fix dangerous.

    `current_on_completed` is computed as `earned / base_completed * 100 if
    base_completed else 0`, so an ungraded course answers **0**, not None. A
    display that gates on the figure prints "0.00% so far" to a student who
    has not been marked on anything -- which reads as a catastrophic grade.
    The weight is the only field that distinguishes the two, so the weight is
    what any display has to ask.
    """
    signup(client)
    seed(client, marks={})
    r = result_for(client)
    assert r["completed_weight"] == 0
    assert r["current_on_completed"] == 0       # NOT None -- this is the trap


def test_the_standing_is_what_the_calculator_computes_from_the_same_rows(student):
    """The invariant the whole fix exists for.

    The grade calculator derives its standing in the browser so the figure
    updates as a mark is typed, before anything is saved. That is a second
    definition of one number, and a second definition is how two screens come
    to disagree. It is allowed to stay only while it agrees, so this pins
    that it does: earned course points over the non-bonus weight that has
    actually been marked.
    """
    r = result_for(student)
    earned = sum((score / out_of) * next(c["weight"] for c in SCHEME if c["name"] == name)
                 for name, (score, out_of) in MARKS.items())
    graded = sum(next(c["weight"] for c in SCHEME if c["name"] == name) for name in MARKS)
    assert round(earned / graded * 100, 2) == r["current_on_completed"]
    assert graded == r["completed_weight"]


def test_a_bonus_is_not_in_the_denominator_the_page_prints(client):
    """`completed_weight` is the number the standing was really divided by.

    A bonus adds points and is never a denominator. Printing "your average
    across the 102% marked" beside a figure computed over 100 would be the
    app disagreeing with itself inside one card -- which is exactly what this
    fix is removing, not introducing.
    """
    scheme = SCHEME + [{"name": "Bonus Opportunities", "weight": 2, "category": "bonus"}]
    signup(client)
    seed(client, scheme=scheme, marks=dict(MARKS, **{"Bonus Opportunities": (2, 2)}))
    r = result_for(client)
    assert r["completed_weight"] == 60, "the bonus must not inflate the denominator"
    assert r["completed_weight_with_bonus"] == 62


def test_every_option_carries_its_own_standing():
    """Multi-option courses have the same gap one level down.

    An option that is not yet complete rendered as the bare word "Incomplete"
    while `_evaluate_option` had already computed what the student is
    averaging under it.
    """
    import inspect

    import app as nexora
    source = inspect.getsource(nexora._evaluate_option)
    assert "'standing':standing" in source.replace(" ", "")
    assert "counted_weight" in source


# ------------------------------------------------ what the workspace shows

def test_the_workspace_reads_the_engines_number_rather_than_its_own():
    """No second copy of the arithmetic on this page.

    The rule the dashboard card, the planner and the at-risk check already
    follow. A page that recomputed the standing here would be free to drift
    from the one the calculator shows, which is the bug being fixed.
    """
    text = workspace_source()
    assert "d.current_on_completed" in text
    assert "function standingNote" in text


def test_the_workspace_asks_the_weight_before_printing_a_standing():
    """The 0-versus-None trap, pinned on the page that could fall into it."""
    text = workspace_source()
    note = text[text.index("function standingNote"):]
    note = note[:note.index("function headlineHtml")]
    assert "Number(d.completed_weight)>0" in note.replace(" ", "")


def test_a_decided_grade_leaves_the_standing_silent():
    """One number per panel.

    Once the official grade exists it is the answer, and a running average
    printed beside it would be two numbers for one student on one screen --
    the failure this file keeps paying for.
    """
    text = workspace_source()
    note = text[text.index("function standingNote"):]
    note = note[:note.index("function headlineHtml")]
    head, _, _ = note.partition("if(d.mode===")
    assert "official_grade!==null" in head.replace(" ", "")
    assert "return null" in head


def test_the_multi_option_panel_never_picks_a_scheme():
    """Which scheme applies is unknown while marks are outstanding.

    So Nexora reports the RANGE across the schemes the student is still
    eligible for, and the cards below break it down. Printing one of them
    large would be the app choosing a grading scheme on the student's behalf
    and showing the result as if it were theirs -- a guess, in the one place
    this product cannot afford one.
    """
    text = workspace_source()
    note = text[text.index("function standingNote"):]
    note = note[:note.index("function headlineHtml")]
    assert "o.eligible" in note, "only schemes still open may be counted"
    assert "Math.min" in note and "Math.max" in note, "the honest answer is a range"


def test_both_branches_render_through_one_headline():
    """Single-scheme and multi-option used to dash out independently.

    Two branches deciding the same thing separately is how one of them gets
    fixed and the other does not.
    """
    text = workspace_source()
    calc = text[text.index("async function calculateGradeOutcomes"):]
    assert calc.count("headlineHtml(d,note)") == 2
    assert "d.official_grade===null?'—'" not in calc.replace(" ", "")


def test_a_scheme_in_progress_shows_what_it_is_averaging():
    """The option cards, which had the same defect as the headline."""
    text = workspace_source()
    option = text[text.index("function optionHtml"):]
    option = option[:option.index("\n", option.index("return `<article"))]
    assert "o.standing" in option
    assert "o.counted_weight>0" in option.replace(" ", "")
    assert "so far" in option


def test_the_panel_can_hold_a_sentence_at_any_width():
    """It sits in a column beside the tutor.

    So the CONTAINER can be a couple of hundred pixels wide while the
    viewport is wide enough that no media query fires. With the sentence in
    the last column of `auto auto 1fr` it rendered one word per line, which
    is why the explanation gets a row of its own.
    """
    text = workspace_source()
    rule = re.search(r"\.official-status\{([^}]*)\}", text)
    assert rule, "the panel needs its own rule"
    assert "grid-template-columns:auto 1fr" in rule.group(1)
    assert ".official-status>p,.official-status>.meta{grid-column:1/-1}" in text


def test_a_constant_from_the_outline_does_not_outshout_the_grade():
    """"Pass mark 50.0%" was the largest number on the grades tab.

    Larger than the student's own standing, which at the time was a dash. It
    is a reference value lifted out of the outline, so it is sized like one.

    `smaller` is not the test. At 25px against a 30px headline it was already
    nominally smaller and still read as the loudest thing on the screen,
    because 83% of a size is the same size to a reader. What this pins is
    that it is visibly SUBORDINATE -- the result is the number the eye lands
    on, and the constant the outline happens to state is not.
    """
    text = workspace_source()
    pass_mark = re.search(r"\.grade-health strong\{font-size:(\d+)px\}", text)
    headline = re.search(r"\.official-status>strong\{font-size:(\d+)px\}", text)
    assert pass_mark and headline
    constant, result = int(pass_mark.group(1)), int(headline.group(1))
    assert constant * 100 <= result * 65, (
        f"the pass mark is {constant}px against a {result}px result, which "
        f"reads as the same size")
