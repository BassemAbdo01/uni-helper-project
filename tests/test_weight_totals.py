"""A scheme whose weights do not add up, said beside the number it ruins.

Reported from production on two real courses -- one scheme totalling 124% and
another 108% -- both rendered as an ordinary policy with a confident
percentage under them. The arithmetic existed: `_outline_model_validation`
has always flagged a total outside 99-101, excluding bonus. Three things made
it invisible:

  * it ran on two of the four analysis paths (the pipeline and an edit), not
    on the single-call analyzer or the public reader;
  * where it did run it landed in `ambiguities`, which is a chip on the
    outline section, while the official-result panel, the Grades card and the
    dashboard card printed the figure with nothing beside them;
  * and a check made at WRITE time can never reach a policy already saved --
    which is every policy, including the two reported.

So `_weights_do_not_total` is one definition, computed FRESH on every read,
and the sentence it returns is the server's: the review chip, both grade
panels, the confirm card, the Grades overview card, the dashboard card and
the public reader all print that one string.
"""

import json
import os
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASSWORD = "correct-horse-battery"
COURSE = "WGHT1000"


def _scheme(components, options=None, confirmed=True):
    out = {"confirmed": confirmed, "pass_mark": 50, "components": components,
           "rules": [], "component_minimums": [], "ambiguities": []}
    if options is not None:
        out["grading_options"] = options
    return out


# 124%, the shape that was reported: a real scheme with one weight read twice.
OVER = [
    {"name": "Assignments", "weight": 20, "category": "assignments"},
    {"name": "Labs", "weight": 24, "category": "labs"},
    {"name": "Midterm", "weight": 30, "category": "midterm"},
    {"name": "Final Exam", "weight": 50, "category": "final"},
]
EXACT = [
    {"name": "Assignments", "weight": 20, "category": "assignments"},
    {"name": "Labs", "weight": 15, "category": "labs"},
    {"name": "Midterm", "weight": 25, "category": "midterm"},
    {"name": "Final Exam", "weight": 40, "category": "final"},
]
# 104 on the page and 100 below the line: a bonus is additive and is never a
# denominator, so this adds up and must not be flagged.
WITH_BONUS = EXACT + [{"name": "Bonus participation", "weight": 4,
                       "category": "bonus"}]


@pytest.fixture()
def student(client):
    import app as nexora
    client.post("/signup", data={"name": "W", "email": "weights@carleton.ca",
                                 "password": PASSWORD})
    with nexora.app.app_context():
        return nexora.User.query.filter_by(email="weights@carleton.ca").first().id


def _seed(nexora, user_id, analysis, marks=None):
    """A saved policy, as it sits in the database today -- stored `ambiguities`
    empty, because every policy already on file was written before this
    check existed."""
    nexora.CourseOutlineProfile.query.filter_by(user_id=user_id,
                                                course_full=COURSE).delete()
    nexora.GradeEntry.query.filter_by(user_id=user_id, course_full=COURSE).delete()
    nexora.db.session.add(nexora.CourseOutlineProfile(
        id=uuid4().hex, user_id=user_id, course_full=COURSE,
        grading_json=json.dumps(analysis), pass_mark=50))
    for comp in analysis["components"]:
        nexora.db.session.add(nexora.GradeEntry(
            id=uuid4().hex, user_id=user_id, course_full=COURSE,
            name=comp["name"], weight=comp["weight"],
            category=comp.get("category") or "",
            score=(marks or {}).get(comp["name"]),
            max_score=100 if (marks or {}).get(comp["name"]) is not None else None))
    nexora.db.session.commit()


# ------------------------------------------------------------ the arithmetic

def test_a_scheme_that_adds_up_is_not_flagged(client):
    import app as nexora
    assert nexora._weights_do_not_total(_scheme(EXACT)) is None


def test_a_bonus_is_additive_and_never_a_denominator(client):
    """104 on the page, 100 below the line. `_is_bonus_label` is the one
    definition of that signal, shared with `_is_bonus_row`, and if the two
    ever disagreed an outline flagged as totalling 100% would be marked out
    of 104."""
    import app as nexora
    assert nexora._weights_do_not_total(_scheme(WITH_BONUS)) is None


def test_a_scheme_over_100_is_flagged_and_says_which_way(client):
    import app as nexora
    out = nexora._weights_do_not_total(_scheme(OVER))
    assert out and out["base"] == 124.0
    assert "124.00%" in out["message"]
    # Over and under are different facts and want different advice: a weight
    # read twice, against part of the course missing.
    assert "read twice" in out["message"]
    assert "missing" not in out["message"]


def test_a_scheme_under_100_is_flagged_as_missing_weight(client):
    import app as nexora
    short = [dict(c) for c in EXACT]
    short[-1]["weight"] = 32
    out = nexora._weights_do_not_total(_scheme(short))
    assert out and out["base"] == 92.0
    assert "missing" in out["message"]
    assert "read twice" not in out["message"]


def test_the_bonus_is_named_only_when_it_changes_the_answer(client):
    """A student whose outline really has a bonus would otherwise read "they
    add up to 124%" beside a list that visibly adds to 128 and conclude the
    warning itself is broken."""
    import app as nexora
    plain = nexora._weights_do_not_total(_scheme(OVER))
    bonused = nexora._weights_do_not_total(
        _scheme(OVER + [{"name": "Bonus quiz", "weight": 4, "category": "bonus"}]))
    assert "bonus weight excluded" not in plain["message"]
    assert "bonus weight excluded" in bonused["message"]
    assert "128.00%" in bonused["message"]


def test_nothing_to_total_is_not_a_warning(client):
    """"No components" and "the components do not add up" are different
    facts. The first is said elsewhere, and a does-not-add-up warning on a
    course with no scheme is noise -- `_evaluate_pass_rules`' rule."""
    import app as nexora
    assert nexora._weights_do_not_total(_scheme([])) is None
    assert nexora._weights_do_not_total({}) is None
    assert nexora._weights_do_not_total(None) is None


def test_it_reads_the_options_when_there_are_options(client):
    """Each option carries its own copy of the weights, so a multi-option
    course is as many totals as it has schemes -- and the bad one is named,
    because "your weights do not add up" is unactionable on a course with
    three schemes."""
    import app as nexora
    analysis = _scheme(EXACT, options=[
        {"option_name": "Standard", "components": EXACT},
        {"option_name": "Midterm transferred", "components": OVER},
    ])
    out = nexora._weights_do_not_total(analysis)
    assert out and out["scheme"] == "Midterm transferred"
    assert out["schemes_affected"] == 1
    assert "Midterm transferred" in out["message"]


def test_the_worst_scheme_is_the_one_quoted_and_the_rest_are_counted(client):
    import app as nexora
    short = [dict(c) for c in EXACT]
    short[-1]["weight"] = 35
    analysis = _scheme(EXACT, options=[
        {"option_name": "A", "components": short},     # 95, off by 5
        {"option_name": "B", "components": OVER},       # 124, off by 24
    ])
    out = nexora._weights_do_not_total(analysis)
    assert out["scheme"] == "B"
    assert out["schemes_affected"] == 2
    assert "2 of this outline" in out["message"]


def test_an_option_with_no_components_is_not_a_total(client):
    """`_check_total` already says "has no components" for that, and counting
    it as a 0% scheme would flag every course whose model emitted an empty
    option."""
    import app as nexora
    analysis = _scheme(EXACT, options=[
        {"option_name": "Standard", "components": EXACT},
        {"option_name": "Empty", "components": []},
    ])
    assert nexora._weights_do_not_total(analysis) is None


# -------------------------------------------- one definition, every consumer

def test_the_engine_carries_the_warning_beside_the_figure(student):
    import app as nexora
    with nexora.app.app_context():
        _seed(nexora, student, _scheme(OVER), marks={"Assignments": 80})
        result, error = nexora._compute_official_result(student, COURSE)
    assert error is None
    assert result["weights_suspect"]["base"] == 124.0


def test_a_scheme_that_adds_up_carries_no_warning(student):
    import app as nexora
    with nexora.app.app_context():
        _seed(nexora, student, _scheme(EXACT), marks={"Assignments": 80})
        result, error = nexora._compute_official_result(student, COURSE)
    assert error is None
    assert result["weights_suspect"] is None


def test_it_reaches_a_policy_saved_before_this_check_existed(student):
    """The reported courses were analysed months ago and their stored
    `ambiguities` says nothing about the total. A check written into the
    ANALYSIS would never reach them -- the `file_ext` lesson -- so the engine
    computes it from the scheme on every read."""
    import app as nexora
    with nexora.app.app_context():
        analysis = _scheme(OVER)
        assert analysis["ambiguities"] == []
        _seed(nexora, student, analysis)
        result, _ = nexora._compute_official_result(student, COURSE)
    assert result["weights_suspect"] is not None


def test_an_edited_weight_changes_the_answer_rather_than_leaving_a_stale_one(student):
    """The other half of computing it fresh: a stored flag would survive the
    correction that fixed it, so the student would be told to check weights
    they had just corrected."""
    import app as nexora
    with nexora.app.app_context():
        _seed(nexora, student, _scheme(OVER))
        profile = nexora.CourseOutlineProfile.query.filter_by(
            user_id=student, course_full=COURSE).first()
        profile.grading_json = json.dumps(_scheme(EXACT))
        nexora.db.session.commit()
        result, _ = nexora._compute_official_result(student, COURSE)
    assert result["weights_suspect"] is None


def test_the_projection_both_screens_read_carries_it(student):
    """`_standing_projection` is the contract four screens read. A warning
    the engine knows about and the projection drops is the warning appearing
    on one screen and not the other, which is the bug
    `static/nexora-standing.js` exists to prevent."""
    import app as nexora
    with nexora.app.app_context():
        _seed(nexora, student, _scheme(OVER), marks={"Assignments": 80})
        result, _ = nexora._compute_official_result(student, COURSE)
        projected = nexora._standing_projection(result)
    assert projected["weights_suspect"]["base"] == 124.0


def test_the_confirm_card_sees_it_before_anyone_taps_looks_right(student):
    """The one thing a student must not confirm without seeing."""
    import app as nexora
    with nexora.app.app_context():
        _seed(nexora, student, _scheme(OVER, confirmed=False))
        preview = nexora._policy_preview(student, COURSE)
    assert preview and preview["weights_suspect"] is not None


def test_the_review_chip_and_the_grade_panel_say_the_same_sentence(student):
    """One wording. It used to be built per scheme inside
    `_outline_model_validation`, so the chip on the outline section and
    anything shown beside the figure could only ever have been two
    phrasings of one fact."""
    import app as nexora
    analysis = _scheme(OVER)
    issues = nexora._outline_model_validation(analysis)
    message = nexora._weights_do_not_total(analysis)["message"]
    assert message in issues


def test_the_grades_overview_card_carries_it(student):
    import app as nexora
    with nexora.app.app_context():
        _seed(nexora, student, _scheme(OVER), marks={"Assignments": 80})
        cards = nexora._grades_overview(student, [{"code": COURSE, "name": COURSE}])
    assert cards and cards[0]["result"]["weights_suspect"] is not None


def test_the_dashboard_card_says_check_rather_than_a_bare_number(student):
    """A card has room for one word, so the marker is the card's and the
    server's sentence is its title -- the way `failed_rule` already works.

    Fully marked, because the card only ever appears once there IS an
    official grade: `_dashboard_course_grades` says nothing rather than
    saying nothing useful."""
    import app as nexora
    with nexora.app.app_context():
        _seed(nexora, student, _scheme(OVER),
              marks={c["name"]: 80 for c in OVER})
        found = nexora._dashboard_course_grades(student, [COURSE])
    assert found[COURSE]["weights_warning"]
    assert "124.00%" in found[COURSE]["weights_warning"]


def test_a_sound_scheme_leaves_the_dashboard_card_alone(student):
    import app as nexora
    with nexora.app.app_context():
        _seed(nexora, student, _scheme(EXACT),
              marks={c["name"]: 80 for c in EXACT})
        found = nexora._dashboard_course_grades(student, [COURSE])
    assert found[COURSE]["weights_warning"] == ""


def test_the_warning_never_moves_pass_or_fail(student):
    """It is a statement about the scheme, not a verdict on the student. A
    flag that could restate a passed course as failed would be the worst
    thing this app can do to someone, arriving through a warning."""
    import app as nexora
    with nexora.app.app_context():
        marks = {c["name"]: 90 for c in OVER}
        _seed(nexora, student, _scheme(OVER), marks=marks)
        result, _ = nexora._compute_official_result(student, COURSE)
    assert result["weights_suspect"] is not None
    assert result["official_status"] == "PASS"
