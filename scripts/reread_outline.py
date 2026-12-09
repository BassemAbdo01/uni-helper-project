"""Read a course's outline again, and refuse if that would lose a typed mark.

**An analysis's last act deletes every `GradeEntry` for the course.** That is
right for one a student PRESSED -- a new reading fully replaces the old
calculator, and mixing two readings of one outline is how a component comes to
carry a mark that belonged to a different scheme. It is not right for one an
operator runs on somebody else's course from a shell: a mark they typed by
hand exists nowhere else, and no sync will bring it back.

So this checks first and refuses by default:

    python scripts/reread_outline.py --user 1 --course PHYS1004 --plan
    python scripts/reread_outline.py --user 1 --course PHYS1004 --apply

`--plan` is the default and reads nothing from Gemini. It says which outline
would be read, what the saved policy says now, and -- the point of the script
-- every `GradeEntry` row carrying a score that a re-read would delete, named
with its mark. Where there is one, `--apply` refuses and prints them, unless
`--force` is passed, which is the operator saying out loud that those marks
are expendable.

A row with NO score is not a typed mark: it is the empty component list the
analysis rebuilds anyway, so it never blocks.

`--apply` runs the analysis synchronously, here, in this process. It spends
Gemini quota and takes a minute or so per course. It is `_analyze_outline_row`
-- the same function both student-facing roads call, which is why it may not
touch `current_user` or `request` -- with `guessed=False`: an operator naming
a course and a document is not Nexora guessing, and `auto=True` would make it
refuse as an unasked reading of a policy already on file.

Point it at a database with `--database-url`, or leave it to read
`DATABASE_URL`. Unlike the diagnostics, this one WRITES on `--apply`, so
nothing here pretends to be read-only: `--plan` simply assigns nothing.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)


def _typed_rows_at_risk(nx, user_id, course):
    """Every `GradeEntry` a re-read would delete that nobody can rebuild.

    `source` is the whole question (`GradeEntry.source` decides who may write
    a row): '' is typed or unrecorded and 'manual' is the student having been
    asked and chosen, so both are the student's own. A row the LMS owns
    ('brightspace', 'canvas') comes back on the next sync and is not at risk
    in any sense that matters.

    A row with no score is not a mark. The analysis rebuilds the component
    list from the outline, so an empty row is exactly what it is about to
    write anyway.
    """
    rows = nx.GradeEntry.query.filter_by(user_id=user_id,
                                         course_full=course).all()
    risky = []
    for row in rows:
        if str(row.source or "") in nx._LMS_OWNED_SOURCES:
            continue
        if row.score is None:
            continue
        risky.append(row)
    return rows, sorted(risky, key=lambda r: str(r.name or "").lower())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default="")
    parser.add_argument("--user", type=int, required=True)
    parser.add_argument("--course", required=True)
    parser.add_argument("--apply", dest="apply_now", action="store_true",
                        help="read the outline again (spends Gemini quota)")
    parser.add_argument("--plan", action="store_true",
                        help="the default: say what would happen")
    parser.add_argument("--force", action="store_true",
                        help="re-read even though typed marks would be lost")
    parser.add_argument("--out", default="", help="write the report here too")
    args = parser.parse_args()

    if args.database_url:
        os.environ["DATABASE_URL"] = args.database_url
    if not os.environ.get("DATABASE_URL"):
        print("No DATABASE_URL. Pass --database-url, or set it in the "
              "environment.")
        return 2

    import app as nx

    lines = []

    def say(text=""):
        print(text)
        lines.append(text)

    rc = 0
    with nx.app.app_context():
        course = nx._normalize_course_code(args.course)
        say("# Re-read %s for user %s" % (course, args.user))
        say()
        say("database: %s" % str(nx.db.engine.url).split("@")[-1])
        say("mode    : %s" % ("APPLY" if args.apply_now else "plan"))
        say()

        user = nx.db.session.get(nx.User, args.user)
        if user is None:
            say("No such account.")
            return 2

        profile = nx.CourseOutlineProfile.query.filter_by(
            user_id=args.user, course_full=course).first()
        if profile is None:
            say("No saved policy for this course. A re-read is an ordinary "
                "first analysis -- nothing to protect, and nothing here to "
                "do that the student's own Analyze button does not.")
        else:
            try:
                analysis = json.loads(profile.grading_json or "{}")
            except (TypeError, ValueError):
                analysis = {}
            comps = [c for c in (analysis.get("components") or [])
                     if isinstance(c, dict)]
            say("## The policy on file")
            say()
            say("- outline   : %r" % str(profile.outline_title or "")[:120])
            say("- confirmed : %s" % ("yes" if analysis.get("confirmed") else "no"))
            say("- components: %d" % len(comps))
            for comp in comps:
                say("  - %r %s%%" % (str(comp.get("name") or ""),
                                     comp.get("weight")))
            bad = nx._unreadable_component_names(analysis)
            if bad:
                say("- unreadable: %s"
                    % ", ".join("%r" % x["name"] for x in bad))
            thin = nx._scheme_looks_incomplete(
                analysis, nx._weights_do_not_total(analysis),
                nx._uncovered_gradebook_items(args.user, course))
            if thin:
                say("- too thin to report: %s (%s)"
                    % (thin["reason"], thin["message"]))
            say()

        row = nx._outline_row_for(args.user, course, profile)
        if row is None:
            say("No outline document on file for this course, so there is "
                "nothing to read again. The student has to upload one.")
            return 2
        say("## The document that would be read")
        say()
        say("- title : %r" % str(row.title or "")[:120])
        say("- uid   : %s" % str(row.source_uid or ""))
        say("- text  : %d characters" % len(str(row.content_text or "")))
        say()

        all_rows, risky = _typed_rows_at_risk(nx, args.user, course)
        say("## What a re-read would delete")
        say()
        say("%d grade row%s on file, %d of them a mark the student typed."
            % (len(all_rows), "" if len(all_rows) == 1 else "s", len(risky)))
        for grade_row in risky:
            say("- **%r** %s / %s (source %r)"
                % (str(grade_row.name or ""), grade_row.score,
                   grade_row.max_score, str(grade_row.source or "")))
        say()

        if risky and not args.force:
            say("**Refused.** %d typed mark%s would be deleted and nothing "
                "can bring %s back -- a synced row returns on the next sync, "
                "a typed one exists only here. Write them down, or pass "
                "`--force` to say they are expendable."
                % (len(risky), "" if len(risky) == 1 else "s",
                   "it" if len(risky) == 1 else "them"))
            rc = 1
        elif not args.apply_now:
            say("Plan only. Nothing was written. Pass `--apply` to read the "
                "outline again.")
        else:
            if risky:
                say("Proceeding with `--force`: %d typed mark%s will be lost."
                    % (len(risky), "" if len(risky) == 1 else "s"))
            # `guessed=False`: an operator naming the course and the document
            # is a decision, not Nexora picking. `auto` is left off for the
            # same reason -- it is what makes a reading unasked, and an
            # unasked reading of a policy already on file is refused.
            payload, status = nx._analyze_outline_row(
                args.user, course, row, guessed=False, auto=False)
            say("## Result")
            say()
            say("- status: %s" % status)
            if status >= 400:
                say("- error : %s" % str(payload.get("error") or "")[:400])
                rc = 1
            else:
                nx.db.session.commit()
                result = payload.get("analysis") or payload.get("result") or {}
                if not isinstance(result, dict):
                    result = {}
                comps = [c for c in (result.get("components") or [])
                         if isinstance(c, dict)]
                say("- components now: %d" % len(comps))
                for comp in comps:
                    say("  - %r %s%%" % (str(comp.get("name") or ""),
                                         comp.get("weight")))
                bad = nx._unreadable_component_names(result)
                say("- unreadable now: %s"
                    % (", ".join("%r" % x["name"] for x in bad) if bad
                       else "none"))
                say()
                say("The policy is UNCONFIRMED again, which is correct: a new "
                    "reading is a reading, and only the student may say it is "
                    "right.")

    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
        print("\nwritten to %s" % args.out)
    return rc


if __name__ == "__main__":
    sys.exit(main())
