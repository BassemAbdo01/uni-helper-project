"""The diagnostics have to be able to see the thing they are diagnosing.

`explain_grade_mapping.py` reported "items with no home : 0" for ELEC2607A on
production, a course whose Final Exam (50) and two midterms (20 each) have
none. It borrowed `_map_survives_a_sync` to decide what counted as a gap --
which is the SYNC's rule, answering "may the next import overwrite this" --
and `nofit` is True for it, because `nofit` is the record that a model was
asked. So every row a model had declined was filtered out as settled, which
is precisely the set being asked about. A diagnostic that filters out the
rows in question reports zero whatever is wrong with them.

Two more one-offs here, both read-then-write-once:

  * `--reopen-nofit` relabels `nofit` as `unplaced` on rows
    `_item_must_be_placed` covers, because the rule is applied at the moment
    a model answers and rows filed before it existed keep `nofit` until
    their outline is re-analysed.
  * `find_unreadable_components.py` counts the saved analyses carrying a
    name like `out of 12)`. The validator runs at analysis time and cannot
    reach a policy already on file.

Both are pinned on the two directions. A rule that only ever fires, or only
ever does not, pins nothing.
"""

import importlib.util
import json
import os
import sys
from uuid import uuid4

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as nexora

PASSWORD = "correct-horse-battery"
COURSE = "DIAG1001A"

SCHEME = {
    "confirmed": True,
    "pass_mark": 50,
    "components": [{"name": "Labs", "weight": 40, "category": "lab"},
                   {"name": "Assignments", "weight": 60,
                    "category": "assignment"}],
}


def _script(name):
    """`scripts/` is not a package, so the module is loaded by path."""
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(os.path.dirname(here), "scripts", name)
    spec = importlib.util.spec_from_file_location(name[:-3], path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_script(name, *argv):
    """Run a script's `main()` and put the process back as it was.

    `sys.argv` and `DATABASE_URL` are PROCESS state, and a test that leaves
    either one changed has changed the run for every test after it. The first
    draft of this file popped `DATABASE_URL` in a `finally` -- which deletes
    the value `conftest.py` set to point the suite at its throwaway database
    -- and `tests/test_stored_url_repair.py` runs its script in a SUBPROCESS
    that inherits the environment. Two of its tests then wrote to a different
    database and failed, in a file nothing here touches, only in a full run.

    `conftest.py` has already pointed `DATABASE_URL` at the test database, so
    nothing needs setting: these scripts read it exactly as they would in the
    Render shell.
    """
    module = _script(name)
    was_argv = list(sys.argv)
    sys.argv = [name] + [str(x) for x in argv]
    try:
        return module.main()
    finally:
        sys.argv = was_argv


def seed(nx, user_id, rows, scheme=None):
    nx.db.session.add(nx.CourseOutlineProfile(
        id=uuid4().hex, user_id=user_id, course_full=COURSE,
        outline_title="DIAG 1001 outline",
        grading_json=json.dumps(scheme or SCHEME), pass_mark=50))
    for name, source, weight in rows:
        nx.db.session.add(nx.SyncedGrade(
            id=uuid4().hex, user_id=user_id, course_full=COURSE,
            origin="brightspace", item_uid="bs:%s" % name, name=name,
            grade_type="Numeric", points=8.0, max_points=10.0,
            displayed="8 / 10", map_source=source, course_weight=weight))
    nx.db.session.commit()


def _account(client, email):
    client.post("/signup", data={"name": "D", "email": email,
                                 "password": PASSWORD}, follow_redirects=True)
    with nexora.app.app_context():
        return nexora.User.query.filter_by(email=email).first().id


# ------------------------------------------------- explain_grade_mapping

def test_a_nofit_row_is_what_the_explainer_is_for(client, capsys):
    """The reported bug. `_map_survives_a_sync` keeps `nofit`, so borrowing
    it hid exactly the rows being asked about."""
    uid = _account(client, "diag-nofit@carleton.ca")
    with nexora.app.app_context():
        seed(nexora, uid, [("Final Exam", "nofit", 50.0)])

    run_script("explain_grade_mapping.py", "--user", uid, "--course", COURSE)
    body = capsys.readouterr().out

    assert "items with no home : 1" in body
    assert "Final Exam" in body
    # The row's own state is printed beside the tiers, because the two
    # together are the whole answer.
    assert "map_source='nofit'" in body
    assert "must be placed" in body


def test_the_sweep_still_skips_what_is_settled(client, capsys):
    """The other direction, and what makes the flag mean anything. Across
    every course the settled rows are noise, so without --course they stay
    skipped -- and the footer says which view this was."""
    uid = _account(client, "diag-sweep@carleton.ca")
    with nexora.app.app_context():
        seed(nexora, uid, [("Final Exam", "nofit", 50.0)])

    run_script("explain_grade_mapping.py", "--user", uid)
    body = capsys.readouterr().out

    assert "items with no home : 0" in body
    assert "pass --include-decided" in body


def test_include_decided_turns_it_back_on_for_a_sweep(client, capsys):
    """And the flag works without --course, or the default would be the
    only way to reach it."""
    uid = _account(client, "diag-flag@carleton.ca")
    with nexora.app.app_context():
        seed(nexora, uid, [("Final Exam", "nofit", 50.0)])

    run_script("explain_grade_mapping.py", "--user", uid, "--include-decided")
    body = capsys.readouterr().out

    assert "items with no home : 1" in body


def test_a_student_answer_is_never_a_gap(client, capsys):
    """They were asked and they answered. There is no tier to explain, in
    either mode."""
    uid = _account(client, "diag-student@carleton.ca")
    with nexora.app.app_context():
        seed(nexora, uid, [("Wildcard Task", "skip", 30.0)])

    run_script("explain_grade_mapping.py", "--user", uid, "--course", COURSE)
    body = capsys.readouterr().out

    assert "items with no home : 0" in body
    assert "Wildcard Task" not in body


# ------------------------------------------------------- --reopen-nofit

def test_reopen_nofit_moves_the_heavy_rows_and_leaves_the_rest(client):
    """The two directions. A 50% final may not sit in `nofit`; an
    orientation quiz worth nothing is exactly what `nofit` is for."""
    remap = _script("remap_grade_items.py")
    uid = _account(client, "diag-reopen@carleton.ca")
    with nexora.app.app_context():
        seed(nexora, uid, [("Final Exam", "nofit", 50.0),
                           ("Orientation", "nofit", 0.0),
                           ("Lab 9", "skip", 20.0),
                           ("Quiz 4", "student", 20.0)])

        remap._reopen_nofit(nexora, write=True)
        state = {r.name: r.map_source for r in
                 nexora.SyncedGrade.query.filter_by(user_id=uid,
                                                    course_full=COURSE).all()}

    assert state["Final Exam"] == "unplaced"
    assert state["Orientation"] == "nofit"
    # Out of reach by construction -- the query asks for `nofit` -- and
    # asserted anyway, because that is the promise the flag makes.
    assert state["Lab 9"] == "skip"
    assert state["Quiz 4"] == "student"


def test_a_plan_writes_nothing(client):
    """Plan first is the whole protocol. A dry run that writes is worse than
    no dry run, because it is the one somebody trusts."""
    remap = _script("remap_grade_items.py")
    uid = _account(client, "diag-plan@carleton.ca")
    with nexora.app.app_context():
        seed(nexora, uid, [("Final Exam", "nofit", 50.0)])

        remap._reopen_nofit(nexora, write=False)
        nexora.db.session.commit()
        row = nexora.SyncedGrade.query.filter_by(
            user_id=uid, course_full=COURSE).first()
        assert row.map_source == "nofit"


# --------------------------------------------- find_unreadable_components

def test_the_scan_finds_a_saved_fragment_and_counts_what_rides_on_it(client,
                                                                     capsys):
    """The validator runs at analysis time, so a policy already on file
    carries the bad name until it is re-read. How many marks are filed under
    it is what decides whether this one matters today."""
    scan = _script("find_unreadable_components.py")
    uid = _account(client, "diag-scan@carleton.ca")
    scheme = {"confirmed": True, "pass_mark": 50,
              "components": [{"name": "Final Exam", "weight": 60},
                             {"name": "out of 12)", "weight": 40}]}
    with nexora.app.app_context():
        seed(nexora, uid, [("Quiz 1", "model", 3.0)], scheme=scheme)
        row = nexora.SyncedGrade.query.filter_by(
            user_id=uid, course_full=COURSE).first()
        row.mapped_to = "out of 12)"
        nexora.db.session.commit()

    run_script("find_unreadable_components.py", "--user", uid)
    body = capsys.readouterr().out

    assert "**1** carry a component name" in body
    assert "out of 12)" in body
    assert "synced marks filed under it: 1" in body


def test_an_ordinary_scheme_is_not_reported(client, capsys):
    """The other direction: a scan that flags every course flags nothing."""
    scan = _script("find_unreadable_components.py")
    uid = _account(client, "diag-clean@carleton.ca")
    with nexora.app.app_context():
        seed(nexora, uid, [("Lab 1", "name", 20.0)])

    run_script("find_unreadable_components.py", "--user", uid)
    body = capsys.readouterr().out

    assert "**0** carry a component name" in body
    assert "Nothing to re-read." in body


def test_a_bad_name_inside_an_option_is_found_too(client, capsys):
    """A scheme can state a component only inside an option, and the
    option's member carries its own copy of the name."""
    uid = _account(client, "diag-option@carleton.ca")
    scheme = {"confirmed": True, "pass_mark": 50,
              "components": [{"name": "Final Exam", "weight": 100}],
              "grading_options": [
                  {"option_name": "Scheme 2",
                   "components": [{"source": "and the", "weight": 30},
                                  {"source": "Final Exam", "weight": 70}]}]}
    with nexora.app.app_context():
        seed(nexora, uid, [], scheme=scheme)

    run_script("find_unreadable_components.py", "--user", uid)
    body = capsys.readouterr().out

    assert "**1** carry a component name" in body
    assert "Scheme 2" in body


# ------------------------------------------------- the harness itself

def test_running_a_script_leaves_the_process_as_it_found_it(client, capsys):
    """The teeth on `run_script`, and a real bug rather than a hypothetical.

    `conftest.py` sets `DATABASE_URL` to point the suite at its throwaway
    database, and `tests/test_stored_url_repair.py` runs its script in a
    SUBPROCESS that inherits the environment. An earlier draft of this file
    popped `DATABASE_URL` in a `finally`, so two of that file's tests wrote
    to a different database and failed -- only in a full run, in a file
    nothing here touches.
    """
    was_db = os.environ.get("DATABASE_URL")
    was_argv = list(sys.argv)
    uid = _account(client, "diag-clean-exit@carleton.ca")
    with nexora.app.app_context():
        seed(nexora, uid, [("Final Exam", "nofit", 50.0)])

    run_script("explain_grade_mapping.py", "--user", uid, "--course", COURSE)
    capsys.readouterr()

    assert os.environ.get("DATABASE_URL") == was_db
    assert sys.argv == was_argv
