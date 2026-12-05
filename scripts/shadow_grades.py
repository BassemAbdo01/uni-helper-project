"""Shadow-run the grade engine: every course it would answer differently.

There is no staging environment and no CI, and the engine decides what a
student is told about whether they are passing. So the rewrite is measured
against real data BEFORE it is what anyone sees: this computes each course's
result twice -- once under the new rules and once under `GRADE_RULES=legacy`
-- and reports every course where the answer changes, with the reason.

    venv/Scripts/python.exe scripts/shadow_grades.py --out shadow.md

Point it at a database with `--database-url`, or leave it to read
`DATABASE_URL` from the environment. **Run it against a RESTORED BACKUP where
one is available**: importing `app` runs `ensure_schema_columns()` and
`grandfather_existing_accounts()`, which write, exactly as an ordinary boot
does -- so this cannot be made read-only all the way down, and the honest
thing is to say so rather than to claim a guarantee it does not have.

`SECRET_KEY` has to be set too, and the error that says so is confusing here:
`IS_PRODUCTION` is derived from `DATABASE_URL` being set, which this script
does by design, so the app then refuses to boot without a key. Nothing read
here is encrypted with it -- grades are not -- so any value will do:

    SECRET_KEY=anything venv/Scripts/python.exe scripts/shadow_grades.py ...

Everything AFTER the import is read-only and enforced to be:

  * on Postgres the session is put into `default_transaction_read_only`, so a
    stray write fails rather than lands
  * the restated marks are assigned to ORM objects in memory and the session
    is rolled back after every course, never committed

Why they have to be restated at all: the aggregation runs at SYNC time and is
stored on `GradeEntry`, so comparing the two engines over the same stored rows
would compare one engine against itself. `_restate` rebuilds each component's
mark from the raw `SyncedGrade` rows under the flag being measured, which is
what the next real sync would write.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

KEYS = ("official_grade", "official_status", "current_on_completed",
        "completed_weight", "remaining_weight", "required_final",
        "max_with_perfect_final", "letter_grade")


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


def _restate(nexora, user_id, course, legacy):
    """Put each component's mark back the way `legacy` would compute it.

    In memory only. The caller rolls back.
    """
    nexora.GRADE_RULES_LEGACY = legacy
    rows = nexora.GradeEntry.query.filter_by(user_id=user_id,
                                             course_full=course).all()
    row_map = nexora._grade_row_map(rows)
    groups = nexora._synced_item_groups(user_id, course)
    for key, row in row_map.items():
        # Ownership first, exactly as `_apply_synced_grades` reads it: a mark
        # the student typed or insisted on is theirs, and no engine rewrites
        # it. An empty row with no score IS filled, because there is nothing
        # there to overwrite -- and that is the common case, since a scheme is
        # usually confirmed before a single mark exists.
        source = str(getattr(row, "source", "") or "")
        if source == "manual" or source not in ("",) + nexora._LMS_OWNED_SOURCES:
            continue
        if source == "" and row.score is not None:
            continue
        group = groups.get(key)
        if not group:
            continue
        record = nexora._aggregate_component(
            [nexora._item_record(r) for r in group],
            drop=max((int(r.drop_lowest or 0) for r in group), default=0))
        row.score = record["points"]
        row.max_score = record["max_points"]
    return nexora._compute_official_result(user_id, course)


def _skip_reason(nexora, user_id, course, err_a, err_b):
    """Why this course has no result, in the terms a student would meet.

    `_compute_official_result` already says: it refuses a policy nobody
    confirmed, and a scheme it cannot read. What it does not say is which of
    those it is, so the facts behind the refusal are read back off the policy
    rather than guessed at from the message.
    """
    said = str(err_b or err_a or "").strip()
    facts = []
    profile = nexora.CourseOutlineProfile.query.filter_by(
        user_id=user_id, course_full=course).first()
    analysis = {}
    if profile:
        try:
            analysis = json.loads(profile.grading_json or "{}")
        except (ValueError, TypeError):
            facts.append("the saved policy is not readable JSON")
    if not profile:
        facts.append("no saved policy at all")
    elif analysis.get("confirmed") is False:
        facts.append("the policy has never been confirmed by the student")
    components = nexora._scheme_component_names(analysis) if analysis else []
    if analysis and not components:
        facts.append("the policy states no components")
    marked = nexora.GradeEntry.query.filter_by(user_id=user_id,
                                               course_full=course).all()
    if components and not any(r.score is not None for r in marked):
        facts.append("no mark has been entered or synced (%d component rows)"
                     % len(marked))
    weight = sum(float(c.get("weight") or 0) for c in
                 (analysis.get("input_components") or analysis.get("components") or [])
                 if isinstance(c, dict))
    if components and not 95 <= weight <= 105:
        facts.append("the component weights total %g, not ~100" % weight)
    return "%s%s" % (said or "no result", (" -- " + "; ".join(facts)) if facts else "")


def _why(legacy, fresh):
    """What the two engines disagreed about, in the student's terms."""
    reasons = []
    old_rows = {r["name"]: r for r in (legacy.get("component_rows") or [])}
    new_rows = {r["name"]: r for r in (fresh.get("component_rows") or [])}
    for name, new in new_rows.items():
        old = old_rows.get(name) or {}
        if new.get("pending") and not old.get("pending"):
            reasons.append("%s: was counted as %s%%, is now pending (no grade "
                           "released)" % (name, old.get("percent")))
        elif old.get("percent") != new.get("percent"):
            reasons.append("%s: %s%% -> %s%% (%s)"
                           % (name, old.get("percent"), new.get("percent"),
                              new.get("how") or new.get("method")))
        if new.get("total_name") and not old.get("total_name"):
            reasons.append("%s: read from %s, its parts no longer added again"
                           % (name, new["total_name"]))
    gone = set(old_rows) - set(new_rows)
    for name in sorted(gone):
        reasons.append("%s: no longer on the sheet" % name)
    old_rules = {r.get("message"): r.get("passed")
                 for r in (legacy.get("pass_rules") or [])}
    for rule in fresh.get("pass_rules") or []:
        was = old_rules.get(rule.get("message"), "absent")
        if was != rule.get("passed"):
            reasons.append("rule %r: %s -> %s"
                           % (str(rule.get("message"))[:70], was, rule.get("passed")))
    # **Say which engine flagged it.** The first version printed this list as
    # "now flagged as not covered", which is a claim about a CHANGE that was
    # never checked -- and neither engine re-maps, because `mapped_to` is
    # written at sync time. So a mapping gap that had been there for weeks
    # read as a regression the new engine had introduced, and the fix for it
    # was nearly built against the wrong diagnosis.
    was = {x["name"] for x in (legacy.get("uncovered_items") or [])}
    now = {x["name"] for x in (fresh.get("uncovered_items") or [])}
    if now & was:
        reasons.append("not covered by the outline under EITHER engine "
                       "(a mapping gap, not a change): %s"
                       % ", ".join(sorted(now & was)))
    if now - was:
        reasons.append("newly flagged as not covered: %s"
                       % ", ".join(sorted(now - was)))
    if was - now:
        reasons.append("no longer flagged as not covered: %s"
                       % ", ".join(sorted(was - now)))
    return reasons


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default="")
    parser.add_argument("--out", default="")
    parser.add_argument("--limit", type=int, default=0,
                        help="stop after this many courses (a smoke test)")
    args = parser.parse_args()

    if args.database_url:
        os.environ["DATABASE_URL"] = args.database_url
    if not os.environ.get("DATABASE_URL"):
        print("No DATABASE_URL. Pass --database-url, or set it in the "
              "environment. Against production, prefer a restored backup.")
        return 2

    import app as nexora

    with nexora.app.app_context():
        guarded = _readonly(nexora.db)
        print("database : %s" % str(nexora.db.engine.url).split("@")[-1])
        print("read-only: %s" % ("enforced by the driver" if guarded
                                 else "NOT enforced (not Postgres) -- relying on rollback"))
        pairs = [(p.user_id, p.course_full) for p in
                 nexora.CourseOutlineProfile.query.order_by(
                     nexora.CourseOutlineProfile.user_id).all()]
        print("policies : %d" % len(pairs))

        changed = []
        same = 0
        # **Why, not how many.** This was a bare counter, so the report said
        # "10 could not be computed by either engine" and named none of them --
        # and a course Nexora cannot compute is exactly the course a student
        # opens to find out where they stand. The reason is already in hand:
        # `_compute_official_result` returns it as its second value.
        skipped = []
        for index, (user_id, course) in enumerate(pairs):
            if args.limit and index >= args.limit:
                break
            try:
                legacy, err_a = _restate(nexora, user_id, course, True)
                nexora.db.session.rollback()
                fresh, err_b = _restate(nexora, user_id, course, False)
                nexora.db.session.rollback()
            except Exception as exc:                      # noqa: BLE001
                nexora.db.session.rollback()
                skipped.append((user_id, course, "raised %s: %s"
                                % (type(exc).__name__, exc)))
                print("  ! %s (user %s): %s" % (course, user_id, exc))
                continue
            finally:
                nexora.GRADE_RULES_LEGACY = False
            if err_a or err_b or not legacy or not fresh:
                skipped.append((user_id, course, _skip_reason(nexora, user_id, course,
                                                              err_a, err_b)))
                continue
            diffs = [(k, legacy.get(k), fresh.get(k)) for k in KEYS
                     if legacy.get(k) != fresh.get(k)]
            reasons = _why(legacy, fresh)
            if not diffs and not reasons:
                same += 1
                continue
            changed.append({"user_id": user_id, "course": course,
                            "diffs": diffs, "reasons": reasons})

        lines = ["# Grade engine shadow run", "",
                 "%d course policies, %d unchanged, %d changed, %d could not be "
                 "computed by either engine." % (len(pairs), same, len(changed),
                                                 len(skipped)),
                 "",
                 "A changed figure is not automatically a changed GRADE: most of",
                 "these are a component that used to be counted as a zero and is",
                 "now pending, which moves the standing and leaves the final",
                 "grade undecided until the work is marked.",
                 "",
                 "An item listed as not covered under EITHER engine is a MAPPING",
                 "gap, not something this change caused: the mapping is written",
                 "at sync time and neither engine re-runs it here.", ""]
        for entry in changed:
            lines.append("## %s (user %s)" % (entry["course"], entry["user_id"]))
            for key, was, now in entry["diffs"]:
                lines.append("- **%s**: %s -> %s" % (key, was, now))
            for reason in entry["reasons"]:
                lines.append("  - %s" % reason)
            lines.append("")
        if skipped:
            lines += ["## Neither engine could compute these", ""]
            for user_id, course, reason in skipped:
                lines.append("- **%s** (user %s): %s" % (course, user_id, reason))
            lines.append("")
        report = "\n".join(lines)
        if args.out:
            with open(os.path.join(ROOT, args.out), "w", encoding="utf-8") as handle:
                handle.write(report)
            print("\nwrote %s (%d changed)" % (args.out, len(changed)))
        else:
            print()
            print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
