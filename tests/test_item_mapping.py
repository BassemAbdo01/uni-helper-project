"""Filing a grade item on the student's own scheme.

The string tiers are in `tests/corpus/item_naming.py`, which is where a rule
that can be written down belongs. This file is about the two things a string
rule must not do:

- **the model tier**, for an item three string rules refused -- `Mid_MCQ`
  against a component called `Midterm`, `PA Quiz 1` against `Tutorial
  Practices`. A model is right about those far more often than not and is
  never trusted with a grade unasked, so it APPLIES only what it was sure
  about and PROPOSES the rest.
- **asking once.** A course with one genuinely unrelated orientation quiz
  must not spend a Gemini call on every visit for the rest of term, so the
  outcome is recorded even when the outcome is "nothing fits".

And one rule the whole file rests on: nothing here can reach an item the
string tiers placed, or one the student settled.
"""

import os
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as nexora  # noqa: E402

PASSWORD = "correct-horse-battery"
SCHEME = [{"name": "Midterm", "weight": 40, "category": "exam"},
          {"name": "Final Exam", "weight": 60, "category": "exam"}]


@pytest.fixture()
def student(client):
    email = f"map{uuid4().hex[:6]}@carleton.ca"
    client.post("/signup", data={"name": "M", "email": email, "password": PASSWORD})
    with nexora.app.app_context():
        return nexora.User.query.filter_by(email=email).first().id


def policy(user_id, course="SYSC2310", scheme=SCHEME, outline=None):
    """The scheme, and optionally the outline's own words behind it.

    `outline` matters because applying a model's mapping without asking needs
    the outline to NAME the item (`_outline_names_the_item`). The default
    names the two items the model tier is tested on, so a test about which
    component the model picked is not silently a test about the gate.
    """
    import json
    if outline is None:
        outline = ("Grading scheme. Midterm 40%. Final Exam 60%. The midterm "
                   "is written in two parts, Mid_MCQ and Mid Last Question. "
                   "Tutorial practices (PA Quiz) are worth no marks.")
    with nexora.app.app_context():
        source_uid = "outline:%s" % uuid4().hex[:8]
        nexora.db.session.add(nexora.CourseContent(
            id=uuid4().hex, user_id=user_id, course_full=course,
            title="Course Outline", content_type="outline",
            source_uid=source_uid, content_text=outline))
        nexora.db.session.add(nexora.CourseOutlineProfile(
            id=uuid4().hex, user_id=user_id, course_full=course, pass_mark=50,
            source_uid=source_uid,
            grading_json=json.dumps({"components": scheme, "input_components": scheme,
                                     "pass_mark": 50, "confirmed": True})))
        for comp in scheme:
            nexora.db.session.add(nexora.GradeEntry(
                id=uuid4().hex, user_id=user_id, course_full=course,
                name=comp["name"], weight=comp["weight"],
                category=comp["category"], score=None, max_score=None))
        nexora.db.session.commit()


def item(user_id, name, course="SYSC2310", *, uid=None, mapped="", source="none",
         points=8.0, out_of=10.0, course_weight=0.5):
    """One synced grade item.

    `course_weight` is stated, and small by default, because how BIG an item
    is decides whether "nothing fits" may be the last word about it
    (`_item_must_be_placed`). A fixture that leaves it out is answered by
    whatever can be inferred instead -- including the item's share of the
    gradebook's own points, and a one-row gradebook makes that row 100% of
    the course. These cases are about which TIER places an item, so they say
    "small and unremarkable" and the ones that are about size say so.
    """
    uid = uid or ("g:" + name)
    with nexora.app.app_context():
        nexora.db.session.add(nexora.SyncedGrade(
            id=uuid4().hex, user_id=user_id, course_full=course, origin="brightspace",
            item_uid=uid, name=name, grade_type="Numeric", points=points,
            max_points=out_of, displayed="%g / %g" % (points, out_of),
            course_weight=course_weight,
            mapped_to=mapped, map_source=source))
        nexora.db.session.commit()
    return uid


def row(user_id, uid, course="SYSC2310"):
    with nexora.app.app_context():
        return nexora.SyncedGrade.query.filter_by(
            user_id=user_id, course_full=course, item_uid=uid).first()


def mapping_reply(reply, calls=None):
    """A `_gemini_json` stand-in that answers only the mapping call.

    Discriminated on this prompt's own wording: every other Gemini-backed
    feature calls the same function, and replying to all of them would hand
    one of them an answer shaped for a different question.
    """
    def call(system, user, *args, **kwargs):
        if "grade book items" in system or "grade book item" in system:
            if calls is not None:
                calls.append(user)
            if isinstance(reply, Exception):
                raise reply
            return reply
        raise RuntimeError("Gemini is not configured")
    return call


def propose(monkeypatch, user_id, reply, course="SYSC2310", calls=None):
    monkeypatch.setattr(nexora, "_gemini_json", mapping_reply(reply, calls))
    with nexora.app.app_context():
        return nexora._propose_grade_mappings(user_id, course)


# --------------------------------------------------------------------------
# the model may only ever choose from the list the server built
# --------------------------------------------------------------------------

def test_the_model_picks_one_of_the_components_it_was_given(client, student, monkeypatch):
    policy(student)
    uid = item(student, "Mid_MCQ")

    applied, proposed, asked = propose(
        monkeypatch, student, {"map": [{"item": 1, "component": 1, "sure": True}]})
    assert (applied, proposed, asked) == (1, 0, 1)
    assert row(student, uid).mapped_to == "Midterm"
    assert row(student, uid).map_source == "model"


def test_a_component_the_model_invents_can_never_come_back(client, student, monkeypatch):
    """It answers with a NUMBER, so there is nothing for a hallucinated name to
    travel on -- the `_model_confirms_the_outline` and `_resolve_known_course`
    rule. A mark filed under a component the scheme does not have is a mark
    nothing can ever read."""
    policy(student)
    uid = item(student, "Mid_MCQ")

    applied, _proposed, _asked = propose(
        monkeypatch, student,
        {"map": [{"item": 1, "component": "Comprehensive Viva", "sure": True}]})
    assert applied == 0
    assert row(student, uid).mapped_to == ""


@pytest.mark.parametrize("where", [3, 99, -1])
def test_a_number_outside_the_list_is_refused(client, student, monkeypatch, where):
    """Never clamped to the nearest component: the nearest one is not a
    reading of anything."""
    policy(student)
    uid = item(student, "Mid_MCQ")

    applied, proposed, _asked = propose(
        monkeypatch, student,
        {"map": [{"item": 1, "component": where, "sure": True}]})
    assert (applied, proposed) == (0, 0)
    assert row(student, uid).mapped_to == ""


def test_an_item_number_outside_the_list_is_refused(client, student, monkeypatch):
    policy(student)
    uid = item(student, "Mid_MCQ")

    propose(monkeypatch, student,
            {"map": [{"item": 7, "component": 1, "sure": True}]})
    assert row(student, uid).mapped_to == ""


def test_a_reply_wrapped_in_a_list_is_unwrapped(client, student, monkeypatch):
    """flash-lite does this often enough that reading it as "nothing matched"
    would be the commonest failure -- the `_outline_amendment_edits` trap."""
    policy(student)
    uid = item(student, "Mid_MCQ")

    propose(monkeypatch, student,
            [{"map": [{"item": 1, "component": 1, "sure": True}]}])
    assert row(student, uid).mapped_to == "Midterm"


def test_a_model_that_cannot_be_reached_changes_nothing(client, student, monkeypatch):
    """No Gemini key, a 429, a timeout. A self-hosted install behaves exactly
    as this did before the tier existed."""
    policy(student)
    uid = item(student, "Mid_MCQ")

    assert propose(monkeypatch, student, RuntimeError("429")) == (0, 0, 0)
    assert row(student, uid).mapped_to == ""
    assert row(student, uid).map_source == "none"


# --------------------------------------------------------------------------
# sure applies, unsure proposes, and only the student's yes writes a grade
# --------------------------------------------------------------------------

def test_an_unsure_answer_is_a_proposal_and_nothing_else(client, student, monkeypatch):
    """"Never auto-map with low confidence." The proposal is shown with a yes
    and a no beside it; the component figure does not move until one is
    pressed."""
    policy(student)
    uid = item(student, "PA Quiz 1")

    applied, proposed, asked = propose(
        monkeypatch, student, {"map": [{"item": 1, "component": 1, "sure": False}]})
    assert (applied, proposed, asked) == (0, 1, 1)
    stored = row(student, uid)
    assert stored.mapped_to == ""
    assert stored.suggested_to == "Midterm"
    assert stored.map_source == "unsure"


def test_a_proposal_is_still_an_uncovered_item(client, student, monkeypatch):
    """It has not been counted, so saying otherwise would be the app claiming
    a mark it has not applied."""
    policy(student)
    item(student, "PA Quiz 1")
    propose(monkeypatch, student, {"map": [{"item": 1, "component": 1, "sure": False}]})

    with nexora.app.app_context():
        found = nexora._uncovered_gradebook_items(student, "SYSC2310")
    assert [x["name"] for x in found] == ["PA Quiz 1"]
    assert found[0]["suggested"] == "Midterm"
    assert found[0]["unasked"] is False


def test_the_student_accepting_a_proposal_is_what_applies_it(client, student, monkeypatch):
    policy(student)
    uid = item(student, "PA Quiz 1")
    propose(monkeypatch, student, {"map": [{"item": 1, "component": 1, "sure": False}]})

    res = client.post("/api/course/SYSC2310/synced-grades/map",
                      json={"item_uid": uid, "component": "Midterm"})
    assert res.status_code == 200
    stored = row(student, uid)
    assert stored.mapped_to == "Midterm"
    assert stored.map_source == "student"


def test_a_proposal_the_student_declines_is_not_proposed_again(client, student,
                                                               monkeypatch):
    policy(student)
    uid = item(student, "PA Quiz 1")
    propose(monkeypatch, student, {"map": [{"item": 1, "component": 1, "sure": False}]})
    client.post("/api/course/SYSC2310/synced-grades/map",
                json={"item_uid": uid, "component": ""})

    calls = []
    assert propose(monkeypatch, student, {"map": []}, calls=calls) == (0, 0, 0)
    assert calls == [], "a settled item was put to the model again"
    assert row(student, uid).map_source == "skip"


# --------------------------------------------------------------------------
# asked once, whatever the answer
# --------------------------------------------------------------------------

def test_nothing_fits_is_an_answer_and_is_remembered(client, student, monkeypatch):
    """A course with one safety-training quiz in it would otherwise spend a
    Gemini call every time the student opened their grades, for ever."""
    policy(student)
    uid = item(student, "FED Student Health and Safety Awareness Training Quiz")

    applied, proposed, asked = propose(
        monkeypatch, student, {"map": [{"item": 1, "component": 0, "sure": True}]})
    assert (applied, proposed, asked) == (0, 0, 1)
    assert row(student, uid).map_source == "nofit"

    calls = []
    assert propose(monkeypatch, student, {"map": []}, calls=calls) == (0, 0, 0)
    assert calls == []


def test_an_item_the_string_tiers_placed_is_never_put_to_a_model(client, student,
                                                                 monkeypatch):
    """Spending quota to re-decide something a stated rule already settled,
    and risking a worse answer for it."""
    policy(student)
    item(student, "Midterm_Total", mapped="Midterm", source="name")

    calls = []
    assert propose(monkeypatch, student, {"map": []}, calls=calls) == (0, 0, 0)
    assert calls == []


def test_a_course_with_no_components_is_not_put_to_a_model(client, student,
                                                           monkeypatch):
    """There is no list for it to choose from, so the call could only invent
    one."""
    item(student, "Mid_MCQ")

    calls = []
    assert propose(monkeypatch, student, {"map": []}, calls=calls) == (0, 0, 0)
    assert calls == []


# --------------------------------------------------------------------------
# what a later sync may undo
# --------------------------------------------------------------------------

def _resync(client, course="SYSC2310", items=()):
    token = client.post("/api/sync/extension-key").get_json()["token"]
    return client.post("/api/sync/grades", json={
        "course": course,
        "definitions": [{"Id": i + 1, "Name": name, "CategoryId": 0,
                         "GradeType": "Numeric", "MaxPoints": 10.0, "Weight": None,
                         "IsBonus": False,
                         "ExcludeFromFinalGradeCalculation": False,
                         "AssociatedTool": None}
                        for i, name in enumerate(items)],
        "values": [{"GradeObjectIdentifier": i + 1, "PointsNumerator": 8.0,
                    "PointsDenominator": 10.0, "DisplayedGrade": "8 / 10",
                    "Comments": {"Text": "", "Html": ""}, "ReleasedDate": None,
                    "LastModified": "2026-11-02T18:30:00.000Z"}
                   for i, name in enumerate(items)],
        "categories": [],
    }, headers={"Authorization": "Bearer " + token})


def test_a_model_mapping_survives_the_next_sync(client, student, monkeypatch):
    """The string tiers run again on every sync and would answer "none" again,
    so without this the model's answer is wiped and re-bought every half
    hour."""
    policy(student)
    item(student, "Mid_MCQ", uid="bs:1")
    propose(monkeypatch, student, {"map": [{"item": 1, "component": 1, "sure": True}]})

    assert _resync(client, items=["Mid_MCQ"]).status_code == 200
    stored = row(student, "bs:1")
    assert stored.mapped_to == "Midterm"
    assert stored.map_source == "model"


def test_a_proposal_for_a_component_that_has_gone_is_decided_again(client, student,
                                                                   monkeypatch):
    """A re-analysed outline can rename or drop a component. A proposal left
    pointing at one that no longer exists is worse than none, because the
    string tiers now have a different answer and would never get to give it."""
    import json
    policy(student)
    item(student, "Mid_MCQ", uid="bs:1")
    propose(monkeypatch, student, {"map": [{"item": 1, "component": 1, "sure": True}]})

    replacement = [{"name": "Mid_MCQ", "weight": 40, "category": "exam"},
                   {"name": "Final Exam", "weight": 60, "category": "exam"}]
    with nexora.app.app_context():
        profile = nexora.CourseOutlineProfile.query.filter_by(
            user_id=student, course_full="SYSC2310").first()
        profile.grading_json = json.dumps({"components": replacement,
                                           "input_components": replacement,
                                           "pass_mark": 50, "confirmed": True})
        old = nexora.GradeEntry.query.filter_by(user_id=student,
                                                course_full="SYSC2310",
                                                name="Midterm").first()
        old.name = "Mid_MCQ"
        nexora.db.session.commit()

    assert _resync(client, items=["Mid_MCQ"]).status_code == 200
    stored = row(student, "bs:1")
    assert stored.map_source == "name", "the string tiers never got to re-decide"
    assert stored.mapped_to == "Mid_MCQ"


def test_a_student_mapping_outranks_everything(client, student, monkeypatch):
    policy(student)
    uid = item(student, "Mid_MCQ", uid="bs:1", mapped="Final Exam", source="student")

    calls = []
    propose(monkeypatch, student, {"map": []}, calls=calls)
    assert calls == []
    assert _resync(client, items=["Mid_MCQ"]).status_code == 200
    stored = row(student, uid)
    assert stored.mapped_to == "Final Exam"
    assert stored.map_source == "student"


# --------------------------------------------------------------------------
# the route
# --------------------------------------------------------------------------

def test_the_panel_carries_the_proposal_and_whether_anything_is_left_to_ask(
        client, student, monkeypatch):
    """The page needs both: `suggested` is what it renders beside the item, and
    `unasked` is what decides whether it asks at all -- without the second, a
    course whose one stray item is a safety quiz spends a Gemini call every
    time its grades are opened."""
    policy(student)
    item(student, "PA Quiz 1", uid="bs:1")
    panel = client.get("/api/course/SYSC2310/synced-grades").get_json()
    row_one = next(x for x in panel["items"] if x["item_uid"] == "bs:1")
    assert row_one["unasked"] is True and row_one["suggested"] == ""

    propose(monkeypatch, student, {"map": [{"item": 1, "component": 1, "sure": False}]})
    panel = client.get("/api/course/SYSC2310/synced-grades").get_json()
    row_one = next(x for x in panel["items"] if x["item_uid"] == "bs:1")
    assert row_one["unasked"] is False
    assert row_one["suggested"] == "Midterm"
    assert row_one["mapped_to"] == "", "a proposal is not a mapping"


def test_the_route_needs_an_account(client):
    assert client.post("/api/course/SYSC2310/synced-grades/propose").status_code in (
        302, 401)


def test_a_prefetch_cannot_spend_the_quota(client, student):
    """POST, not GET: it reaches Gemini and it writes."""
    assert client.get("/api/course/SYSC2310/synced-grades/propose").status_code == 405


def test_the_route_is_rate_limited_like_every_other_ai_route():
    """CLAUDE.md's rule is that the question is not "does this call Gemini" but
    "can anything it calls reach Gemini". The limit is on THIS route rather
    than on the sync because a first sync imports every course a student has
    ever taken, and a model call per course would spend the whole free key on
    the one path that must not be slow."""
    import inspect
    import re

    source = inspect.getsource(nexora)

    def decorators(name):
        before = source[:source.index(f"\ndef {name}(")]
        return re.findall(r"^@(\S+)", before.rsplit("\n\n", 1)[-1], re.M)

    assert "ai_limit" in decorators("propose_synced_grade_mapping")
    assert "login_required" in decorators("propose_synced_grade_mapping")
    # and NOT on the bulk sync path, which stays deterministic
    assert "ai_limit" not in decorators("sync_grades")


# --------------------------------------------------------------------------
# a stored key is not a matching key
# --------------------------------------------------------------------------

def test_improving_the_matcher_did_not_move_a_stored_calendar_id(client):
    """`_outline_date_uid` is the only place a stem reaches the database, and
    its whole job is to be stable: it is what stops a date the student deleted
    from coming back on the next page load. Splitting the case boundary made
    `_assessment_stem` better and would have changed every uid with a camelCase
    title in it, silently un-dismissing those entries."""
    from datetime import date

    day = date(2026, 10, 30)
    assert nexora._outline_date_uid("SYSC2310", day, "FinalExam").endswith("finalexam")
    assert nexora._frozen_stem("FinalExam") == "finalexam"
    # ...while the matcher reads it as the two words it is
    assert nexora._assessment_stem("FinalExam") == "final exam"


# --------------------------------------------------------------------------
# a numbered item belongs to the SAME-numbered component, or to a family
# --------------------------------------------------------------------------
#
# The end-to-end shapes are corpus cases N7-N10. These pin the string rules
# underneath them one at a time, because the corpus could not: with every
# case written and passing, five of the eight rules could be switched off
# without a single red. A rule nothing fails for is a rule nobody is keeping.


def placed(item, *components):
    return nexora._match_assessment(item, {c: c for c in components})


def test_the_family_tier_checks_the_number_too():
    """Not only the first tier. The reported MATH1005B case is decided by
    `_stems_match`, so a gate on that tier alone looks sufficient and leaves
    `_belongs_to_family` free to reach "Lab 10" with Lab 1's mark -- which it
    did, because `_assessment_stem("Lab 10")` is "lab" and a numbered
    component was being read as a family.

    This shape reaches the family tier and nothing else: "lab" does not prefix
    "weekly lab", so the first tier refuses, and only the family rule's
    suffix direction can place it.
    """
    assert placed("Lab 1", "Weekly Lab 1", "Weekly Lab 10") == "Weekly Lab 1"
    assert placed("Lab 10", "Weekly Lab 1", "Weekly Lab 10") == "Weekly Lab 10"


def test_a_number_that_states_a_RULE_is_not_an_index():
    """"Tests 1-4" is a group and every test belongs to it. Reading the 4 as
    an index would leave three of four marks with nowhere to go, which is a
    component that silently never fills -- and the trailing-number test alone
    cannot see it, because the name ends in a number. Two numbers is the
    signal."""
    assert nexora._component_index("Tests 1-4") is None
    for number in (1, 2, 3, 4):
        assert placed("Test %d" % number, "Tests 1-4") == "Tests 1-4"


def test_an_index_is_written_last_and_anything_else_is_a_title():
    """"Unit 3 Assignments" is the third unit's assignments -- a group of
    them -- not assignment number three. A number with words after it is part
    of a name, so the component carries no index and takes every instance."""
    assert nexora._component_index("Unit 3 Assignments") is None
    assert placed("Assignment 1", "Unit 3 Assignments") == "Unit 3 Assignments"
    # ...while the same number written last IS an index
    assert nexora._component_index("Assignment 3") == 3
    assert placed("Assignment 1", "Assignment 3") is None


def test_a_price_in_the_name_is_not_a_number_the_match_may_use():
    """The reported items were "Test 1 (out of 30)". The first number is the
    instance either way, so the item side survives without stripping -- the
    COMPONENT side does not. An outline transcribed as "Quiz 1 (out of 20)"
    carries two numbers, which reads as a group, and a group takes every
    quiz: Quiz 2's mark lands on Quiz 1, the reported bug arriving from the
    other side of the comparison."""
    assert nexora._component_index("Quiz 1 (out of 20)") == 1
    assert placed("Quiz 2", "Quiz 1 (out of 20)", "Quiz 2 (out of 20)") == "Quiz 2 (out of 20)"


def test_a_course_codes_digits_are_not_an_instance_number():
    """A deadline's own title reaches `_match_assessment` through the id tier,
    and a university prints the course code on it. Unstripped, the item's
    number reads as 2004 and a component called "Lab 9" is refused -- which
    was already true of `_instance_head` before the number rule existed, so
    "SYSC2004A Lab 09" reached no component at all."""
    assert nexora._item_index("SYSC2004A Lab 09") == 9
    assert placed("SYSC2004A Lab 09", "Lab 9", "Lab 10") == "Lab 9"
    # Four digits exactly, and the item keeps a three-digit number of its own.
    assert nexora._item_index("Test 100") == 100


def test_an_abbreviation_reaches_the_component_that_spells_it_out():
    """Reported from production. BIOL1103 publishes "Lab 1 Assignment"..
    "Lab 4 Assignment" against a component the outline calls "Laboratory", so
    the item stem is `lab assignment` and the component's is `laboratory`.
    `_stems_match` compares token by token -- which is what stops a Pre-Lab
    Quiz answering a lab requirement -- so nothing could see that those are
    one word, and four marks were left out of a component worth 40% of the
    course."""
    assert placed("Lab 1 Assignment", "Laboratory") == "Laboratory"
    assert placed("Lab 4 Assignment", "Laboratory") == "Laboratory"
    # Either side may be the abbreviated one: the grade book writes whichever
    # the instructor typed and so does the outline.
    assert placed("Laboratory 2", "Labs") == "Labs"
    assert placed("Final Examination", "Final Exam") == "Final Exam"
    assert placed("Assn 3", "Assignments") == "Assignments"


def test_the_pairs_are_a_closed_list_and_never_a_prefix_rule():
    """The whole safety argument. "lab" is a prefix of "label", "labelling"
    and "labour", and a prefix rule would file every one of them under the
    laboratory component -- the "Labs 16/16" bug, where a quiz answered a lab
    requirement for a student with no lab marks at all."""
    assert placed("Labelling Exercise 1", "Laboratory") is None
    assert placed("Labour Economics Essay", "Labs") is None
    assert nexora._same_token("lab", "label") is False
    assert nexora._same_token("lab", "laboratory") is True


def test_a_word_in_front_still_changes_the_assessment():
    """The abbreviation rule works one token at a time, so it cannot widen
    `_stems_match` into containment. A pre-lab quiz is not a laboratory mark
    whichever way either name is spelled."""
    assert placed("Pre-Lab Quiz 1", "Laboratory") is None
    assert placed("Pre-Lab Quiz 1", "Labs") is None


def test_no_stored_key_passes_through_the_abbreviation_rule():
    """`_outline_date_uid` is the only place a stem is written to the
    database and its whole job is to be stable -- a changed key silently
    un-dismisses a calendar entry the student deleted. `_frozen_stem` has its
    own implementation for exactly that reason, and the abbreviation list is
    reached only from `_same_token`."""
    assert nexora._frozen_stem("Lab 1 Assignment") == "lab assignment"
    assert nexora._frozen_stem("Laboratory") == "laboratory"


# --------------------------------------------------------------------------
# sure is no longer enough: the outline has to name the item
# --------------------------------------------------------------------------

def test_a_sure_answer_the_outline_never_mentions_is_only_a_proposal(
        client, student, monkeypatch):
    """The 54-row audit. `--propose` applied every mapping a model called
    `sure`, and one of them filed an academic-integrity quiz into a graded
    component -- a mark the outline never promised, dragging the component
    down with nothing on screen to say so. Confidence is the model's opinion
    of itself; the outline is evidence."""
    policy(student, outline="Midterm 40%. Final Exam 60%.")
    uid = item(student, "Academic Integrity Quiz")

    applied, proposed, asked = propose(
        monkeypatch, student, {"map": [{"item": 1, "component": 1, "sure": True}]})
    assert (applied, proposed, asked) == (0, 1, 1)
    assert row(student, uid).mapped_to == ""
    assert row(student, uid).map_source == "unsure"
    # The guess is kept, because the student still has to be able to say yes.
    assert row(student, uid).suggested_to == "Midterm"


def test_an_item_the_outline_names_is_still_applied(client, student, monkeypatch):
    """The gate must not turn the model tier off. ELEC2501B's "PA Quiz 1"
    against "Tutorial Practices" is the case it exists for, and an outline
    that names the practices is exactly the evidence that was missing."""
    policy(student, scheme=[{"name": "Tutorial Practices", "weight": 10,
                             "category": "assessment"},
                            {"name": "Final Exam", "weight": 90,
                             "category": "exam"}],
           outline="Tutorial practices 10%, run as PA Quizzes. Final Exam 90%.")
    uid = item(student, "PA Quiz 1")

    applied, proposed, asked = propose(
        monkeypatch, student, {"map": [{"item": 1, "component": 1, "sure": True}]})
    assert (applied, proposed, asked) == (1, 0, 1)
    assert row(student, uid).map_source == "model"
    assert row(student, uid).mapped_to == "Tutorial Practices"


def test_the_category_may_be_what_the_outline_names(client, student, monkeypatch):
    """An outline prices a CATEGORY far more often than it lists every
    instance: "Quizzes 20%" and nothing about quiz 7."""
    policy(student, outline="Midterm 40%. Final Exam 60%. Midterm quizzes count.")
    with nexora.app.app_context():
        nexora.db.session.add(nexora.SyncedGrade(
            id=uuid4().hex, user_id=student, course_full="SYSC2310",
            origin="brightspace", item_uid="bs:cat", name="W7Q",
            category_name="Midterm Quizzes", grade_type="Numeric",
            points=8.0, max_points=10.0, displayed="8 / 10"))
        nexora.db.session.commit()

    applied, _proposed, _asked = propose(
        monkeypatch, student, {"map": [{"item": 1, "component": 1, "sure": True}]})
    assert applied == 1
    assert row(student, "bs:cat").map_source == "model"


def test_the_outline_is_read_as_tokens_and_never_as_a_substring():
    """`_verify_contacts`' lesson: `value in source` passes "Lab" against
    "Labelling" and "a.patel@" against "anita.patel@". A gate that can be
    satisfied by a word that merely CONTAINS the item's name is not a gate."""
    assert nexora._outline_names_the_item(
        "Labelling exercises are not assessed.", "Lab") == ""
    assert nexora._outline_names_the_item(
        "Labour economics is the theme.", "Labs") == ""
    # The closed abbreviation list is deliberate and is not a substring leak:
    # an outline writes "Laboratory" where the grade book writes "Lab".
    assert nexora._outline_names_the_item(
        "Laboratory work is 40%.", "Lab") == "laboratory"


def test_the_window_is_the_items_own_width_and_that_asymmetry_is_the_point():
    """A LONGER item name cannot be satisfied by a shorter mention.

    This is the direction the audit cared about: "Academic Integrity Quiz"
    must not be licensed by an outline that merely says "quiz" somewhere, and
    it is not -- the window is three words wide, so the outline has to say all
    three. The reverse is deliberately weaker: an item called "Quiz" IS named
    by the word "quiz", even inside a longer phrase, and refusing that would
    only turn the gate into a second matcher that disagrees with the first.
    """
    assert nexora._outline_names_the_item(
        "Quizzes are worth 20%.", "Academic Integrity Quiz") == ""
    assert nexora._outline_names_the_item(
        "The academic integrity quiz carries 2%.",
        "Academic Integrity Quiz") == "academic integrity quiz"


def test_an_instance_number_is_not_required_of_the_outline():
    """An outline says "Quizzes 20%" and the grade book says "Quiz 3". The
    instance number is the grade book's and requiring it would refuse every
    numbered item, which is most of them."""
    body = "Assignments are worth 30% in total."
    # The answer is the outline's word as the matcher reduces it -- the stem,
    # singular, which is the same reduction `_match_assessment` compares.
    assert nexora._outline_names_the_item(body, "Assignment 4") == "assignment"
    assert nexora._outline_names_the_item(body, "Assignments") == "assignment"


def test_an_outline_nexora_cannot_read_is_not_permission(client, student,
                                                         monkeypatch):
    """A course whose outline text never arrived must not auto-apply
    everything by default. "If Nexora is not sure, it says so" -- a missing
    document is the least sure it gets."""
    assert nexora._outline_names_the_item("", "Midterm") == ""
    policy(student, outline="")
    uid = item(student, "Mid_MCQ")

    applied, proposed, _asked = propose(
        monkeypatch, student, {"map": [{"item": 1, "component": 1, "sure": True}]})
    assert (applied, proposed) == (0, 1)
    assert row(student, uid).map_source == "unsure"


# --------------------------------------------------------------------------
# a formality the course states no weight for is not part of the scheme
# --------------------------------------------------------------------------

def test_an_orientation_quiz_is_not_filed_under_the_component_it_sounds_like():
    """BIOL1103's "Lab Plagiarism Quiz" against an outline stating "Labs".

    The name tiers place it: "lab" is a prefix of "labs" on a token boundary
    and nothing is buried, so a 100% formality was folding into the lab
    average and MOVING a mark. The id tier still runs, because an explicit
    tool link is the LMS saying so rather than a word rule guessing.
    """
    catalogue, index = [{"name": "Labs"}, {"name": "Final Exam"}], {}
    quiz = {"name": "Lab Plagiarism Quiz", "category_name": "Course Orientation",
            "course_weight": None}
    assert nexora._map_grade_item(quiz, catalogue, index)[0] == ""
    # The same row once the course says how big it is: an ordinary lab item.
    assert nexora._map_grade_item(dict(quiz, course_weight=4.0),
                                  catalogue, index)[0] == "Labs"
    # And an ordinary lab is untouched by any of it.
    assert nexora._map_grade_item({"name": "Lab 3", "course_weight": None},
                                  catalogue, index)[0] == "Labs"


def test_a_model_may_not_overturn_the_formality_rule_either(client, student,
                                                            monkeypatch):
    """`_component_is_buried_in_item`'s rule, same shape: the string tiers
    refused this on a stated rule, so a model saying otherwise is overturning
    it rather than adding evidence. Only the outline naming the item may."""
    policy(student, scheme=[{"name": "Quizzes", "weight": 100, "category": "quiz"}],
           outline="Grading scheme. Quizzes 100%.")
    uid = item(student, "Academic Integrity Quiz", course_weight=None)

    applied, proposed, asked = propose(
        monkeypatch, student, {"map": [{"item": 1, "component": 1, "sure": True}]})
    assert (applied, proposed, asked) == (0, 0, 1)
    settled = row(student, uid)
    assert settled.mapped_to == ""
    assert settled.suggested_to == ""
    # Asked once, and recorded, so the question is not put to a model again.
    assert settled.map_source in ("nofit", "unplaced")


def test_an_outline_that_names_it_is_still_the_way_in(client, student, monkeypatch):
    """The formality rule is a default, not a verdict. A course whose outline
    really does count its integrity quiz says so in its own words, and that
    is the one thing allowed to overturn a word rule."""
    policy(student, scheme=[{"name": "Quizzes", "weight": 100, "category": "quiz"}],
           outline="Grading scheme. The academic integrity quiz is part of the "
                   "Quizzes component, worth 100%.")
    uid = item(student, "Academic Integrity Quiz", course_weight=None)

    applied, _proposed, _asked = propose(
        monkeypatch, student, {"map": [{"item": 1, "component": 1, "sure": True}]})
    assert applied == 1
    assert row(student, uid).mapped_to == "Quizzes"
