"""The two figures a student is asked to choose between, and a mark the
gradebook has not answered yet.

Three defects, all found by reading production in a browser on 2026-12-09, all
of them a true number answering the wrong question.

**1. The conflict box compared a typed mark against one ROW.** SYSC2310's
Grades tab said:

    Midterm      you entered 24/25, Brightspace posted 30/30
    Assignments  you entered 10/10, Brightspace posted 20/20

30/30 is `Mid_Last_Question`, one part of a midterm whose total is
`Midterm_Total` 87/90. 20/20 is `Assignment 0`, one of six. Both numbers are
really in the gradebook and neither is the comparison being offered: the
component is what the mark on the sheet stands for, so the component's
AGGREGATE is the only thing a typed mark can be weighed against. Same
arithmetic as the sheet (`_aggregate_component`), which is also what gets
stored if the student picks it.

**2. A typed mark was reported as a final result.** The same course said
"PASS -- every assessment is marked" off a final exam mark its owner had typed
in to see what he needed. Nothing was outstanding because every component had
a score, so the course was finished. `_marks_waiting_on_the_lms` is the
refusal: the gradebook HAS the item and has posted nothing against it, so
there is no official grade yet -- and `source='manual'` is the student saying
the mark is theirs, which settles it.

**3. A stale proposal is a one-tap wrong answer.** "Pre-Lab Quiz 1 -> Labs?
[Yes]" was still on offer after `_component_is_buried_in_item` shipped,
because the rule is applied where a model ANSWERS and that row answered
before it existed. Re-checked on READ, so it reaches rows already in the
database.

The gradebook here is `tests/golden/parts_totals_and_two_schemes.py` -- the
real SYSC2310 rows, which is where the parts, the total and the Pre-Lab Quiz
all come from.
"""
import json
import os
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.golden import parts_totals_and_two_schemes as sysc  # noqa: E402

PASSWORD = "correct-horse-battery"
COURSE = sysc.COURSE


def _template(name):
    """A template's source. The wording of a button is a rule about what a
    student is promised, so it is pinned where it is written."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "templates", name)
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def _signup(client, nexora, slug):
    email = "conflict+%s@carleton.ca" % slug
    client.post("/signup", data={"name": "Case", "email": email,
                                 "password": PASSWORD})
    with nexora.app.app_context():
        return nexora.User.query.filter_by(email=email).first().id


def _policy(nexora, uid, analysis=None):
    """SYSC2310's confirmed scheme, with its four components on the sheet."""
    with nexora.app.app_context():
        nexora.db.session.add(nexora.CourseOutlineProfile(
            id=uuid4().hex, user_id=uid, course_full=COURSE,
            source_uid="outline-row",
            grading_json=json.dumps(analysis or sysc.ANALYSIS), pass_mark=50))
        nexora.db.session.commit()


def _entry(nexora, uid, name, weight, score=None, out_of=None, source=""):
    with nexora.app.app_context():
        nexora.db.session.add(nexora.GradeEntry(
            id=uuid4().hex, user_id=uid, course_full=COURSE, name=name,
            weight=weight, category="assessment", score=score,
            max_score=out_of, source=source))
        nexora.db.session.commit()


def _sync(client, nexora, uid, definitions=None, values=None):
    token = client.post("/api/sync/extension-key").get_json()["token"]
    res = client.post("/api/sync/grades", json={
        "course": COURSE,
        "definitions": definitions if definitions is not None else sysc.DEFINITIONS,
        "values": values if values is not None else sysc.VALUES,
        "categories": sysc.CATEGORIES,
    }, headers={"Authorization": "Bearer " + token})
    assert res.status_code == 200, res.get_data(as_text=True)[:400]
    return res.get_json()


def _panel(nexora, uid):
    with nexora.app.app_context():
        return nexora._synced_grade_panel(uid, COURSE)


def _conflict(panel, component):
    return next((c for c in panel["conflicts"]
                 if c["component"].lower() == component.lower()), None)


# ------------------------------------------- 1. the two figures being compared

def test_the_midterm_conflict_shows_the_total_not_one_part(client):
    """The reported defect. 87/90 is the midterm; 30/30 is a question in it."""
    import app as nexora
    uid = _signup(client, nexora, "midterm")
    _policy(nexora, uid)
    # Typed before the marks arrived, and not touched since: `source=''` with
    # a score is exactly what `_apply_synced_grades` calls a conflict.
    _entry(nexora, uid, "Midterm", 20, score=24.0, out_of=25.0)
    _entry(nexora, uid, "Assignments", 10, score=10.0, out_of=10.0)
    _sync(client, nexora, uid)

    row = _conflict(_panel(nexora, uid), "Midterm")
    assert row, "the midterm conflict is not being reported at all"
    assert row["theirs"] == "87/90", row
    assert abs(row["theirs_percent"] - 96.67) < 0.01, row
    assert row["mine"] == "24/25"
    # And it says WHERE that came from, in the words every other screen uses.
    assert "Midterm_Total" in row["theirs_note"], row["theirs_note"]


def test_an_averaged_component_is_compared_as_an_average(client):
    """Six assignments, five marked: 97%, not Assignment 0's 20/20.

    Derived rather than written down: the average of the percentages of
    whatever the fixture marks, which is what the engine itself computes.
    """
    import app as nexora
    uid = _signup(client, nexora, "assignments")
    _policy(nexora, uid)
    _entry(nexora, uid, "Assignments", 10, score=10.0, out_of=10.0)
    _sync(client, nexora, uid)

    row = _conflict(_panel(nexora, uid), "Assignments")
    assert row, "the assignments conflict is not being reported at all"
    marked = [v for v in sysc.VALUES
              if v["GradeObjectIdentifier"] in (210, 211, 212, 213, 214)]
    want = sum(v["PointsNumerator"] / v["PointsDenominator"] * 100
               for v in marked) / len(marked)
    assert abs(row["theirs_percent"] - round(want, 2)) < 0.01, row
    # An average has no "out of" of its own and must never borrow the
    # component's weight for one: it is stored out of 100.
    assert row["theirs"].endswith("/100"), row["theirs"]
    assert "average" in row["theirs_note"].lower(), row["theirs_note"]


def test_choosing_the_lms_mark_writes_the_aggregate(client):
    """"Use Brightspace's" has to store the figure it just showed."""
    import app as nexora
    uid = _signup(client, nexora, "resolve")
    _policy(nexora, uid)
    _entry(nexora, uid, "Midterm", 20, score=24.0, out_of=25.0)
    _sync(client, nexora, uid)

    shown = _conflict(_panel(nexora, uid), "Midterm")["theirs"]
    res = client.post("/api/course/%s/synced-grades/resolve" % COURSE,
                      json={"component": "Midterm", "choice": "lms"})
    assert res.status_code == 200, res.get_data(as_text=True)[:300]
    with nexora.app.app_context():
        row = nexora.GradeEntry.query.filter_by(
            user_id=uid, course_full=COURSE, name="Midterm").first()
        assert "%g/%g" % (row.score, row.max_score) == shown == "87/90"
        assert row.source == "brightspace"


def test_a_component_the_lms_does_not_feed_reports_no_figure(client):
    """No group, no comparison -- and never a borrowed one."""
    import app as nexora
    uid = _signup(client, nexora, "nogroup")
    _policy(nexora, uid)
    _sync(client, nexora, uid)
    with nexora.app.app_context():
        groups = nexora._synced_item_groups(uid, COURSE)
        assert nexora._lms_component_view(groups, "Final Exam") is None
        assert nexora._lms_component_view(groups, "Midterm")["label"] == "87/90"


# ------------------------------------------- 2. a mark the gradebook owes us

def _final_exam_rows(points=None):
    """SYSC2310 plus a Final Exam item Brightspace has created and not marked.

    Which is the ordinary state of a final exam row all term: Brightspace
    creates the value row with the grade item, so it arrives as 0/100 with
    nothing released.
    """
    definitions = sysc.DEFINITIONS + [
        {"Id": 240, "Name": "Final Exam", "CategoryId": 0,
         "GradeType": "Numeric", "MaxPoints": 100.0, "Weight": 55,
         "IsBonus": False, "ExcludeFromFinalGradeCalculation": False,
         "AssociatedTool": None}]
    values = sysc.VALUES + [
        {"GradeObjectIdentifier": 240,
         "PointsNumerator": 0.0 if points is None else points,
         "PointsDenominator": 100.0,
         "DisplayedGrade": "" if points is None else "%g / 100" % points,
         "Comments": {"Text": "", "Html": ""},
         "ReleasedDate": None if points is None else "2026-12-08T12:00:00.000Z",
         "LastModified": "2026-11-02T18:30:00.000Z"}]
    return definitions, values


def _single_scheme():
    """The same scheme without the two options, so the course can finish."""
    analysis = dict(sysc.ANALYSIS)
    analysis["grading_options"] = []
    analysis["derived_components"] = []
    analysis["pass_rules"] = []
    return analysis


def _complete_sheet(nexora, uid):
    _entry(nexora, uid, "Labs", 15, score=80.0, out_of=100.0, source="manual")
    _entry(nexora, uid, "Assignments", 10)
    _entry(nexora, uid, "Midterm", 20)
    # The typed one: a final exam mark entered before the exam was marked.
    _entry(nexora, uid, "Final Exam", 55, score=70.0, out_of=100.0)


def test_a_typed_mark_the_lms_has_not_posted_is_not_a_final_grade(client):
    """The reported defect: PASS over a mark nobody has been given yet."""
    import app as nexora
    uid = _signup(client, nexora, "provisional")
    _policy(nexora, uid, _single_scheme())
    _complete_sheet(nexora, uid)
    definitions, values = _final_exam_rows()
    _sync(client, nexora, uid, definitions, values)

    with nexora.app.app_context():
        result, error = nexora._compute_official_result(uid, COURSE)
    assert not error, error
    assert result["provisional_components"] == ["Final Exam"], result["provisional_components"]
    assert result["official_grade"] is None
    assert result["official_status"] == "INCOMPLETE"
    # The figure itself is still shown -- planning with a typed mark is what
    # the calculator is for. What is withheld is the verdict.
    assert result["current_on_completed"] > 0
    # And the row carries it, because the row is where it can be acted on.
    row = next(r for r in result["component_rows"] if r["name"] == "Final Exam")
    assert row["provisional"] is True
    assert next(r for r in result["component_rows"]
                if r["name"] == "Midterm")["provisional"] is False


def test_the_same_mark_once_the_lms_posts_it_is_final(client):
    """The refusal is about the gradebook's silence, nothing else."""
    import app as nexora
    uid = _signup(client, nexora, "posted")
    _policy(nexora, uid, _single_scheme())
    _complete_sheet(nexora, uid)
    definitions, values = _final_exam_rows(points=70.0)
    _sync(client, nexora, uid, definitions, values)

    with nexora.app.app_context():
        result, error = nexora._compute_official_result(uid, COURSE)
    assert not error, error
    assert result["provisional_components"] == []
    assert result["official_grade"] is not None
    assert result["official_status"] in ("PASS", "FAIL")


def test_the_student_can_say_the_mark_is_theirs(client):
    """`manual` is the way out, and it has to BE a way out.

    Without it a course whose instructor never posts to Brightspace would sit
    at INCOMPLETE for ever with nothing the student could do about it.
    """
    import app as nexora
    uid = _signup(client, nexora, "mine")
    _policy(nexora, uid, _single_scheme())
    _complete_sheet(nexora, uid)
    definitions, values = _final_exam_rows()
    _sync(client, nexora, uid, definitions, values)

    res = client.post("/api/course/%s/synced-grades/resolve" % COURSE,
                      json={"component": "Final Exam", "choice": "mine"})
    assert res.status_code == 200, res.get_data(as_text=True)[:300]
    with nexora.app.app_context():
        result, _error = nexora._compute_official_result(uid, COURSE)
    assert result["provisional_components"] == []
    assert result["official_grade"] is not None


def test_a_course_with_no_lms_at_all_still_finishes(client):
    """A student typing every mark by hand is not waiting on anything."""
    import app as nexora
    uid = _signup(client, nexora, "byhand")
    _policy(nexora, uid, _single_scheme())
    _complete_sheet(nexora, uid)
    with nexora.app.app_context():
        rows = nexora.GradeEntry.query.filter_by(user_id=uid,
                                                 course_full=COURSE).all()
        for row in rows:
            if row.score is None:
                row.score, row.max_score = 60.0, 100.0
        nexora.db.session.commit()
        waiting = nexora._marks_waiting_on_the_lms(uid, COURSE, rows)
    assert waiting == []


def test_the_lms_label_is_read_off_the_rows(client):
    """"Brightspace hasn't posted it yet" to a Canvas student is the small
    wrongness that costs the sentence its credibility."""
    import app as nexora
    uid = _signup(client, nexora, "label")
    _policy(nexora, uid, _single_scheme())
    _complete_sheet(nexora, uid)
    definitions, values = _final_exam_rows()
    _sync(client, nexora, uid, definitions, values)
    with nexora.app.app_context():
        result, _error = nexora._compute_official_result(uid, COURSE)
    assert result["lms_label"] == "Brightspace"


# ------------------------------------------- 3. a proposal that no longer holds

def test_a_buried_name_proposal_is_not_offered_again(client):
    """Pre-Lab Quiz is not one of the Labs, however the row got written."""
    import app as nexora
    uid = _signup(client, nexora, "buried")
    _policy(nexora, uid)
    _sync(client, nexora, uid)
    with nexora.app.app_context():
        row = nexora.SyncedGrade.query.filter_by(
            user_id=uid, course_full=COURSE, name="Pre-Lab Quiz").first()
        assert row is not None and not row.mapped_to
        # Written by a model before `_component_is_buried_in_item` existed.
        row.suggested_to = "Labs"
        row.map_source = "unsure"
        nexora.db.session.commit()

    panel = _panel(nexora, uid)
    item = next(i for i in panel["items"] if i["name"] == "Pre-Lab Quiz")
    assert item["suggested"] == "", item
    with nexora.app.app_context():
        uncovered = nexora._uncovered_gradebook_items(uid, COURSE)
    assert next(i for i in uncovered
                if i["name"] == "Pre-Lab Quiz")["suggested"] == ""


def test_a_proposal_the_rules_still_allow_survives(client):
    """The filter is the buried-name rule and nothing wider: a proposal is a
    one-tap Yes, and taking a good one away costs the student the tap.

    `Pre-Lab Quiz` carries a real weight and "Assignments" is nowhere inside
    its name, so neither rule has anything to say about it. It used to be
    `Pre-course Quiz_2026`, which the course prices at 0 and which today is a
    formality -- see the case below."""
    import app as nexora
    uid = _signup(client, nexora, "stands")
    _policy(nexora, uid)
    _sync(client, nexora, uid)
    with nexora.app.app_context():
        row = nexora.SyncedGrade.query.filter_by(
            user_id=uid, course_full=COURSE, name="Pre-Lab Quiz").first()
        row.suggested_to = "Assignments"
        row.map_source = "unsure"
        nexora.db.session.commit()
    item = next(i for i in _panel(nexora, uid)["items"]
                if i["name"] == "Pre-Lab Quiz")
    assert item["suggested"] == "Assignments", item


def test_a_proposal_for_a_zero_weight_item_is_not_offered(client):
    """**A weight stated as zero is an answer.** `Pre-course Quiz_2026` is
    priced at 0 in a gradebook that prices other things in percent, so it has
    nowhere it needs to go and a one-tap Yes about it asks the student for a
    decision that cannot have a consequence. Bassem's, 2026-12-24."""
    import app as nexora
    uid = _signup(client, nexora, "weightless")
    _policy(nexora, uid)
    _sync(client, nexora, uid)
    with nexora.app.app_context():
        row = nexora.SyncedGrade.query.filter_by(
            user_id=uid, course_full=COURSE, name="Pre-course Quiz_2026").first()
        assert (row.course_weight or 0) == 0, row.course_weight
        row.suggested_to = "Assignments"
        row.map_source = "unsure"
        nexora.db.session.commit()
    item = next(i for i in _panel(nexora, uid)["items"]
                if i["name"] == "Pre-course Quiz_2026")
    assert item["suggested"] == "", item
    assert item["must_place"] is False, item


def test_the_outline_naming_the_item_still_licenses_it(client):
    """`_outline_names_the_item` is the one override, here as everywhere."""
    import app as nexora
    uid = _signup(client, nexora, "licensed")
    _policy(nexora, uid)
    _sync(client, nexora, uid)
    with nexora.app.app_context():
        nexora.db.session.add(nexora.CourseContent(
            id=uuid4().hex, user_id=uid, course_full=COURSE,
            title="Course Outline", content_type="outline",
            source_uid="outline-row",
            content_text="Labs 15%. The Pre-Lab Quiz is marked as part of the "
                         "lab component and counts towards it."))
        row = nexora.SyncedGrade.query.filter_by(
            user_id=uid, course_full=COURSE, name="Pre-Lab Quiz").first()
        row.suggested_to = "Labs"
        row.map_source = "unsure"
        nexora.db.session.commit()
    item = next(i for i in _panel(nexora, uid)["items"]
                if i["name"] == "Pre-Lab Quiz")
    assert item["suggested"] == "Labs", item


def test_a_sync_takes_the_stale_proposal_off_the_row(client):
    """The read filter hides it; the sync is what finally clears it, so the
    audit scripts stop reporting a mapping nobody will ever be offered."""
    import app as nexora
    uid = _signup(client, nexora, "cleared")
    _policy(nexora, uid)
    _sync(client, nexora, uid)
    with nexora.app.app_context():
        row = nexora.SyncedGrade.query.filter_by(
            user_id=uid, course_full=COURSE, name="Pre-Lab Quiz").first()
        row.suggested_to = "Labs"
        row.map_source = "unsure"
        nexora.db.session.commit()
    _sync(client, nexora, uid)
    with nexora.app.app_context():
        row = nexora.SyncedGrade.query.filter_by(
            user_id=uid, course_full=COURSE, name="Pre-Lab Quiz").first()
        assert row.suggested_to == ""
        # A student's answer is never touched by any of this.
        assert row.map_source in ("unsure", "nofit", "unplaced", "model")


# ------------------------------------------- 4. and nothing about the model

def test_which_model_read_the_outline_is_not_an_ambiguity():
    """"This outline was read by a smaller model than usual" sat in the one
    list a student is meant to read line by line. It asks them to be careful
    without saying what about, and it is a fact about Nexora's quota."""
    import inspect
    import app as nexora
    source = inspect.getsource(nexora._high_accuracy_outline_analysis)
    body = source.split("ambiguities.append")
    assert "smaller model" not in source or all(
        "smaller model" not in chunk[:400] for chunk in body[1:]), (
        "a model-provenance sentence is being appended to ambiguities again")
    # The operator half survives: the log line and the confidence cap.
    assert "GEMINI_REASONING_MODEL" in source
    assert "a smaller model than usual read it" in source


# --------------------------------------------------------------------------
# the label is the thing itself
# --------------------------------------------------------------------------

def test_the_buttons_say_what_pressing_them_does():
    """"Review" and "Place them" are Nexora's words for its own bookkeeping.
    The label says what the student is about to do and how much of it there
    is, so they know what it costs before they press it. Bassem's,
    2026-12-09."""
    body = _template("course_workspace.html")
    assert "See the ${rows.length} differences" in body
    assert "Choose where ${rows.length} marks go" in body
    # And nothing left offering the old words, including the markup the
    # painter has not reached yet on first paint.
    assert ">Review</button>" not in body
    assert ">Place them</button>" not in body


def test_the_fix_offered_is_the_fix():
    """Where the figure is withheld because marks have nowhere to go,
    re-reading the outline is not what is wrong with it: a student who
    presses it gets the same screen back. The server says WHY (`reason`),
    and the button follows that."""
    body = _template("course_workspace.html")
    i = body.index("const why=((d&&d.scheme_incomplete)||{}).reason")
    window = body[i:i + 400]
    assert "Choose where they go" in window
    assert "Read my outline again" in window
