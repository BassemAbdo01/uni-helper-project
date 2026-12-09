"""What the student reads while deciding, and the document nobody could read.

**The unsettled list was in the wrong place.** "What the outline did not
settle" is written for the moment a student decides whether Nexora read their
outline correctly, and it was rendered only inside the collapsed "How Nexora
read your outline" section -- which is below the button, and nobody opens it
once the button has been tapped. So the one list meant to be read line by
line was the one thing not on screen at the moment it was for. It is now in
the confirm card, one line each, and the collapsed section keeps the full set
for afterwards. One definition on the server (`_ambiguity_lines`), because
two templates formatting one list differently is how the same fact comes to
read as two.

**An unreadable name already blocked confirming**, and the card said nothing
about it: the student tapped Looks right and got an alert. The card now says
so with the way out beside it.

**And the outline Brightspace had already filed.** The workspace said "Needs
fetching or upload" beside a PDF the university filed as the course outline,
because D2L's content API hands over a title and a description and never the
document. The fetch has to happen in the browser, signed in; the DECISION
stays on the server (`_outline_bodies_to_fetch`), which is the rule for every
line that interprets an LMS payload.
"""
import io
import json
import os
import re
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as nexora  # noqa: E402

PASSWORD = "correct-horse-battery"
COURSE = "PHYS1004A"

SCHEME = [{"name": "Labs", "weight": 30, "category": "lab"},
          {"name": "Final Exam", "weight": 70, "category": "exam"}]


@pytest.fixture()
def student(client):
    email = "cc%s@carleton.ca" % uuid4().hex[:6]
    client.post("/signup", data={"name": "C", "email": email,
                                 "password": PASSWORD})
    with nexora.app.app_context():
        return nexora.User.query.filter_by(email=email).first().id


def _policy(uid, components=SCHEME, **extra):
    analysis = {"components": components, "input_components": components,
                "pass_mark": 50, "confirmed": False, "total_weight": 100}
    analysis.update(extra)
    with nexora.app.app_context():
        nexora.db.session.add(nexora.CourseOutlineProfile(
            id=uuid4().hex, user_id=uid, course_full=COURSE, pass_mark=50,
            grading_json=json.dumps(analysis)))
        nexora.db.session.commit()
    return analysis


def _card(body):
    """Just the confirm card, so a match cannot come from the detail below."""
    start = body.index('id="policyPreview"')
    return body[start:body.index('id="outlineDetail"', start)]


# ------------------------------------------------- the moment of deciding

def test_the_unsettled_items_are_in_the_confirm_card(client, student):
    _policy(student, ambiguities=[
        "The outline does not say whether the lowest lab is dropped.",
        {"topic": "Final exam", "description": "Two different weights are "
                                               "stated for the final."},
    ])
    body = client.get("/course/%s?tab=grades" % COURSE).get_data(as_text=True)
    card = _card(body)
    assert "does not say whether the lowest lab is dropped" in card
    assert "Two different weights are stated for the final" in card
    # The topic is kept where the model gave one, because "Final exam:" is
    # what makes a one-line summary legible.
    assert "Final exam:" in card


def test_a_dict_and_a_string_read_the_same_way():
    """One definition, so the card and the collapsed detail cannot format the
    same list differently."""
    lines = nexora._ambiguity_lines({"ambiguities": [
        "A plain sentence.",
        {"topic": "Labs", "description": "Unclear whether attendance counts."},
        {"message": "No topic on this one."},
        {"topic": "Labs", "description": "Labs are unclear."},
        "",
        None,
    ]})
    assert lines == ["A plain sentence.",
                     "Labs: Unclear whether attendance counts.",
                     "No topic on this one.",
                     # The topic is not repeated where the description
                     # already opens with it.
                     "Labs are unclear."]


def test_a_long_list_says_how_many_more_there_are(client, student):
    """Twenty lines in a confirm card is a form again, which is the thing the
    card exists to stop being."""
    _policy(student, ambiguities=["Ambiguity number %d." % n for n in range(9)])
    card = _card(client.get("/course/%s?tab=grades" % COURSE).get_data(as_text=True))
    shown = [n for n in range(9) if ("Ambiguity number %d." % n) in card]
    assert len(shown) == nexora._AMBIGUITY_CARD_MAX
    assert "%d more" % (9 - nexora._AMBIGUITY_CARD_MAX) in card


def test_the_full_list_is_still_there_afterwards(client, student):
    """Once confirmed they live in the collapsed section, which is where a
    student goes back to check what Nexora was unsure about."""
    _policy(student, ambiguities=["Ambiguity number %d." % n for n in range(9)])
    body = client.get("/course/%s?tab=grades" % COURSE).get_data(as_text=True)
    detail = body[body.index('id="outlineDetail"'):]
    for n in range(9):
        assert "Ambiguity number %d." % n in detail


def test_a_course_with_nothing_unsettled_says_nothing(client, student):
    """Two empty states on one screen read as two broken things."""
    _policy(student, ambiguities=[])
    card = _card(client.get("/course/%s?tab=grades" % COURSE).get_data(as_text=True))
    assert "could not settle" not in card


# ------------------------------------------------- a name that blocks the tap

def test_the_card_offers_the_reread_rather_than_a_refused_tap(client, student):
    """`/outline/confirm` answers 409 `needs_reread` for this policy, so the
    card has to say so before the student taps."""
    _policy(student, components=[{"name": "out of 12)", "weight": 15,
                                  "category": "quiz"},
                                 {"name": "Final Exam", "weight": 85,
                                  "category": "exam"}])
    body = client.get("/course/%s?tab=grades" % COURSE).get_data(as_text=True)
    card = _card(body)
    assert "needs another pass" in card
    assert "ppRereadBtn" in card
    assert "out of 12)" in card
    # And the refusal it is warning about is real.
    res = client.post("/api/course/%s/outline/confirm" % COURSE)
    assert res.status_code == 409
    assert res.get_json().get("needs_reread") is True


def test_a_readable_scheme_gets_no_such_offer(client, student):
    _policy(student)
    card = _card(client.get("/course/%s?tab=grades" % COURSE).get_data(as_text=True))
    assert "needs another pass" not in card
    assert "ppRereadBtn" not in card


# ------------------------------------------------- the document nobody read

def _outline_row(uid, text="", title="Course Outline",
                 url="https://brightspace.carleton.ca/d2l/le/content/1/1",
                 kind="outline"):
    with nexora.app.app_context():
        row = nexora.CourseContent(
            id=uuid4().hex, user_id=uid, course_full=COURSE, title=title,
            content_type=kind, source_uid="topic:%s" % uuid4().hex[:8],
            source_url=url, content_text=text, file_ext="pdf")
        nexora.db.session.add(row)
        nexora.db.session.commit()
        return row.source_uid


def _asked_for(uid):
    with nexora.app.app_context():
        return nexora._outline_bodies_to_fetch(uid, COURSE)


def test_an_outline_with_no_body_is_asked_for(client, student):
    uid = _outline_row(student)
    asked = _asked_for(student)
    assert [r["source_uid"] for r in asked] == [uid]
    assert asked[0]["course"] == COURSE
    assert asked[0]["download_url"]


def test_an_outline_that_has_already_been_read_is_not(client, student):
    _outline_row(student, text="Labs 30%. " * 60)
    assert _asked_for(student) == []


def test_a_document_nobody_is_confident_about_is_not_fetched(client, student):
    """An unasked fetch of the wrong document spends a student's bandwidth on
    a reading list. `confident` is the same gate that decides whether an
    analysis may run unasked."""
    _outline_row(student, title="Week 3 slides", kind="lecture", text="")
    assert _asked_for(student) == []


def test_a_row_with_no_usable_link_is_not_fetched(client, student):
    """`_lms_link` gates every scraped URL, and Nexora never constructs one."""
    _outline_row(student, url="")
    assert _asked_for(student) == []


def test_the_sync_tells_the_extension_what_to_fetch(client, student):
    """End to end: the answer rides on the content sync's own response, so no
    extra round trip and no second opinion about which document it is."""
    uid = _outline_row(student)
    token = client.post("/api/sync/extension-key").get_json()["token"]
    res = client.post("/api/sync/content", json={
        "course": COURSE, "items": [], "scan_meta": {"complete": True},
    }, headers={"Authorization": "Bearer " + token})
    assert res.status_code == 200, res.get_data(as_text=True)[:300]
    assert [r["source_uid"] for r in res.get_json().get("fetch_bodies", [])] == [uid]


def test_a_course_with_nothing_to_fetch_says_nothing(client, student):
    token = client.post("/api/sync/extension-key").get_json()["token"]
    res = client.post("/api/sync/content", json={
        "course": COURSE, "items": [], "scan_meta": {"complete": True},
    }, headers={"Authorization": "Bearer " + token})
    assert "fetch_bodies" not in res.get_json()


def test_the_extension_carries_it_and_decides_nothing():
    """The extension is transport. If it ever starts choosing the document,
    `content_type` is deciding a grading policy again."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = io.open(os.path.join(root, "extension", "background.js"),
                  encoding="utf-8").read()
    start = src.index("fetch_bodies")
    window = src[max(0, start - 900):start + 500]
    assert "fetchAndProcessLecture(request)" in window
    # No classification, no title matching, no picking among candidates.
    assert not re.search(r"(outline|syllabus)\s*(?:=~|\.test|match)", window, re.I)
