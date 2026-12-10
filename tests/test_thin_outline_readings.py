"""A reading of an outline that is too thin to report a grade from.

Three findings off production, all of them a confident number over a reading
that was missing most of the course:

  * ELEC2607A's saved analysis found "Labs" and nothing else -- no midterms,
    no final -- on a course whose gradebook carries a Final Exam worth 50 and
    two midterms worth 20 each. Nexora printed a percentage for it, in the
    place and the size a grade over a whole course is printed in.
  * PHYS1004 carried components called `out of 12)` (two accounts) and `10`
    (a third, who had CONFIRMED it). A name like that is the join key every
    synced mark is matched against, so nothing can say where those marks
    belong -- and confirming is one tap, which students take without reading.
  * ECOR1034B's two "Class Activity" items carry `Weight: 10` from
    Brightspace and no derivable course weight, because their category
    states none. `_item_must_be_placed` read the missing number as a small
    one and filed both away as `nofit`. An unknown weight is not a light
    weight.

Each rule is pinned in both directions. A healthy scheme must keep printing
its figure, or "too thin to report" would just be Nexora refusing to answer.
"""

import importlib.util
import json
import os
import sys
from uuid import uuid4

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as nexora

PASSWORD = "correct-horse-battery"
COURSE = "THIN1001A"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

WHOLE = {"confirmed": True, "pass_mark": 50,
         "components": [{"name": "Labs", "weight": 20, "category": "lab"},
                        {"name": "Midterm", "weight": 30, "category": "test"},
                        {"name": "Final Exam", "weight": 50,
                         "category": "final"}]}
LABS_ONLY = {"confirmed": True, "pass_mark": 50,
             "components": [{"name": "Labs", "weight": 20, "category": "lab"}]}
GARBAGE = {"confirmed": False, "pass_mark": 50,
           "components": [{"name": "Final Exam", "weight": 85},
                          {"name": "out of 12)", "weight": 15}]}


class Row(object):
    """Only what `_item_must_be_placed` and `_gradebook_points_total` read."""

    def __init__(self, name="", course_weight=None, lms_weight=None,
                 max_points=None, is_bonus=False, excluded=False):
        self.name = name
        self.course_weight = course_weight
        self.lms_weight = lms_weight
        self.max_points = max_points
        self.is_bonus = is_bonus
        self.excluded = excluded


def _script(name):
    path = os.path.join(ROOT, "scripts", name)
    spec = importlib.util.spec_from_file_location(name[:-3], path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_script(name, *argv):
    """Run a script's `main()` and put the process back as it was.

    `sys.argv` is process state and `DATABASE_URL` is pointed at the suite's
    throwaway database by `conftest.py` -- see the note on the same helper in
    `tests/test_mapping_diagnostics.py`, where popping it broke two tests in
    a file nothing there touched.
    """
    module = _script(name)
    was_argv = list(sys.argv)
    sys.argv = [name] + [str(x) for x in argv]
    try:
        return module.main()
    finally:
        sys.argv = was_argv


def _account(client, email):
    client.post("/signup", data={"name": "T", "email": email,
                                 "password": PASSWORD}, follow_redirects=True)
    with nexora.app.app_context():
        return nexora.User.query.filter_by(email=email).first().id


def seed(nx, user_id, scheme, marks=(), items=(), document=False):
    uid = uuid4().hex[:12]
    if document:
        # The outline the re-read script would read again. Nothing else here
        # needs it: an analysis already on file is the policy, and the
        # document is only what a re-read goes back to.
        nx.db.session.add(nx.CourseContent(
            id=uuid4().hex, user_id=user_id, course_full=COURSE,
            title="THIN 1001 Course Outline", content_type="outline",
            source_uid=uid,
            content_text="Evaluation:\nLabs 20%\nMidterm 30%\nFinal Exam 50%\n"))
    nx.db.session.add(nx.CourseOutlineProfile(
        id=uuid4().hex, user_id=user_id, course_full=COURSE,
        outline_title="THIN 1001 outline", source_uid=uid if document else "",
        grading_json=json.dumps(scheme), pass_mark=50))
    for comp in scheme.get("components") or []:
        nx.db.session.add(nx.GradeEntry(
            id=uuid4().hex, user_id=user_id, course_full=COURSE,
            name=comp["name"], weight=comp["weight"],
            score=dict(marks).get(comp["name"]), max_score=100.0,
            source="" if comp["name"] in dict(marks) else ""))
    for name, weight, source in items:
        nx.db.session.add(nx.SyncedGrade(
            id=uuid4().hex, user_id=user_id, course_full=COURSE,
            origin="brightspace", item_uid="bs:%s" % name, name=name,
            grade_type="Numeric", points=8.0, max_points=10.0,
            displayed="8 / 10", map_source=source, course_weight=weight))
    nx.db.session.commit()


# --------------------------------------------- a name that is not a name

def test_the_parser_no_longer_files_a_count_as_a_component():
    """The PHYS1004 shape, end to end through the local parser: a grade table
    whose cells are "Weekly quizzes", "10" and "15%". The count cell used to
    look like a different component starting, which abandoned the real name
    and filed 15% under one called "10"."""
    out = nexora._local_outline_analysis(
        "Evaluation:\nWeekly quizzes\n10\n15%\nMidterm\n35%\nFinal Exam\n50%\n")
    names = [c["name"] for c in out["components"]]
    assert "10" not in names
    assert ("Quizzes", 15.0) in [(c["name"], c["weight"])
                                 for c in out["components"]]


def test_a_short_code_with_a_number_is_a_name():
    """The other direction, and it matters more now that an unreadable name
    blocks the confirm button: plenty of outlines label assessments A1, Q3,
    T-2, and calling those unreadable would cost a student their grade
    screen."""
    for name in ("A1", "Q3", "T-2", "MCQ1"):
        assert nexora._component_name_is_readable(name), name
    for name in ("out of 12)", "out of 12", "10", "=", "and the", "best 10 of 12"):
        assert not nexora._component_name_is_readable(name), name


def test_an_option_member_is_walked_too():
    """A scheme can state a component only inside an option, and the member
    carries its own copy of the name."""
    found = nexora._unreadable_component_names(
        {"components": [{"name": "Final Exam", "weight": 100}],
         "grading_options": [{"option_name": "Scheme 2", "components": [
             {"source": "and the", "weight": 30},
             {"source": "Final Exam", "weight": 70}]}]})
    assert [x["name"] for x in found] == ["and the"]
    assert found[0]["where"] == "Scheme 2"


def test_confirming_is_refused_while_a_name_names_nothing(client):
    """One tap, and students tap without reading. The refusal is the server's
    -- a page that hid the button would still leave the route open, and one
    of the three PHYS1004 policies in this state is already confirmed."""
    uid = _account(client, "thin-garbage@carleton.ca")
    with nexora.app.app_context():
        seed(nexora, uid, GARBAGE)

    r = client.post("/api/course/%s/outline/confirm" % COURSE)
    assert r.status_code == 409
    body = r.get_json()
    assert "out of 12)" in body["error"]
    assert body["unreadable_components"] == ["out of 12)"]

    with nexora.app.app_context():
        profile = nexora.CourseOutlineProfile.query.filter_by(
            user_id=uid, course_full=COURSE).first()
        assert json.loads(profile.grading_json).get("confirmed") is False


def test_an_ordinary_policy_still_confirms_in_one_tap(client):
    """The direction that keeps the gate honest."""
    uid = _account(client, "thin-ok@carleton.ca")
    with nexora.app.app_context():
        seed(nexora, uid, {"confirmed": False, "pass_mark": 50,
                           "components": [{"name": "Final Exam",
                                           "weight": 100}]})

    assert client.post("/api/course/%s/outline/confirm" % COURSE).status_code == 200
    with nexora.app.app_context():
        profile = nexora.CourseOutlineProfile.query.filter_by(
            user_id=uid, course_full=COURSE).first()
        assert json.loads(profile.grading_json).get("confirmed") is True


# ------------------------------------------ too thin to report a grade from

def test_a_scheme_covering_a_fifth_of_the_course_is_not_reported():
    """ELEC2607A. 20% of a course is not a course, and a sentence beside a
    wrong number is still a wrong number."""
    thin = nexora._scheme_looks_incomplete(
        LABS_ONLY, nexora._weights_do_not_total(LABS_ONLY), [])
    assert thin and thin["reason"] == "coverage"
    assert thin["coverage"] == 20.0
    assert "20% of the course" in thin["message"]


def test_a_whole_scheme_is_reported_as_usual():
    """The other direction. This is the common case and it must be silent --
    an incompleteness warning on a healthy course trains students to ignore
    the one that matters."""
    assert nexora._scheme_looks_incomplete(
        WHOLE, nexora._weights_do_not_total(WHOLE), []) is None


def test_a_scheme_that_is_merely_a_little_off_still_reports():
    """The weights tolerance answers a different question and answers it
    beside the figure. 96% is a reading with a gap in it; 20% is a reading
    that missed the outline."""
    scheme = {"confirmed": True, "components": [{"name": "Labs", "weight": 46},
                                                {"name": "Final", "weight": 50}]}
    assert nexora._weights_do_not_total(scheme) is not None
    assert nexora._scheme_looks_incomplete(
        scheme, nexora._weights_do_not_total(scheme), []) is None


def test_a_heavy_mark_with_nowhere_to_go_stops_the_figure():
    """The second reason, and the one ELEC2607A would hit even if its labs
    were worth 100: marks arrived, a model looked, nothing fitted, and they
    are too big to leave out of a grade."""
    uncovered = [{"name": "Final Exam", "must_place": True,
                  "blocks_grade": True, "unasked": False},
                 {"name": "Welcome quiz", "must_place": False,
                  "blocks_grade": False, "unasked": False}]
    thin = nexora._scheme_looks_incomplete(WHOLE, None, uncovered)
    assert thin and thin["reason"] == "unplaced"
    assert thin["items"] == ["Final Exam"]
    assert "Welcome quiz" not in thin["message"]


def test_an_item_nobody_has_been_asked_about_yet_is_not_a_reason():
    """`unasked` means the question has not been put to anything yet. A row
    waiting its turn is not evidence the outline is missing a component, and
    treating it as one would blank the grade on every first sync."""
    uncovered = [{"name": "Final Exam", "must_place": True,
                  "blocks_grade": True, "unasked": True}]
    assert nexora._scheme_looks_incomplete(WHOLE, None, uncovered) is None


def test_a_mark_worth_asking_about_is_not_a_mark_worth_withholding_a_grade():
    """BIOL1103: two orientation quizzes a model declined, with no course
    weight between them, took the whole course's figure off the page. The
    student is still asked where they go -- that is `must_place`, and it
    costs them a line. Withholding the grade needs the stricter fact."""
    uncovered = [{"name": "Lab Introduction Quiz", "must_place": True,
                  "blocks_grade": False, "unasked": False},
                 {"name": "Lab Plagiarism Quiz", "must_place": True,
                  "blocks_grade": False, "unasked": False}]
    assert nexora._scheme_looks_incomplete(WHOLE, None, uncovered) is None


def test_a_name_that_names_nothing_is_the_third_reason():
    """And it reaches the three PHYS1004 accounts, one of which confirmed
    its policy before the check existed -- blocking confirm does nothing for
    that one, so the grade screen has to answer too."""
    thin = nexora._scheme_looks_incomplete(
        GARBAGE, nexora._weights_do_not_total(GARBAGE), [])
    assert thin and thin["reason"] == "unreadable"
    assert thin["unreadable"] == ["out of 12)"]


def test_no_scheme_at_all_is_a_different_fact():
    """`_why_no_scheme` answers that one, and a "too thin" sentence on a
    course with no outline would be two empty states on one screen."""
    assert nexora._scheme_looks_incomplete({"confirmed": True,
                                            "components": []}, None, []) is None
    assert nexora._scheme_looks_incomplete(None, None, []) is None


def test_the_flag_travels_with_the_figure(client):
    """It is in the projection every screen reads, so no screen has to
    remember to ask -- the screen that forgot would be the one printing the
    number."""
    assert "scheme_incomplete" in nexora._STANDING_FIELDS
    uid = _account(client, "thin-engine@carleton.ca")
    with nexora.app.app_context():
        seed(nexora, uid, LABS_ONLY, marks=(("Labs", 80.0),))
    r = client.post("/api/course/%s/grade-outcomes" % COURSE, json={})
    assert r.status_code == 200
    thin = r.get_json().get("scheme_incomplete")
    assert thin and thin["reason"] == "coverage"


def test_the_display_rule_lives_in_one_place():
    """`static/nexora-standing.js` is what four screens read. A copy of this
    rule per page is how three of them would have kept printing the
    number."""
    body = open(os.path.join(ROOT, "static", "nexora-standing.js"),
                encoding="utf-8").read()
    assert "function schemeWarning" in body
    for fn in ("function headlineHtml", "function standingLine",
               "function previewLine"):
        start = body.index(fn)
        end = body.index("\n  }", start)
        assert "schemeWarning" in body[start:end], fn


def test_the_dashboard_card_prints_no_number(client):
    """The one card a student sees without asking for it. CHECK with a
    confident percentage beside it is still a confident percentage."""
    body = open(os.path.join(ROOT, "templates", "index.html"),
                encoding="utf-8").read()
    assert "c.grade_scheme_warning" in body
    i = body.index("grade_scheme_warning")
    assert "{% if not c.grade_scheme_warning %}<b>" in body[i:i + 1200]


# ------------------------------------ an unknown weight is not a light one

def test_an_undeniable_weight_nexora_could_not_derive_is_asked_about():
    """ECOR1034B. `Weight: 10` with a category stating no weight of its own
    gives `course_weight` None, correctly -- the 10 is category-relative, not
    10% of the course. Reading the absence as "small" filed two marks away
    silently."""
    assert nexora._item_must_be_placed(Row("Sept 21 Class Activity",
                                           course_weight=None, lms_weight=10.0))


def test_a_derived_course_weight_still_decides_where_there_is_one():
    """Both directions of the threshold, which is the course-level number and
    not the LMS's own. A 0.5% lab carries `Weight: 8.333` inside its
    category; reading that as the course weight is 16x wrong."""
    assert nexora._item_must_be_placed(Row("Project", course_weight=5.0,
                                           lms_weight=8.333))
    assert not nexora._item_must_be_placed(Row("Lab 1", course_weight=0.5,
                                               lms_weight=8.333))


def test_points_out_of_n_never_make_an_item_heavy():
    """BIOL1103, and Bassem's decision of 2026-12-09. An item's share of the
    gradebook's total points used to count as a reading of its size. It is
    not one: 23 points is 23 points, and nothing about a 23-point orientation
    quiz and a 23-point lab report says which is which. Only a weight stated
    in percent, a name that can only be a whole-course assessment, or a
    weight the LMS stated and Nexora could not convert."""
    assert not nexora._item_must_be_placed(Row("Report", max_points=97.0))
    assert not nexora._item_must_be_placed(Row("Participation", max_points=3.0))
    # The same row, once the course says how big it is.
    assert nexora._item_must_be_placed(Row("Report", course_weight=40.0,
                                           max_points=97.0))


def test_an_unweighted_orientation_quiz_never_blocks_a_grade():
    """BIOL1103 in production: "Lab Introduction Quiz" and "Lab Plagiarism
    Quiz", 23 and 22 points and no course weight, were held to be too big to
    leave out, and the whole course's grade was withheld until the student
    filed two formalities somewhere."""
    quizzes = [Row("Lab Introduction Quiz", max_points=23.0),
               Row("Lab Plagiarism Quiz", max_points=22.0)]
    for row in quizzes:
        assert nexora._looks_like_orientation_item(row)
        assert not nexora._item_must_be_placed(row)
        assert not nexora._item_blocks_a_grade(row)


def test_the_orientation_rule_is_a_precondition_not_a_word_list():
    """`_looks_non_academic`'s shape. The words are trusted only where the
    course states no weight for the row and the name is not an assessment --
    so a midterm on introductory material is a midterm, and a quiz the
    course really does weight is still asked about."""
    assert not nexora._looks_like_orientation_item(
        Row("Introduction to Thermodynamics Midterm"))
    assert not nexora._looks_like_orientation_item(
        Row("Academic Integrity Quiz", course_weight=10.0))
    assert nexora._item_must_be_placed(Row("Academic Integrity Quiz",
                                           course_weight=10.0))


def test_asking_and_blocking_are_two_questions():
    """ECOR1034B's rule and BIOL1103's rule are both kept by splitting the
    predicate: an unknown weight is not a light weight, which is why the
    student is ASKED -- and it is not evidence the course cannot be
    reported, which is why the figure is not withheld."""
    row = Row("Sept 21 Class Activity", course_weight=None, lms_weight=10.0)
    assert nexora._item_must_be_placed(row)
    assert not nexora._item_blocks_a_grade(row)
    heavy = Row("Final Exam", course_weight=50.0)
    assert nexora._item_must_be_placed(heavy)
    assert nexora._item_blocks_a_grade(heavy)


# ----------------------------------------------------- the re-read script

def test_a_re_read_refuses_to_delete_a_typed_mark(client, capsys):
    """An analysis's last act deletes every `GradeEntry` for the course,
    which is right for one a student pressed and never right for one an
    operator runs on their course from a shell: a typed mark exists nowhere
    else and no sync brings it back."""
    uid = _account(client, "thin-reread@carleton.ca")
    with nexora.app.app_context():
        seed(nexora, uid, WHOLE, marks=(("Labs", 72.0),), document=True)

    rc = run_script("reread_outline.py", "--user", uid, "--course", COURSE,
                    "--apply")
    body = capsys.readouterr().out

    assert rc == 1
    assert "Refused" in body
    assert "Labs" in body
    with nexora.app.app_context():
        assert nexora.GradeEntry.query.filter_by(
            user_id=uid, course_full=COURSE).count() == 3


def test_a_plan_writes_nothing_and_an_empty_row_does_not_block(client, capsys):
    """The other direction. A row with no score is the component list the
    analysis rebuilds anyway, so it is not a mark and must not block -- a
    refusal that fires on every course is a refusal nobody can act on."""
    uid = _account(client, "thin-plan@carleton.ca")
    with nexora.app.app_context():
        seed(nexora, uid, WHOLE, document=True)

    rc = run_script("reread_outline.py", "--user", uid, "--course", COURSE)
    body = capsys.readouterr().out

    assert rc == 0
    assert "Refused" not in body
    assert "Plan only" in body
    with nexora.app.app_context():
        profile = nexora.CourseOutlineProfile.query.filter_by(
            user_id=uid, course_full=COURSE).first()
        assert json.loads(profile.grading_json).get("confirmed") is True
