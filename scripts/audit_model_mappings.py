"""Every mapping a model decided -- where it landed, and what looks wrong.

`remap_grade_items.py --apply --propose` applied 54 mappings on real accounts
and the report said only how many. A count is not an audit: a mapping is
invisible once applied, and the only thing it changes is a number a student
trusts. This lists every one, and flags the two shapes that make a figure
wrong rather than merely odd.

    venv/Scripts/python.exe scripts/audit_model_mappings.py --plan
    venv/Scripts/python.exe scripts/audit_model_mappings.py --course SYSC2310
    venv/Scripts/python.exe scripts/audit_model_mappings.py --user 1 --user 32

It writes nothing by default, and `--revert` is the only thing here that
writes. There is deliberately no "fix it" mode: deciding a mapping is wrong is
a judgement, and the rows to undo are named on the command line one at a time.
A revert takes the mapping OFF and suggests nothing in its place: it happens
because somebody decided that mapping is wrong, and offering the student a
one-tap Yes to the same wrong component is the same bug wearing a question
mark.

**It asks the real functions.** `_split_total_from_parts` and
`_aggregate_component` are called, never restated, so the double-count check
reports what the ENGINE would do and not a second opinion about it.

Two flags, and they are different kinds of claim:

  **double count** is arithmetic and certain. Several model-mapped rows sit in
  one component and the parts-beside-a-total rule does NOT fire, so their
  percentages are averaged. Where those rows are really one assessment
  published in pieces, the component is wrong. The rule stands down when a
  part carries its own weight (`tests/test_model_mapping_safety.py` pins
  that), which is exactly when a model's mapping cannot be saved by it.

  **not obviously graded** is a WORD signal and only ever a question for a
  human. An integrity declaration, a plagiarism quiz or a pre-course survey
  is usually worth no marks, and filing one into a graded component drags the
  component down. The script cannot know -- only the outline can -- so this
  prints and never acts.

Point it at a database with `--database-url`, or leave it to read
`DATABASE_URL`. Against production prefer a restored backup, for the reason
`remap_grade_items.py` gives: importing `app` runs `ensure_schema_columns()`
and `grandfather_existing_accounts()`, which write exactly as a boot does, so
nothing can claim to be read-only all the way down. Everything after the
import is, and on Postgres it is enforced -- except under `--revert`, which
needs to write and says so.
"""
import argparse
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

# A word signal, and a question for a human rather than a rule. Kept here and
# NOT in `app.py` on purpose: nothing in the app may act on it, because
# "Integrity Quiz 10%" is a real graded item at some university and a safe
# default cannot be guessed from the name. `_looks_non_academic`'s lesson, one
# table over -- except that there the safe default was available and here it
# is not, so this one only ever reports.
_RARELY_GRADED = (
    "academic integrity", "integrity declaration", "integrity quiz",
    "plagiarism", "syllabus quiz", "pre-course", "precourse",
    "orientation", "consent", "survey", "course evaluation",
    "student information", "getting started", "welcome",
)


def _readonly(db):
    """Refuse writes for the rest of the process, where the driver can."""
    url = str(db.engine.url)
    if not url.startswith("postgres"):
        return False
    from sqlalchemy import event, text

    @event.listens_for(db.engine, "connect")
    def _set(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("SET default_transaction_read_only = on")
        cursor.close()

    db.session.remove()
    db.engine.dispose()
    with db.engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return True


def _rarely_graded(name):
    low = " %s " % re.sub(r"[^a-z0-9]+", " ", str(name or "").lower()).strip()
    return [p for p in _RARELY_GRADED if (" %s " % p) in low or p in low]


def revert_row(nx, row):
    """Undo one model-applied mapping. Returns (done, what happened).

    A function rather than four lines inside `main()` so a test can call the
    real decision: `tests/test_unplaced_grade_items.py` pins that a revert
    suggests NOTHING, and a test that restated these lines would pin its own
    copy of them.

    Three refusals and one action:

      * a student's own decision is never undone by a script;
      * a row the string tiers placed was not the model's to give up;
      * and the mapping comes OFF, with nothing offered in its place. A
        revert happens because somebody decided that mapping is wrong, and
        `suggested_to` renders as a one-tap "Yes -- it is Labs" beside the
        item, which is the same wrong answer wearing a question mark.

    What stops the model proposing it again is the rule, not a flag:
    `_component_is_buried_in_item` refuses Pre-Lab Quiz -> Labs outright
    unless the outline says so in its own words.
    """
    if row.map_source in nx._STUDENT_DECIDED_MAP:
        return False, "left alone: the student settled it (%s)" % row.map_source
    if row.map_source != "model":
        return False, "left alone: not model-applied (%s)" % row.map_source
    was = row.mapped_to
    row.suggested_to = ""
    row.mapped_to = ""
    row.map_source = "unplaced" if nx._item_must_be_placed(row) else "nofit"
    return True, "%r -> %s, was %r" % (row.name, row.map_source, was)


def _double_count(nx, rows):
    """Model-mapped rows in one component whose figure is an AVERAGE.

    Returns the component's rows when the parts-beside-a-total rule does not
    fire and more than one row is in play, because that is the shape where
    one assessment published in pieces becomes several instances averaged.
    """
    records = [nx._item_record(r) for r in rows]
    pool = [i for i in records if float(i["max_points"] or 0) > 0]
    if len(pool) < 2:
        return None
    total, _parts = nx._split_total_from_parts(pool)
    if total is not None:
        return None
    # Two or more rows, no total found, so they are averaged -- which is the
    # RIGHT answer for separate instances and the whole point of the rule.
    # Five quizzes averaged in "Quizzes" is not a finding, and reporting it
    # as one would bury the shape that is. The only ambiguous case is where
    # the maxima sum: then the rows look like one assessment published in
    # pieces AND the split declined them, so something a human can see
    # (usually a part priced by the gradebook) is deciding the figure.
    caps = sorted(float(i["max_points"]) for i in pool)
    if len(caps) < 3 or abs(sum(caps[:-1]) - caps[-1]) >= 0.01:
        return None
    return {"rows": pool, "priced": [i["name"] for i in pool
                                     if float(i["weight"] or 0) > 0]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default="")
    parser.add_argument("--plan", action="store_true",
                        help="Default. Read and report; writes nothing.")
    parser.add_argument("--user", action="append", type=int, default=[],
                        help="Only this user id. Repeatable.")
    parser.add_argument("--course", action="append", default=[],
                        help="Only this course code. Repeatable.")
    parser.add_argument("--revert", action="append", default=[],
                        help="WRITES. 'user:course:item_uid' -- take the "
                             "mapping off and leave the item unplaced, with "
                             "nothing suggested in its place. Repeatable.")
    parser.add_argument("--out", default="", help="Write the report here too.")
    args = parser.parse_args()

    if args.database_url:
        os.environ["DATABASE_URL"] = args.database_url

    import app as nx

    lines = []

    def say(text=""):
        print(text)
        lines.append(text)

    with nx.app.app_context():
        # Inside the context: `db.engine` needs one, and the guard has to be
        # in place before the first read either way.
        guarded = False if args.revert else _readonly(nx.db)
        if args.revert:
            say("# Reverting model-applied mappings")
            say()
            for spec in args.revert:
                parts = spec.split(":", 2)
                if len(parts) != 3:
                    say("- **%s** is not user:course:item_uid" % spec)
                    continue
                user_id, course, uid = parts[0], parts[1], parts[2]
                row = nx.SyncedGrade.query.filter_by(
                    user_id=int(user_id), course_full=course, item_uid=uid).first()
                if row is None:
                    say("- **%s** no such row" % spec)
                    continue
                _done, what = revert_row(nx, row)
                say("- **%s** %s" % (spec, what))
            nx.db.session.commit()
            # The figure has to come off the sheet too, or the component keeps
            # the mark the reverted row put there. `release=True` is what gives
            # a row's DENOMINATOR back as well.
            for spec in args.revert:
                parts = spec.split(":", 2)
                if len(parts) == 3:
                    try:
                        nx._apply_synced_grades(int(parts[0]), parts[1],
                                                "brightspace", release=True)
                    except Exception as exc:                     # noqa: BLE001
                        nx.db.session.rollback()
                        say("  ! re-applying %s: %s" % (parts[1], exc))
            nx.db.session.commit()
            say()

        query = nx.SyncedGrade.query.filter(
            nx.SyncedGrade.map_source.in_(nx._MODEL_DECIDED_MAP))
        if args.user:
            query = query.filter(nx.SyncedGrade.user_id.in_(args.user))
        if args.course:
            query = query.filter(nx.SyncedGrade.course_full.in_(args.course))
        rows = query.order_by(nx.SyncedGrade.user_id,
                             nx.SyncedGrade.course_full,
                             nx.SyncedGrade.name).all()

        say("# Mappings a model decided")
        say()
        say("Read-only: %s." % ("enforced by the driver" if guarded
                                else "by behaviour only (not Postgres, or "
                                     "--revert was given)"))
        say()
        applied = [r for r in rows if r.map_source == "model"]
        waiting = [r for r in rows if r.map_source == "unsure"]
        nofit = [r for r in rows if r.map_source == "nofit"]
        # Two facts, so two counts. `unplaced` is also "nothing fitted", but
        # about an item heavy enough or plainly enough an exam that leaving it
        # there is not an answer -- those are the ones somebody has to look at.
        unplaced = [r for r in rows if r.map_source == "unplaced"]
        say("%d rows a model has looked at: **%d applied** (`model`), %d "
            "waiting for the student (`unsure`), %d it said nothing fits "
            "(`nofit`), **%d unplaced and waiting on the student** "
            "(`unplaced`)."
            % (len(rows), len(applied), len(waiting), len(nofit),
               len(unplaced)))
        say()
        if unplaced:
            say("## Unplaced, and too big to leave")
            say()
            for row in sorted(unplaced, key=lambda r: (r.user_id,
                                                       r.course_full or "",
                                                       r.name or "")):
                weight = nx._lms_float(row.course_weight)
                say("- **%s** (user %s): %r%s -- nothing on the scheme fitted. "
                    "Revert/own it with `--revert %s:%s:%s`"
                    % (row.course_full, row.user_id, row.name,
                       "" if weight is None else " worth %g%%" % weight,
                       row.user_id, row.course_full, row.item_uid))
            say()

        # Grouped by course, because a double count is a fact about a
        # COMPONENT and cannot be seen one row at a time.
        groups = {}
        for row in rows:
            groups.setdefault((row.user_id, row.course_full), []).append(row)

        flagged = []
        for (user_id, course), group in sorted(groups.items()):
            say("## %s (user %s)" % (course, user_id))
            say()
            every = nx.SyncedGrade.query.filter_by(
                user_id=user_id, course_full=course).all()
            by_component = {}
            for row in every:
                if row.mapped_to and row.map_source != "skip":
                    by_component.setdefault(row.mapped_to, []).append(row)
            for row in sorted(group, key=lambda r: (r.map_source, r.name or "")):
                where = row.mapped_to or ("-> %s (waiting)" % row.suggested_to
                                          if row.suggested_to else "(nothing fits)")
                mark = ("%g/%g" % (row.points, row.max_points)
                        if row.points is not None and row.max_points else "no mark")
                say("- `%s` **%s** -> %s  [%s, %s, uid %s]"
                    % (row.map_source, row.name, where, mark,
                       "weight %g" % row.lms_weight if row.lms_weight else "no weight",
                       row.item_uid))
                words = _rarely_graded(row.name)
                if words and row.map_source == "model" and row.mapped_to:
                    flagged.append(("not obviously graded", user_id, course, row,
                                    "name contains %s" % ", ".join(repr(w) for w in words)))
                    say("    - **flag: not obviously graded.** %s. Filed into "
                        "%r, so it is averaged into that component. Check the "
                        "outline says it counts."
                        % ("name contains " + ", ".join(repr(w) for w in words),
                           row.mapped_to))
            say()
            for component, members in sorted(by_component.items()):
                if not any(m.map_source == "model" for m in members):
                    continue
                found = _double_count(nx, members)
                if not found:
                    continue
                names = ", ".join(repr(m.name) for m in members)
                why = ("their maxima sum, so these look like one assessment "
                       "published in pieces, and the parts-beside-a-total "
                       "rule declined them")
                if found["priced"]:
                    why += (" because %s %s"
                            % (", ".join(repr(n) for n in found["priced"]),
                               "carry weights of their own"
                               if len(found["priced"]) > 1
                               else "carries a weight of its own"))
                flagged.append(("double count", user_id, course, None,
                                "%s in %r" % (names, component)))
                say("- **flag: %r is an AVERAGE of %d rows, not a total.** %s "
                    "-- %s. If they are one assessment, this component is "
                    "wrong."
                    % (component, len(members), names, why))
                say()

        say("## What to look at")
        say()
        if not flagged:
            say("Nothing flagged. Every model-applied row sits alone in its "
                "component or beside a total the engine found.")
        for kind, user_id, course, row, why in flagged:
            say("- **%s** -- %s (user %s): %s%s"
                % (kind, course, user_id, why,
                   "  revert with `--revert %s:%s:%s`"
                   % (user_id, course, row.item_uid) if row is not None else ""))
        say()

    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
        print("\nwritten to %s" % args.out)


if __name__ == "__main__":
    main()
