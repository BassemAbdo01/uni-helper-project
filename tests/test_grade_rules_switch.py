"""`GRADE_RULES=legacy` puts the old arithmetic back, and both directions are
pinned.

There is no staging environment and no CI, so the grade engine's rewrite ships
with a rollback that costs an environment variable rather than a revert. A
switch nobody tests is a switch that does not work when it is needed, and the
moment it is needed is the moment a student's grade is wrong on production.

Each test drives the SAME gradebook through both settings, so what is pinned
is the difference, not either number on its own. Every one of them was
confirmed to fail with the branch removed.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.gradecases import (category, definition, install, resync, rows,
                              scheme, value)

LABS_RULE = {"type": "component_minimum", "component": "Labs",
             "minimum_percent": 50,
             "message": "At least 50% on the labs is required to pass."}

# Three labs out of different totals, one of them a zero with no grade
# released, and a final nobody has sat.
CASE = {
    "slug": "rules-switch", "title": "the rollback switch", "course": "SWCH1001",
    "analysis": scheme([{"name": "Labs", "weight": 40, "category": "lab"},
                        {"name": "Final Exam", "weight": 60, "category": "exam"}],
                       pass_rules=[LABS_RULE]),
    "definitions": [
        definition(1, "Lab 1", category=1, weight=13.4, max_points=10.0),
        definition(2, "Lab 2", category=1, weight=13.3, max_points=50.0),
        definition(3, "Lab 3", category=1, weight=13.3, max_points=10.0),
        definition(9, "Final Exam", category=2, weight=60, max_points=100.0),
    ],
    "values": [value(1, 8.0, 10.0), value(2, 25.0, 50.0),
               value(3, 0.0, 10.0, displayed="")],
    "categories": [category(1, "Labs", 40), category(2, "Final Exam", 60)],
    "expect": {},
}


@pytest.fixture()
def both(client, monkeypatch):
    """(legacy result, new result) over one gradebook, one account.

    The same payload is synced twice with the flag flipped in between, which
    is exactly what setting `GRADE_RULES` on Render and letting the next sync
    run would do -- the aggregation happens at sync time, so re-reading the
    stored result would compare one engine against itself.
    """
    import app as nexora
    monkeypatch.setattr(nexora, "GRADE_RULES_LEGACY", True)
    loaded = install(client, nexora, CASE)
    legacy = loaded["result"]
    monkeypatch.setattr(nexora, "GRADE_RULES_LEGACY", False)
    return {"legacy": legacy,
            "new": resync(client, nexora, CASE, loaded["uid"])}


def test_legacy_counts_the_placeholder_zero_and_the_new_rules_do_not(both):
    """8/10 is 80% and 25/50 is 50%, so the labs are 65%. Legacy summed the
    points of all three rows -- 33 out of 70 -- and the third row is a zero
    nobody has marked, so it reported **47.14%** for a student on 65."""
    legacy = rows(both["legacy"])["Labs"]
    fresh = rows(both["new"])["Labs"]
    assert legacy["percent"] == pytest.approx(47.14, abs=0.01)
    assert fresh["percent"] == pytest.approx(65.0, abs=0.01)
    assert fresh["based_on"] == 2 and fresh["of"] == 3
    assert legacy["based_on"] == 3, "legacy read the placeholder as a mark"


def test_legacy_answers_a_requirement_from_part_of_a_term_and_the_new_rules_wait(both):
    """The labs can still finish anywhere from 43.3% to 76.6%, so the 50%
    minimum is not yet known. Legacy scored it against whatever was in."""
    def verdict(result):
        return {r["message"]: r["passed"] for r in result["pass_rules"]}[LABS_RULE["message"]]

    assert verdict(both["legacy"]) is False, \
        "legacy failed a requirement nobody can answer yet"
    assert verdict(both["new"]) is None
