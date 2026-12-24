"""Everything students have sent, printed. Read-only, no --apply, ever.

Feedback was saved to the database and never emailed, on both paths -- the
Feedback page and "Report a mistake" under every grade -- while the page said
"Your feedback was sent". The emailing is fixed at the writer; this is how
the backlog gets read, because nothing that has been sent so far exists
anywhere else.

    python scripts/list_feedback.py
    python scripts/list_feedback.py --days 30 --kind grade
    python scripts/list_feedback.py --limit 20 --full

**It writes nothing.** Importing `app` runs `ensure_schema_columns()` and
`grandfather_existing_accounts()`, which DO write, so that is not a promise
the import can keep by itself -- it is enforced afterwards, on Postgres, with
`default_transaction_read_only`, the same way `find_unreadable_components.py`
does it. A `--days` window reads the stored string timestamp, which is UTC
and sortable because it is written `%Y-%m-%d %H:%M:%S`.

The student's own words are personal. This prints them, because reading them
is the point, but it prints a USER ID and never a name or an address: finding
who sent one is a separate, deliberate query.
"""
import argparse
import os
import sys
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default="")
    parser.add_argument("--days", type=int, default=0,
                        help="only rows recorded in the last N days")
    parser.add_argument("--kind", default="", help="general | grade")
    parser.add_argument("--user", type=int, default=0, help="only this account")
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--full", action="store_true",
                        help="print the stored engine context as well")
    parser.add_argument("--out", default="", help="write the report here too")
    args = parser.parse_args()

    if args.database_url:
        os.environ["DATABASE_URL"] = args.database_url
    import app as nx                                             # noqa: E402

    lines = []

    def say(text=""):
        print(text)
        lines.append(text)

    with nx.app.app_context():
        # Enforced AFTER the import, because the import itself writes.
        if nx.db.engine.dialect.name == "postgresql":
            nx.db.session.execute(nx.text("SET default_transaction_read_only = on"))

        query = nx.Feedback.query
        if args.kind:
            query = query.filter(nx.Feedback.kind == args.kind)
        if args.user:
            query = query.filter(nx.Feedback.user_id == args.user)
        rows = query.order_by(nx.Feedback.id.desc()).limit(max(1, args.limit)).all()

        if args.days > 0:
            cutoff = (datetime.utcnow() - timedelta(days=args.days)).strftime("%Y-%m-%d %H:%M:%S")
            # String compare is correct for this format and needs no parsing,
            # which matters because some very old rows were written by a
            # version that stamped local time and a parse would mask that.
            rows = [r for r in rows if str(r.created_at or "") >= cutoff]

        total = nx.Feedback.query.count()
        say("# Feedback — %d shown, %d in the table" % (len(rows), total))
        say()
        for row in rows:
            say("## #%s  %s  %s" % (row.id, row.created_at or "(no timestamp)",
                                    row.kind or "general"))
            say("user %s%s" % (row.user_id,
                               "  ·  %s" % row.course_full if row.course_full else ""))
            say()
            say((row.message or "").strip() or "(empty)")
            if args.full and (row.context or ""):
                say()
                say("context: %s" % (row.context or "")[:4000])
            say()
            say("-" * 60)
            say()

        if not rows:
            say("Nothing recorded for that filter.")

    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines))
        print("\nWritten to %s" % args.out)


if __name__ == "__main__":
    main()
