"""Synthetic grade cases: one per pattern a real gradebook uses.

`tests/golden/` holds the two real courses that exposed the bugs. These are
the PATTERNS behind them, written so a fix has to be a general rule rather
than a reading of those two courses. Every module here exports `CASES`, a
list of case dicts in the shape `tests/gradecases.py` documents, and
`tests/test_grade_corpus.py` picks them up with no further wiring.

A case pins ONE mechanism and says in its slug which. Several of them exist
specifically to stop a fix going too far -- `a_zero_the_instructor_entered_is_
a_mark` is the counter-case to treating every zero as pending, and it matters
more than the case it guards.
"""
