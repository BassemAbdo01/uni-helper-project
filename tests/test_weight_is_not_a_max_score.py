"""A component's WEIGHT must never be offered as what it was marked out of.

Reported from a real SYSC 2310 workspace: an unmarked Midterm rendered
**0 / 20** and an unmarked Final **0 / 55**, which are the two components'
weights. In a box, beside a slash, that reads as a mark -- and the value was
FILLED rather than a placeholder, so a student typing 18 saved `18/20` for a
test really out of 85 and the weight became a real maximum in the database.

An unmarked component has no maximum. The box is empty, the student supplies
both halves of their own mark, and the hint says what the weight actually is
so the number is not simply unexplained.

Attendance is the one exception and it is not an exception to the rule: its
"out of" is a count of sessions, which the outline states.
"""
import json
import os
import re
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as nexora  # noqa: E402

COURSE = "WGHT2001"
SCHEME = {
    "confirmed": True, "total_weight": 100, "pass_mark": 50,
    "components": [
        {"name": "Midterm", "weight": 20, "category": "exam"},
        {"name": "Final Exam", "weight": 55, "category": "exam"},
        {"name": "Labs", "weight": 25, "category": "lab"},
    ],
    "input_components": [
        {"name": "Midterm", "weight": 20, "category": "exam"},
        {"name": "Final Exam", "weight": 55, "category": "exam"},
        {"name": "Labs", "weight": 25, "category": "lab"},
    ],
    "selection_rules": [], "pass_rules": [], "rules": [],
    "grading_options": [], "ambiguities": [],
}


@pytest.fixture()
def workspace(client):
    email = "weight%s@carleton.ca" % uuid4().hex[:6]
    client.post("/signup", data={"name": "W", "email": email,
                                 "password": "weight-pass-1"})
    with nexora.app.app_context():
        uid = nexora.User.query.filter_by(email=email).first().id
        nexora.db.session.add(nexora.CourseOutlineProfile(
            id=uuid4().hex, user_id=uid, course_full=COURSE,
            grading_json=json.dumps(SCHEME), pass_mark=50))
        for comp in SCHEME["components"]:
            nexora.db.session.add(nexora.GradeEntry(
                id=uuid4().hex, user_id=uid, course_full=COURSE,
                name=comp["name"], weight=comp["weight"],
                category=comp["category"], score=None, max_score=None))
        nexora.db.session.commit()
    return client.get("/course/%s?tab=grades" % COURSE).get_data(as_text=True)


def _max_inputs(html):
    return re.findall(r'<input class="edit-max-input[^>]*>', html)


def test_an_unmarked_component_offers_no_maximum(workspace):
    boxes = _max_inputs(workspace)
    assert boxes, "the mark inputs still render"
    for box in boxes:
        value = re.search(r'value="([^"]*)"', box)
        assert value and value.group(1) == "", \
            "an unmarked component pre-filled its out-of box: %s" % box


def test_no_components_weight_is_offered_as_its_out_of(workspace):
    """The specific numbers from the report: 20 and 55 are weights."""
    boxes = " ".join(_max_inputs(workspace))
    for weight in (20, 55, 25):
        assert 'value="%d"' % weight not in boxes, \
            "the weight %d is being offered as a maximum" % weight
        assert 'placeholder="%d"' % weight not in boxes, \
            "the weight %d is being suggested as a maximum" % weight


def test_the_page_does_not_claim_the_weight_is_the_mark_total(workspace):
    assert "to match this component's weight" not in workspace, \
        "the hint still tells the student the weight is what they were marked out of"
