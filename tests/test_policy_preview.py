"""Confirming a detected policy is one tap, and the figure on it is real.

The review section asks a student to audit every component, every pass rule
and every piece of detected logic as editable chips before the button
underneath means anything. That is a form, and a form is what rule 2 calls
broken. What answers "is this right" is the OUTCOME -- the scheme in a line,
and where any marks exist, where it puts them.

So the preview is the same engine with the confirmed check skipped, and that
is the whole risk this file exists to bound:

- `_compute_official_result` must still refuse every ORDINARY caller. An
  unconfirmed policy is Nexora's reading of an outline, and reporting a grade
  from one is the refusal the rest of the app is built on.
- the figure must be the figure they get. "If this is right, your grade is
  84.67%" followed by a different number after confirming is two numbers for
  one student, shown at the moment they are deciding whether to trust any of
  them.
"""

import json
import os
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as nexora  # noqa: E402

PASSWORD = "correct-horse-battery"
COURSE = "ELEC2501B"
SCHEME = [{"name": "Midterm", "weight": 40, "category": "exam"},
          {"name": "Final Exam", "weight": 60, "category": "exam"}]


@pytest.fixture()
def student(client):
    email = f"prev{uuid4().hex[:6]}@carleton.ca"
    client.post("/signup", data={"name": "P", "email": email, "password": PASSWORD})
    with nexora.app.app_context():
        return nexora.User.query.filter_by(email=email).first().id


def policy(user_id, confirmed, marks=None, course=COURSE):
    """A saved analysis and its grade sheet, confirmed or not."""
    marks = marks or {}
    with nexora.app.app_context():
        nexora.db.session.add(nexora.CourseOutlineProfile(
            id=uuid4().hex, user_id=user_id, course_full=course, pass_mark=50,
            grading_json=json.dumps({"components": SCHEME, "input_components": SCHEME,
                                     "pass_mark": 50, "confirmed": confirmed})))
        for comp in SCHEME:
            got = marks.get(comp["name"])
            nexora.db.session.add(nexora.GradeEntry(
                id=uuid4().hex, user_id=user_id, course_full=course,
                name=comp["name"], weight=comp["weight"], category=comp["category"],
                score=(got[0] if got else None), max_score=(got[1] if got else None)))
        nexora.db.session.commit()


def confirm(user_id, course=COURSE):
    with nexora.app.app_context():
        profile = nexora.CourseOutlineProfile.query.filter_by(
            user_id=user_id, course_full=course).first()
        saved = json.loads(profile.grading_json)
        saved["confirmed"] = True
        profile.grading_json = json.dumps(saved)
        nexora.db.session.commit()


def result(user_id, course=COURSE, **kw):
    with nexora.app.app_context():
        return nexora._compute_official_result(user_id, course, **kw)


def test_an_unconfirmed_policy_still_refuses_every_ordinary_caller(student):
    """The refusal the whole app rests on, pinned from outside the preview."""
    policy(student, confirmed=False, marks={"Midterm": (34, 40)})
    data, error = result(student)
    assert data is None
    # (message, status, ...) -- the 409 the grade sheet renders the card on.
    assert error and "confirm" in error[0].lower() and error[1] == 409


def test_the_preview_answers_about_a_policy_nobody_has_confirmed(student):
    policy(student, confirmed=False, marks={"Midterm": (34, 40)})
    data, error = result(student, preview=True)
    assert error is None
    assert data and data["official_status"] == "INCOMPLETE"
    # 85% of the 40% that is marked. The figure is the point of the card.
    assert round(data["current_on_completed"], 2) == 85.0
    assert data["completed_weight"] == 40


def test_the_previewed_figure_is_the_figure_they_get_after_confirming(student):
    """"If this is right, you are at X%" and then a different X is the oldest
    bug in this codebase, arriving at the worst possible moment."""
    policy(student, confirmed=False, marks={"Midterm": (34, 40), "Final Exam": (45, 60)})
    before, error = result(student, preview=True)
    assert error is None
    confirm(student)
    after, error = result(student)
    assert error is None
    assert json.dumps(nexora._standing_projection(before), sort_keys=True) == \
        json.dumps(nexora._standing_projection(after), sort_keys=True)
    assert round(after["official_grade"], 2) == 79.0


def test_preview_changes_nothing_else_about_the_answer(student):
    """It skips ONE check. A flag that quietly relaxed a second rule would be
    a different engine for the screen where the student trusts Nexora least."""
    policy(student, confirmed=True, marks={"Midterm": (34, 40)})
    plain, _ = result(student)
    previewed, _ = result(student, preview=True)
    assert json.dumps(plain, sort_keys=True, default=str) == \
        json.dumps(previewed, sort_keys=True, default=str)


def test_a_confirmed_policy_has_no_preview_card(student):
    """There is nothing left to confirm, and a card asking anyway re-opens a
    decision the student already made."""
    policy(student, confirmed=True, marks={"Midterm": (34, 40)})
    with nexora.app.app_context():
        assert nexora._policy_preview(student, COURSE) is None


def test_a_course_with_no_analysis_has_no_preview_card(student):
    with nexora.app.app_context():
        assert nexora._policy_preview(student, "MATH1004") is None


def test_the_card_carries_only_what_the_shared_renderer_reads(student):
    """`_standing_projection` is the contract between the server and
    `window.NexoraStanding`. Sending the whole result would put the engine's
    internals on a page and invite a second display rule to grow out of
    them -- which is how the two grade screens came to disagree."""
    policy(student, confirmed=False, marks={"Midterm": (34, 40)})
    with nexora.app.app_context():
        card = nexora._policy_preview(student, COURSE)
    assert card is not None
    # `needs_reread`/`reread_sentence` are not display fields and are not a
    # second opinion about the figure: they are what `/outline/confirm` will
    # REFUSE, carried here so no page has to remember the gate for itself.
    # See `_policy_preview`.
    assert set(card) == (set(nexora._STANDING_FIELDS)
                         | {"best_option", "options",
                            "needs_reread", "reread_sentence"})


def test_nothing_marked_previews_without_inventing_a_figure(student):
    """`current_on_completed` is 0 rather than null here, so the WEIGHT is the
    only field that separates "nothing to say" from "a catastrophic grade"."""
    policy(student, confirmed=False)
    with nexora.app.app_context():
        card = nexora._policy_preview(student, COURSE)
    assert card is not None
    assert card["official_grade"] is None
    assert not card["completed_weight"]


def test_the_grade_sheets_refusal_hands_the_preview_over(client, student):
    """The 409 is a state, not a failure, and it has to be resolvable on the
    page that met it -- sending a student elsewhere to press one button, with
    no link to it, read as the calculator being broken."""
    policy(student, confirmed=False, marks={"Midterm": (34, 40)})
    with nexora.app.app_context():
        email = nexora.User.query.get(student).email
    client.post("/login", data={"email": email, "password": PASSWORD})
    res = client.post(f"/api/course/{COURSE}/grade-outcomes", json={"target": 50})
    assert res.status_code == 409
    body = res.get_json()
    assert body["preview"]["completed_weight"] == 40
    assert round(body["preview"]["current_on_completed"], 2) == 85.0
