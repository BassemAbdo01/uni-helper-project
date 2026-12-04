"""Every route that can reach Gemini is charged for it.

Two routes took a file and extracted text, which does not look like AI work.
But `_extract_uploaded_course_file` falls through to Gemini Vision whenever
local OCR returns little -- and Render ships no Tesseract binary, so in
production every image reaching either route was a Gemini call with no AI
limit on it, bounded only by the global 600/hour. That is the whole free key,
spendable by one account.

The test that matters here is the LAST one: it asks which routes can reach the
vision call and insists each of them is decorated, so the answer stays right
when a third route starts extracting files. Naming the two known ones would
pin a measurement; this pins the rule.
"""

import io
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def source():
    return io.open(os.path.join(ROOT, "app.py"), encoding="utf-8").read()


def test_the_extraction_helper_really_can_call_gemini():
    """The premise. If this ever stops being true the rest of this file is
    enforcing a rule that no longer has a reason."""
    body = source()
    start = body.index("def _extract_uploaded_course_file(")
    window = body[start:start + 7000]
    assert "_gemini_image_to_outline_text(" in window


def _decorators_above(body, route_literal):
    """Every decorator line stacked on the view that route belongs to."""
    at = body.index(route_literal)
    tail = body[at:at + 1200]
    lines = []
    for line in tail.splitlines()[1:]:
        stripped = line.strip()
        if stripped.startswith("@"):
            lines.append(stripped)
        elif stripped.startswith("def "):
            break
    return lines


def test_the_manual_upload_is_charged():
    decorators = _decorators_above(
        source(), "@app.route('/api/course/<course_code>/material/upload'")
    assert "@ai_limit" in decorators


def test_the_extension_file_route_is_charged():
    decorators = _decorators_above(
        source(), "@app.route('/api/sync/process-content'")
    assert "@ai_limit" in decorators


def test_the_extension_file_route_checks_entitlement():
    """The other six token-authenticated sync routes do. This one did not, so
    an expired account could still spend Gemini quota through the single route
    that reaches Vision."""
    body = source()
    start = body.index("def process_course_content_file(")
    window = body[start:start + 2000]
    assert "_entitlement(" in window
    assert "402" in window


def test_the_limiter_keys_the_extension_on_its_token_not_its_address():
    """A university NATs its campus. Keyed on the address, one student
    analysing outlines would spend the budget for everyone on their network --
    which is precisely what keying on the account exists to prevent, and the
    extension carries no session for `current_user` to see."""
    import app as nexora
    with nexora.app.test_request_context(
            "/api/sync/process-content",
            headers={"Authorization": "Bearer abc123"}):
        first = nexora._rate_limit_identity()
    with nexora.app.test_request_context(
            "/api/sync/process-content",
            headers={"Authorization": "Bearer different"}):
        second = nexora._rate_limit_identity()
    with nexora.app.test_request_context("/api/sync/process-content"):
        anonymous = nexora._rate_limit_identity()

    assert first.startswith("ext:")
    assert first != second, "two accounts must not share one budget"
    assert "abc123" not in first, "the raw token is a full-account credential"
    assert not anonymous.startswith("ext:"), "no token still means by address"


def test_a_signed_in_account_still_outranks_a_token():
    """Order matters: a session is the better answer when both are present."""
    body = source()
    start = body.index("def _rate_limit_identity(")
    window = body[start:start + 1800]
    assert window.index("current_user.is_authenticated") < window.index("Authorization")


def test_every_route_that_can_reach_vision_is_bounded():
    """The rule, not the list.

    Any view whose body calls `_extract_uploaded_course_file` can reach Gemini
    Vision, so each one has to carry a bound on what it can spend. A new
    file-reading route fails this until it does.

    **`@ai_limit` is not the only acceptable bound, and insisting on it would
    be wrong.** `ai_limit` keys on the account, falling back to the address --
    which is exactly the right answer for a signed-in route and no answer at
    all for `/api/public/analyze-outline`, where a thousand strangers asking
    once each is a thousand calls and every one of them is a different
    address. That route is bounded twice instead: `PUBLIC_ANALYSES_PER_IP` on
    the limiter, and `PUBLIC_ANALYSES_PER_DAY` counted in the DATABASE, which
    is the only place a count survives a redeploy and is shared across
    gunicorn workers. So the test asks whether a route is bounded, and names
    which bounds count.
    """
    body = source()
    unbounded = []
    for match in re.finditer(r"^def ([a-z_0-9]+)\(", body, re.M):
        name = match.group(1)
        view_body = body[match.start():match.start() + 6000]
        nxt = re.search(r"^@app\.(route|post|get)", view_body[10:], re.M)
        if nxt:
            view_body = view_body[:nxt.start() + 10]
        if "_extract_uploaded_course_file(" not in view_body:
            continue
        if name == "_extract_uploaded_course_file":
            continue
        # the decorator stack sits above the def
        above = [line.strip() for line in body[:match.start()].splitlines()[-12:]]
        if not any(line.startswith("@app.") for line in above):
            continue                       # a helper, not a view
        charged = any(line == "@ai_limit" for line in above)
        metered = (any(line.startswith("@limiter.limit(") for line in above)
                   and "_public_budget_left(" in view_body)
        if not (charged or metered):
            unbounded.append(name)
    assert not unbounded, (
        "these views can reach Gemini Vision with nothing bounding what they "
        "spend: %s" % ", ".join(unbounded))


def test_the_public_reader_is_bounded_by_a_count_that_survives_a_redeploy():
    """The other half of the exemption above, pinned so it stays true.

    A per-IP limit does not bound the bill, and an in-memory count gives every
    worker its own allowance and every redeploy a fresh one. If this route
    ever loses its database counter, the test above would start accepting it
    on the strength of a per-IP limit alone.
    """
    body = source()
    start = body.index("def public_analyze_outline(")
    window = body[start:start + 3000]
    assert "_public_budget_left(" in window
    assert "_spend_public_budget(" in window
    assert "PublicUsage" in body[body.index("def _spend_public_budget("):][:400], \
        "the count has to be a row, not a module-level integer"
