""""Nothing fits" is not an answer about a 50% final exam.

Three things measured on real accounts, all of them silent:

  * ELEC 2607 (user 29) had a Final Exam worth 50 and two midterms worth 20
    each recorded as `nofit` -- a model had been asked, said nothing on the
    scheme matched, and Nexora filed that as settled. 90% of the course sat
    outside the grade with the student told nothing.
  * ECOR 1034 (user 31) had two "Class Activity" items worth 10 each in the
    same state.
  * `nofit` was permanent. It is kept so the same question is not put to a
    model twice, which is right while the scheme is the one the model saw --
    and a re-analysis replaces that scheme, so the answer should have gone
    with it.

The rule is not "the model must try harder". It is that a mark this big has
to reach a human: the model's answer is still recorded (re-asking costs
quota) but as `unplaced`, which means a model looked, nothing fitted, and
the STUDENT is now being asked.

The teeth on the threshold are the two directions: a heavy item must move
out of `nofit`, and a weightless one must stay in it, or the state means
nothing.
"""

import json
import os
import sys
from uuid import uuid4

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as nexora

PASSWORD = "correct-horse-battery"
COURSE = "UNPL1001A"

SCHEME = {
    "confirmed": True,
    "pass_mark": 50,
    "components": [{"name": "Labs", "weight": 40, "category": "lab"},
                   {"name": "Assignments", "weight": 60,
                    "category": "assignment"}],
}


def _audit_script():
    """`scripts/` is not a package, so the module is loaded by path. The real
    decision is called, never restated here -- a test that copied those four
    lines in would pin its own copy of them."""
    import importlib.util
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(os.path.dirname(here), "scripts",
                        "audit_model_mappings.py")
    spec = importlib.util.spec_from_file_location("audit_model_mappings", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Row(object):
    """Only what `_item_must_be_placed` reads."""

    def __init__(self, name="", course_weight=None):
        self.name = name
        self.course_weight = course_weight


# ------------------------------------------------- which items must be placed

def test_a_heavy_item_may_not_be_filed_away():
    """ECOR 1034's shape: a name that says nothing, a weight that says a lot."""
    assert nexora._item_must_be_placed(Row("Sept 21 Class Activity", 10.0))
    assert nexora._item_must_be_placed(Row("Something unrecognisable", 5.0))


def test_an_exam_may_not_be_filed_away_even_with_no_weight():
    """Brightspace often gives Nexora no weight it can trust -- a category
    with `Weight: null` records none rather than inventing one -- so weight
    alone would have left ELEC 2607's final exactly where it was."""
    for name in ("Final Exam", "Midterm 1", "Mid-Term", "Test 3",
                 "Examination"):
        assert nexora._item_must_be_placed(Row(name, None)), name


def test_a_small_unremarkable_item_is_allowed_to_be_nofit():
    """The other direction, which is what makes the rule mean anything. An
    orientation quiz worth nothing is exactly what `nofit` is for; showing
    every one of them is how a student learns to ignore the list."""
    assert not nexora._item_must_be_placed(Row("Orientation survey", 0.0))
    assert not nexora._item_must_be_placed(Row("Syllabus acknowledgement", None))
    assert not nexora._item_must_be_placed(Row("Welcome activity", 4.9))


# ------------------------------------- a component buried inside an item name

def test_a_component_buried_in_an_item_name_is_not_that_component():
    """"Pre-Lab Quiz" against "Labs". `_stems_match` refuses it because a
    word in FRONT changes the assessment -- a substring test once answered a
    lab requirement with a Pre-Lab Quiz mark and showed a student with no lab
    marks "Labs 16/16"."""
    assert nexora._component_is_buried_in_item("Pre-Lab Quiz 1", "Labs")
    assert nexora._component_is_buried_in_item("Pre-lab quiz", "Laboratory")


def test_a_component_at_either_end_is_the_ordinary_case():
    """Buried means strictly buried. The three matching tiers exist for a
    gradebook that names an instance after its group, and a rule that caught
    those would switch the matcher off."""
    assert not nexora._component_is_buried_in_item("Assignment 3 Part B",
                                                   "Assignments")
    assert not nexora._component_is_buried_in_item("Final Exam Makeup",
                                                   "Final Exam")
    assert not nexora._component_is_buried_in_item("Week 5 Quiz", "Quizzes")
    assert not nexora._component_is_buried_in_item("Labs", "Labs")


# ------------------------------------------------ nofit is not for ever

def seed(nx, user_id, rows):
    nx.db.session.add(nx.CourseOutlineProfile(
        id=uuid4().hex, user_id=user_id, course_full=COURSE,
        outline_title="UNPL 1001 outline",
        grading_json=json.dumps(SCHEME), pass_mark=50))
    for name, source, suggested in rows:
        nx.db.session.add(nx.SyncedGrade(
            id=uuid4().hex, user_id=user_id, course_full=COURSE,
            origin="brightspace", item_uid="bs:%s" % name, name=name,
            grade_type="Numeric", points=8.0, max_points=10.0,
            # Stated, because the size of an item is the question these
            # cases are about and a fixture that leaves it out is answered
            # by whatever `_item_must_be_placed` can infer -- which now
            # includes an item's share of the gradebook's own points, and two
            # 10-point rows make every one of them half the course. Small and
            # unremarkable is the default here; the cases that are about a
            # heavy item say so in the NAME, which is the other signal.
            course_weight=0.5,
            displayed="8 / 10", map_source=source, suggested_to=suggested))
    nx.db.session.commit()


def test_a_re_analysis_reopens_what_a_model_closed(client):
    """The scheme the model was shown has been replaced, so its "nothing
    fits" is about a course that no longer exists. Leaving it makes `nofit`
    permanent: the question would never be put again."""
    client.post("/signup", data={"name": "U", "email": "unpl-reopen@carleton.ca",
                                 "password": PASSWORD}, follow_redirects=True)
    with nexora.app.app_context():
        uid = nexora.User.query.filter_by(
            email="unpl-reopen@carleton.ca").first().id
        seed(nexora, uid, [("Orientation", "nofit", ""),
                           ("Final Exam", "unplaced", ""),
                           ("Quiz 1", "unsure", "Labs"),
                           ("Lab 1", "student", ""),
                           ("Survey", "skip", ""),
                           ("Lab 2", "model", "")])
        moved = nexora._reopen_model_decided_mappings(uid, COURSE)
        nexora.db.session.commit()
        assert moved == 3
        state = {r.name: (r.map_source, r.suggested_to) for r in
                 nexora.SyncedGrade.query.filter_by(user_id=uid,
                                                    course_full=COURSE).all()}

    assert state["Orientation"] == ("none", "")
    assert state["Final Exam"] == ("none", "")
    assert state["Quiz 1"] == ("none", "")
    # The student's own answers are not a model's, and a re-read of the
    # outline is not a reason to ask them the same question again.
    assert state["Lab 1"][0] == "student"
    assert state["Survey"][0] == "skip"
    # A mapping a model APPLIED is retired by `_map_survives_a_sync` when the
    # component it named has gone, which is a different question from this.
    assert state["Lab 2"][0] == "model"


# ------------------------------------------- what the screens are handed

def test_an_unplaced_item_is_still_uncovered_and_says_it_must_be_placed(client):
    """`unplaced` is a record that the model was asked, not a mapping, so the
    item is still waiting -- and the page is told which of the waiting rows
    cannot simply be left there."""
    client.post("/signup", data={"name": "U", "email": "unpl-panel@carleton.ca",
                                 "password": PASSWORD}, follow_redirects=True)
    with nexora.app.app_context():
        uid = nexora.User.query.filter_by(
            email="unpl-panel@carleton.ca").first().id
        seed(nexora, uid, [("Final Exam", "unplaced", ""),
                           ("Orientation", "nofit", "")])

    panel = client.get("/api/course/%s/synced-grades" % COURSE).get_json()
    by_name = {x["name"]: x for x in panel["items"]}
    assert by_name["Final Exam"]["must_place"] is True
    assert by_name["Orientation"]["must_place"] is False
    # Neither is mapped, so neither is counted -- that is the whole point.
    assert by_name["Final Exam"]["mapped_to"] == ""

    with nexora.app.app_context():
        uid = nexora.User.query.filter_by(
            email="unpl-panel@carleton.ca").first().id
        waiting = {x["name"]: x for x in
                   nexora._uncovered_gradebook_items(uid, COURSE)}
    assert waiting["Final Exam"]["must_place"] is True
    # Asked already: `unplaced` records that a model looked, so a page must
    # not spend another Gemini call on it.
    assert waiting["Final Exam"]["unasked"] is False


def test_a_model_may_not_overturn_the_buried_stem_rule(client):
    """The string tiers refused Pre-Lab Quiz -> Labs on purpose. A model
    answering "Labs" is not supplying evidence they lacked; it is undoing the
    rule that exists because that exact pairing once showed a student with no
    lab marks "Labs 16/16, 100%". So the proposal is not even offered -- and
    because the item is small and unremarkable, the model's look is recorded
    as `nofit` so it is not asked again.

    The second half is what makes this pin anything: the same stub answering
    about an item the rule does NOT catch is applied as a proposal."""
    client.post("/signup", data={"name": "U", "email": "unpl-buried@carleton.ca",
                                 "password": PASSWORD}, follow_redirects=True)
    answers = {"bs:Pre-Lab Quiz 1": ("Labs", False),
               "bs:Week 5 Exercise": ("Labs", False)}
    real = nexora._model_maps_gradebook_items
    nexora._model_maps_gradebook_items = lambda items, names, course: {
        uid: answers[uid] for uid, _n in items if uid in answers}
    try:
        with nexora.app.app_context():
            uid = nexora.User.query.filter_by(
                email="unpl-buried@carleton.ca").first().id
            seed(nexora, uid, [("Pre-Lab Quiz 1", "none", ""),
                               ("Week 5 Exercise", "none", "")])
            nexora._propose_grade_mappings(uid, COURSE)
            nexora.db.session.commit()
            state = {r.name: (r.map_source, r.suggested_to, r.mapped_to)
                     for r in nexora.SyncedGrade.query.filter_by(
                         user_id=uid, course_full=COURSE).all()}
    finally:
        nexora._model_maps_gradebook_items = real

    assert state["Pre-Lab Quiz 1"] == ("nofit", "", "")
    # ...while an item the rule does not catch still becomes a proposal, so
    # this is the rule firing and not the model being ignored.
    assert state["Week 5 Exercise"] == ("unsure", "Labs", "")


def test_reverting_does_not_re_offer_the_mapping_it_undid(client):
    """`--revert` exists because somebody decided a mapping is wrong.
    Demoting it to `suggested_to` put a one-tap "Yes -- it is Labs" beside
    the item, with Nexora's name on the same wrong answer."""
    audit = _audit_script()

    client.post("/signup", data={"name": "U", "email": "unpl-revert@carleton.ca",
                                 "password": PASSWORD}, follow_redirects=True)
    with nexora.app.app_context():
        uid = nexora.User.query.filter_by(
            email="unpl-revert@carleton.ca").first().id
        seed(nexora, uid, [("Pre-Lab Quiz 1", "model", ""),
                           ("Final Exam", "model", ""),
                           ("Lab 1", "student", "")])
        rows = {r.name: r for r in nexora.SyncedGrade.query.filter_by(
            user_id=uid, course_full=COURSE).all()}
        for name in ("Pre-Lab Quiz 1", "Final Exam", "Lab 1"):
            rows[name].mapped_to = "Labs"
        nexora.db.session.commit()

        assert audit.revert_row(nexora, rows["Pre-Lab Quiz 1"])[0] is True
        assert audit.revert_row(nexora, rows["Final Exam"])[0] is True
        # A student's own decision is never undone by a script.
        done, why = audit.revert_row(nexora, rows["Lab 1"])
        nexora.db.session.commit()

        assert done is False and "student settled it" in why
        assert rows["Lab 1"].mapped_to == "Labs"
        # Nothing is offered in place of the mapping that came off.
        assert rows["Pre-Lab Quiz 1"].mapped_to == ""
        assert rows["Pre-Lab Quiz 1"].suggested_to == ""
        # ...and an item too big to leave says which kind it is.
        assert rows["Pre-Lab Quiz 1"].map_source == "nofit"
        assert rows["Final Exam"].map_source == "unplaced"


def test_the_grades_tab_renders_the_unplaced_notice(client):
    """A mark with nowhere to go was on no screen a student with an outline
    ever opened -- `#syncedBeforeOutline` is gone once there is one."""
    client.post("/signup", data={"name": "U", "email": "unpl-tab@carleton.ca",
                                 "password": PASSWORD}, follow_redirects=True)
    with nexora.app.app_context():
        uid = nexora.User.query.filter_by(
            email="unpl-tab@carleton.ca").first().id
        seed(nexora, uid, [("Final Exam", "unplaced", "")])

    body = client.get("/course/%s?tab=grades" % COURSE).get_data(as_text=True)
    assert 'id="markUnplaced"' in body
    assert "could not place" in body
