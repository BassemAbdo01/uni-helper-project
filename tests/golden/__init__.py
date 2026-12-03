"""Golden course fixtures: a real outline and a real gradebook, in, and the
exact result a student must be shown, out.

Every one of these is a course that Nexora got WRONG on a real account. They
are regression tests and nothing else -- **no rule in `app.py` may be written
against a course in here**. The fix for anything these catch has to be a
general rule that holds for any outline at any university; if a change makes
one of these pass by recognising its item names, its numbers or its course
code, the change is wrong and the fixture has stopped doing its job.

Adding a course that came out wrong:

1. Drop a module in this package exporting a `GOLDEN` dict (copy an existing
   one -- the shape is documented in `tests/test_golden_courses.py`).
2. Put the REAL outline text and the REAL gradebook rows in it, and the exact
   expected result.
3. `tests/test_golden_courses.py` picks it up with no further wiring.

The expected values carry their arithmetic in comments, because a golden file
whose numbers nobody can re-derive is just a snapshot of whatever the code
did on the day it was written -- which is the opposite of the point.
"""
