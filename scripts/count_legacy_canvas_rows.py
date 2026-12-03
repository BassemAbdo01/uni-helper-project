"""How many rows would the Canvas rewire delete, and is any of them yours?

`_canvas_clear_legacy_rows` removes the per-assignment `grade_entry` rows the
OLD Canvas importer wrote, because they carry weight and would go on
double-counting beside the components the marks now map onto. That is a
DELETE against existing data, so the number has to be known before the
deploy rather than after it.

    python scripts/count_legacy_canvas_rows.py --url "postgresql://..."

Read-only. There is no `--apply` and there is nothing to apply: the deletion
happens inside an ordinary Canvas sync, per course, when that student next
syncs. This script only counts what is eligible.

**It deliberately does not import `app`.** Importing it runs
`ensure_schema_columns()` at module level, which issues `ALTER TABLE` -- so
"just import the real predicate" would make a read-only count write to
production. The predicate is therefore restated here, and
`tests/test_legacy_canvas_count.py` pins this copy against the real function
so the two cannot drift. That test is the only reason restating it is
acceptable.

The external connection string is on the Render dashboard under the database,
"Connections" -> "External Database URL".

WHAT COUNTS AS ELIGIBLE

A row the old importer wrote, identified the two ways it was ever keyed:

  - `source = 'canvas'` and `lms_uid` is one of Nexora's own `canvas:<id>`
    keys. This is the Phase B shape.
  - `source` is `''` or `'canvas'` and `notes` holds such a key. This is the
    pre-Phase-B shape, where the join key lived in a field the student reads
    and edits on their own grade sheet.

A row reading `source = 'manual'` is EXCLUDED on both roads, and that is the
property this script exists to demonstrate rather than assert: `manual` is the
student having been asked and having kept their own figure, and a sync undoing
that is the whole class of bug the rewire was fixing. The count is printed
alongside the manual rows that carry the same keys and are being left alone,
so the exclusion is visible as a number and not just as a claim.

The count is an UPPER BOUND. A row is deleted only when its course next syncs
AND that assignment is still in the Canvas payload, so a row whose assignment
has been removed from the course is counted here and never touched.
"""
import argparse
import os
import re
import sys

try:
    import psycopg2
except ImportError:
    sys.exit("psycopg2 is missing. Run: venv/Scripts/python.exe -m pip install psycopg2-binary")


# `canvas:<id>`, the only shape Nexora's own Canvas importer ever wrote into
# either field. Anything else in `notes` is a sentence the student typed.
#
# Deliberately `\S+` and not `\d+`. Both importers build the key as
# f"canvas:{assignment.get('id')}" from whatever Canvas sent, so an id that is
# not a plain integer still produces a key the real deleter would match -- and
# a narrower pattern here would UNDERCOUNT, which is the wrong direction for a
# number read before a deploy. Anchored at both ends, so a sentence mentioning
# a key ("see canvas:5512 for the rubric") is not one.
LEGACY_KEY = re.compile(r"^canvas:\S+$")

# The `GradeEntry.source` values that mean "an LMS wrote this row". Mirrors
# `_LMS_OWNED_SOURCES` plus the empty string, which is "typed, or old enough
# that nobody recorded it" -- and a Nexora-written key sitting in `notes` is
# what settles which of those two an empty source means.
CANVAS_OWNED = ("", "canvas")


def is_legacy_canvas_row(source, lms_uid, notes):
    """Mirror of `_canvas_clear_legacy_rows`' per-row test, minus the payload.

    The real function also requires the key to be in the payload it is
    importing right now. That cannot be known from the database, so this is
    the rest of the predicate and the result is an upper bound.
    """
    source = (source or "").strip()
    if source == "manual":
        return False                      # the student insisted; never ours
    if source == "canvas" and LEGACY_KEY.match((lms_uid or "").strip()):
        return True
    if source in CANVAS_OWNED and LEGACY_KEY.match((notes or "").strip()):
        return True
    return False


def connect(url):
    # Render hands out postgres:// which psycopg2 accepts, and sslmode is
    # required from outside their network.
    if "sslmode=" not in url:
        url += ("&" if "?" in url else "?") + "sslmode=require"
    return psycopg2.connect(url)


# Every row that could possibly be one, fetched and then filtered in Python by
# the predicate above -- so what is counted is the predicate the test pins, not
# a second one written in SQL that could quietly disagree with it.
CANDIDATES = """
    SELECT id, user_id, course_full, name, source,
           COALESCE(lms_uid, ''), COALESCE(notes, ''), weight, score
    FROM grade_entry
    WHERE COALESCE(lms_uid, '') LIKE 'canvas:%%'
       OR COALESCE(notes, '')   LIKE 'canvas:%%'
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=os.environ.get("DATABASE_URL", ""),
                    help="Postgres URL. Defaults to DATABASE_URL.")
    args = ap.parse_args()
    if not args.url:
        sys.exit("No database URL. Pass --url or set DATABASE_URL.")

    conn = connect(args.url)
    conn.set_session(readonly=True)
    with conn, conn.cursor() as cur:
        cur.execute(CANDIDATES)
        rows = cur.fetchall()

    doomed, kept_manual, other = [], [], []
    for row in rows:
        _id, user_id, course, name, source, lms_uid, notes, weight, score = row
        if is_legacy_canvas_row(source, lms_uid, notes):
            doomed.append(row)
        elif (source or "").strip() == "manual":
            kept_manual.append(row)
        else:
            other.append(row)

    print("\n=== Rows carrying a canvas: key ===")
    print(f"  {len(rows):,} candidates examined")

    print("\n=== WOULD BE DELETED (upper bound) ===")
    print(f"  {len(doomed):,} rows")
    if doomed:
        by_source, weighted = {}, 0.0
        for row in doomed:
            by_source[(row[4] or "")] = by_source.get((row[4] or ""), 0) + 1
            weighted += float(row[7] or 0)
        for source, n in sorted(by_source.items()):
            print(f"    source={source!r}: {n:,}")
        print(f"    carrying {weighted:,.1f} weight in total -- this is the "
              f"double-count being removed")
        print(f"    across {len({r[1] for r in doomed}):,} student(s), "
              f"{len({(r[1], r[2]) for r in doomed}):,} course(s)")
        print("\n  A sample:")
        for row in doomed[:10]:
            key = (row[5] or "").strip() or (row[6] or "").strip()
            where = "lms_uid" if (row[5] or "").strip() else "notes"
            print(f"    {row[2]:<12} {str(row[3])[:34]:<34} "
                  f"w={float(row[7] or 0):<6g} score={row[8]} "
                  f"[{where}={key}]")

    print("\n=== LEFT ALONE because the student claimed them ===")
    print(f"  {len(kept_manual):,} rows read source='manual' and carry one of "
          f"the same keys.")
    if kept_manual:
        print("  Every one of these is excluded by the predicate above. They "
              "are listed so")
        print("  the exclusion is a number you can check, not a claim:")
        for row in kept_manual[:10]:
            print(f"    {row[2]:<12} {str(row[3])[:34]:<34} score={row[8]}")
    else:
        print("  (none, so the exclusion is untested against real data -- it "
              "is pinned by")
        print("   tests/test_legacy_canvas_count.py on both the lms_uid and "
              "the notes road)")

    if other:
        print("\n=== Neither ===")
        print(f"  {len(other):,} rows carry a canvas: key and are not eligible "
              f"for another reason")
        for row in other[:10]:
            print(f"    {row[2]:<12} {str(row[3])[:34]:<34} source={row[4]!r}")

    print("\nRead-only: nothing was changed.")
    if not doomed:
        print("Nothing to delete, so the deploy touches no existing grade row.")


if __name__ == "__main__":
    main()
