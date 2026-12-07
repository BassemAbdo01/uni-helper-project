"""Why a grade item has nowhere to go -- per item, per component, per tier.

A mapping gap is INVISIBLE. An item with no component quietly stops counting
toward one, and the only thing that says so is a line on a panel the student
may never scroll to. `remap_grade_items.py --plan` reports HOW MANY are
uncovered, which is the number; this reports WHY each one is, which is the
measurement you can act on.

    venv/Scripts/python.exe scripts/explain_grade_mapping.py --plan
    venv/Scripts/python.exe scripts/explain_grade_mapping.py --user 1 --course BIOL1103

**A row a model already decided is the question, not the answer.** This used
to skip anything `_map_survives_a_sync` kept, which is the SYNC's rule -- it
answers "may the next import overwrite this", and `nofit` is True for it. So
every item a model had declined was filtered out as settled, and ELEC2607A
came back "items with no home : 0" on a course whose Final Exam (50) and two
midterms (20 each) had none. `--include-decided` explains them, and it is the
DEFAULT when `--course` is given: asking about one course is asking why its
items are where they are.

It writes nothing, ever. There is no `--apply`: this answers a question, and
the answer to it is a change to the matcher, which belongs in `app.py` behind
a corpus case -- not in a script that patches rows.

**It asks the real functions.** `_match_assessment`'s three tiers, the
aggregate-word roll-up and the number rule are called, not restated: a
diagnostic that reimplements the matcher reports its own opinion, which is
exactly the measurement nobody can trust. `app.py`'s "Measure before
diagnosing" -- and a pair of names is a measurement.

Point it at a database with `--database-url`, or leave it to read
`DATABASE_URL`. Against production prefer a restored backup, for the reason
`remap_grade_items.py` gives: importing `app` runs `ensure_schema_columns()`
and `grandfather_existing_accounts()`, which write exactly as a boot does, so
nothing can claim to be read-only all the way down. Everything after the
import is, and on Postgres it is enforced.
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)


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


def _why_not(nx, title, component):
    """The first tier that could have taken this item, and what stopped it.

    Reported in `_match_assessment`'s own order, because the order is its
    whole safety argument: a looser rule only ever sees what the stricter
    ones refused, so naming the tier that got closest is naming the one a fix
    would have to change.
    """
    stem = nx._assessment_stem(title)
    other = nx._assessment_stem(component)
    if not stem:
        return "the item's name reduces to nothing"
    if not other:
        return "the component's name reduces to nothing"

    def _numbers(where):
        item_n = nx._item_index(title)
        comp_n = nx._component_index(component)
        return ("%s, but the numbers disagree: item %s, component %s"
                % (where,
                   "none" if item_n is None else item_n,
                   "none" if comp_n is None else comp_n))

    if nx._stems_match(stem, other):
        return _numbers("tier 1 (stems) matched %r ~ %r" % (stem, other))
    rolled = nx._drop_aggregate_word(stem)
    if rolled and rolled != stem and nx._stems_match(rolled, other):
        return _numbers("tier 2 (aggregate word dropped) matched %r ~ %r"
                        % (rolled, other))
    if nx._belongs_to_family(title, component):
        return _numbers("tier 3 (family) matched %r" % nx._instance_head(title))
    return ("no tier matched: item stem %r vs component stem %r" % (stem, other))


def _explain_item(nx, row, catalogue, tool_index):
    """Everything the three string tiers were given, and what each refused."""
    tool_title = ""
    if row.tool_item_id:
        found = tool_index.get(str(row.tool_item_id))
        if found:
            tool_title = found[1]
    lines = []
    for candidate, how in ((tool_title, "id"), (row.name, "name"),
                           (row.category_name, "category")):
        if not candidate:
            lines.append("    %-8s -- nothing to match on" % how)
            continue
        lines.append("    %-8s %r" % (how, str(candidate)))
        for comp in catalogue:
            lines.append("      vs %-28s %s"
                         % (comp["name"][:28],
                            _why_not(nx, str(candidate), comp["name"])))
    return lines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default="")
    parser.add_argument("--plan", action="store_true",
                        help="the only mode there is; accepted so the command "
                             "reads like the other scripts")
    parser.add_argument("--user", type=int, default=0,
                        help="only this account")
    parser.add_argument("--course", default="",
                        help="only this course code")
    parser.add_argument("--out", default="")
    parser.add_argument("--limit", type=int, default=0,
                        help="stop after this many courses")
    parser.add_argument("--max-items", type=int, default=8,
                        help="items explained per course (the rest are counted)")
    parser.add_argument("--include-decided", dest="include_decided",
                        action="store_true", default=None,
                        help="explain items a model already settled "
                             "(nofit/unplaced/unsure) and ones only a model "
                             "placed. ON by default when --course is given.")
    parser.add_argument("--only-undecided", dest="include_decided",
                        action="store_false",
                        help="the sweep's view: skip anything already settled.")
    args = parser.parse_args()

    # Asking about ONE course is asking "why is this item where it is", and
    # the answer "a model settled it" is the thing being questioned. Asking
    # about every course is asking "what is still broken", and there the
    # settled rows are noise. So the default follows the question.
    if args.include_decided is None:
        args.include_decided = bool(args.course)

    if args.database_url:
        os.environ["DATABASE_URL"] = args.database_url
    if not os.environ.get("DATABASE_URL"):
        print("No DATABASE_URL. Pass --database-url, or set it in the "
              "environment. Against production, prefer a restored backup.")
        return 2

    import app as nexora

    out = []

    def say(line=""):
        print(line)
        out.append(line)

    with nexora.app.app_context():
        guarded = _readonly(nexora.db)
        say("database : %s" % str(nexora.db.engine.url).split("@")[-1])
        say("read-only: %s" % ("enforced by the driver" if guarded
                               else "NOT enforced (not Postgres) -- this "
                                    "script assigns nothing either way"))
        # The matcher has a legacy branch, so a reading taken under the
        # rollback is a reading of a DIFFERENT matcher. Said out loud rather
        # than left to be noticed, because the whole output is about which
        # rule refused what.
        if nexora.GRADE_RULES_LEGACY:
            say("rules    : LEGACY (GRADE_RULES=legacy is set in this shell) "
                "-- the tiers below are the OLD matcher's")
        else:
            say("rules    : current")

        pairs = sorted({(r.user_id, r.course_full) for r in
                        nexora.db.session.query(nexora.SyncedGrade.user_id,
                                                nexora.SyncedGrade.course_full)
                        .distinct().all()})
        if args.user:
            pairs = [p for p in pairs if p[0] == args.user]
        if args.course:
            wanted = nexora._normalize_course_code(args.course)
            pairs = [p for p in pairs if p[1] == wanted]
        say("courses  : %d with a synced grade book%s"
            % (len(pairs), " matching the filters" if (args.user or args.course) else ""))
        say()

        courses_with_gaps = 0
        items_uncovered = 0
        for index, (user_id, course) in enumerate(pairs):
            if args.limit and index >= args.limit:
                break
            rows = nexora.SyncedGrade.query.filter_by(
                user_id=user_id, course_full=course).all()
            if not rows:
                continue
            catalogue, _analysis = nexora._component_catalogue(user_id, course)
            if not catalogue:
                # "Nothing to repair" and "nothing Nexora CAN do" are
                # different facts, and the server already answers the second.
                try:
                    why = nexora._why_no_scheme(user_id, course)
                except Exception as exc:                         # noqa: BLE001
                    why = "could not be determined (%s)" % type(exc).__name__
                say("%s (user %s): no scheme to map onto -- %s"
                    % (course, user_id, why))
                continue
            component_keys = {nexora._grade_key(c["name"]) for c in catalogue}
            tool_index = nexora._tool_item_index(user_id, course)
            gaps = []
            for row in rows:
                source = str(row.map_source or "")
                # A student's answer is never a gap, in either mode. They were
                # asked and they answered; there is no tier to explain.
                if source in nexora._STUDENT_DECIDED_MAP:
                    continue
                # **`_map_survives_a_sync` is the SYNC's rule, and borrowing
                # it here was the bug.** It answers "may the next import
                # overwrite this", and `nofit` is True for it -- the record
                # that a model was asked. So every row a model had declined
                # was skipped as settled, and ELEC2607A's Final Exam (50),
                # Midterm 1 and Midterm 2 (20 each) came back as "items with
                # no home : 0" on a course where three of them had none. A
                # diagnostic that filters out exactly the rows being asked
                # about reports zero whatever is wrong with them.
                if not args.include_decided and nexora._map_survives_a_sync(
                        row, component_keys):
                    continue
                mapped, how, _uid = nexora._map_grade_item(
                    {"tool_item_id": row.tool_item_id, "name": row.name,
                     "category_name": row.category_name},
                    catalogue, tool_index)
                if mapped and not args.include_decided:
                    continue
                if mapped and source != "model" and row.mapped_to:
                    # A string tier can reach it and that is where it sits.
                    # Nothing to explain.
                    continue
                gaps.append((row, mapped, how))
            if not gaps:
                continue
            courses_with_gaps += 1
            items_uncovered += sum(1 for _r, mapped, _h in gaps if not mapped)
            say("%s (user %s): %d of %d items no string tier can place"
                % (course, user_id,
                   sum(1 for _r, mapped, _h in gaps if not mapped), len(rows)))
            say("  components on the sheet: %s"
                % ", ".join(repr(c["name"]) for c in catalogue))
            for row, mapped, how in gaps[:args.max_items]:
                say("  item %r  (category %r, tool id %s)"
                    % (str(row.name or ""), str(row.category_name or ""),
                       row.tool_item_id or "none"))
                # What the ROW says about itself, beside what the tiers say.
                # Two different facts, and the whole reason this run exists.
                say("    stored   map_source=%r mapped_to=%r suggested_to=%r%s"
                    % (str(row.map_source or ""), str(row.mapped_to or ""),
                       str(row.suggested_to or ""),
                       "  [must be placed: too heavy or an exam]"
                       if nexora._item_must_be_placed(row) else ""))
                if mapped:
                    say("    tiers    a string tier CAN place it now: %r (%s)"
                        % (mapped, how))
                for line in _explain_item(nexora, row, catalogue, tool_index):
                    say(line)
            if len(gaps) > args.max_items:
                say("  ... and %d more on this course"
                    % (len(gaps) - args.max_items))
            say()

        say("courses with a gap : %d" % courses_with_gaps)
        say("items with no home : %d" % items_uncovered)
        say("decided rows       : %s"
            % ("explained too (--include-decided)" if args.include_decided
               else "skipped (pass --include-decided to explain them)"))

    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write("\n".join(out) + "\n")
        print("\nwritten to %s" % args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
