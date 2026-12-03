"""The read-only count must agree with the code that does the deleting.

`scripts/count_legacy_canvas_rows.py` restates `_canvas_clear_legacy_rows`'
per-row test instead of importing it, and it has to: importing `app` runs
`ensure_schema_columns()` at module level, which issues `ALTER TABLE`, so a
script that imported the real predicate could not be pointed at production
without writing to it.

That leaves two definitions of one rule, which is the drift this codebase
keeps paying for -- the same shape as `_term_meta` and `_student_course_colours`
before they were made single definitions. This file is the thing that makes
restating it acceptable: every case is run through BOTH, and they have to
answer the same. If someone changes the deletion rule and not the script, the
count he reads before a deploy stops describing what the deploy will do, and
that is exactly the kind of confident-but-stale statement CLAUDE.md opens by
warning about.
"""
import os
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

COURSE = "SYSC2004"


def signup(client):
    return client.post("/signup", data={"name": "Legacy", "email": "legacy@carleton.ca",
                                        "password": "correct-horse-battery"})


# (source, lms_uid, notes, eligible, why)
CASES = [
    ("canvas", "canvas:5512", "",            True,  "the Phase B shape"),
    ("",       "",            "canvas:5512", True,  "the pre-Phase-B shape"),
    ("canvas", "",            "canvas:5512", True,  "both markers, still ours"),
    ("manual", "canvas:5512", "",            False, "the student insisted"),
    ("manual", "",            "canvas:5512", False, "insisted, keyed the old way"),
    ("brightspace", "canvas:5512", "",       False, "not Canvas's row to clear"),
    ("",       "",            "",            False, "a row nobody synced"),
    ("",       "",            "Resit agreed with prof", False,
     "a sentence the student typed is not a join key"),
    ("canvas", "canvas:9999", "",            False, "not in this payload"),
]


@pytest.mark.parametrize("source,lms_uid,notes,eligible,why", CASES)
def test_the_script_and_the_deleter_agree(client, source, lms_uid, notes, eligible, why):
    """Run one row through both definitions and require the same answer."""
    import app as nexora
    from count_legacy_canvas_rows import is_legacy_canvas_row

    signup(client)
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="legacy@carleton.ca").first()
        row_id = uuid4().hex
        nexora.db.session.add(nexora.GradeEntry(
            id=row_id, user_id=user.id, course_full=COURSE, name="Essay",
            weight=20, score=14.0, max_score=20.0,
            source=source, lms_uid=lms_uid, notes=notes))
        nexora.db.session.commit()

        # The payload being imported. `canvas:9999` is deliberately not in it,
        # which is the one case the script cannot see -- it counts that row and
        # the deleter leaves it, so the count is an upper bound and says so.
        removed = nexora._canvas_clear_legacy_rows(
            user.id, COURSE, [{"item_uid": "canvas:5512"}])
        gone = nexora.GradeEntry.query.filter_by(id=row_id).first() is None

    assert gone == (removed == 1), "the return value must match what happened"

    predicted = is_legacy_canvas_row(source, lms_uid, notes)
    if lms_uid == "canvas:9999":
        # The documented upper-bound case: counted, not deleted.
        assert predicted is True and gone is False
        return
    assert predicted == gone == eligible, (
        "the script says %s and the deleter %s for %s"
        % (predicted, gone, why))


def test_a_claimed_row_is_never_counted_whichever_way_it_is_keyed():
    """The property he asked to be sure of, stated on its own rather than only
    falling out of the table above. A `manual` row is the student having been
    asked and having kept their own figure."""
    from count_legacy_canvas_rows import is_legacy_canvas_row
    assert is_legacy_canvas_row("manual", "canvas:5512", "") is False
    assert is_legacy_canvas_row("manual", "", "canvas:5512") is False
    assert is_legacy_canvas_row("manual", "canvas:5512", "canvas:5512") is False


def test_only_nexoras_own_key_shape_is_recognised():
    """`notes` is a 255-character field the student writes sentences in. Only
    `canvas:<digits>` is a key Nexora wrote; a substring match would read a
    note ABOUT Canvas as one and delete a row over it."""
    from count_legacy_canvas_rows import is_legacy_canvas_row
    assert is_legacy_canvas_row("", "", "canvas:5512") is True
    assert is_legacy_canvas_row("", "", " canvas:5512 ") is True, "trimmed"
    assert is_legacy_canvas_row("", "", "see canvas:5512 for the rubric") is False
    assert is_legacy_canvas_row("", "", "canvas:") is False
    # Not `\d+`: both importers build the key from whatever id Canvas sent, so
    # a non-numeric one is still a key the deleter would match. The script may
    # over-count and must never under-count.
    assert is_legacy_canvas_row("", "", "canvas:abc") is True
