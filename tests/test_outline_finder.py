"""The outline finder: which document is this course's outline.

Five places asked that question and answered it differently, and two of them
-- Ask-the-outline and the planner's course brief -- matched on
`content_type` alone, which is the EXTENSION's answer from scrape time. So a
student who picked their outline by hand could have it analysed and then not
be able to ask it a question: Ask found no text and answered from the saved
numbers with no document behind it.

What these tests pin is the shape of the decision, never a score:

- a title that can only be naming the outline is trusted on its own
- a title that merely suggests it has to be corroborated by the contents
- nothing that is ABOUT one assessment is ever the outline
- the list is ORDERED, because the page reads the first entry
- `confident` separates offering a document from reading one
- an analysis nobody asked for never deletes a mark somebody typed
"""

import os
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as nexora  # noqa: E402

PASSWORD = "correct-horse-battery"

GRADING_BODY = """
COURSE OUTLINE -- ELEC 2501
Instructor: Dr. A. Patel.  Office hours: Tuesdays 10:00-11:30, ME 4158.
Prerequisite: ELEC 2501 or equivalent. Academic integrity applies.
Evaluation:
Assignments 20%
Midterm Examination 30%
Final Examination 50%
Late penalty: 10% per day.
"""

LAB_BODY = """
LAB 3 -- Operational Amplifiers. Bring your own breadboard.
Build the circuit in figure 2 and record the gain at each frequency.
Your report is due one week after the session. Late reports are not accepted.
"""


class Row(object):
    """A content row's duck type, for the scoring tests that need no database."""

    def __init__(self, title, kind="page", body=""):
        self.title = title
        self.content_type = kind
        self.content_text = body
        self.source_uid = "uid:" + title


@pytest.fixture()
def student(client):
    """A signed-in account. `/signup` logs the client in, so the same client
    then speaks for this student."""
    email = f"of{uuid4().hex[:6]}@carleton.ca"
    client.post("/signup", data={"name": "S", "email": email, "password": PASSWORD})
    with nexora.app.app_context():
        return nexora.User.query.filter_by(email=email).first().id


def content(user_id, course, title, kind="page", body="", uid=None):
    with nexora.app.app_context():
        nexora.db.session.add(nexora.CourseContent(
            id=uuid4().hex, user_id=user_id, course_full=course,
            source_uid=uid or ("uid:" + title), title=title, content_type=kind,
            content_text=body, module_name="", source_url=""))
        nexora.db.session.commit()


def profile(user_id, course, source_uid, title=""):
    with nexora.app.app_context():
        nexora.db.session.add(nexora.CourseOutlineProfile(
            id=uuid4().hex, user_id=user_id, course_full=course,
            source_uid=source_uid, outline_title=title, grading_json="{}"))
        nexora.db.session.commit()


def mark(user_id, course, name, score, weight=30, max_score=100):
    with nexora.app.app_context():
        nexora.db.session.add(nexora.GradeEntry(
            id=uuid4().hex, user_id=user_id, course_full=course, name=name,
            weight=weight, score=score, max_score=max_score))
        nexora.db.session.commit()


def marks(user_id, course):
    with nexora.app.app_context():
        return [(g.name, g.score) for g in nexora.GradeEntry.query.filter_by(
            user_id=user_id, course_full=course).all()]


# --------------------------------------------------------------------------
# the signal
# --------------------------------------------------------------------------

@pytest.mark.parametrize("title", [
    "Course Outline",
    "ECOR 1032 Course Outline",
    "Syllabus",
    "Course Syllabus Winter 2026",
    "Course Information",
    "Green Sheet",
    "Grading Scheme",
    "BIOL 1103 Course Policies",
])
def test_a_title_that_names_the_outline_is_trusted_on_its_own(title):
    """No body at all. A strong title is the document saying what it is, and a
    row whose text Brightspace has not handed over yet still has to be
    offerable -- that is the normal first state."""
    score, confident, _why = nexora._outline_candidate_score(Row(title))
    assert score > 0
    assert confident is True


@pytest.mark.parametrize("title", [
    "ELEC 2501 Outline.pdf",
    "Outline",
    "First Day Handout",
    "About this course",
])
def test_a_title_that_only_suggests_the_outline_needs_the_contents_to_agree(title):
    """"Essay outline template" is a real course file. The word alone cannot be
    enough, so these are confident only once the body proves it."""
    bare = nexora._outline_candidate_score(Row(title))
    with_body = nexora._outline_candidate_score(Row(title, body=GRADING_BODY))
    assert bare[0] > 0, "still worth offering"
    assert bare[1] is False, "but not worth reading unasked"
    assert with_body[1] is True
    assert with_body[0] > bare[0]


@pytest.mark.parametrize("title", [
    "Essay outline template",
    "Assignment 1: outline of your term paper",
    "Outline quiz",
    "Lab 3 manual",
])
def test_a_document_about_one_assessment_is_never_the_outline(title):
    score, confident, _why = nexora._outline_candidate_score(Row(title, body=LAB_BODY))
    assert score == 0
    assert confident is False


@pytest.mark.parametrize("title", [
    "01 SLIDES", "Lecture 4", "Piazza", "Welcome!", "Grades FAQ",
    "Thermodynamics.pptx", "Module 3 Discussion Board", "data.csv",
    "Lecture 3 Recording.mp4", "Java Install Guide",
])
def test_ordinary_course_material_is_not_a_candidate(title):
    """Titles from a real account. The cost of a false positive is an analysis
    of the wrong document, so the ordinary contents of a course score nothing."""
    assert nexora._outline_candidate_score(Row(title, kind="lecture"))[0] == 0


def test_the_academic_integrity_page_quotes_the_outline_and_is_not_it():
    """Body hints alone must never qualify a row. The integrity page, the
    office-hours page and the deferred-exam policy all read like an outline
    because they quote one."""
    body = ("Academic Integrity Policy. Plagiarism is a serious offence. "
            "Office hours are listed on the course outline. Instructor "
            "approval is required. See the undergraduate calendar. "
            "Prerequisite rules are unaffected.")
    assert nexora._outline_candidate_score(Row("Academic Integrity Policy", body=body))[0] == 0


# ------------------------------------------- an announcement is not a document

# A real notice: it restates the whole scheme, and it is still not the outline.
# Everything that would qualify a row is in here on purpose -- four weights
# adding to 100, office hours, the integrity policy, a late penalty.
NOTICE_BODY = """
Following the cancellation of Test 3, here is the full updated grading
scheme for the remainder of the term, as discussed in lecture.

Assignments ............ 20%
Laboratory work ........ 15%
Midterm Test ........... 25%
Final Examination ...... 40%

Students must obtain at least 50% on the final examination to pass. Office
hours remain Wednesday 2-4pm. The academic integrity policy applies to all
submitted work and the late penalty is 10% per day. Prerequisite waivers go
through the department. Learning outcomes and the required text are unchanged.
"""


@pytest.mark.parametrize("title", [
    "Test 3 cancelled",            # named after its news, as notices are
    "Updated grading information",
    "Test 4 is this week",
    "Course outline posted",       # names the outline and is still not it
])
@pytest.mark.parametrize("kind", ["announcement", "news"])
def test_an_announcement_is_never_the_outline(title, kind):
    """Found by probing the scorer, not by reading it.

    "Test 3 cancelled" scored 56 and came back CONFIDENT, so the workspace
    would have read it unasked and written a grading policy out of a notice.
    A notice states what CHANGED; the outline states the rest, so treating one
    as the whole scheme silently drops every component it did not mention.

    `/outline/amend` is the route for this text and it applies the change ON
    TOP of the outline, which is the correct reading.
    """
    score, confident, _why = nexora._outline_candidate_score(
        Row(title, kind=kind, body=NOTICE_BODY))
    assert score == 0
    assert confident is False


def test_the_exclusion_is_on_the_kind_and_not_on_the_words():
    """The title is exactly what cannot be relied on here: a notice is named
    after its news. The same body under a document kind is a candidate, so the
    rule is about what the LMS says the row IS."""
    assert nexora._outline_candidate_score(
        Row("Course Outline", kind="outline", body=NOTICE_BODY))[0] > 0
    assert nexora._outline_candidate_score(
        Row("Course Outline", kind="announcement", body=NOTICE_BODY))[0] == 0


def test_an_announcement_never_reaches_the_candidate_list(student):
    """The list is what the page renders and what the analyze route falls back
    on, so the exclusion has to hold there and not only in the scorer."""
    user_id = student
    course = "SYSC2100A"
    content(user_id, course, "Test 3 cancelled", kind="announcement",
            body=NOTICE_BODY)
    content(user_id, course, "Course Outline", kind="outline", body=GRADING_BODY)
    titles = [c["row"].title
              for c in nexora._outline_candidates(user_id, course)]
    assert "Course Outline" in titles
    assert "Test 3 cancelled" not in titles


def test_an_addendum_is_a_candidate_but_never_the_leading_one():
    """It is an addition TO the outline -- the amendment route exists for this
    text -- so losing it is wrong and leading with it is worse: the scheme
    would be built from the correction alone."""
    outline = nexora._outline_candidate_score(Row("Course Outline", body=GRADING_BODY))
    addendum = nexora._outline_candidate_score(
        Row("Course Outline Addendum", body=GRADING_BODY))
    assert addendum[0] > 0
    assert addendum[0] < outline[0]


# --------------------------------------------------------------------------
# the order, which is the half the page depends on
# --------------------------------------------------------------------------

def test_the_candidates_come_back_best_first(client, student):
    """The workspace analyses the FIRST candidate that has text. Left unordered
    that was whichever row the query happened to yield -- the
    `_newest_offering_per_code` bug one screen over."""
    content(student, "ELEC2501", "Week 2 reading outline", body=LAB_BODY)
    content(student, "ELEC2501", "ELEC 2501 Outline.pdf", kind="resource",
            body=GRADING_BODY)
    content(student, "ELEC2501", "ELEC 2501 Course Outline", kind="outline",
            body=GRADING_BODY)

    with nexora.app.app_context():
        picks = nexora._outline_candidates(student, "ELEC2501")
        titles = [c["row"].title for c in picks]
        row, confident = nexora._best_outline_row(student, "ELEC2501")
        assert titles[0] == "ELEC 2501 Course Outline"
        assert row.title == "ELEC 2501 Course Outline"
        assert confident is True


def test_a_row_with_no_text_yet_is_still_offered(client, student):
    """A detected outline Brightspace has not handed over is the normal first
    state. The analyze route answers `needs_content` for it and the extension
    fetches it, so handing back nothing would stall that."""
    content(student, "CHEM1101", "CHEM 1101 Course Outline", kind="outline", body="")
    with nexora.app.app_context():
        row, _confident = nexora._best_outline_row(student, "CHEM1101")
        assert row is not None
        assert row.title == "CHEM 1101 Course Outline"


def test_a_course_with_no_outline_anywhere_answers_nothing(client, student):
    content(student, "MATH1004", "Lecture 1", kind="lecture",
            body="Limits and continuity. Nothing about marks here.")
    with nexora.app.app_context():
        assert nexora._outline_candidates(student, "MATH1004") == []
        assert nexora._best_outline_row(student, "MATH1004") == (None, False)


# --------------------------------------------------------------------------
# one resolver, so the document read is the document analysed
# --------------------------------------------------------------------------

def test_the_row_the_profile_was_built_from_wins(client, student):
    """`profile.source_uid` records a DECISION -- the student picked that file,
    or confirmed the analysis of it -- and a decision outranks a guess."""
    content(student, "SYSC2004", "Course Outline", kind="outline", body=GRADING_BODY)
    content(student, "SYSC2004", "Syllabus (corrected)", kind="resource",
            body=GRADING_BODY, uid="uid:picked")
    profile(student, "SYSC2004", "uid:picked", "Syllabus (corrected)")

    with nexora.app.app_context():
        assert nexora._outline_row_for(student, "SYSC2004").source_uid == "uid:picked"


def test_a_profile_pointing_at_a_row_that_is_gone_falls_back(client, student):
    """`_import_content` deletes a course's rows and re-imports them, so a
    recorded uid can stop existing. Returning None there would silently empty
    Ask-the-outline."""
    content(student, "SYSC2004", "Course Outline", kind="outline", body=GRADING_BODY)
    profile(student, "SYSC2004", "uid:deleted-by-a-sync", "gone")

    with nexora.app.app_context():
        row = nexora._outline_row_for(student, "SYSC2004")
        assert row is not None
        assert row.title == "Course Outline"


def test_ask_the_outline_reads_a_document_the_extension_never_typed(client, student):
    """The failure this fixes. The outline is a `resource` as far as the
    extension is concerned, so Ask found no text and answered from the saved
    numbers with no document behind it -- which is exactly what
    `_verify_quote_in_source` exists to prevent."""
    content(student, "ELEC2501", "ELEC 2501 Outline.pdf", kind="resource",
            body=GRADING_BODY)
    with nexora.app.app_context():
        row = nexora._outline_row_for(student, "ELEC2501")
        assert row is not None
        assert "Final Examination 50%" in row.content_text


# --------------------------------------------------------------------------
# the route
# --------------------------------------------------------------------------

def test_the_route_reads_the_best_candidate_and_names_it(client, student):
    """A scheme read out of the wrong file looks exactly as authoritative as
    one read out of the right file, so the answer has to say which it was."""
    content(student, "ELEC2501", "ELEC 2501 Outline.pdf", kind="resource",
            body=GRADING_BODY)

    res = client.post("/api/course/ELEC2501/outline/analyze", json={})
    assert res.status_code == 200, res.get_data(as_text=True)
    body = res.get_json()
    assert body["source_guessed"] is True
    assert body["source_title"] == "ELEC 2501 Outline.pdf"


def test_a_document_the_student_named_is_never_second_guessed(client, student):
    content(student, "ELEC2501", "Course Outline", kind="outline", body=GRADING_BODY)
    content(student, "ELEC2501", "Syllabus", kind="resource", body=GRADING_BODY,
            uid="uid:chosen")

    res = client.post("/api/course/ELEC2501/outline/analyze",
                      json={"source_uid": "uid:chosen"})
    assert res.status_code == 200, res.get_data(as_text=True)
    body = res.get_json()
    assert body["source_guessed"] is False
    assert body["source_title"] == "Syllabus"


def test_the_404_says_what_to_do_instead_of_describing_nexoras_state(client, student):
    content(student, "MATH1004", "Lecture 1", kind="lecture", body="Limits.")
    res = client.post("/api/course/MATH1004/outline/analyze", json={})
    assert res.status_code == 404
    message = res.get_json()["error"].lower()
    assert "upload" in message or "paste" in message


# --------------------------------------------------------------------------
# never overwrite a score the student entered manually without asking
# --------------------------------------------------------------------------

def test_an_unasked_analysis_does_not_delete_entered_marks(client, student):
    """The route's last act is to delete every GradeEntry for the course --
    right for an analysis someone PRESSED, and not something to do unprompted
    to marks that exist nowhere else. Measured before the guard: one
    hand-entered Midterm 27/30 was removed."""
    content(student, "ELEC2501", "Course Outline", kind="outline", body=GRADING_BODY)
    mark(student, "ELEC2501", "Midterm", 27, weight=30, max_score=30)

    res = client.post("/api/course/ELEC2501/outline/analyze", json={"auto": True})
    assert res.status_code == 409
    assert res.get_json()["skipped"] == "entered_marks"
    assert marks(student, "ELEC2501") == [("Midterm", 27.0)]


def test_an_analysis_the_student_asked_for_still_replaces_the_calculator(client, student):
    """The guard is about being UNASKED, not about the delete. A new outline
    replacing the old scheme is what pressing Analyze means."""
    content(student, "ELEC2501", "Course Outline", kind="outline", body=GRADING_BODY)
    mark(student, "ELEC2501", "Old guess", 5, weight=10, max_score=10)

    res = client.post("/api/course/ELEC2501/outline/analyze", json={})
    assert res.status_code == 200, res.get_data(as_text=True)
    assert "Old guess" not in {name for name, _score in marks(student, "ELEC2501")}


def test_an_unasked_analysis_runs_when_there_is_nothing_to_lose(client, student):
    """An unscored row is the assessment list, not a mark. Refusing on those
    would stop a detected outline being read at all for every student who has
    one."""
    content(student, "ELEC2501", "Course Outline", kind="outline", body=GRADING_BODY)
    mark(student, "ELEC2501", "Midterm", None, weight=30)

    res = client.post("/api/course/ELEC2501/outline/analyze", json={"auto": True})
    assert res.status_code == 200, res.get_data(as_text=True)


# --------------------------------------------------------------------------
# Gemini confirms the document, and may only choose from the server's list
#
# The regexes are good at "this title names an outline" and bad at telling two
# plausible documents apart. That second question is the one a model answers
# well, so it is asked that and nothing else -- never what the weights are,
# which is the pipeline's job.
# --------------------------------------------------------------------------

# Two documents that both carry a readable scheme and neither of whose titles
# says what it is: scored, NOT confident, and both analysable. That last part
# matters -- a body the deterministic parser cannot read would 503 before the
# confirmation could be observed at all.
HANDOUT_A = """
Evaluation for this course.
Assignments 20%
Midterm Examination 30%
Final Examination 50%
Everything must be handed in through the folder before the stated time.
Keep a copy of all your work until the end of the term.
"""

HANDOUT_B = """
Evaluation for this course.
Quizzes 10%
Project 40%
Final Examination 50%
Everything must be handed in through the folder before the stated time.
Keep a copy of all your work until the end of the term.
"""


def confirmation_reply(reply, calls=None):
    """A `_gemini_json` stand-in that answers only the confirmation call.

    Discriminated on the confirmation prompt's own wording, because the
    analysis pipeline calls the same function -- replying to everything would
    hand the pipeline an answer shaped for a different question and test two
    things at once.
    """
    def call(system, user, *args, **kwargs):
        if '"pick"' in system:
            if calls is not None:
                calls.append(user)
            if isinstance(reply, Exception):
                raise reply
            return reply
        raise RuntimeError("Gemini is not configured")
    return call


def candidate_rows(titles_and_bodies):
    return [Row(title, "page", body) for title, body in titles_and_bodies]


def scored(rows):
    """`_outline_candidates`' own shape, built without a database."""
    out = []
    for row in rows:
        score, confident, why = nexora._outline_candidate_score(row)
        out.append({"row": row, "score": score, "confident": confident, "why": why})
    return out


def test_a_lone_candidate_is_still_asked_about(monkeypatch):
    """"It is the only thing here" is not evidence that it IS the outline.

    This is only ever reached when the deterministic finder was not confident,
    so the one document on offer is a row whose title merely suggests the
    outline and whose body did not parse as a scheme -- and an unasked
    analysis writes a grading policy out of it.
    """
    asked = []
    monkeypatch.setattr(nexora, "_gemini_json",
                        confirmation_reply({"pick": 1}, calls=asked))
    one = scored(candidate_rows([("Course Handout", HANDOUT_A)]))

    uid, _why = nexora._model_confirms_the_outline(one, "ELEC2501")
    assert uid == "uid:Course Handout"
    assert len(asked) == 1


def test_no_candidates_is_not_a_question(monkeypatch):
    asked = []
    monkeypatch.setattr(nexora, "_gemini_json",
                        confirmation_reply({"pick": 1}, calls=asked))

    assert nexora._model_confirms_the_outline([], "ELEC2501") == (None, "")
    assert asked == []


def test_the_model_picks_one_of_the_documents_it_was_given(monkeypatch):
    monkeypatch.setattr(nexora, "_gemini_json", confirmation_reply(
        {"pick": 2, "why": "it states the scheme for the whole course"}))
    two = scored(candidate_rows([("Course Handout", HANDOUT_A),
                                 ("Marking Document", HANDOUT_B)]))

    uid, why = nexora._model_confirms_the_outline(two, "ELEC2501")
    assert uid == "uid:Marking Document"
    assert "whole course" in why


def test_saying_it_cannot_tell_is_a_real_answer(monkeypatch):
    """A refusal has to come back as a refusal. Reading it as a pick would be
    the model deciding by accident, which is worse than not asking."""
    monkeypatch.setattr(nexora, "_gemini_json",
                        confirmation_reply({"pick": None, "why": "both are plausible"}))
    two = scored(candidate_rows([("Course Handout", HANDOUT_A),
                                 ("Marking Document", HANDOUT_B)]))

    assert nexora._model_confirms_the_outline(two, "ELEC2501")[0] is None


def test_a_model_that_cannot_be_reached_changes_nothing(monkeypatch):
    """No key, a 429, an overload, a malformed reply. The deterministic
    finder's answer stands, so a self-hosted install with no Gemini key
    behaves exactly as this did before the confirmation existed."""
    monkeypatch.setattr(nexora, "_gemini_json",
                        confirmation_reply(RuntimeError("429 quota")))
    two = scored(candidate_rows([("Course Handout", HANDOUT_A),
                                 ("Marking Document", HANDOUT_B)]))

    assert nexora._model_confirms_the_outline(two, "ELEC2501") == (None, "")


def test_a_reply_wrapped_in_a_list_is_unwrapped(monkeypatch):
    """flash-lite occasionally wraps its object in a one-element list -- the
    `_outline_amendment_edits` trap. Reading that as "no answer" is the one
    wrong answer that looks like the feature not working."""
    monkeypatch.setattr(nexora, "_gemini_json", confirmation_reply([{"pick": 1}]))
    two = scored(candidate_rows([("Course Handout", HANDOUT_A),
                                 ("Marking Document", HANDOUT_B)]))

    assert nexora._model_confirms_the_outline(two, "ELEC2501")[0] == "uid:Course Handout"


@pytest.mark.parametrize("pick", [0, 3, 99, -1, "the outline", "", {}, [1]])
def test_a_number_outside_the_list_is_refused(monkeypatch, pick):
    """The model may only ever choose from the list the SERVER built. An index
    it invented must not become the document a grading policy is written
    from -- the `_resolve_known_course` rule."""
    monkeypatch.setattr(nexora, "_gemini_json", confirmation_reply({"pick": pick}))
    two = scored(candidate_rows([("Course Handout", HANDOUT_A),
                                 ("Marking Document", HANDOUT_B)]))

    assert nexora._model_confirms_the_outline(two, "ELEC2501")[0] is None


def test_a_title_the_model_invents_can_never_come_back(monkeypatch):
    """It answers with a number, so there is nothing for a hallucinated title
    to travel on. Pinned because the obvious design -- asking for the title --
    would have no such property."""
    monkeypatch.setattr(nexora, "_gemini_json", confirmation_reply(
        {"pick": None, "title": "ELEC 2501 Course Outline Final.pdf"}))
    two = scored(candidate_rows([("Course Handout", HANDOUT_A),
                                 ("Marking Document", HANDOUT_B)]))

    assert nexora._model_confirms_the_outline(two, "ELEC2501")[0] is None


def test_the_shortlist_is_bounded(monkeypatch):
    """A course with forty plausible rows must not put forty excerpts in one
    prompt: it is slower, costlier, and a long prompt is a variable in its own
    right on a small model."""
    seen = []
    monkeypatch.setattr(nexora, "_gemini_json",
                        confirmation_reply({"pick": None}, calls=seen))
    many = scored(candidate_rows([("Course Handout %d" % i, HANDOUT_A)
                                  for i in range(20)]))

    nexora._model_confirms_the_outline(many, "ELEC2501")
    assert len(seen) == 1
    assert "[%d]" % nexora._OUTLINE_CONFIRM_MAX in seen[0]
    assert "[%d]" % (nexora._OUTLINE_CONFIRM_MAX + 1) not in seen[0]


# --------------------------------------------------------------------------
# and on the route: auto-pick a clear winner, ask only when unsure
# --------------------------------------------------------------------------

def test_a_clear_winner_is_not_put_to_a_model(client, student, monkeypatch):
    """`confident` means the document's own title says what it is, or its
    contents prove it. Confirming that costs quota on every workspace render
    and cannot change the answer."""
    asked = []
    monkeypatch.setattr(nexora, "_gemini_json",
                        confirmation_reply({"pick": 1}, calls=asked))
    content(student, "ELEC2501", "Course Outline", kind="outline", body=GRADING_BODY)
    content(student, "ELEC2501", "Course Handout", body=HANDOUT_A)

    res = client.post("/api/course/ELEC2501/outline/analyze", json={})
    assert res.status_code == 200, res.get_data(as_text=True)
    assert res.get_json()["source_title"] == "Course Outline"
    assert res.get_json()["source_confirmed"] == ""
    assert asked == [], "it spent a call confirming a document already settled"


def test_a_document_the_student_named_is_not_confirmed_either(client, student,
                                                              monkeypatch):
    """They can see the title and Nexora cannot. Second-guessing a pick a
    student made is the app overruling the only person in the room who knows."""
    asked = []
    monkeypatch.setattr(nexora, "_gemini_json",
                        confirmation_reply({"pick": 1}, calls=asked))
    content(student, "ELEC2501", "Course Handout", body=HANDOUT_A)
    content(student, "ELEC2501", "Marking Document", body=HANDOUT_B,
            uid="uid:chosen")

    res = client.post("/api/course/ELEC2501/outline/analyze",
                      json={"source_uid": "uid:chosen"})
    assert res.status_code == 200, res.get_data(as_text=True)
    assert res.get_json()["source_title"] == "Marking Document"
    assert asked == []


def test_the_model_can_move_the_analysis_onto_the_other_document(client, student,
                                                                 monkeypatch):
    """Two documents the regexes score identically. The model's answer decides
    WHICH is read, and the response says so -- a scheme read out of the wrong
    file looks exactly as authoritative as one read out of the right file."""
    monkeypatch.setattr(nexora, "_gemini_json", confirmation_reply(
        {"pick": 2, "why": "it is the only one stating the whole course"}))
    content(student, "ELEC2501", "Course Handout", body=HANDOUT_A)
    content(student, "ELEC2501", "Marking Document", body=HANDOUT_B)

    res = client.post("/api/course/ELEC2501/outline/analyze", json={})
    assert res.status_code == 200, res.get_data(as_text=True)
    body = res.get_json()
    assert body["source_title"] == "Marking Document"
    assert body["source_confirmed"] == "model_changed"
    assert "whole course" in body["source_confirm_why"]


def test_the_model_agreeing_is_recorded_as_a_confirmation(client, student,
                                                          monkeypatch):
    monkeypatch.setattr(nexora, "_gemini_json", confirmation_reply({"pick": 1}))
    content(student, "ELEC2501", "Course Handout", body=HANDOUT_A)
    content(student, "ELEC2501", "Marking Document", body=HANDOUT_B)

    res = client.post("/api/course/ELEC2501/outline/analyze", json={})
    assert res.status_code == 200, res.get_data(as_text=True)
    body = res.get_json()
    assert body["source_title"] == "Course Handout"
    assert body["source_confirmed"] == "model"


def test_an_analysis_the_student_pressed_still_proceeds_unconfirmed(client, student,
                                                                   monkeypatch):
    """They are watching, and the answer names the document it read. Refusing
    outright would leave a student with an outline on file and no scheme --
    and `confirmed: False` is still the real guarantee underneath."""
    monkeypatch.setattr(nexora, "_gemini_json", confirmation_reply({"pick": None}))
    content(student, "ELEC2501", "Course Handout", body=HANDOUT_A)
    content(student, "ELEC2501", "Marking Document", body=HANDOUT_B)

    res = client.post("/api/course/ELEC2501/outline/analyze", json={})
    assert res.status_code == 200, res.get_data(as_text=True)
    assert res.get_json()["source_confirmed"] == "unconfirmed"


def test_an_unasked_analysis_asks_rather_than_picking(client, student, monkeypatch):
    """Nobody pressed anything. An automatic analysis writes a grading policy,
    and a policy read off the wrong document is confidently wrong on the one
    screen that decides whether someone is passing -- so it asks."""
    monkeypatch.setattr(nexora, "_gemini_json", confirmation_reply({"pick": None}))
    content(student, "ELEC2501", "Course Handout", body=HANDOUT_A)
    content(student, "ELEC2501", "Marking Document", body=HANDOUT_B)

    res = client.post("/api/course/ELEC2501/outline/analyze", json={"auto": True})
    assert res.status_code == 409, res.get_data(as_text=True)
    body = res.get_json()
    assert body["needs_pick"] is True
    titles = [c["title"] for c in body["candidates"]]
    assert "Course Handout" in titles and "Marking Document" in titles
    assert all(c["source_uid"] for c in body["candidates"]), \
        "a candidate with no uid cannot be picked"
    assert "could not tell" in body["error"]


def test_the_question_is_asked_once_and_no_policy_is_written(client, student,
                                                             monkeypatch):
    """The refusal comes BEFORE the pipeline, so nothing is spent producing a
    scheme that may have to be thrown away -- and nothing is saved that the
    student would later be asked to confirm."""
    monkeypatch.setattr(nexora, "_gemini_json", confirmation_reply({"pick": None}))
    content(student, "ELEC2501", "Course Handout", body=HANDOUT_A)
    content(student, "ELEC2501", "Marking Document", body=HANDOUT_B)

    client.post("/api/course/ELEC2501/outline/analyze", json={"auto": True})
    with nexora.app.app_context():
        assert nexora.CourseOutlineProfile.query.filter_by(
            user_id=student, course_full="ELEC2501").count() == 0


def test_the_background_job_remembers_whether_anybody_asked(client, student):
    """The worker runs in its own thread and its own session, with no request
    left to ask, so the flag has to ride on the row. Without it every
    background analysis would read as one the student pressed."""
    content(student, "ELEC2501", "Course Outline", kind="outline", body=GRADING_BODY)

    res = client.post("/api/course/ELEC2501/outline/analyze/start",
                      json={"auto": True})
    assert res.status_code == 202, res.get_data(as_text=True)
    with nexora.app.app_context():
        job = (nexora.AnalysisJob.query
               .filter_by(user_id=student, course_full="ELEC2501").first())
        assert job is not None and job.auto is True


def test_a_single_unvouched_document_is_asked_about_not_read(client, student,
                                                             monkeypatch):
    """One document, nothing able to say it is the outline. "Pick the right
    one" is not an instruction anybody can follow here, so the sentence is a
    different one -- and no scheme is written."""
    monkeypatch.setattr(nexora, "_gemini_json", confirmation_reply({"pick": None}))
    content(student, "ELEC2501", "Course Handout", body=HANDOUT_A)

    res = client.post("/api/course/ELEC2501/outline/analyze", json={"auto": True})
    assert res.status_code == 409, res.get_data(as_text=True)
    body = res.get_json()
    assert body["needs_pick"] is True
    assert len(body["candidates"]) == 1
    assert "not sure" in body["error"]
    assert "Pick the right one" not in body["error"]
    with nexora.app.app_context():
        assert nexora.CourseOutlineProfile.query.filter_by(
            user_id=student, course_full="ELEC2501").count() == 0


def test_the_student_can_press_through_an_unvouched_document(client, student,
                                                             monkeypatch):
    """The refusal is about being UNASKED. Pressing Analyze grading on the
    document Nexora was unsure about has to read it -- the student can see the
    title and Nexora cannot."""
    monkeypatch.setattr(nexora, "_gemini_json", confirmation_reply({"pick": None}))
    content(student, "ELEC2501", "Course Handout", body=HANDOUT_A)

    res = client.post("/api/course/ELEC2501/outline/analyze", json={})
    assert res.status_code == 200, res.get_data(as_text=True)
    assert res.get_json()["source_confirmed"] == "unconfirmed"


def test_the_page_naming_the_candidate_is_not_the_student_naming_it(client, student,
                                                                    monkeypatch):
    """Found by driving the workspace, not by reading it.

    The automatic analysis sends the uid of the leading candidate, so every
    unasked analysis arrived looking like a document the student had picked --
    `guessed` was False, the confirmation never ran, and the whole "ask when
    unsure" branch was unreachable from the one path it exists for. `auto` is
    the caller saying nobody chose.
    """
    monkeypatch.setattr(nexora, "_gemini_json", confirmation_reply({"pick": None}))
    content(student, "ELEC2501", "Course Handout", body=HANDOUT_A, uid="uid:a")
    content(student, "ELEC2501", "Marking Document", body=HANDOUT_B, uid="uid:b")

    res = client.post("/api/course/ELEC2501/outline/analyze",
                      json={"source_uid": "uid:a", "auto": True})
    assert res.status_code == 409, res.get_data(as_text=True)
    assert res.get_json()["needs_pick"] is True


def test_a_uid_with_auto_still_decides_which_row_is_read(client, student,
                                                         monkeypatch):
    """`auto` changes whether the pick is TRUSTED, never which row the caller
    asked about -- the needs_content round trip is about a specific
    document."""
    monkeypatch.setattr(nexora, "_gemini_json", confirmation_reply({"pick": 1}))
    content(student, "ELEC2501", "Marking Document", body=HANDOUT_B, uid="uid:b")

    res = client.post("/api/course/ELEC2501/outline/analyze",
                      json={"source_uid": "uid:b", "auto": True})
    assert res.status_code == 200, res.get_data(as_text=True)
    assert res.get_json()["source_title"] == "Marking Document"
