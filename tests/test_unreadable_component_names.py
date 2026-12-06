"""A component name must NAME something.

PHYS 1004 came back from the pipeline with a component literally called
`out of 12)` -- the tail half of "Quizzes (best 10 out of 12)", split across
two lines upstream and filed as an assessment carrying real weight. Twelve
synced quizzes were then mapped into it, and the student's Grades tab showed
a row called `out of 12)`.

The local parser already refuses that shape (`_looks_like_grading_label`
rejects an unbalanced trailing bracket). A model answering JSON reaches none
of that code, so the check has to sit where every path passes --
`_normalize_advanced_grading_model` -- and the test for it is that a bad name
is DETECTED and SAID, not that it is corrected: the weight is real, so
dropping the component loses marks the student earned, and renaming it would
be Nexora guessing what the outline said.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as nexora


# ---------------------------------------------------------- the name itself

def test_a_sentence_fragment_is_not_a_name():
    """The reported case, and the shapes next to it."""
    for bad in ("out of 12)", "of 12)", ")", "   ", "best 3 of 4)",
                "and the", "12%)", "[2"):
        assert not nexora._component_name_is_readable(bad), bad


def test_an_ordinary_component_name_is_left_alone():
    """Including the ones a narrower rule would have broken: a bracket that
    OPENS is ordinary ("Quizzes (best 10 of 12)"), a bonus component is a
    real component, and a name may be a single word or carry a number."""
    for good in ("Quizzes (best 10 out of 12)", "Final Exam", "Labs",
                 "Bonus Quiz", "Midterm 2", "Assignment 3 (group)",
                 "In-class participation", "Projet final"):
        assert nexora._component_name_is_readable(good), good


# ------------------------------------------------- what the analysis does

def test_an_unreadable_name_is_flagged_and_quoted_back():
    """Flagged, not fixed. The student is told which fragment Nexora read so
    they can find the line in their outline that produced it."""
    parsed = nexora._normalize_advanced_grading_model({
        "components": [{"name": "Final Exam", "weight": 60},
                       {"name": "out of 12)", "weight": 40}],
        "confidence": "high",
    })
    assert parsed["unreadable_components"] == ["out of 12)"]
    said = " ".join(
        str(x.get("description") if isinstance(x, dict) else x)
        for x in parsed.get("ambiguities") or [])
    assert "out of 12)" in said
    assert "could not read the name" in said


def test_the_weight_and_the_component_both_survive():
    """Dropping it would lose 40% of the course. The name is the problem."""
    parsed = nexora._normalize_advanced_grading_model({
        "components": [{"name": "Final Exam", "weight": 60},
                       {"name": "out of 12)", "weight": 40}],
    })
    weights = {c["name"]: c["weight"] for c in parsed["components"]}
    assert weights == {"Final Exam": 60, "out of 12)": 40}


def test_a_scheme_nexora_cannot_name_is_not_one_it_is_sure_about():
    """`high` is a claim about the whole reading, and part of this reading is
    a fragment. Capped rather than zeroed -- the weights may well be right."""
    parsed = nexora._normalize_advanced_grading_model({
        "components": [{"name": "out of 12)", "weight": 100}],
        "confidence": "high",
    })
    assert parsed["confidence"] == "medium"


def test_a_clean_scheme_says_nothing_about_names():
    """No field, no sentence, no capped confidence. A warning that fires on
    every course is a warning nobody reads."""
    parsed = nexora._normalize_advanced_grading_model({
        "components": [{"name": "Final Exam", "weight": 60},
                       {"name": "Quizzes (best 10 out of 12)", "weight": 40}],
        "confidence": "high",
    })
    assert "unreadable_components" not in parsed
    assert parsed["confidence"] == "high"
    said = " ".join(
        str(x.get("description") if isinstance(x, dict) else x)
        for x in parsed.get("ambiguities") or [])
    assert "could not read the name" not in said


def test_the_flag_clears_when_the_name_is_repaired():
    """This runs more than once on the same model down the pipeline, and the
    audit stage can replace a bad answer with a good one between passes. A
    flag that could only ever be set would outlive the thing it described."""
    parsed = nexora._normalize_advanced_grading_model({
        "components": [{"name": "out of 12)", "weight": 100}],
    })
    assert parsed["unreadable_components"]
    parsed["components"][0]["name"] = "Quizzes"
    again = nexora._normalize_advanced_grading_model(parsed)
    assert "unreadable_components" not in again


def test_saying_it_twice_does_not_say_it_twice():
    """Idempotent on the ambiguity list too: the sentence is appended, and
    two passes over one model must not leave two copies of it."""
    parsed = nexora._normalize_advanced_grading_model({
        "components": [{"name": "out of 12)", "weight": 100}],
    })
    parsed = nexora._normalize_advanced_grading_model(parsed)
    said = [str(x.get("description") if isinstance(x, dict) else x)
            for x in parsed.get("ambiguities") or []]
    assert sum(1 for x in said if "could not read the name" in x) == 1
