"""The figure under the mark boxes is a contribution, and has to say so.

The grade calculator printed `19.00 of 25 pts` beneath a midterm the student
had entered as 38/50. Those are weight points -- percent x weight -- and the
figure is worth showing. What made it dangerous is where it sits and what the
other rows teach:

    Assignments   17 / 20    "17.00 of 20 pts"   <- the real mark, by accident
    Labs          12 / 15    "12.00 of 15 pts"   <- the real mark, by accident
    Midterm       38 / 50    "19.00 of 25 pts"   <- reads as a wrong mark

Two rows in an ordinary course match the entered mark by coincidence, because
a component marked out of its own weight is common. That trains the reading,
and then the one row where weight and maximum differ looks like Nexora
recording the wrong number -- on the page whose entire job is to be right
about marks.

These tests are on the TEMPLATE text rather than on rendered output because
the line is built in JavaScript from `components[i]`, which no server-side
render produces. What they pin is the rule, not the wording: the line names
what the figure does, and shows the mark it came from.
"""

import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

HERE = os.path.dirname(os.path.abspath(__file__))
CALC = os.path.join(os.path.dirname(HERE), "templates", "grade_calculator.html")


def source():
    with open(CALC, encoding="utf-8") as handle:
        return handle.read()


def contribution_branch(text):
    """The `else` arm of el.refresh that paints a marked component."""
    start = text.index("contribution.replaceChildren()")
    return text[start:start + 1200]


def test_the_line_says_what_the_number_does():
    """"19.00" alone is a quantity; "adds 19.00" is a claim about the grade.

    This is the whole defect in one word. Without a verb the figure is a bare
    pair of numbers sitting under two mark boxes, and a bare pair of numbers
    there is read as a mark.
    """
    branch = contribution_branch(source())
    assert "adds " in branch
    assert "final grade" in branch


def test_the_entered_mark_is_shown_beside_it():
    """The contribution and the mark it came from, on one line.

    A student who can see `38/50` next to `19.00` cannot mistake the second
    for the first. Reading them off two different parts of the card is what
    made the confusion possible.
    """
    branch = contribution_branch(source())
    assert "components[i].earned" in branch and "components[i].outOf" in branch


def test_it_never_prints_a_bare_out_of_again():
    """`of 25 pts` is the exact string that reads as a maximum.

    `pts` after a weight is the trap: the student has just typed a mark into a
    box labelled "of", so another "of N" underneath is read as the same kind
    of thing.
    """
    text = source()
    assert "of ${w} pts" not in text
    assert " pts`" not in text


def test_the_explanation_spells_out_the_whole_chain():
    """The hover says mark, percentage, weight and contribution in a sentence.

    Nothing on the card depends on it -- the line is meant to stand alone --
    but a student who is unsure has somewhere to go that is not support.
    """
    branch = contribution_branch(source())
    assert "contribution.title" in branch
    for part in ("You entered", "worth", "% of the course", "final grade"):
        assert part in branch


def test_an_unmarked_or_missed_component_claims_nothing():
    """Neither state may keep the last mark's explanation.

    `el.refresh` reuses one span for all three states, so a title set while a
    mark was entered would still be hanging off the element after the student
    cleared it or flagged the assessment missed -- describing a mark that is
    no longer there.
    """
    text = source()
    refresh = text[text.index("el.refresh = () =>"):]
    refresh = refresh[:refresh.index("el.refresh();")]
    assert "contribution.removeAttribute('title')" in refresh
    assert refresh.index("removeAttribute('title')") < refresh.index("if (isMissed)")
    assert "'not written'" in refresh and "'not marked yet'" in refresh


def test_the_line_has_a_row_of_its_own():
    """It shared a flex row with the weight box and the missed toggle.

    That left it 67 pixels -- about ten characters -- which is why it could
    only ever say something as short as "19.00 of 25 pts". A label that does
    not fit is not a label, so the width is part of the fix rather than
    decoration on top of it.
    """
    squash = lambda css: re.sub(r"\s+", "", css)
    text = source()
    assert "contribution.className = 'contrib'" in text
    rule = re.search(r"\.comp-foot \.contrib\{([^}]*)\}", text)
    assert rule, "the contribution needs its own rule"
    assert squash("flex: 0 0 100%") in squash(rule.group(1))
    foot = re.search(r"\.comp-foot\{([^}]*)\}", text)
    assert squash("flex-wrap: wrap") in squash(foot.group(1)), \
        "without wrapping, a 100% item cannot take its own line"


def test_the_arithmetic_itself_is_unchanged():
    """percent x weight, and the dial is still the one definition of percent.

    This fix is about a label. If it moved a number it would be the class of
    change this file exists to catch.
    """
    branch = contribution_branch(source())
    assert "(now / 100 * w).toFixed(2)" in branch


@pytest.mark.parametrize("earned,out_of,weight,adds", [
    (38, 50, 25, "19.00"),     # the reported case
    (17, 20, 20, "17.00"),     # the coincidence that trained the misreading
    (12, 15, 15, "12.00"),     # and the other one
    (0, 50, 25, "0.00"),       # a zero is a mark, not an absence
    (50, 50, 4, "4.00"),       # full marks on a small component
])
def test_the_figure_it_describes(earned, out_of, weight, adds):
    """The page's own arithmetic, so the sentence cannot drift from it.

    `pctOf` is `(earned / outOf) * 100` and the contribution is
    `percent / 100 * weight`, which is `earned / outOf * weight`. Pinned here
    because the label now states both halves, and a label that disagrees with
    the number beside it is worse than the label that was there before.
    """
    percent = (earned / out_of) * 100
    assert f"{percent / 100 * weight:.2f}" == adds
