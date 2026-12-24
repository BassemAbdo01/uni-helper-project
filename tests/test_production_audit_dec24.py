"""The correctness and security findings from the 2026-12-24 production audit.

Bassem went through the live site as a student and came back with a list. The
ones pinned here are the ones where Nexora said something that was not true,
or said two things at once:

  * **One number per course.** The Grades overview printed 91.22% as the
    headline and "you are averaging 90.6%" in the sentence under it. Two
    figures, three lines apart, for the same course -- because the headline
    counted a typed mark the LMS has not posted and the verdict's sentence
    did not. `_result_as_reported` is now the one place either is read from.
  * **A requirement already met is not a requirement.** SYSC2310 showed
    "PASS 90.00%" with "You need 27% on the final exam" beneath it.
  * **The outline's drop rules belong in the conflict check.** Assignments
    read "Brightspace 97.5% (average of 6), yours 100%" -- the outline drops
    the lowest, which makes the two figures the same figure.
  * **Zero is a price, not a gap.** A pre-course quiz worth 0% was being put
    to the student to place.
  * **The confirm gate must hold wherever the button is.** PHYS1004 offered
    "Looks right" and the server answered 409.
  * **A feed address is a credential.** It was printed in clear text.
  * **A course that does not exist must not render a workspace.**
  * **Feedback was saved and never sent**, while the page said it had been.

Every one of these is a general rule. The courses are examples that exposed
them; the fixtures here are regression tests, not the design.
"""
import json
import os
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as nexora  # noqa: E402

PASSWORD = "correct-horse-battery"
COURSE = "AUDT2001A"
SCHEME = [{"name": "Labs", "weight": 30, "category": "lab"},
          {"name": "Midterm", "weight": 20, "category": "exam"},
          {"name": "Final Exam", "weight": 50, "category": "exam"}]


def _signup(client, tag="a"):
    # Signed out first: /signup redirects an authenticated visitor, so a
    # second account in one test silently never gets created.
    client.post("/logout")
    email = "audit-%s-%s@carleton.ca" % (tag, uuid4().hex[:6])
    client.post("/signup", data={"name": "S", "email": email,
                                 "password": PASSWORD})
    with nexora.app.app_context():
        row = nexora.User.query.filter_by(email=email).first()
    assert row is not None, "signup failed for " + email
    return row.id, email


@pytest.fixture()
def student(client):
    return _signup(client, "one")[0]


def policy(user_id, marks=(), scheme=SCHEME, course=COURSE, analysis_extra=None,
           confirmed=True):
    """A scheme on file and whatever marks the case is about."""
    analysis = {"confirmed": confirmed, "pass_mark": 50, "total_weight": 100,
                "components": scheme, "input_components": scheme,
                "grading_options": [], "pass_rules": [], "ambiguities": []}
    analysis.update(analysis_extra or {})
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


def synced(user_id, name, *, points, out_of, released="2026-11-02T18:30:00.000Z",
           course=COURSE, mapped="", weight=None, item=""):
    with nexora.app.app_context():
        nexora.db.session.add(nexora.SyncedGrade(
            id=uuid4().hex, user_id=user_id, course_full=course,
            origin="brightspace", item_uid=item or ("bs:" + name), name=name,
            grade_type="Numeric", points=points, max_points=out_of,
            course_weight=weight,
            displayed="" if released is None else "%g / %g" % (points, out_of),
            posted_at=None, mapped_to=mapped or name, map_source="name"))
        nexora.db.session.commit()


# --------------------------------------------------------------------------
# 1. one number per course
# --------------------------------------------------------------------------

def test_the_headline_and_the_sentence_count_the_same_marks(client, student):
    """**Two true numbers for one course is the bug.** The card's figure came
    straight off the engine, which counts a typed mark; the verdict under it
    came off `_posted_result_for_status`, which does not. Both now read one
    result, so there is nothing for them to disagree about."""
    policy(student, marks=(("Labs", 90.0), ("Midterm", 90.0),
                           ("Final Exam", 100.0)))
    # The gradebook has the final as an item with nothing released: the mark
    # on screen is the student's own guess at what they need.
    synced(student, "Final Exam", points=0.0, out_of=100.0, released=None)

    with nexora.app.app_context():
        result, error = nexora._compute_official_result(student, COURSE)
        assert not error
        assert result["provisional_components"], "fixture must have a waiting mark"
        reported, waiting = nexora._result_as_reported(student, COURSE, result)

    assert waiting == ["Final Exam"]
    # The typed 100 is not in the figure the card prints...
    assert reported["current_on_completed"] != result["current_on_completed"]
    # ...and the verdict is computed from that same filtered result, so the
    # two cannot part company again: whatever the card's figure says, the
    # sentence under it was computed from the same marks.
    status = nexora._course_status(reported, "", waiting)
    assert status is not None
    # The card has to SAY why its figure leaves a mark out -- a lower figure
    # than the student's own sheet with no account of why is the same silent
    # wrongness one step quieter.
    assert "Final Exam" in status["reason"]
    assert "not counted here" in status["reason"]
    # The row keeps its flag, which is what draws "It is final, use mine" --
    # blanking the mark must not take away the only way to make it count.
    flags = [r.get("provisional") for r in reported["component_rows"]
             if r.get("name") == "Final Exam"]
    assert flags == [True]


def test_a_course_whose_only_mark_is_waiting_reports_no_figure(client, student):
    """When every marked component is waiting on the LMS there is nothing
    posted to report, and the figure must not quietly become the typed one.
    `completed_weight` is what decides whether there is anything to say --
    `current_on_completed` is 0 and not None when nothing has been marked,
    so the figure alone cannot be asked."""
    policy(student, marks=(("Labs", 88.0),))
    synced(student, "Labs", points=0.0, out_of=100.0, released=None)

    with nexora.app.app_context():
        result, _error = nexora._compute_official_result(student, COURSE)
        reported, waiting = nexora._result_as_reported(student, COURSE, result)

    assert waiting == ["Labs"]
    # Not the 88 the student typed, and not a figure of any kind.
    assert reported["completed_weight"] == 0
    # ...and no verdict is invented over it either.
    status = nexora._course_status(reported, "", waiting)
    assert status is None or status["state"] == "unknown"


def test_the_what_if_screen_is_not_filtered(client, student):
    """A hypothetical is the one place a typed mark SHOULD count -- it is the
    question being asked. The exclusion belongs at the reporting layer, so
    `_hypothetical_rows` and the what-if route never come through it."""
    import inspect
    src = inspect.getsource(nexora._hypothetical_rows)
    assert "_result_as_reported" not in src
    assert "_posted_result_for_status" not in src


# --------------------------------------------------------------------------
# 2. a requirement already met is not a requirement
# --------------------------------------------------------------------------

def test_the_need_line_is_hidden_once_there_is_a_final_result():
    """"PASS 90.00%" and "You need 27% on the final exam" on one screen. The
    second sentence is about a mark that has already been counted."""
    page = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "templates", "course_workspace.html")
    with open(page, encoding="utf-8") as handle:
        text = handle.read()
    body = text.split("function needSentence", 1)[1].split("function ", 1)[0]
    assert "official_grade" in body, "needSentence must check for a final result"
    # And the line itself is hidden, not merely emptied, so no stray label is
    # left behind it.
    paint = text.split("function paintReread", 1)[1].split("\n  function ", 1)[0]
    assert "needLine" in paint and "official_grade" in paint


# --------------------------------------------------------------------------
# 3. the outline's drop rules reach the conflict check
# --------------------------------------------------------------------------

DROP_SCHEME = [{"name": "Assignments", "weight": 40, "category": "assignment"},
               {"name": "Final Exam", "weight": 60, "category": "exam"}]
DROP_RULE = {"type": "drop_lowest", "drop": 1, "output_component": "Assignments",
             "components": ["Assignment 1", "Assignment 2", "Assignment 3"]}


def test_the_outlines_drop_rule_is_read_as_a_drop(client, student):
    """**A selection rule nothing else claims is this component's own drop
    rule.** Its members are not components on the sheet, so
    `_virtual_components` discards it -- which is exactly how we know it is
    not already being applied somewhere else."""
    analysis = {"selection_rules": [DROP_RULE]}
    with nexora.app.app_context():
        drops = nexora._outline_drop_counts(
            analysis, [c["name"] for c in DROP_SCHEME])
    assert drops == {nexora._grade_key("Assignments"): 1}


def test_a_rule_choosing_between_real_components_is_not_a_drop(client, student):
    """Where the members ARE components on the sheet the rule is choosing
    between them, `_virtual_components` owns it, and reading it here as well
    would drop a mark twice."""
    analysis = {"selection_rules": [
        {"type": "drop_lowest", "drop": 1, "output_component": "Best Two",
         "components": ["Midterm", "Final Exam"]}]}
    names = [c["name"] for c in SCHEME] + ["Best Two"]
    with nexora.app.app_context():
        assert nexora._outline_drop_counts(analysis, names) == {}


def test_the_conflict_check_drops_before_it_compares(client, student):
    """Six assignments, the lowest dropped by the outline: Brightspace's own
    average reads 97.5% and the student's figure is 100%, and they are the
    same answer. `_lms_component_view` is the figure the conflict box prints
    and compares against, so the drop has to reach it there."""
    marks = [("Assignment %d" % n, 100.0) for n in range(1, 6)] + [("Assignment 6", 85.0)]
    rule = dict(DROP_RULE, components=[n for n, _ in marks])
    policy(student, marks=(("Assignments", 100.0),), scheme=DROP_SCHEME,
           analysis_extra={"selection_rules": [rule]})
    for name, points in marks:
        synced(student, name, points=points, out_of=100.0,
               mapped="Assignments", item="bs:" + name, weight=40.0 / 6)

    with nexora.app.app_context():
        rows = nexora.SyncedGrade.query.filter_by(
            user_id=student, course_full=COURSE).all()
        groups = {nexora._grade_key("Assignments"): rows}
        catalogue, analysis = nexora._component_catalogue(student, COURSE)
        drops = nexora._outline_drop_counts(
            analysis, [c["name"] for c in catalogue])
        theirs = nexora._lms_component_view(groups, "Assignments", drops)
        raw = nexora._lms_component_view(groups, "Assignments")

    # With the outline's rule applied, the gradebook agrees with the student.
    assert theirs["percent"] == 100.0
    # And without it, it does not -- which is the difference the student was
    # being asked to resolve, so this case cannot pass either way.
    assert raw["percent"] == 97.5


# --------------------------------------------------------------------------
# 5. zero is a price, not a gap
# --------------------------------------------------------------------------

class _Row(object):
    def __init__(self, name, weight, category=""):
        self.name = name
        self.course_weight = weight
        self.category_name = category


def test_an_item_the_course_prices_at_zero_is_never_put_to_the_student():
    """0 and "no weight" are opposite facts. None is "Nexora could not work
    out what this is worth" -- the ECOR1034B finding, and a reason to ASK. 0
    is the course saying it cannot move the grade by any amount."""
    book = [_Row("Final Exam", 100.0), _Row("Pre-course Quiz", 0.0)]
    weighted = nexora._gradebook_prices_anything(book)
    assert weighted is True
    assert nexora._item_is_weightless(book[1], weighted) is True
    assert nexora._item_must_be_placed(book[1], weighted) is False
    # And an unknown weight is NOT a light one: the other direction of the
    # same guess.
    assert nexora._item_is_weightless(_Row("Class Activity", None), weighted) is False


def test_a_points_only_gradebook_states_no_zero_at_all():
    """The precondition, and the whole of what makes the rule safe. Every
    item in a points-based book reads 0, so a bare zero there is a format and
    not a price -- reading it as "worth nothing" would drop the lot."""
    book = [_Row("Final Exam", 0.0), _Row("Survey", 0.0)]
    weighted = nexora._gradebook_prices_anything(book)
    assert weighted is False
    assert nexora._item_is_weightless(book[1], weighted) is False
    # The default is the safe one, so a caller that forgets to ask the
    # question gets the behaviour Nexora had before the rule existed.
    assert nexora._item_is_weightless(book[1]) is False


def test_a_zero_weight_item_is_not_listed_as_uncovered(client, student):
    """End to end, through the list the Grades tab actually reads."""
    policy(student, marks=(("Final Exam", 70.0),),
           scheme=[{"name": "Final Exam", "weight": 100, "category": "exam"}])
    synced(student, "Final Exam", points=70.0, out_of=100.0, weight=100.0)
    synced(student, "Pre-course Quiz", points=10.0, out_of=10.0, weight=0.0,
           mapped="", item="bs:pre")

    with nexora.app.app_context():
        rows = nexora.SyncedGrade.query.filter_by(
            user_id=student, course_full=COURSE, name="Pre-course Quiz").all()
        for row in rows:
            row.mapped_to = ""
        nexora.db.session.commit()
        uncovered = nexora._uncovered_gradebook_items(student, COURSE)

    assert [u["name"] for u in uncovered] == []


# --------------------------------------------------------------------------
# 6. the confirm gate holds wherever the button is
# --------------------------------------------------------------------------

BAD_NAME = [{"name": "out of 12)", "weight": 40, "category": "quiz"},
            {"name": "Final Exam", "weight": 60, "category": "exam"}]


def test_the_preview_says_what_confirm_will_refuse(client, student):
    """`/outline/confirm` answers 409 for a name Nexora cannot read. The
    calculator offered the button anyway and handed back the error, because
    the gate lived where it was written down instead of wherever a student
    can press. One server fact, read fresh: the saved policies carrying
    "out of 12)" predate the check and carry no flag."""
    policy(student, marks=(), scheme=BAD_NAME, confirmed=False)
    with nexora.app.app_context():
        preview = nexora._policy_preview(student, COURSE)
    assert preview is not None
    assert preview["needs_reread"] is True
    assert "out of 12)" in preview["reread_sentence"]


def test_a_readable_policy_still_offers_the_button(client, student):
    """The gate must not close on every unconfirmed course."""
    policy(student, marks=(), confirmed=False)
    with nexora.app.app_context():
        preview = nexora._policy_preview(student, COURSE)
    assert preview is not None
    assert preview["needs_reread"] is False
    assert preview["reread_sentence"] == ""


def test_the_unreadable_warning_is_printed_once(client, student):
    """`_flag_unreadable_component_names` files the sentence as an ambiguity
    AND the card prints it as its own block with the re-read beside it, so
    the card said one thing twice in two voices. Filtered by the sentence
    itself, never by words in it."""
    analysis = {"ambiguities": [{"topic": "Component name",
                                 "description": "placeholder"},
                                {"topic": "Weights", "description": "They sum to 90%."}],
                "components": BAD_NAME, "input_components": BAD_NAME}
    with nexora.app.app_context():
        nexora._flag_unreadable_component_names(analysis)
        full = nexora._ambiguity_lines(analysis)
        card = nexora._ambiguity_lines(analysis, skip_unreadable=True)

    sentence = nexora._unreadable_names_sentence(
        nexora._unreadable_component_names(analysis))
    assert any(sentence in line for line in full), "the record keeps every line"
    assert not any(sentence in line for line in card), "the card does not repeat it"
    # And nothing else is lost.
    assert len(card) == len(full) - 1
    assert any("90%" in line for line in card)


def test_the_card_does_not_repeat_the_sentence_the_figure_already_printed():
    """Three places on one screen printed it: the preview line (in place of
    the figure, which is `previewLine`'s job), the stop block, and the
    collapsed record. The record is right; the card said it twice."""
    page = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "templates", "course_workspace.html")
    with open(page, encoding="utf-8") as handle:
        text = handle.read()
    # The last occurrence is the markup; the first is the CSS rule for it.
    stop = text.rsplit("pp-amb-stop", 1)[1].split("{% endif %}", 1)[0]
    assert "ppRereadBtn" in stop, "the way out stays"
    assert "unreadable_names_sentence" not in stop


def test_an_unconfirmed_course_does_not_sit_on_a_spinner():
    """The engine refuses an unconfirmed policy, so nothing ever came back to
    replace "Working out what you need…" and the line stayed on screen for as
    long as the page was open."""
    page = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "templates", "course_workspace.html")
    with open(page, encoding="utf-8") as handle:
        text = handle.read()
    body = text.split("function unconfirmedNote", 1)[1].split("\n  async function", 1)[0]
    assert "needLine" in body and "hidden=true" in body


def test_a_formality_is_not_put_to_the_student_as_a_question():
    """The panel keeps the row -- it is the audit of what arrived, and hiding
    a mark is the other failure -- but "tell Nexora where this goes" is not
    asked about a 0% pre-course quiz."""
    page = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "templates", "course_workspace.html")
    with open(page, encoding="utf-8") as handle:
        text = handle.read()
    body = text.split("function paintUnplaced", 1)[1].split("\n  function ", 1)[0]
    assert "!x.formality" in body


def test_the_banner_does_not_point_at_a_card_that_is_below_it():
    """"Confirm the grading policy above" was printed inside the grade panel,
    which sits above the card it was pointing at."""
    page = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "templates", "course_workspace.html")
    with open(page, encoding="utf-8") as handle:
        body = handle.read().split("function unconfirmedNote", 1)[1].split("\n", 1)[0]
    assert "above" not in body


# --------------------------------------------------------------------------
# 7. a feed address is a credential
# --------------------------------------------------------------------------

def test_the_feed_link_is_not_printed_in_clear_text(client):
    """The token in that address opens the student's whole Brightspace
    calendar to anyone holding it. It was rendered as plain text on a page
    people open in libraries and lectures."""
    page = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "templates", "connect_brightspace.html")
    with open(page, encoding="utf-8") as handle:
        text = handle.read()
    field = [line for line in text.splitlines() if 'id="feed_url"' in line]
    assert field, "the field must still be there"
    assert all('type="password"' in line for line in field), field
    # Masked, not hidden: there is a deliberate way to read it back.
    assert 'id="revealFeed"' in text


# --------------------------------------------------------------------------
# 8. a course that does not exist
# --------------------------------------------------------------------------

def test_an_unknown_course_is_not_a_workspace(client):
    """It rendered in full: empty tabs, live buttons, and an outline intake
    that would have written a grading policy for a mistyped code."""
    user_id, email = _signup(client, "ghost")
    client.post("/login", data={"email": email, "password": PASSWORD})

    res = client.get("/course/NOSUCH9999A")
    assert res.status_code == 404
    assert b"has nothing under" in res.data


def test_visiting_an_unknown_course_writes_nothing(client):
    """A 404 that creates a row is a 404 that lies. Counted per table and
    committed in the same session, because the test client tears its own
    session down with a rollback."""
    user_id, email = _signup(client, "ghost2")
    client.post("/login", data={"email": email, "password": PASSWORD})

    models = (nexora.SyncedCourse, nexora.CourseContent, nexora.GradeEntry,
              nexora.SyncedGrade, nexora.CourseOutlineProfile, nexora.Task,
              nexora.AnalysisJob)
    with nexora.app.app_context():
        before = [m.query.count() for m in models]

    assert client.get("/course/NOSUCH9999A").status_code == 404
    assert client.get("/course/ANOTHER0000B?tab=grades").status_code == 404

    with nexora.app.app_context():
        nexora.db.session.commit()
        after = [m.query.count() for m in models]
    assert before == after


def test_a_course_with_only_an_outline_still_opens(client):
    """Not "is there a SyncedCourse": a course exists for a student who
    uploaded an outline and never synced, and 404ing on those would delete
    real work from under them."""
    user_id, email = _signup(client, "outline")
    policy(user_id, marks=(), course="PAPER1001A")
    client.post("/login", data={"email": email, "password": PASSWORD})

    assert client.get("/course/PAPER1001A").status_code == 200


def test_a_course_whose_marks_arrived_first_still_opens(client):
    """`/api/sync/grades` can land before the course list does, and marks on
    file are the course existing as surely as anything else."""
    user_id, email = _signup(client, "marksfirst")
    synced(user_id, "Quiz 1", points=7.0, out_of=10.0, course="EARLY1001A")
    client.post("/login", data={"email": email, "password": PASSWORD})

    assert client.get("/course/EARLY1001A").status_code == 200


# --------------------------------------------------------------------------
# 8b. one student never sees another's anything
# --------------------------------------------------------------------------

def test_a_second_account_cannot_reach_the_first_ones_course(client):
    """Two real accounts, one course, every door tried. Scoping that is right
    in nine routes and wrong in the tenth is not scoping."""
    owner, owner_email = _signup(client, "owner")
    policy(owner, marks=(("Labs", 77.0),), course="PRIV2001A")
    synced(owner, "Labs", points=77.0, out_of=100.0, course="PRIV2001A")
    with nexora.app.app_context():
        nexora.db.session.add(nexora.CourseContent(
            id=uuid4().hex, user_id=owner, course_full="PRIV2001A",
            title="Owner lecture notes", content_type="lecture",
            source_uid="priv:1", content_text="secret"))
        nexora.db.session.commit()

    intruder, intruder_email = _signup(client, "intruder")
    client.post("/login", data={"email": intruder_email, "password": PASSWORD})

    # The workspace itself.
    res = client.get("/course/PRIV2001A")
    assert res.status_code == 404
    assert b"Owner lecture notes" not in res.data

    # The engine, asked directly for the other account's course.
    with nexora.app.app_context():
        result, error = nexora._compute_official_result(intruder, "PRIV2001A")
    assert error or not (result or {}).get("component_rows")

    # Every JSON route that takes a course in the path.
    for path in ("/api/course/PRIV2001A/grade-outcomes",
                 "/api/course/PRIV2001A/synced-grades"):
        res = client.get(path)
        assert res.status_code != 200 or b"77" not in res.data, path


def test_a_feed_address_only_ever_answers_for_its_own_account(client):
    """The address IS the credential, so the one thing it must never do is
    answer for somebody else. Both accounts have a deadline; each feed
    carries exactly one of them."""
    owner, _owner_email = _signup(client, "feedowner")
    intruder, intruder_email = _signup(client, "feedother")
    with nexora.app.app_context():
        for user_id, code in ((owner, "FEED1001A"), (intruder, "FEED2002B")):
            row = nexora.db.session.get(nexora.User, user_id)
            row.calendar_token = "tok-" + uuid4().hex[:16]
            nexora.db.session.add(nexora.Task(
                id=uuid4().hex, user_id=user_id, group_id=uuid4().hex,
                course_full=code, title="%s essay" % code,
                due_raw=nexora._today_for_request().isoformat(),
                kind="due", is_deadline=True))
        nexora.db.session.commit()
        tokens = {u: (nexora.db.session.get(nexora.User, u).calendar_token or "")
                  for u in (owner, intruder)}

    # Signed OUT: the token is the whole credential, and that is the point.
    client.post("/logout")
    res = client.get("/calendar/feed/%s.ics" % tokens[intruder])
    assert res.status_code == 200
    assert b"FEED2002B" in res.data
    assert b"FEED1001A" not in res.data

    # And an address nobody minted answers for nobody.
    assert client.get(
        "/calendar/feed/tok-not-a-real-token-at-all.ics").status_code == 404


# --------------------------------------------------------------------------
# 9. feedback reaches a human
# --------------------------------------------------------------------------

def test_feedback_is_saved_and_emailed(client, monkeypatch):
    """It was saved and never sent, on both paths, while the page said "Your
    feedback was sent"."""
    sent = []
    monkeypatch.setattr(nexora, "email_is_configured", lambda: True)
    monkeypatch.setattr(nexora, "send_email",
                        lambda to, subject, body: sent.append((to, subject, body)) or True)

    user_id, email = _signup(client, "fb")
    client.post("/login", data={"email": email, "password": PASSWORD})
    res = client.post("/feedback", data={"message": "The grade is wrong"})
    assert res.status_code == 200

    with nexora.app.app_context():
        rows = nexora.Feedback.query.filter_by(user_id=user_id).all()
    assert len(rows) == 1

    assert len(sent) == 1
    to, subject, body = sent[0]
    assert to == (nexora.SUPPORT_EMAIL or nexora.ADMIN_EMAIL)
    assert "The grade is wrong" in body
    # Everything a human needs to act on it.
    assert str(user_id) in body
    assert str(rows[0].created_at) in body


def test_a_failed_send_never_loses_the_feedback(client, monkeypatch):
    """The row is committed before the message goes out, so a mail server
    that is down, slow or misconfigured cannot cost a student their report --
    and the student is not shown an error about Nexora's own SMTP."""
    def _boom(*_args, **_kwargs):
        raise RuntimeError("smtp: 535 authentication failed")

    monkeypatch.setattr(nexora, "email_is_configured", lambda: True)
    monkeypatch.setattr(nexora, "send_email", _boom)

    user_id, email = _signup(client, "fbfail")
    client.post("/login", data={"email": email, "password": PASSWORD})
    res = client.post("/feedback", data={"message": "Still has to be kept"})

    assert res.status_code == 200
    assert b"Thanks" in res.data
    assert b"535" not in res.data
    with nexora.app.app_context():
        rows = nexora.Feedback.query.filter_by(user_id=user_id).all()
    assert [r.message for r in rows] == ["Still has to be kept"]


def test_a_grade_report_is_emailed_too(client, monkeypatch):
    """"Report a mistake" is the one under every grade, and it is the one
    that matters most."""
    sent = []
    monkeypatch.setattr(nexora, "email_is_configured", lambda: True)
    monkeypatch.setattr(nexora, "send_email",
                        lambda to, subject, body: sent.append((to, subject, body)) or True)

    user_id, email = _signup(client, "fbgrade")
    policy(user_id, marks=(("Labs", 80.0),))
    client.post("/login", data={"email": email, "password": PASSWORD})
    res = client.post("/api/grades/report",
                      json={"course": COURSE, "message": "Labs should be 90"})
    assert res.status_code == 200

    assert len(sent) == 1
    _to, subject, body = sent[0]
    assert COURSE in subject or COURSE in body
    assert "Labs should be 90" in body


def test_nothing_is_claimed_when_there_is_no_smtp(client, monkeypatch):
    """With nothing configured nothing is attempted -- the reminders rule --
    and the row is still saved, which is the whole point."""
    monkeypatch.setattr(nexora, "email_is_configured", lambda: False)
    monkeypatch.setattr(nexora, "send_email", lambda *a, **k: pytest.fail(
        "nothing may be attempted with no SMTP"))

    user_id, email = _signup(client, "fbnosmtp")
    client.post("/login", data={"email": email, "password": PASSWORD})
    assert client.post("/feedback", data={"message": "kept anyway"}).status_code == 200
    with nexora.app.app_context():
        assert nexora.Feedback.query.filter_by(user_id=user_id).count() == 1
