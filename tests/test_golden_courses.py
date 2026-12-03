"""Real courses Nexora got wrong, pinned exactly.

Each module in `tests/golden/` exports a `GOLDEN` dict in the shape
`tests/gradecases.py` documents, holding the REAL outline text, the REAL
gradebook rows, and the exact result a student must be shown.

**No rule in `app.py` may be written against anything in here.** These are
regression tests; the design is the general rules in CLAUDE.md, and the
patterns behind them are `tests/corpus/`. A change that makes one of these
pass by recognising its item names, its numbers or its course code has broken
the fixture rather than fixed the bug -- which is why the two suites share one
loader and one set of checkers.
"""
import importlib
import os
import pkgutil
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tests.golden as golden_pkg
from tests.gradecases import (check_components, check_course, check_pass_rules,
                              check_schemes, check_uncovered, install, rows)


def _load():
    found = []
    for mod in pkgutil.iter_modules(golden_pkg.__path__):
        module = importlib.import_module("tests.golden." + mod.name)
        if hasattr(module, "GOLDEN"):
            found.append(module.GOLDEN)
    assert found, "no golden courses found"
    return sorted(found, key=lambda g: g["slug"])


GOLDEN_COURSES = _load()
IDS = [g["slug"] for g in GOLDEN_COURSES]
every = pytest.mark.parametrize("loaded", GOLDEN_COURSES, ids=IDS, indirect=True)


@pytest.fixture()
def loaded(client, request):
    import app as nexora
    return install(client, nexora, request.param)


def _report(case, problems):
    assert not problems, case["title"] + "\n  - " + "\n  - ".join(problems)


@every
def test_every_component_reports_the_right_percentage(loaded):
    """The headline: each component's figure, to two places, and what it
    rests on. "90.6%" and "90.6% based on 3 of 4 tests" are different claims,
    and only one of them is honest while an assessment is outstanding."""
    assert not loaded["error"], loaded["error"]
    _report(loaded["case"], check_components(loaded["case"], loaded["result"]))


@every
def test_an_unwritten_assessment_is_pending_and_never_zero(loaded):
    """Brightspace publishes an unwritten assessment as `0 / max`, and a zero
    that is not a mark drags a whole standing down -- 42.75% reported to a
    student who was really on 91.7%, with "you need -0.45% on the final"
    underneath it."""
    case, result = loaded["case"], loaded["result"]
    table = rows(result)
    assert table, "no per-component breakdown"
    problems = []
    for name, want in (case["expect"].get("components") or {}).items():
        row = table.get(name) or {}
        if want.get("pending") and not row.get("pending"):
            problems.append("%s has not been written and is not pending "
                            "(percent=%s)" % (name, row.get("percent")))
        if want.get("pending") and row.get("percent") == 0:
            problems.append("%s is being counted as a real zero" % name)
    _report(case, problems)


@every
def test_a_component_says_how_it_was_calculated(loaded):
    """A figure with no account of itself cannot be checked, and a student who
    cannot check it has to take it on trust."""
    case = loaded["case"]
    table = rows(loaded["result"])
    assert table, "no per-component breakdown"
    problems = []
    for name in (case["expect"].get("components") or {}):
        row = table.get(name) or {}
        if not str(row.get("how") or "").strip():
            problems.append("%s says nothing about where its figure came from"
                            % name)
    _report(case, problems)


@every
def test_a_weight_is_never_used_as_a_max_score(loaded):
    """A component weighted 55 is not a component marked out of 55. Shown on
    the sheet it reads as a mark the student can compare against, and an
    unmarked one read "0 / 55"."""
    import app as nexora
    case = loaded["case"]
    weights = {c["name"]: float(c["weight"])
               for c in case["analysis"]["components"]}
    problems = []
    with nexora.app.app_context():
        for row in nexora.GradeEntry.query.filter_by(
                user_id=loaded["uid"], course_full=case["course"]).all():
            want = weights.get(row.name)
            if want is None or row.max_score is None:
                continue
            if abs(float(row.max_score) - want) < 0.001 and want != 100.0:
                problems.append("%s: max_score %s is its weight"
                                % (row.name, row.max_score))
    _report(case, problems)


@every
def test_items_the_outline_does_not_cover_are_flagged(loaded):
    """Silently counting one invents a scheme the outline does not state;
    silently dropping one loses a mark the student earned. Either way they are
    never told, which is what makes it a trust problem."""
    _report(loaded["case"], check_uncovered(loaded["case"], loaded["result"]))


@every
def test_a_rule_that_cannot_be_evaluated_does_not_fail_the_student(loaded):
    """`_evaluate_pass_rules` is tri-state and this is why -- in both
    directions. A labs rule reading False because no lab has been marked tells
    a student on track that they have failed; reading True because a Pre-Lab
    Quiz was mistaken for a lab tells them a requirement they have not started
    is already met."""
    if not loaded["case"]["expect"].get("pass_rules"):
        pytest.skip("no pass rules pinned for this course")
    _report(loaded["case"], check_pass_rules(loaded["case"], loaded["result"]))


@every
def test_the_course_level_figures(loaded):
    """Standing, status, and what is still needed."""
    _report(loaded["case"], check_course(loaded["case"], loaded["result"]))


@every
def test_each_alternative_scheme_reports_its_own_standing(loaded):
    """Where an outline offers two schemes the student is entitled to see both
    while neither is settled -- "the greater of the two" cannot be applied
    until the work is done."""
    if not loaded["case"]["expect"].get("scheme_standings"):
        pytest.skip("single scheme")
    _report(loaded["case"], check_schemes(loaded["case"], loaded["result"]))
