"""Re-decide where already-synced grade items belong, for every real course.

`SyncedGrade.mapped_to` is written at SYNC time, so a better matcher only ever
helps what is scraped after it ships -- the `file_ext` and deadline-date trap.
The sync repairs itself, because `_import_grades` recomputes every row
`_map_survives_a_sync` does not protect, so a student who syncs again is fixed
with no script at all. This is for the one who does not sync for a month: a
mapping gap is INVISIBLE, since an item with nowhere to go is quietly left out
of the component it belongs to.

    venv/Scripts/python.exe scripts/remap_grade_items.py --plan
    venv/Scripts/python.exe scripts/remap_grade_items.py --apply

`--plan` is the default and writes nothing. Everything after the import is
read-only under it, and enforced to be:

  * on Postgres the session is put into `default_transaction_read_only`, so a
    stray write fails rather than lands
  * `_remap_grade_items(..., write=False)` assigns nothing at all

Two things it never touches, both of them the student's:

  * **a mark they typed.** The mapping decides which component a synced mark
    is filed under; writing it onto the sheet is `_apply_synced_grades`, whose
    ownership rule is unchanged -- a `manual` row, or a blank-source row with
    a score in it, is a CONFLICT and is left exactly as it was.
  * **a mapping they settled.** `_map_survives_a_sync` is the sync's own rule
    and this uses it verbatim: `student` and `skip` survive everything, and a
    model's answer survives while the component it named still exists. Two
    rules for one question is how a sheet and a script come to disagree about
    where a mark goes.

Point it at a database with `--database-url`, or leave it to read
`DATABASE_URL`. **Against production, prefer a restored backup for `--plan`**:
importing `app` runs `ensure_schema_columns()` and
`grandfather_existing_accounts()`, which write exactly as an ordinary boot
does, so this cannot claim to be read-only all the way down.

`SECRET_KEY` has to be set too, and the error that says so is confusing here:
`IS_PRODUCTION` is derived from `DATABASE_URL` being set, which this script
does by design, so the app refuses to boot without a key. Nothing read here is
encrypted with it -- grades are not -- so any value will do:

    SECRET_KEY=anything venv/Scripts/python.exe scripts/remap_grade_items.py --plan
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


def _is_confirmed(nexora, user_id, course):
    """Whether the saved policy has been confirmed by the student."""
    profile = nexora.CourseOutlineProfile.query.filter_by(
        user_id=user_id, course_full=course).first()
    if profile is None:
        return False
    try:
        import json
        return bool(json.loads(profile.grading_json or "{}").get("confirmed"))
    except Exception:                                            # noqa: BLE001
        return False


def _reopen_nofit(nexora, write, out_path=""):
    """Relabel `nofit` as `unplaced` wherever the item is too big to leave.

    `_item_must_be_placed` is applied at the moment a model answers, so rows
    that were filed before it existed keep `nofit` until their outline is
    re-analysed -- ELEC2607A's Final Exam (50) and two midterms (20 each),
    ECOR1034B's two 10% class activities. This is the one-off that brings
    them forward without waiting for a re-read.

    **It is a relabel and nothing more.** No mapping is made, no mark moves,
    no mark is cleared, and `_apply_synced_grades` is not called -- there is
    nothing new to apply, because an unplaced item is by definition filed
    nowhere. What changes is which state the row is in, and therefore whether
    `audit_model_mappings.py` lists it and how the Grades tab sorts and words
    it. Both states already render in `#markUnplaced`.

    Student answers are out of reach by construction: the query asks for
    `map_source == 'nofit'`, and `_STUDENT_DECIDED_MAP` is 'student'/'skip'.
    """
    rows = (nexora.SyncedGrade.query
            .filter(nexora.SyncedGrade.map_source == "nofit")
            .order_by(nexora.SyncedGrade.user_id, nexora.SyncedGrade.course_full,
                      nexora.SyncedGrade.name).all())
    moving = [r for r in rows if nexora._item_must_be_placed(r)]
    lines = ["# Reopening `nofit` on items too big to leave", "",
             "%d rows are `nofit`. **%d** %s `unplaced`; the other %d stay as "
             "they are -- an orientation quiz worth nothing is exactly what "
             "`nofit` is for."
             % (len(rows), len(moving),
                "have been relabelled" if write else "would be relabelled",
                len(rows) - len(moving)),
             "",
             "Nothing is mapped and no mark moves. This changes which STATE a "
             "row is in, so the audit script lists it and the Grades tab leads "
             "with it; both states already appear under \"marks Nexora could "
             "not place\".",
             ""]
    for row in moving:
        weight = nexora._lms_float(row.course_weight)
        lines.append("- **%s** (user %s): %r%s"
                     % (row.course_full, row.user_id, str(row.name or ""),
                        "" if weight is None else " worth %g%%" % weight))
    if not moving:
        lines.append("- nothing to reopen.")
    lines.append("")
    if write:
        for row in moving:
            row.map_source = "unplaced"
            row.suggested_to = ""
        nexora.db.session.commit()
        lines.append("Written.")
    else:
        lines.append("Dry run: nothing was written. Re-run with `--apply`.")
    report = "\n".join(lines)
    print(report)
    if out_path:
        with open(out_path, "w", encoding="utf-8") as handle:
            handle.write(report + "\n")
        print("\nwritten to %s" % out_path)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default="")
    parser.add_argument("--apply", action="store_true",
                        help="write the repaired mappings (default is --plan)")
    parser.add_argument("--plan", action="store_true",
                        help="report only, writing nothing (the default)")
    parser.add_argument("--out", default="")
    parser.add_argument("--limit", type=int, default=0,
                        help="stop after this many courses (a smoke test)")
    parser.add_argument("--propose", action="store_true",
                        help="after the string tiers, put the leftovers to a "
                             "model (needs --apply, and spends Gemini quota)")
    parser.add_argument("--propose-max", type=int, default=20,
                        help="courses to ask a model about, at most")
    parser.add_argument("--reopen-nofit", dest="reopen_nofit",
                        action="store_true",
                        help="relabel `nofit` as `unplaced` on every item "
                             "`_item_must_be_placed` covers. Does nothing "
                             "else; honours --plan/--apply.")
    args = parser.parse_args()

    # Refused rather than resolved: one of these two writes, and picking a
    # winner for a contradictory command line means the run that was meant to
    # be a plan may not have been one.
    if args.apply and args.plan:
        print("--plan and --apply contradict each other. Pass one.")
        return 2

    # `--propose` WRITES -- an item a model is sure about is applied and the
    # rest become proposals on the student's own sheet -- so it cannot ride on
    # a plan. Refused rather than downgraded to a no-op: a run meant to ask a
    # model and silently not asking is the measurement nobody can trust.
    if args.propose and not args.apply:
        print("--propose writes (a sure answer is applied, an unsure one "
              "becomes a proposal the student answers). Pass --apply with it.")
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
    # **`GRADE_RULES=legacy` turns the matcher back too**, and that is not
    # obvious from the flag's name: `_match_assessment` has a legacy branch,
    # so under it this script re-decides every row with the OLD matcher and
    # writes those answers over the new ones -- a regression, committed, on
    # the one path whose whole purpose is repair. `--plan` is allowed so the
    # difference can be measured; `--apply` is refused, because the rollback
    # flag being set on Render is exactly the state in which someone would
    # reach for this.
    if nexora.GRADE_RULES_LEGACY:
        print("rules    : LEGACY (GRADE_RULES=legacy is set in this shell)")
        if write:
            print("Refusing to --apply under the legacy rules: the matcher is "
                  "rolled back too, so this would write the OLD mapping over "
                  "the new one. Unset GRADE_RULES and run it again.")
            return 2

    with nexora.app.app_context():
        guarded = False if write else _readonly(nexora.db)
        print("database : %s" % str(nexora.db.engine.url).split("@")[-1])
        print("mode     : %s" % ("APPLY -- this writes" if write else "plan (read-only)"))
        if not write:
            print("read-only: %s" % ("enforced by the driver" if guarded
                                     else "NOT enforced (not Postgres) -- "
                                          "nothing is assigned either way"))

        if args.reopen_nofit:
            return _reopen_nofit(nexora, write, args.out)

        # Every (student, course) that has a synced grade book, which is not
        # the same set as every course with a policy: a grade book is stored
        # whether or not the course has an outline, and only the MAPPING needs
        # one.
        pairs = sorted({(r.user_id, r.course_full) for r in
                        nexora.db.session.query(nexora.SyncedGrade.user_id,
                                                nexora.SyncedGrade.course_full)
                        .distinct().all()})
        print("courses  : %d with a synced grade book" % len(pairs))

        moved = []
        proposals = []
        asked_courses = 0
        clean = 0
        no_scheme = 0
        unconfirmed = 0
        reasons = {}
        total = {"rows": 0, "gained": 0, "changed": 0, "cleared": 0,
                 "kept": 0, "unmapped": 0}
        # `total` is accumulated from `_remap_grade_items`, which is the four
        # STRING tiers and runs BEFORE the model is asked anything. So a row a
        # model placed never reached `total["gained"]`, and the headline read
        # "0 gained" beside "54 applied" further down -- one report
        # contradicting itself about one run. Counted here instead, because
        # they are two different facts: folding them into one number would
        # hide which tier did the work, which is the thing worth knowing
        # before trusting 54 mappings nobody has seen.
        model_applied = 0
        model_suggested = 0
        for index, (user_id, course) in enumerate(pairs):
            if args.limit and index >= args.limit:
                break
            try:
                out = nexora._remap_grade_items(user_id, course, write=write)
            except Exception as exc:                             # noqa: BLE001
                nexora.db.session.rollback()
                print("  ! %s (user %s): %s" % (course, user_id, exc))
                continue
            for key in total:
                total[key] += out[key]
            # A course with no scheme to map onto is a different fact from one
            # whose mapping was already right, and folding them together reads
            # as "nothing to do here" on a course where there is nothing
            # Nexora CAN do. The `_evaluate_pass_rules` split, and the helper
            # states it rather than leaving it to be inferred from counts.
            if not out["scheme"]:
                no_scheme += 1
                # "74 of 90 have no scheme" is a number nobody can act on,
                # and the states behind it want different things done. Asked
                # of the server so the answer comes from the same facts the
                # app reads, rather than from a second opinion assembled here.
                try:
                    why = nexora._why_no_scheme(user_id, course)
                except Exception as exc:                         # noqa: BLE001
                    why = "could not be determined (%s)" % type(exc).__name__
                reasons[why] = reasons.get(why, 0) + 1
                continue
            # A separate axis, and deliberately not one of the reasons above:
            # mapping reads the components whether or not the policy was
            # confirmed. What an unconfirmed policy blocks is the GRADE.
            if not _is_confirmed(nexora, user_id, course):
                unconfirmed += 1
            # **The model tier has never run outside the grades panel.**
            # `_import_grades` and `_remap_grade_items` are the four STRING
            # tiers; the model is only reached from
            # `POST /api/course/<code>/synced-grades/propose`, which the panel
            # asks. So a student who has never opened that panel keeps every
            # item only a model can place -- ELEC2501B's "PA Quiz 1".."PA Quiz
            # 5" against a component the outline calls "Tutorial Practices",
            # which no string rule can reach and none should try to.
            #
            # Opt-in and bounded, because it is one Gemini call per course and
            # `_import_grades` deliberately is not an AI route: a first sync
            # carries every course a student has ever taken, and that is the
            # one path that must not be slow.
            if args.propose and asked_courses < args.propose_max:
                try:
                    applied, suggested, asked = nexora._propose_grade_mappings(
                        user_id, course)
                except Exception as exc:                         # noqa: BLE001
                    nexora.db.session.rollback()
                    print("  ! propose %s (user %s): %s" % (course, user_id, exc))
                else:
                    if asked:
                        asked_courses += 1
                        model_applied += applied
                        model_suggested += suggested
                        proposals.append({"user_id": user_id, "course": course,
                                          "applied": applied,
                                          "suggested": suggested, "asked": asked})
            if not out["moves"]:
                clean += 1
                continue
            moved.append({"user_id": user_id, "course": course, "out": out})

        lines = ["# Re-map of already-synced grade items", "",
                 "%d courses with a synced grade book, %d already mapped as the "
                 "current matcher would, %d with no scheme to map onto, %d with "
                 "something to repair." % (len(pairs), clean, no_scheme, len(moved)),
                 "",
                 # The tense is not decoration. Under --apply this has already
                 # happened, and a report that says "would" about a write it
                 # has just made is the app claiming something that is not so.
                 "%d item rows seen. Of the four STRING tiers: %d %s a "
                 "mapping, %d %s to a different "
                 "component, %d %s one, %d were left alone because the student "
                 "or a model had settled them, %d are still not covered by any "
                 "component."
                 % (total["rows"],
                    total["gained"], "gained" if write else "would gain",
                    total["changed"], "moved" if write else "would move",
                    total["cleared"], "lost" if write else "would lose",
                    total["kept"], total["unmapped"]),
                 "",
                 "A row that LOSES a mapping is the only direction that can take",
                 "a figure off a sheet, and it means the component it pointed at",
                 "is no longer on the scheme -- a re-analysed outline renamed or",
                 "dropped it. The mark is not deleted: the item keeps its row and",
                 "is listed as not covered, for the student to place.",
                 "",
                 "Nothing here writes a mark. The mapping decides which component",
                 "a synced mark is filed under, and `_apply_synced_grades` still",
                 "decides whether it may be written -- a mark the student typed is",
                 "a conflict and is left exactly as it was.",
                 ""]
        # Beside the figure it appeared to contradict, not only in the section
        # further down. Printed whenever --propose ran, zeros included: "the
        # model was asked about nothing" and "the model placed nothing" are
        # different answers, and a line that appears only on a non-zero result
        # cannot tell them apart.
        if args.propose:
            lines += ["A model was then asked about %d %s. It placed **%d** rows "
                      "no string rule could reach%s and left **%d** as proposals "
                      "waiting on the student -- listed per course below."
                      % (asked_courses,
                         "course" if asked_courses == 1 else "courses",
                         model_applied,
                         "" if write else " (dry run: nothing was written)",
                         model_suggested),
                      ""]
        if reasons:
            lines += ["## Why %d courses have no scheme to map onto" % no_scheme, "",
                      "Each state wants something different done about it, so they are",
                      "counted apart rather than together.", ""]
            for why, count in sorted(reasons.items(), key=lambda kv: -kv[1]):
                lines.append("- **%d** -- %s" % (count, why))
            lines += ["",
                      "**Confirmation is not one of these.** `_component_catalogue`",
                      "reads the analysis whether or not the policy was confirmed, so",
                      "an unconfirmed analysis maps marks perfectly well. What it",
                      "cannot do is report a GRADE, which is a separate refusal and",
                      "the right one. Of the %d courses that DO have a scheme, **%d**"
                      % (clean + len(moved), unconfirmed),
                      "carry a policy the student has never confirmed -- so their marks",
                      "are filed correctly and no grade is reported from them.",
                      ""]
        if proposals:
            lines += ["## What a model was asked about", "",
                      "The string tiers refused these, which is the only thing that",
                      "reaches a model at all. A SURE answer is applied; anything less",
                      "is a proposal on the student's own sheet with a yes and a no",
                      "beside it, and the component's figure does not move until they",
                      "press it. An item nothing fits is marked so the question is",
                      "never put twice.", ""]
            for item in sorted(proposals, key=lambda p: (p["course"], p["user_id"])):
                lines.append("- **%s** (user %s): %d asked, %d applied, %d waiting "
                             "on the student"
                             % (item["course"], item["user_id"], item["asked"],
                                item["applied"], item["suggested"]))
            lines.append("")
            if asked_courses >= args.propose_max:
                lines += ["Stopped at --propose-max=%d courses. Run it again to "
                          "carry on." % args.propose_max, ""]
        if write:
            lines[1:1] = ["", "**Applied.** The mappings below were written."]
        for item in sorted(moved, key=lambda m: (m["course"], m["user_id"])):
            out = item["out"]
            lines.append("## %s (user %s)" % (item["course"], item["user_id"]))
            lines.append("")
            lines.append("%d gained, %d moved, %d lost, %d left alone, %d still "
                         "uncovered, of %d rows."
                         % (out["gained"], out["changed"], out["cleared"],
                            out["kept"], out["unmapped"], out["rows"]))
            lines.append("")
            for move in out["moves"]:
                lines.append("- `%s` -- %s -> **%s** (matched on its %s)"
                             % (move["item"], move["was"] or "not covered",
                                move["now"] or "not covered", move["how"]))
            lines.append("")

        report = "\n".join(lines)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as handle:
                handle.write(report + "\n")
            print("wrote %s" % args.out)
        else:
            print("")
            print(report)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
