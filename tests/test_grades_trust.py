"""What Nexora says about ITSELF on a Grades screen.

Nexora reads an outline a human wrote and a gradebook a human filled in, and
it is wrong sometimes. Rule 1 covers one figure -- if it is not sure it says
so. These three sentences cover the whole screen, which is a different job: a
student can only check a number they have been told to check, and every
figure on this page could be individually honest while the page as a whole
reads like a transcript.

  * the PERMANENT line, under the grade, every course, never dismissible
  * the FIRST-VISIT notice, once per ACCOUNT, dismissible
  * REPORT A MISTAKE, always, carrying enough to become a regression test

The wording is a server constant and the markup is one include, because
there are two Grades screens -- the workspace's Grades tab and
`grade_calculator.html`, which is both the rail's Grades overview and the
calculator. Two wordings of one promise is two promises, and the weaker one
is the one that gets quoted back. The last test here is the teeth on that:
`/terms` prints the same string, so a reworded disclaimer that forgets the
Terms page fails rather than shipping.
"""

import json
import os
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASSWORD = "correct-horse-battery"
COURSE = "TRST1001A"

SCHEME = {
    "confirmed": True,
    "pass_mark": 50,
    "components": [{"name": "Midterm", "weight": 40, "category": "exam"},
                   {"name": "Final Exam", "weight": 60, "category": "exam"}],
}


def signup(client, email):
    return client.post("/signup", data={"name": "Trust Student",
                                        "email": email, "password": PASSWORD},
                       follow_redirects=True)


def seed_course(nexora, user_id, origin=""):
    """A course with a confirmed policy, and optionally a synced mark.

    `origin` is what decides the LMS the disclaimer names, which is the whole
    point of reading it off the rows rather than writing "Brightspace" into
    the sentence.
    """
    nexora.db.session.add(nexora.CourseOutlineProfile(
        id=uuid4().hex, user_id=user_id, course_full=COURSE,
        outline_title="TRST 1001 outline",
        grading_json=json.dumps(SCHEME), pass_mark=50))
    # The sheet the engine actually reads. Without these the policy exists
    # and there is nothing to compute it over, which is a different state
    # from the one these tests are about.
    for comp in SCHEME["components"]:
        nexora.db.session.add(nexora.GradeEntry(
            id=uuid4().hex, user_id=user_id, course_full=COURSE,
            name=comp["name"], weight=comp["weight"],
            category=comp["category"], score=None, max_score=None))
    if origin:
        nexora.db.session.add(nexora.SyncedGrade(
            id=uuid4().hex, user_id=user_id, course_full=COURSE,
            origin=origin, item_uid="%s:mid" % origin, name="Midterm",
            grade_type="Numeric", points=30.0, max_points=40.0,
            displayed="30 / 40", mapped_to="Midterm", map_source="name"))
    nexora.db.session.commit()


def both_screens(client):
    """The two screens that show a grade, as a student reaches them."""
    return {
        "workspace": client.get("/course/%s?tab=grades" % COURSE)
                           .get_data(as_text=True),
        "calculator": client.get("/grade-calculator").get_data(as_text=True),
    }


# ------------------------------------------------------- the permanent line

def test_the_permanent_line_is_on_every_grades_screen(client):
    """Not a feature of one page. A disclaimer that appears on the screen a
    student happens not to use is a disclaimer they have never read."""
    import app as nexora
    signup(client, "trust-line@carleton.ca")
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="trust-line@carleton.ca").first()
        seed_course(nexora, user.id, origin="brightspace")

    for where, body in both_screens(client).items():
        assert "Check it against your official grades" in body, where
        assert "Report a mistake" in body, where


def test_the_line_names_the_lms_the_student_actually_uses(client):
    """"Brightspace" is right for most of Nexora's students and false for
    every Canvas one, and a disclaimer that names the wrong system is the
    small wrongness that costs the whole sentence its credibility."""
    import app as nexora
    signup(client, "trust-canvas@carleton.ca")
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="trust-canvas@carleton.ca").first()
        seed_course(nexora, user.id, origin="canvas")

    body = client.get("/course/%s?tab=grades" % COURSE).get_data(as_text=True)
    assert "from your outline and Canvas" in body
    assert "from your outline and Brightspace" not in body


def test_a_student_with_nothing_synced_is_not_told_about_an_lms(client):
    """Their marks are their own, so the sentence says so rather than naming
    a system they have never connected."""
    import app as nexora
    signup(client, "trust-none@carleton.ca")
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="trust-none@carleton.ca").first()
        seed_course(nexora, user.id)          # no synced rows at all

    body = client.get("/course/%s?tab=grades" % COURSE).get_data(as_text=True)
    assert "from your outline and the marks you entered" in body
    assert "Brightspace. Check it against" not in body


def test_a_course_with_no_outline_claims_no_calculation(client):
    """There is no grade on this screen, so "calculated by Nexora from your
    outline" would be describing something that has not happened. The report
    link stays: a student with no grade where they expected one has the most
    useful thing to tell us."""
    import app as nexora
    signup(client, "trust-bare@carleton.ca")
    # A course that EXISTS and has no outline. It used to be a code nobody
    # was enrolled in, which is a 404 now: a workspace for a course the
    # account holds nothing under is a claim that the course exists.
    with nexora.app.app_context():
        user_id = nexora.User.query.filter_by(
            email="trust-bare@carleton.ca").first().id
        nexora.db.session.add(nexora.SyncedCourse(
            id=uuid4().hex, user_id=user_id, source_uid="bare:1",
            course_code="NOPE1001A", course_name="A course with no outline"))
        nexora.db.session.commit()
    body = client.get("/course/NOPE1001A?tab=grades").get_data(as_text=True)
    assert "Calculated by Nexora" not in body
    assert "Report a mistake" in body


# -------------------------------------------------------- the first notice

def test_the_notice_is_shown_once_and_the_account_remembers(client):
    """One flag for every Grades screen. A student who has read it on the
    workspace has read it, and `localStorage` would show it again on their
    laptop -- `tour_done`'s reason, and the same column shape."""
    import app as nexora
    signup(client, "trust-once@carleton.ca")
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="trust-once@carleton.ca").first()
        seed_course(nexora, user.id, origin="brightspace")

    before = both_screens(client)
    assert "Nexora can make mistakes" in before["workspace"]
    assert "Nexora can make mistakes" in before["calculator"]

    assert client.post("/api/grades-notice").get_json()["grades_notice_done"]

    after = both_screens(client)
    # Dismissed on one screen is dismissed on BOTH -- the flag is the fact,
    # not the page that happened to show it.
    assert "Nexora can make mistakes" not in after["workspace"]
    assert "Nexora can make mistakes" not in after["calculator"]
    # ...and the permanent line is untouched by the dismissal. It is not
    # news, it is what the number is.
    assert "Check it against your official grades" in after["workspace"]


def test_dismissing_the_notice_is_not_a_get(client):
    """A state-changing GET is forgeable, and a prefetch would spend the one
    time this is ever shown."""
    signup(client, "trust-get@carleton.ca")
    assert client.get("/api/grades-notice").status_code == 405
    assert client.delete("/api/grades-notice").get_json()[
        "grades_notice_done"] is False


# ------------------------------------------------------- report a mistake

def test_a_report_carries_the_course_and_what_the_engine_said(client):
    """A report that is only a sentence cannot become a test."""
    import app as nexora
    signup(client, "trust-report@carleton.ca")
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="trust-report@carleton.ca").first()
        uid = user.id
        seed_course(nexora, uid, origin="brightspace")

    res = client.post("/api/grades/report", json={
        "course": COURSE, "message": "My midterm shows the wrong mark."})
    assert res.status_code == 200, res.get_data(as_text=True)[:300]

    with nexora.app.app_context():
        row = nexora.Feedback.query.filter_by(user_id=uid).first()
        assert row is not None
        assert row.kind == "grade"
        assert row.course_full == COURSE
        context = json.loads(row.context)
        # Enough to rebuild the case: which course, which outline, what the
        # engine concluded and what it rested on.
        assert context["course"] == COURSE
        assert context["outline_title"] == "TRST 1001 outline"
        assert "status" in context
        names = {c["name"] for c in context.get("components") or []}
        assert "Midterm" in names


def test_the_context_is_the_servers_and_not_the_pages(client):
    """A client that reports its own state reports whatever it is showing,
    including a stale render -- and the figure in dispute is exactly the one
    that must not be taken on trust. Anything the page sends beyond the
    course and the sentence is ignored."""
    import app as nexora
    signup(client, "trust-liar@carleton.ca")
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="trust-liar@carleton.ca").first()
        uid = user.id
        seed_course(nexora, uid, origin="brightspace")

    client.post("/api/grades/report", json={
        "course": COURSE, "message": "wrong",
        "context": {"official_grade": 99.0, "status": "PASS"},
        "status": "PASS", "official_grade": 99.0})

    with nexora.app.app_context():
        context = json.loads(nexora.Feedback.query.filter_by(user_id=uid)
                             .first().context)
    # The course has one mark of two components, so the engine cannot have
    # concluded PASS. Whatever it did conclude, it is not what the page said.
    assert context.get("official_grade") != 99.0
    assert context.get("status") != "PASS"


def test_an_empty_report_is_refused(client):
    """Nothing to act on, and a row with no sentence in it is a row nobody
    can turn into a test."""
    signup(client, "trust-empty@carleton.ca")
    res = client.post("/api/grades/report", json={"course": COURSE,
                                                  "message": "   "})
    assert res.status_code == 400


def test_a_report_survives_a_course_the_engine_cannot_read(client):
    """A report about a broken screen must not be lost because the screen is
    broken. The sentence is what matters; the context is a bonus."""
    import app as nexora
    signup(client, "trust-broken@carleton.ca")
    with nexora.app.app_context():
        uid = nexora.User.query.filter_by(
            email="trust-broken@carleton.ca").first().id

    res = client.post("/api/grades/report", json={
        "course": "GHOST9999A", "message": "There is no grade here at all."})
    assert res.status_code == 200

    with nexora.app.app_context():
        row = nexora.Feedback.query.filter_by(user_id=uid).first()
        assert row is not None
        assert "no grade here" in row.message


def test_ordinary_feedback_is_still_ordinary_feedback(client):
    """`kind` exists so the admin list can tell a grade report from a note
    about the colour scheme. The old route must keep writing the old kind."""
    import app as nexora
    signup(client, "trust-general@carleton.ca")
    with nexora.app.app_context():
        uid = nexora.User.query.filter_by(
            email="trust-general@carleton.ca").first().id

    client.post("/feedback", data={"message": "The study room is lovely."})
    with nexora.app.app_context():
        row = nexora.Feedback.query.filter_by(user_id=uid).first()
        assert row.kind == "general"
        assert row.course_full == ""


# ------------------------------------------------------------- one wording

def test_the_terms_page_quotes_the_app_word_for_word(client):
    """The teeth on "one definition per fact" for a sentence that lives in
    four places. Reword the disclaimer and forget the Terms page and this
    fails, rather than the Terms page quietly promising something else."""
    import app as nexora
    body = client.get("/terms").get_data(as_text=True)
    # Rendered from the same constants, so the assertion is built from them
    # too -- a literal copied in here would be a fifth place to forget.
    assert nexora.GRADES_DISCLAIMER % "your LMS" in body
    assert nexora.GRADES_FIRST_NOTICE % "your LMS" in body


def test_the_store_listing_makes_the_same_promise():
    """The listing is the one copy nobody re-reads, and a store description
    that claims more than the app does is the same failure as a page that
    does. Pinned on the SUBSTANCE -- the two sentences a student must come
    away with -- rather than on the paragraph's exact words, which are
    marketing and will be rewritten."""
    here = os.path.dirname(os.path.abspath(__file__))
    listing = os.path.join(os.path.dirname(here), "store", "LISTING.md")
    if not os.path.exists(listing):                       # pragma: no cover
        pytest.skip("store listing not in this checkout")
    with open(listing, encoding="utf-8") as handle:
        text = handle.read().lower()
    assert "nexora can make mistakes" in text
    assert "official grade is always what your university" in text
