"""Queue an outline analysis for every course that has one and never read it.

A grading policy has only ever been produced by a student OPENING a course
workspace, which analyses a detected outline on its own. So a plainly-named
outline sitting in a course nobody opened was never read -- and until it is
read there is no scheme, which means no grade, no pass rules, and nowhere for
a synced mark to go. `scripts/remap_grade_items.py --plan` reported 74 of 90
courses with a grade book and no scheme to map onto, and 44 of those were
exactly this: "an outline is on file, named plainly, and was never analysed".

    venv/Scripts/python.exe scripts/analyze_pending_outlines.py --plan
    venv/Scripts/python.exe scripts/analyze_pending_outlines.py --apply

**`--apply` QUEUES; it does not analyse.** An outline analysis is 37-60
seconds of sequential Gemini calls and the most expensive thing Nexora does,
so running 44 of them inside one shell session would spend a free key's whole
day in half an hour, hold 44 database connections, and depend on a shell that
may drop. It writes `AnalysisJob` rows in state `queued` instead, and the
queue is drained a couple at a time by `/api/analysis/sweep` -- which the
dashboard asks for once it has painted. The quota is therefore spent on
students who are actually there to see the result, and a dormant account costs
nothing. `--start N` starts N immediately, for checking that it works.

`--plan` is the default and writes nothing. On Postgres the session is put
into `default_transaction_read_only`, so a stray write fails rather than
lands, and `--plan` calls nothing that assigns.

What it will not queue, and each of these is a rule rather than a filter:

  * **a course whose policy is already on file.** A re-analysis is a
    legitimate thing for a student to ASK for -- a new outline replaces the
    old scheme -- and is never something to do to them unprompted.
  * **a document nothing has vouched for.** `_best_outline_row` has to come
    back `confident`: the title says what it is, or the body parses as a
    grading scheme. An unasked analysis WRITES a grading policy, and where
    nothing can vouch the workspace asks the student which document it is --
    a question that belongs to a page they are looking at, not to a sweep
    running behind them.
  * **a course with marks entered by hand.** The analysis's last act is to
    delete every `GradeEntry` for the course, which is right for an analysis
    somebody pressed and would silently destroy a calculator a student built
    themselves.
  * **a course already tried once.** Any job on file ends it, so this is safe
    to run twice and cannot turn into a sweep that re-reads the same outline
    every few hours for the rest of term.

Every one of those lives in `_outline_sweep_target` in `app.py` and is used
from here verbatim. Restating them in a script is how a sweep and a page come
to disagree about which outlines are safe to read unasked.

Point it at a database with `--database-url`, or leave it to read
`DATABASE_URL`. **Against production, prefer a restored backup for `--plan`**:
importing `app` runs `ensure_schema_columns()` and
`grandfather_existing_accounts()`, which write exactly as an ordinary boot
does, so this cannot claim to be read-only all the way down.

`SECRET_KEY` has to be set too, and the error that says so is confusing here:
`IS_PRODUCTION` is derived from `DATABASE_URL` being set, which this script
does by design, so the app then refuses to boot without a key. Nothing read
here is encrypted with it:

    SECRET_KEY=anything venv/Scripts/python.exe scripts/analyze_pending_outlines.py --plan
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default="")
    parser.add_argument("--apply", action="store_true",
                        help="write the queued jobs (default is --plan)")
    parser.add_argument("--plan", action="store_true",
                        help="report only, writing nothing (the default)")
    parser.add_argument("--start", type=int, default=0,
                        help="with --apply, also START this many at once "
                             "(default 0: the dashboard drains the queue)")
    parser.add_argument("--out", default="")
    parser.add_argument("--limit", type=int, default=0,
                        help="stop after this many students (a smoke test)")
    args = parser.parse_args()

    # Refused rather than resolved: one of these two writes, and picking a
    # winner for a contradictory command line means the run that was meant to
    # be a plan may not have been one.
    if args.apply and args.plan:
        print("--plan and --apply contradict each other. Pass one.")
        return 2
    if args.start and not args.apply:
        print("--start only makes sense with --apply: there is nothing queued "
              "to start under a plan.")
        return 2

    if args.database_url:
        os.environ["DATABASE_URL"] = args.database_url
    if not os.environ.get("DATABASE_URL"):
        print("No DATABASE_URL. Pass --database-url, or set it in the "
              "environment. For --plan against production, prefer a restored "
              "backup.")
        return 2

    import app as nexora

    write = bool(args.apply)
    with nexora.app.app_context():
        guarded = False if write else _readonly(nexora.db)
        print("database : %s" % str(nexora.db.engine.url).split("@")[-1])
        print("mode     : %s" % ("APPLY -- this writes queued jobs" if write
                                 else "plan (read-only)"))
        if not write:
            print("read-only: %s" % ("enforced by the driver" if guarded
                                     else "NOT enforced (not Postgres) -- "
                                          "nothing is assigned either way"))
        print("budget   : %d unasked analyses left today of %d"
              % (max(0, nexora._sweep_budget_left()), nexora.ANALYSIS_SWEEP_PER_DAY))

        users = [u.id for u in nexora.User.query.order_by(nexora.User.id).all()]
        print("students : %d" % len(users))

        queue, skipped, totals = [], {}, {"courses": 0}
        for index, user_id in enumerate(users):
            if args.limit and index >= args.limit:
                break
            courses, filtered = nexora._sweep_courses_for(user_id)
            for reason, count in filtered.items():
                skipped[reason] = skipped.get(reason, 0) + count
                totals["courses"] += count
            for course in courses:
                totals["courses"] += 1
                # The one definition, asked rather than restated. Under --plan
                # this only READS: `_outline_sweep_target` runs queries and a
                # bounded parse and assigns nothing.
                row, reason = nexora._outline_sweep_target(user_id, course)
                if row is None:
                    skipped[reason] = skipped.get(reason, 0) + 1
                    continue
                queue.append((user_id, course, (row.title or "")[:90]))

        lines = ["# Outlines waiting to be read", "",
                 "%d course%s considered across %d student%s. %d would be queued."
                 % (totals["courses"], "" if totals["courses"] == 1 else "s",
                    len(users), "" if len(users) == 1 else "s", len(queue)), "",
                 "Queued is not analysed: the dashboard drains the queue a couple",
                 "at a time, so the Gemini quota is spent on students who are",
                 "there to see the result.", ""]
        if queue:
            lines += ["## Would be queued", ""]
            for user_id, course, title in queue:
                lines.append("- **%s** (user %s) -- %s" % (course, user_id, title or "untitled"))
            lines.append("")
        if skipped:
            # Why, not how many. "74 of 90 have no scheme" is the number this
            # whole script exists because nobody could act on it.
            lines += ["## Not queued, and why", ""]
            for reason, count in sorted(skipped.items(), key=lambda kv: -kv[1]):
                lines.append("- %d: %s" % (count, reason))
            lines.append("")

        wrote = 0
        if write:
            for user_id, course, _title in queue:
                job, reason = nexora._queue_outline_analysis(user_id, course)
                if job is not None:
                    wrote += 1
            nexora.db.session.commit()
            lines += ["## Applied", "", "%d job%s queued." % (wrote, "" if wrote == 1 else "s"), ""]
            if args.start:
                drained = nexora._drain_analysis_queue(limit=args.start)
                lines += ["%d started now, %d still waiting%s."
                          % (drained["started"], drained["waiting"],
                             (" (stopped: %s)" % drained["stopped"]) if drained["stopped"] else ""),
                          ""]

        report = "\n".join(lines)
        if args.out:
            with open(os.path.join(ROOT, args.out), "w", encoding="utf-8") as handle:
                handle.write(report)
            print("\nwrote %s (%d queued)" % (args.out, len(queue)))
        else:
            print()
            print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
