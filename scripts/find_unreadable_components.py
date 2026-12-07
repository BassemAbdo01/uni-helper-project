"""Saved analyses carrying a component name that is not a name.

PHYS1004 had a component literally called `out of 12)` -- the tail half of
"Quizzes (best 10 out of 12)", split across two lines upstream and filed as
an assessment carrying real weight, with twelve synced quizzes mapped into
it. `_component_name_is_readable` now refuses that shape at analysis time, on
every path. It cannot reach a policy that was already saved: the check runs
when a model answers, and these answered months ago.

So this counts them. How many courses are in that state is the question that
decides whether the answer is "re-read these four" or something larger, and
it is not a number to guess at.

    venv/Scripts/python.exe scripts/find_unreadable_components.py
    venv/Scripts/python.exe scripts/find_unreadable_components.py --user 1
    venv/Scripts/python.exe scripts/find_unreadable_components.py --out report.md

**It writes nothing, ever, and there is no `--apply`.** Renaming a component
is a guess about what the outline said, and dropping it loses the weight --
the reason `_flag_unreadable_component_names` flags rather than fixes. The
repair is a re-read of the outline, which is the student's to press or
`scripts/analyze_pending_outlines.py`'s to queue, and it rebuilds the
assessment list, so it is never something a report should do by itself.

**It asks the real function.** `_component_name_is_readable` is called, not
restated: a scan with its own idea of a bad name reports its own opinion.

Point it at a database with `--database-url`, or leave it to read
`DATABASE_URL`. Against production prefer a restored backup, for the reason
`remap_grade_items.py` gives: importing `app` runs `ensure_schema_columns()`
and `grandfather_existing_accounts()`, which write exactly as a boot does, so
nothing can claim to be read-only all the way down. Everything after the
import is, and on Postgres it is enforced.
"""
import argparse
import json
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
    from sqlalchemy import event

    @event.listens_for(db.engine, "connect")
    def _set(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("SET default_transaction_read_only = on")
        cursor.close()

    db.session.remove()
    db.engine.dispose()
    return True


def _bad_names(nx, analysis):
    """Every component name in this analysis that names nothing.

    Options are walked as well as the component list: an option's member
    carries its own copy of the name (`source`), and a scheme can state a
    component only inside one.
    """
    seen = []
    for comp in analysis.get("components") or []:
        if isinstance(comp, dict):
            name = str(comp.get("name") or "").strip()
            if name and not nx._component_name_is_readable(name):
                weight = comp.get("weight")
                seen.append((name, weight, "component"))
    for option in analysis.get("grading_options") or []:
        if not isinstance(option, dict):
            continue
        label = str(option.get("option_name") or "option")
        for member in option.get("components") or []:
            if not isinstance(member, dict):
                continue
            name = str(member.get("source") or member.get("name") or "").strip()
            if name and not nx._component_name_is_readable(name):
                seen.append((name, member.get("weight"), label))
    # One row per distinct name: a component repeated across four options is
    # one bad name, not four, and counting it four times makes the headline
    # figure mean nothing.
    out = []
    for name, weight, where in seen:
        if any(name == x[0] for x in out):
            continue
        out.append((name, weight, where))
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default="")
    parser.add_argument("--user", type=int, default=0, help="only this account")
    parser.add_argument("--course", default="", help="only this course code")
    parser.add_argument("--out", default="", help="write the report here too")
    args = parser.parse_args()

    if args.database_url:
        os.environ["DATABASE_URL"] = args.database_url
    if not os.environ.get("DATABASE_URL"):
        print("No DATABASE_URL. Pass --database-url, or set it in the "
              "environment. Against production, prefer a restored backup.")
        return 2

    import app as nx

    lines = []

    def say(text=""):
        print(text)
        lines.append(text)

    with nx.app.app_context():
        guarded = _readonly(nx.db)
        say("# Saved analyses with an unreadable component name")
        say()
        say("database : %s" % str(nx.db.engine.url).split("@")[-1])
        say("read-only: %s" % ("enforced by the driver" if guarded
                               else "NOT enforced (not Postgres) -- this "
                                    "script assigns nothing either way"))
        say()

        query = nx.CourseOutlineProfile.query
        if args.user:
            query = query.filter_by(user_id=args.user)
        if args.course:
            query = query.filter_by(
                course_full=nx._normalize_course_code(args.course))
        profiles = query.order_by(nx.CourseOutlineProfile.user_id,
                                  nx.CourseOutlineProfile.course_full).all()

        unreadable = []
        broken_json = 0
        for profile in profiles:
            try:
                analysis = json.loads(profile.grading_json or "{}")
            except (TypeError, ValueError):
                broken_json += 1
                continue
            if not isinstance(analysis, dict):
                broken_json += 1
                continue
            bad = _bad_names(nx, analysis)
            if bad:
                unreadable.append((profile, analysis, bad))

        say("%d saved %s read%s. **%d** carry a component name that names "
            "nothing."
            % (len(profiles), "analysis" if len(profiles) == 1 else "analyses",
               "" if not broken_json
               else " (%d could not be parsed and are not counted)" % broken_json,
               len(unreadable)))
        say()

        if not unreadable:
            say("Nothing to re-read.")
        for profile, analysis, bad in unreadable:
            say("## %s (user %s)" % (profile.course_full, profile.user_id))
            say()
            say("- outline: %r" % str(profile.outline_title or "")[:120])
            say("- confirmed: %s"
                % ("yes" if analysis.get("confirmed") else "no"))
            for name, weight, where in bad:
                say("- **%r**%s (%s)"
                    % (name,
                       "" if weight in (None, "") else " worth %s%%" % weight,
                       where))
            # How many marks are riding on it, which is what decides whether
            # this one matters today.
            filed = nx.SyncedGrade.query.filter_by(
                user_id=profile.user_id,
                course_full=profile.course_full).filter(
                nx.SyncedGrade.mapped_to.in_([x[0] for x in bad])).count()
            say("- synced marks filed under it: %d" % filed)
            say()

        say("## What to do")
        say()
        say("Re-read the outline. The validator runs at analysis time, so a "
            "re-read both repairs the name and carries the warning if it "
            "cannot. Nothing here renames a component: that is a guess about "
            "what the outline said, and dropping it loses the weight.")
        say()
        say("    venv/Scripts/python.exe scripts/analyze_pending_outlines.py --plan")

    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
        print("\nwritten to %s" % args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
