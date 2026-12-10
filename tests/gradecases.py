"""Shared machinery for grade cases: a scheme and a gradebook in, a result out.

Two suites use this. `tests/golden/` holds real courses Nexora got wrong, and
`tests/corpus/` holds synthetic ones covering the patterns a university
gradebook actually uses. They share a loader on purpose: a fix that passes a
golden course and fails the pattern it belongs to has special-cased the
course, which is the one thing these fixtures exist to prevent.

A case is a dict:

    slug          short id, used in test names
    title         one line for a human reading the failure
    course        the course code to import under
    analysis      the confirmed grading policy
    definitions   the LMS grade definitions
    values        the LMS grade values
    categories    the LMS categories
    expect        what a student must be shown

`expect` keys, all optional -- a case pins the mechanism it is about and
nothing else, because an expectation nobody can re-derive is a snapshot of
whatever the code did on the day it was written:

    components        {name: {percent, pending, based_on, of, bonus}}
    scheme_standings  {option name: standing while it is incomplete}
    pass_rules        {message: True | False | None}
    uncovered_items   names the scheme does not account for
    plus any course-level key of the result (current_on_completed,
    official_grade, official_status, required_final, ...)
"""
import json
from uuid import uuid4

PASSWORD = "correct-horse-battery"


# --------------------------------------------------------------- LMS payloads

def definition(gid, name, *, category=0, weight=None, max_points=10.0,
               bonus=False, excluded=False, kind="Numeric", tool_item=None):
    """One row of the LMS's grade-item definitions, in its own shape."""
    return {"Id": gid, "Name": name, "CategoryId": category, "GradeType": kind,
            "MaxPoints": max_points, "Weight": weight, "IsBonus": bonus,
            "ExcludeFromFinalGradeCalculation": excluded,
            "AssociatedTool": ({"ToolId": 51000, "ToolItemId": tool_item}
                               if tool_item else None)}


def value(gid, points, out_of=10.0, *, displayed=None, released=None):
    """One row of the student's marks.

    `displayed` defaults to the mark written out, which is what the LMS sends
    for anything it has actually marked. Pass `displayed=""` for a row the LMS
    publishes with no grade released -- the shape that must never be read as a
    zero.
    """
    if displayed is None:
        displayed = "" if points is None else "%g / %g" % (points, out_of)
    return {"GradeObjectIdentifier": gid, "PointsNumerator": points,
            "PointsDenominator": out_of, "DisplayedGrade": displayed,
            "Comments": {"Text": "", "Html": ""}, "ReleasedDate": released,
            "LastModified": "2026-11-02T18:30:00.000Z"}


def category(cid, name, weight, *, drop=0, excluded=False, distribution=1,
             max_points=None):
    return {"Id": cid, "Name": name, "Weight": weight, "MaxPoints": max_points,
            "NumberOfLowestToDrop": drop, "NumberOfHighestToDrop": 0,
            "ExcludeFromFinalGrade": excluded,
            "WeightDistributionType": distribution}


def scheme(components, **extra):
    """A confirmed analysis around a component list.

    Confirmed because `_compute_official_result` refuses to report a grade
    from a policy the student has not agreed to, and every one of these cases
    is about the arithmetic rather than about that gate.
    """
    out = {"confirmed": True, "total_weight": sum(c["weight"] for c in components),
           "pass_mark": 50, "confidence": "high",
           "components": components, "input_components": components,
           "selection_rules": [], "pass_rules": [], "rules": [],
           "grading_options": [], "ambiguities": []}
    out.update(extra)
    return out


# ------------------------------------------------------------------- the load

def install(client, nexora, case):
    """Sign up, save the policy, seed the sheet, sync the gradebook."""
    email = "case+%s@carleton.ca" % case["slug"]
    client.post("/signup", data={"name": "Case", "email": email,
                                 "password": PASSWORD})
    with nexora.app.app_context():
        uid = nexora.User.query.filter_by(email=email).first().id
        nexora.db.session.add(nexora.CourseOutlineProfile(
            id=uuid4().hex, user_id=uid, course_full=case["course"],
            grading_json=json.dumps(case["analysis"]),
            pass_mark=case["analysis"].get("pass_mark") or 50))
        for comp in case["analysis"]["components"]:
            nexora.db.session.add(nexora.GradeEntry(
                id=uuid4().hex, user_id=uid, course_full=case["course"],
                name=comp["name"], weight=comp["weight"],
                category=comp.get("category") or "assessment",
                score=None, max_score=None))
        nexora.db.session.commit()

    token = client.post("/api/sync/extension-key").get_json()["token"]
    res = client.post("/api/sync/grades", json={
        "course": case["course"], "definitions": case.get("definitions") or [],
        "values": case.get("values") or [],
        "categories": case.get("categories") or [],
    }, headers={"Authorization": "Bearer " + token})
    assert res.status_code == 200, res.get_data(as_text=True)[:400]

    with nexora.app.app_context():
        result, error = nexora._compute_official_result(uid, case["course"])
    return {"case": case, "uid": uid, "result": result, "error": error,
            "sync": res.get_json()}


def resync(client, nexora, case, uid):
    """Post the same gradebook again and recompute.

    What flipping `GRADE_RULES` and letting the next sync run actually does.
    The aggregation happens at sync time, so re-reading the stored result
    would compare one engine against itself.
    """
    token = client.post("/api/sync/extension-key").get_json()["token"]
    res = client.post("/api/sync/grades", json={
        "course": case["course"], "definitions": case.get("definitions") or [],
        "values": case.get("values") or [],
        "categories": case.get("categories") or [],
    }, headers={"Authorization": "Bearer " + token})
    assert res.status_code == 200, res.get_data(as_text=True)[:400]
    with nexora.app.app_context():
        result, error = nexora._compute_official_result(uid, case["course"])
    assert not error, error
    return result


def rows(result):
    """The per-component breakdown, whatever it ends up being called."""
    for key in ("component_rows", "components", "breakdown"):
        found = (result or {}).get(key)
        if isinstance(found, list) and found:
            return {str(r.get("name")): r for r in found if isinstance(r, dict)}
    return {}


# ------------------------------------------------------------------- checkers
# Each returns a list of problems, so one failure can report every number that
# is wrong rather than only the first.

COURSE_KEYS = ("current_on_completed", "completed_weight", "remaining_weight",
               "required_final", "max_with_perfect_final", "official_grade",
               "official_status", "needed_average", "best_possible",
               "worst_possible", "letter_grade",
               # Whether the reading is too thin to report at all. `None` is
               # the load-bearing expectation: it says this course's figure
               # is NOT withheld, which is the thing BIOL1103 lost.
               "scheme_incomplete")


def _close(got, want):
    try:
        return abs(float(got) - float(want)) <= 0.01
    except (TypeError, ValueError):
        return False


def check_components(case, result):
    want_all = case["expect"].get("components") or {}
    if not want_all:
        return []
    table = rows(result)
    if not table:
        return ["no per-component breakdown in the result (keys: %s)"
                % sorted((result or {}).keys())]
    problems = []
    for name, want in want_all.items():
        row = table.get(name)
        if row is None:
            problems.append("%s: missing from the breakdown" % name)
            continue
        if "percent" in want:
            got, exp = row.get("percent"), want["percent"]
            if exp is None and got is not None:
                problems.append("%s: expected no figure, got %s" % (name, got))
            elif exp is not None and not _close(got, exp):
                problems.append("%s: expected %s%%, got %s" % (name, exp, got))
        if want.get("pending") and not row.get("pending"):
            problems.append("%s: not marked pending (percent=%s)"
                            % (name, row.get("percent")))
        if want.get("pending") is False and row.get("pending"):
            problems.append("%s: marked pending but its marks are all in" % name)
        for key in ("based_on", "of"):
            if key in want and row.get(key) != want[key]:
                problems.append("%s: %s expected %s, got %s"
                                % (name, key, want[key], row.get(key)))
        if "bonus" in want and bool(row.get("bonus")) != bool(want["bonus"]):
            problems.append("%s: bonus expected %s, got %s"
                            % (name, want["bonus"], row.get("bonus")))
        # Which item, if any, was read as the whole assessment. An empty
        # expectation is the load-bearing one: it says nothing here is a
        # total, so no real mark was folded away into another.
        if "total_name" in want and (row.get("total_name") or "") != want["total_name"]:
            problems.append("%s: total_name expected %r, got %r"
                            % (name, want["total_name"], row.get("total_name") or ""))
    return problems


def check_pass_rules(case, result):
    want_all = case["expect"].get("pass_rules")
    if not want_all:
        return []
    got = {str(r.get("message")): r.get("passed")
           for r in (result or {}).get("pass_rules") or []}
    problems = []
    for message, expected in want_all.items():
        if message not in got:
            problems.append("rule missing: %r (have %s)"
                            % (message[:60], [m[:40] for m in got]))
        elif got[message] is not expected:
            problems.append("%r: expected passed=%s, got %s"
                            % (message[:60], expected, got[message]))
    return problems


def check_uncovered(case, result):
    if "uncovered_items" not in case["expect"]:
        return []
    expected = case["expect"]["uncovered_items"]
    # A dict asks about the FACTS Nexora recorded against each uncovered item
    # -- whether it is heavy enough to put to the student, and whether it is
    # heavy enough to withhold the course's figure. A list of names alone
    # cannot tell a 50% final from an orientation quiz, and those two are the
    # whole question. See `_item_must_be_placed` / `_item_blocks_a_grade`.
    rows_by_name = {str(x.get("name")): x
                    for x in ((result or {}).get("uncovered_items") or [])
                    if isinstance(x, dict)}
    want = sorted(expected)
    got = sorted(str(x.get("name") if isinstance(x, dict) else x)
                 for x in ((result or {}).get("uncovered_items") or []))
    if got != want:
        return ["expected %s flagged as not covered by the scheme, got %s"
                % (want, got)]
    if not isinstance(expected, dict):
        return []
    problems = []
    for name, facts in expected.items():
        row = rows_by_name.get(name) or {}
        for key, value_wanted in (facts or {}).items():
            if bool(row.get(key)) != bool(value_wanted):
                problems.append("%s: %s expected %s, got %s"
                                % (name, key, value_wanted, row.get(key)))
    return problems


def check_schemes(case, result):
    want_all = case["expect"].get("scheme_standings")
    if not want_all:
        return []
    got = {}
    for opt in (result or {}).get("options") or []:
        name = str(opt.get("option_name"))
        got[name] = opt.get("standing", opt.get("grade"))
    problems = []
    for name, expected in want_all.items():
        if name not in got:
            problems.append("scheme missing: %r (have %s)" % (name, sorted(got)))
        elif not _close(got[name], expected):
            problems.append("%s: expected standing %s, got %s"
                            % (name, expected, got[name]))
    return problems


def check_course(case, result):
    problems = []
    for key in COURSE_KEYS:
        if key not in case["expect"]:
            continue
        got, want = (result or {}).get(key), case["expect"][key]
        if want is None:
            if got is not None:
                problems.append("%s: expected nothing, got %s" % (key, got))
        elif isinstance(want, str):
            if got != want:
                problems.append("%s: expected %r, got %r" % (key, want, got))
        elif not _close(got, want):
            problems.append("%s: expected %s, got %s" % (key, want, got))
    return problems


CHECKERS = (check_components, check_pass_rules, check_uncovered,
            check_schemes, check_course)


def check_all(case, result):
    problems = []
    for checker in CHECKERS:
        problems.extend(checker(case, result))
    return problems
