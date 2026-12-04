"""Marks that arrived before anything knew what they were worth.

`_import_grades` stores a `SyncedGrade` row whether or not the course has an
outline -- only the MAPPING onto the student's sheet needs one. So a student
whose whole gradebook has synced already has every mark on file, and until this
shipped the one screen that rendered `_synced_grade_panel` was the grade
calculator. The course workspace's Grade Intelligence tab showed them the
"Course outline required" banner and nothing else, which reads as Nexora having
received nothing at all.

What it must NOT do is answer the question it cannot answer. CLAUDE.md:
"It records no weight rather than inventing one", and only 8 of 28 real courses
measured have LMS weights totalling within five points of 100. So the card
lists what arrived and names what is missing -- it never derives a grade.

Two defects of the same family were fixed alongside it, because the field this
card needs is the field that was wrong:

- **a placeholder `0 / 25` was printed as a mark.** Brightspace creates the
  value row with the grade item, so a final nobody has sat arrives that way.
  `_grade_is_released` has always kept it out of the arithmetic -- the
  December report where a student perfect on everything written was shown
  42.75% is what put it there -- and the calculator's own list of what arrived
  went on printing `0/25` beside real marks, which teaches the reading the
  arithmetic refuses.
- **every sentence in that panel said "Brightspace".** A Canvas student reads
  all of them, and "Brightspace says something different" on a Canvas course is
  a false claim of the ordinary kind: true when it was written, wrong once the
  second integration landed.
"""

import json
import os
import re
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASSWORD = "correct-horse-battery"
EMAIL = "beforeoutline@carleton.ca"
COURSE = "SYSC2004A"
HERE = os.path.dirname(os.path.abspath(__file__))
WORKSPACE = os.path.join(os.path.dirname(HERE), "templates", "course_workspace.html")
CALCULATOR = os.path.join(os.path.dirname(HERE), "templates", "grade_calculator.html")
CARD_START = "const box=document.getElementById('syncedBeforeOutline')"


def card_source():
    """Just the block that builds the card, so a neighbour cannot pass for it."""
    source = open(WORKSPACE, encoding="utf-8").read()
    assert source.count(CARD_START) == 1
    return source.split(CARD_START, 1)[1].split("})();", 1)[0]


# ------------------------------------------------------------------ helpers

def signup(client):
    return client.post("/signup", data={
        "name": "Early Student", "email": EMAIL, "password": PASSWORD})


def token_for(client):
    return client.post("/api/sync/extension-key").get_json()["token"]


def definition(gid, name, *, category=0, weight=None, max_points=10.0,
               kind="Numeric"):
    return {"Id": gid, "Name": name, "CategoryId": category, "GradeType": kind,
            "MaxPoints": max_points, "Weight": weight, "IsBonus": False,
            "ExcludeFromFinalGradeCalculation": False, "AssociatedTool": None}


def value(gid, points, out_of=10.0, *, displayed=None):
    """`displayed=""` is the shape that matters: a row never marked.

    That is not a stylistic choice in the fixture. It is the only signal in
    D2L's payload that separates an unsat final from a zero somebody entered,
    which is what `_grade_is_released` reads.
    """
    if displayed is None:
        displayed = f"{points} / {out_of}" if points is not None else ""
    return {"GradeObjectIdentifier": gid, "PointsNumerator": points,
            "PointsDenominator": out_of, "DisplayedGrade": displayed,
            "Comments": {"Text": "", "Html": ""}, "ReleasedDate": None,
            "LastModified": "2026-11-02T18:30:00.000Z"}


def category(cid, name, weight):
    return {"Id": cid, "Name": name, "Weight": weight, "MaxPoints": None,
            "NumberOfLowestToDrop": 0, "NumberOfHighestToDrop": 0,
            "ExcludeFromFinalGrade": False, "WeightDistributionType": 1}


def post_grades(client, definitions, values, categories=()):
    return client.post("/api/sync/grades", json={
        "course": COURSE, "definitions": list(definitions),
        "values": list(values), "categories": list(categories),
    }, headers={"Authorization": "Bearer " + token_for(client)})


def panel(client):
    r = client.get(f"/api/course/{COURSE}/synced-grades")
    assert r.status_code == 200
    return r.get_json()


def by_name(data):
    return {item["name"]: item for item in data["items"]}


class Row:
    """Enough of a `SyncedGrade` for the pure helpers, with no database."""

    def __init__(self, **kw):
        self.origin = kw.get("origin", "brightspace")
        self.name = kw.get("name", "Item")
        self.mapped_to = kw.get("mapped_to", "")
        self.map_source = kw.get("map_source", "name")
        self.course_weight = kw.get("course_weight")
        self.points = kw.get("points")
        self.max_points = kw.get("max_points", 10.0)
        self.displayed = kw.get("displayed", "")
        self.grade_type = kw.get("grade_type", "Numeric")
        self.is_bonus = kw.get("is_bonus", False)
        self.excluded = kw.get("excluded", False)


@pytest.fixture
def student(client):
    signup(client)
    return client


# ------------------------------------------------- a placeholder is not a mark

def test_a_placeholder_zero_is_not_offered_as_a_mark(student):
    """`0 / 25` with nothing displayed is the row the LMS created, not a zero."""
    post_grades(student,
                [definition(1, "Midterm", max_points=60.0),
                 definition(2, "Final Exam", max_points=25.0)],
                [value(1, 51, 60.0), value(2, 0, 25.0, displayed="")])
    items = by_name(panel(student))
    assert items["Midterm"]["released"] is True
    assert items["Final Exam"]["released"] is False


def test_a_zero_the_instructor_entered_is_still_a_mark(student):
    """The counter-case, and it matters more than the case.

    Leaving a missed assignment out overstates a grade, and a student who
    skipped one has to see it. A zero the LMS has DISPLAYED is a mark.
    """
    post_grades(student, [definition(3, "Assignment 1", max_points=35.0)],
                [value(3, 0, 35.0, displayed="0 / 35")])
    assert by_name(panel(student))["Assignment 1"]["released"] is True


def test_the_counts_separate_what_is_marked_from_what_is_not(student):
    post_grades(student,
                [definition(4, "Quiz 1"), definition(5, "Quiz 2"),
                 definition(6, "Final Exam", max_points=40.0)],
                [value(4, 8), value(5, 9), value(6, 0, 40.0, displayed="")])
    data = panel(student)
    assert (data["marked"], data["unmarked"]) == (2, 1)


def test_a_pass_fail_item_counts_as_marked_rather_than_unmarked(student):
    """It is not waiting for a number; there is no number in it.

    Folding it in with the unmarked would say an assessment was outstanding
    when it has been assessed -- `_evaluate_pass_rules` again, where "nothing
    to say" and "not yet" are different facts.
    """
    post_grades(student, [definition(7, "Lab Safety", kind="PassFail",
                                     max_points=1.0)],
                [value(7, 1, 1.0, displayed="Pass")])
    data = panel(student)
    item = by_name(data)["Lab Safety"]
    assert item["display_only"] is True
    assert item["has_mark"] is True
    assert (data["marked"], data["unmarked"]) == (1, 0)


def test_a_pass_fail_item_nobody_has_graded_is_not_counted_as_assessed(student):
    """`released` cannot answer this one, which is why `has_mark` exists.

    It is about points, and a PassFail row has none that mean anything -- so
    an ungraded one is display-only with nothing to display, and counting it
    would say the student had been assessed when they have not been. Found by
    driving the page, where it printed a dash under "marks that arrived".
    """
    post_grades(student, [definition(11, "Lab Safety", kind="PassFail",
                                     max_points=1.0)],
                [value(11, None, 1.0, displayed="")])
    data = panel(student)
    assert by_name(data)["Lab Safety"]["has_mark"] is False
    assert (data["marked"], data["unmarked"]) == (0, 1)


def test_the_heading_does_not_claim_marks_a_course_has_not_got():
    """A course set up before term starts has every row unmarked.

    "Marks Brightspace has already posted" over a list that says "not marked
    yet" ten times is a heading contradicting its own rows -- the same shape
    as "0 due this week" above five items due in three days.
    """
    block = card_source()
    assert "What ${lms} has set up for this course" in block
    assert "marked.length?`Marks" in block.replace("\n", "").replace(" ", "")


def test_the_card_counts_what_the_server_counted(student):
    """One definition of "is this marked", or the list and the sentence differ.

    The sentence above the list and the list itself are the "0 due this week"
    bug waiting to happen: a stat and the rows under it taken from two
    different filters.
    """
    block = card_source()
    assert "x.has_mark" in block
    assert "x.released" not in block


# ------------------------------------------------------- naming the real LMS

def test_the_panel_names_the_lms_the_marks_came_from(student):
    post_grades(student, [definition(8, "Quiz 1")], [value(8, 7)])
    assert panel(student)["source_label"] == "Brightspace"


def test_a_canvas_course_is_not_told_it_came_from_brightspace():
    import app as nexora
    assert nexora._grade_source_label([Row(origin="canvas")]) == "Canvas"


def test_marks_from_two_sources_claim_neither():
    """Nexora does not know which one the student means, so it says neither."""
    import app as nexora
    assert nexora._grade_source_label(
        [Row(origin="canvas"), Row(origin="brightspace")]) == "your LMS"


def test_rows_with_no_origin_at_all_are_described_honestly():
    import app as nexora
    assert nexora._grade_source_label([Row(origin="")]) == "your LMS"
    assert nexora._grade_source_label([]) == "your LMS"


def test_the_weight_disagreement_sentence_names_the_same_lms():
    """The one sentence in this feature that quotes two numbers at a student.

    It is built on the server, so the label has to reach it there -- a page
    that fixes its own headings while the server's sentence still says
    Brightspace is the drift this whole file is about.
    """
    import app as nexora
    # The weights have to total ~100 or the comparison is never made at all:
    # on 20 of 28 real courses the LMS disagrees with itself, and a flag that
    # cried wolf on three courses in four would stop being read.
    rows = [Row(origin="canvas", mapped_to="Assignments", course_weight=40.0,
                points=8, displayed="8 / 10"),
            Row(origin="canvas", mapped_to="Final Exam", course_weight=60.0,
                points=55, max_points=60.0, displayed="55 / 60")]
    catalogue = [{"name": "Assignments", "weight": 20.0, "row": None}]
    out, meta = nexora._grade_weight_disagreements(rows, catalogue)
    assert meta["compared"] is True
    assert len(out) == 1
    assert out[0]["message"].startswith("Canvas weights Assignments")
    assert "Brightspace" not in out[0]["message"]


# --------------------------------------------- the card on the workspace tab

def seed_outline(email=EMAIL):
    import app as nexora
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email=email).first()
        scheme = [{"name": "Midterm", "weight": 40, "category": "Exam"},
                  {"name": "Final Exam", "weight": 60, "category": "Exam"}]
        nexora.db.session.add(nexora.CourseOutlineProfile(
            id=uuid4().hex, user_id=user.id, course_full=COURSE,
            grading_json=json.dumps({"components": scheme,
                                     "input_components": scheme,
                                     "pass_mark": 50, "confirmed": True}),
            pass_mark=50))
        nexora.db.session.commit()


def workspace(client):
    r = client.get(f"/course/{COURSE}")
    assert r.status_code == 200
    return r.get_data(as_text=True)


def test_the_workspace_offers_the_posted_marks_when_there_is_no_outline(student):
    post_grades(student, [definition(9, "Quiz 1")], [value(9, 7)])
    page = workspace(student)
    assert 'id="syncedBeforeOutline"' in page
    assert "/synced-grades" in page


def test_once_there_is_an_outline_the_card_is_gone(student):
    """Two lists of one student's marks on one tab is the disagreement.

    With a policy on file the components below carry the same marks AND the
    weights that make them mean something, so a second list above them could
    only ever be the lesser answer sitting over the better one.
    """
    post_grades(student, [definition(10, "Midterm", max_points=60.0)],
                [value(10, 51, 60.0)])
    seed_outline()
    page = workspace(student)
    assert 'id="syncedBeforeOutline"' not in page


def test_the_card_never_offers_a_grade_or_a_weight():
    """The rule that decides what this card is allowed to say.

    The LMS's own weights are not a scheme -- they do not total 100 on 20 of
    28 real courses measured -- so the card names what is missing instead of
    filling it in. Pinned against the source because the temptation is a
    one-line change: `course_weight` is right there on every item.
    """
    block = card_source()
    assert "cannot turn these into a course grade" in block
    assert "course_weight" not in block
    assert "outline" in block


def test_everything_the_card_writes_into_html_goes_through_esc():
    """An LMS item name reaches this DOM through `innerHTML`.

    It is scraped text -- a course names its grade items whatever it likes --
    so the rule CLAUDE.md states for the whole app applies here: anything
    rendered through `innerHTML` goes through `esc()`. Only the piece that
    BUILDS the markup is checked; the numbers above it are arithmetic on a
    float column and never reach a tag on their own.
    """
    block = card_source()
    markup = block.split("return `<li>", 1)[1].split("}).join('')", 1)[0]
    interpolated = re.findall(r"\$\{([^}]+)\}", markup)
    assert interpolated, "the card builds no markup -- this test is pinning nothing"
    for piece in interpolated:
        if "item" in piece or "mark" in piece:
            assert "esc(" in piece, piece


def test_the_card_asks_the_one_endpoint_rather_than_rebuilding_the_panel():
    """One definition of what arrived, the `_student_course_colours` rule."""
    block = card_source()
    assert "/synced-grades" in block
    assert "SyncedGrade" not in block


# ------------------------------------- the calculator's own list of what came

def test_the_calculator_has_one_definition_of_what_a_mark_says():
    """It printed `0/25` in two places, and both are now `markText`.

    A second copy is how a placeholder comes to read as a mark on one of them
    -- the same reason `_is_bonus_row` and `pctOf` are single definitions.
    """
    source = open(CALCULATOR, encoding="utf-8").read()
    assert "function markText(item)" in source
    assert source.count("function markText") == 1
    render = source.split("function renderSync(data)", 1)[1]
    assert render.count("markText(item)") == 2
    assert "item.points}/${item.max_points}" not in render


def test_the_calculator_reads_the_lms_name_from_the_response():
    source = open(CALCULATOR, encoding="utf-8").read()
    render = source.split("function renderSync(data)", 1)[1].split("async function loadSynced", 1)[0]
    assert "data.source_label" in render
    # Every SENTENCE that used to be hardcoded now takes the label. The
    # comments still name Brightspace, because the behaviour they record was
    # measured against it.
    for gone in ("Use the Brightspace mark", "'Brightspace: '",
                 "Brightspace says something different",
                 "so Brightspace has not touched it"):
        assert gone not in render, gone
    markup = source.split('id="syncPanel"', 1)[1].split("</section>", 1)[0]
    assert "Brightspace" not in markup
