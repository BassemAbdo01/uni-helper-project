"""Nothing changes state because another site asked for it.

`SESSION_COOKIE_SAMESITE = "Lax"` was the whole defence, and it was a browser
default we relied on rather than a check we made. Lax is real and it is not
sufficient on its own:

- it deliberately allows a cross-site top-level GET, so every state-changing
  GET was forgeable by a link or an `<img>` tag -- which `/logout` and `/sync`
  both were;
- a browser that does not implement it has no defence at all, and the server
  cannot tell which browser it is talking to;
- it is same-SITE, not same-ORIGIN.

So this file pins the check we now make ourselves, and it runs with the
protection ON while the rest of the suite runs with it off (conftest.py says
why). A protection whose only appearance in a test suite is being switched off
is not tested.

**The rule-level tests are the ones that matter.** `test_every_state_changing_
route_is_protected_or_exempt_for_a_stated_reason` walks the real url_map, so a
route added next month is covered without anybody remembering this file; and
`test_every_exempt_route_authenticates_without_the_cookie` checks the claim the
exemption makes, so an exemption cannot be used as a way to make a failing
route pass.
"""

import io
import json
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PASSWORD = "correct-horse-battery"
SAFE = {"GET", "HEAD", "OPTIONS", "TRACE"}

# The exemptions, with the reason each one is allowed. Written down here as
# well as in app.py because the point of the list is that it is SHORT and
# reviewed: a new name appearing in it has to be added in two places by
# somebody who has read this docstring.
EXEMPT_BEARER = {
    "sync_courses", "sync_course_content", "sync_grades",
    "sync_course_file", "process_course_content_file", "canvas_ingest",
    # The extension reporting a sync that never reached any other endpoint.
    # Same bearer token as the six above, and the same reason: it is called
    # from a worker with no cookie. It writes a failure COUNT on the account
    # and nothing a forged call could use -- the worst a cross-site caller
    # could do is tell a student their syncing is broken.
    "sync_failed",
}
EXEMPT_OTHER = {
    "reminders_dispatch",        # external cron, REMINDER_DISPATCH_TOKEN, no session
    "public_analyze_outline",    # unauthenticated, writes to no account
}
EXEMPT = EXEMPT_BEARER | EXEMPT_OTHER


def read(path):
    return io.open(os.path.join(ROOT, path), encoding="utf-8").read()


@pytest.fixture()
def guarded(client):
    """The ordinary test client with the protection switched back on."""
    import app as nexora
    nexora.app.config["NEXORA_CSRF_ENABLED"] = True
    try:
        yield client
    finally:
        nexora.app.config["NEXORA_CSRF_ENABLED"] = False


def token_of(client):
    """The token as a browser would get it: off a rendered page.

    /privacy, because it is the one page that renders the same whether or not
    anybody is signed in -- /login redirects an authenticated client to the
    dashboard, which made this read the token off a 302 body.
    """
    page = client.get("/privacy").get_data(as_text=True)
    found = re.search(r'name="csrf-token" content="([^"]+)"', page)
    assert found, "every shell has to carry the meta tag"
    return found.group(1)


def signed_in(client, email="csrf@carleton.ca"):
    """Sign up through the real form, which means through the real check."""
    token = token_of(client)
    res = client.post("/signup", data={"name": "CSRF Student", "email": email,
                                       "password": PASSWORD,
                                       "csrf_token": token},
                      follow_redirects=True)
    assert res.status_code == 200
    return res


# ----------------------------------------------------------- the check itself

def test_a_post_with_no_token_is_refused(guarded):
    signed_in(guarded)
    res = guarded.post("/api/timezone", json={"timezone": "America/Toronto"})
    assert res.status_code == 400
    assert res.get_json()["code"] == "csrf"


def test_a_post_with_the_wrong_token_is_refused(guarded):
    signed_in(guarded)
    res = guarded.post("/api/timezone", json={"timezone": "America/Toronto"},
                       headers={"X-CSRF-Token": "not-the-token"})
    assert res.status_code == 400


def test_a_post_with_the_token_is_let_through(guarded):
    """The half that proves the check is not simply "refuse everything"."""
    signed_in(guarded)
    res = guarded.post("/api/timezone", json={"timezone": "America/Toronto"},
                       headers={"X-CSRF-Token": token_of(guarded)})
    assert res.status_code == 200


def test_a_form_field_works_with_no_javascript(guarded):
    """The nine HTML forms carry a hidden field rather than a header, because
    logging in has to work with JavaScript turned off entirely."""
    signed_in(guarded, "noscript@carleton.ca")
    res = guarded.post("/feedback",
                       data={"message": "The calendar is excellent.",
                             "csrf_token": token_of(guarded)},
                       follow_redirects=True)
    assert res.status_code == 200


def test_a_delete_is_checked_too(guarded):
    """`/api/account` DELETE erases everything a student has. A method other
    than POST is not a loophole."""
    signed_in(guarded, "del@carleton.ca")
    assert guarded.delete("/api/account").status_code == 400


def test_the_message_tells_the_student_what_to_do(guarded):
    """A forged request and an expired session arrive identically, so the one
    answer has to be useful to the student who is not being attacked -- which
    is almost all of them."""
    signed_in(guarded, "msg@carleton.ca")
    body = guarded.post("/api/timezone", json={}).get_json()["error"]
    assert "Reload" in body
    assert "nothing was changed" in body.lower()


def test_an_html_post_gets_a_page_not_json(guarded):
    signed_in(guarded, "page@carleton.ca")
    res = guarded.post("/feedback", data={"message": "hello"})
    assert res.status_code == 400
    assert b"Please reload the page" in res.data


# --------------------------------------------------- the state-changing GETs

def test_logout_does_not_happen_on_a_get(guarded):
    """As a GET this was a one-tag attack: `<img src="/logout">` on any page
    anywhere signed a student out, and SameSite=Lax does not stop a top-level
    cross-site GET."""
    signed_in(guarded, "out@carleton.ca")
    guarded.get("/logout")
    assert b"Log out of" in guarded.get("/logout").data, "still signed in"
    # and the dashboard still answers, which is the real proof
    assert guarded.get("/dashboard").status_code == 200


def test_logout_still_works_as_a_post(guarded):
    signed_in(guarded, "post-out@carleton.ca")
    res = guarded.post("/logout", data={"csrf_token": token_of(guarded)},
                       follow_redirects=True)
    assert res.status_code == 200
    assert guarded.get("/dashboard", follow_redirects=False).status_code in (301, 302)


def test_an_old_logout_bookmark_lands_on_a_button(guarded):
    """A bookmark is worth a page with a button on it, not a hole -- and not a
    405 either, which tells the student nothing."""
    signed_in(guarded, "bookmark@carleton.ca")
    page = guarded.get("/logout")
    assert page.status_code == 200
    assert b"Log out" in page.data


def test_the_feed_sync_cannot_be_fired_by_a_get(guarded):
    """It fetches the university's feed and rewrites deadlines. It was an
    `<a href="/sync">`, so any page could spend a student's network call on
    Carleton and reshape their calendar."""
    signed_in(guarded, "sync@carleton.ca")
    assert guarded.get("/sync").status_code == 405


# An endpoint may legitimately answer GET and a mutating method, where the GET
# reads and the POST writes -- `/api/grading-scale` is the shape. What may NOT
# happen is a GET that changes something, and no amount of reading the url_map
# can tell those apart. So the set is written down and reviewed: a new name
# here is a line in a diff that somebody has to justify, which is the strongest
# mechanical guard available. `logout` and `sync_now` were the two that were
# really wrong, and neither is on it.
GET_AND_WRITE = {
    # the form page and its submission share an endpoint; the GET renders
    "login", "signup", "forgot_password", "reset_password", "feedback",
    "home",                   # the dashboard; its POST adds a task
    # GET reads, POST writes, and the GET branch was read to confirm it
    "grading_scale_api", "timetable_api", "course_target", "timetable_block",
    "day_notes", "day_note", "course_grades", "update_event", "tour_state",
    "extension_key",
    # GET reads; it calls `_study_preference`, which creates a row of DEFAULTS
    # when none exists. That is a write and it is not a state CHANGE: the row
    # it creates says exactly what its absence said, and opening the study
    # plan creates it anyway. Reviewed, not overlooked.
    "study_preferences_api",
    # GET reads only since this commit. It used to MINT the feed token, which
    # is a GET that creates a credential -- the address in that URL is the
    # credential, which is why the .ics route is unauthenticated. Creating is a
    # POST now, and rotating is a POST carrying {rotate: true}, because "give
    # me my link" and "replace my link" must never be the same request.
    "calendar_feed_link",
}


def test_no_get_route_was_left_changing_something():
    """The rule behind the two tests above.

    Both defects were a GET that wrote: `/logout` signed a student out, and
    `/sync` fetched the university's feed and rewrote their deadlines. Either
    could be fired by a link or an `<img>` tag on any page in the world, and
    SameSite=Lax does not stop a cross-site top-level GET -- it deliberately
    allows one.
    """
    import app as nexora
    unreviewed = []
    for rule in nexora.app.url_map.iter_rules():
        methods = set(rule.methods or ())
        if "GET" not in methods or not (methods - SAFE):
            continue
        if rule.endpoint not in GET_AND_WRITE:
            unreviewed.append("%s (%s)" % (rule.endpoint,
                                           ",".join(sorted(methods - SAFE))))
    assert not unreviewed, (
        "these endpoints answer GET as well as a state-changing method and are "
        "not on the reviewed list -- check the GET itself writes nothing, then "
        "add it: %s" % "; ".join(sorted(unreviewed)))


def test_the_two_that_were_really_wrong_are_post_only():
    """Named as well as covered by the rule above, because these are the
    defects this commit exists for and the rule's list is editable."""
    import app as nexora
    for endpoint in ("logout", "sync_now"):
        methods = set()
        for rule in nexora.app.url_map.iter_rules():
            if rule.endpoint == endpoint:
                methods |= set(rule.methods or ())
        assert "POST" in methods, endpoint
        assert "GET" not in methods, (
            "%s answers GET again, which is how it was forgeable" % endpoint)


# ------------------------------------------------------------- the rule tests

def test_every_state_changing_route_is_protected_or_exempt_for_a_stated_reason():
    """Walks the real url_map, so a route added next month is covered without
    anybody remembering this file exists."""
    import app as nexora
    unaccounted = []
    for rule in nexora.app.url_map.iter_rules():
        if not (set(rule.methods or ()) - SAFE):
            continue
        view = nexora.app.view_functions.get(rule.endpoint)
        exempt = bool(getattr(view, "_nexora_csrf_exempt", False))
        if exempt and rule.endpoint not in EXEMPT:
            unaccounted.append("%s is exempt and not on the reviewed list"
                               % rule.endpoint)
        elif not exempt and rule.endpoint in EXEMPT:
            unaccounted.append("%s is on the list and not marked exempt"
                               % rule.endpoint)
    assert not unaccounted, "; ".join(unaccounted)


def test_every_exempt_route_authenticates_without_the_cookie():
    """The claim an exemption makes, checked against the code.

    `csrf_exempt` means "this route is not authenticated by the session
    cookie". If that is false the decorator is not an exemption, it is a hole
    -- so each name on the bearer list has to actually read the token, and the
    two others have to authenticate by something that is not a session either.
    """
    body = read("app.py")
    wrong = []
    for name in sorted(EXEMPT_BEARER):
        start = body.index("def %s(" % name)
        window = body[start:start + 2500]
        if "_extension_user_from_request()" not in window:
            wrong.append("%s does not read the extension bearer token" % name)
    dispatch = body[body.index("def reminders_dispatch("):][:2500]
    if "REMINDER_DISPATCH_TOKEN" not in dispatch:
        wrong.append("reminders_dispatch does not check its own token")
    public = body[body.index("def public_analyze_outline("):][:2500]
    if "login_required" in public or "current_user" in public:
        wrong.append("public_analyze_outline is not anonymous after all")
    assert not wrong, "; ".join(wrong)


def test_no_exempt_route_carries_login_required():
    """The sharpest version of the rule above: a route behind `@login_required`
    is authenticated by the session cookie by definition, so it can never be
    exempt -- and the day one is, that is a real hole rather than a judgement
    call. Read off the decorator stack in the source, because at runtime the
    limiter's own wrapper is indistinguishable from Flask-Login's."""
    body = read("app.py")
    bad = []
    for name in sorted(EXEMPT):
        at = body.index("def %s(" % name)
        stack = body[:at].splitlines()[-14:]
        if any(line.strip() == "@login_required" for line in stack):
            bad.append(name)
    assert not bad, ("these are CSRF-exempt and behind @login_required, so "
                     "they ARE cookie-authenticated: %s" % ", ".join(bad))


def test_the_extension_can_still_sync(guarded):
    """The reason the bearer routes are exempt, driven rather than argued: the
    extension has no page of ours to read a token from, so if these were
    protected every sync would break the day this shipped."""
    import app as nexora
    signed_in(guarded, "ext@carleton.ca")
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="ext@carleton.ca").first()
        user.extension_token = "a-real-extension-token"
        nexora.db.session.commit()

    res = guarded.post("/api/sync/courses",
                       headers={"Authorization": "Bearer a-real-extension-token"},
                       json={"courses": []})
    assert res.status_code != 400 or res.get_json().get("code") != "csrf"


def test_a_bad_bearer_token_is_still_refused(guarded):
    """Exempt from CSRF is not exempt from authentication."""
    assert guarded.post("/api/sync/courses",
                        headers={"Authorization": "Bearer nonsense"},
                        json={"courses": []}).status_code == 401


# ------------------------------------------------------------- the wiring

def test_every_shell_carries_the_token_and_the_shim():
    """Five files, because `course_workspace` and `study_room` deliberately do
    not extend `app_base`, and `landing` is its own page. A shell without the
    meta tag is a page whose every fetch is refused."""
    for shell in ("app_base.html", "auth_base.html", "landing.html",
                  "course_workspace.html", "study_room.html"):
        body = read(os.path.join("templates", shell))
        assert 'name="csrf-token"' in body, "%s has no token" % shell
        assert "nexora-csrf.js" in body, "%s does not load the shim" % shell


def test_the_shim_loads_before_any_page_script():
    """In <head>, deliberately. Loaded lower down, a page script's fetch could
    fire before the wrapper existed and be refused by our own server."""
    for shell in ("app_base.html", "auth_base.html", "landing.html",
                  "course_workspace.html", "study_room.html"):
        body = read(os.path.join("templates", shell))
        head_end = body.index("</head>")
        assert body.index("nexora-csrf.js") < head_end, \
            "%s loads the shim after </head>" % shell


def test_the_shim_and_the_server_agree_on_which_methods_are_safe():
    """Two lists, one rule. If they disagree the app refuses its own
    requests -- a failure that would look like the feature being broken."""
    import app as nexora
    shim = read(os.path.join("static", "nexora-csrf.js"))
    found = re.search(r"const SAFE = /\^\(([A-Z|]+)\)\$/i", shim)
    assert found, "the shim should still declare its safe methods explicitly"
    assert set(found.group(1).split("|")) == nexora._CSRF_SAFE_METHODS


def test_the_shim_never_sends_the_token_to_another_origin():
    """The token is a credential. Sending it to another host would hand it to
    whoever runs that host, which is worse than the bug this fixes."""
    shim = read(os.path.join("static", "nexora-csrf.js"))
    assert "window.location.origin" in shim
    assert "!ours(url)" in shim


def test_every_jinja_form_that_posts_carries_the_field():
    """The rule, so a tenth form fails this until it has the field. A form
    that silently 400s on submit reads as the Save button doing nothing --
    which is exactly how the exams-only filter bug was reported."""
    missing = []
    for name in sorted(os.listdir(os.path.join(ROOT, "templates"))):
        if not name.endswith(".html"):
            continue
        body = read(os.path.join("templates", name))
        for match in re.finditer(r"<form[^>]*>", body, re.I):
            tag = match.group(0)
            if not re.search(r'method\s*=\s*["\']?post', tag, re.I):
                continue
            after = body[match.end():match.end() + 900]
            if 'name="csrf_token"' not in after:
                missing.append("%s: %s" % (name, tag[:70]))
    assert not missing, ("these forms post and carry no token: %s"
                         % "; ".join(missing))


# -------------------------------------------------------------- the token

def test_the_token_changes_when_someone_signs_in(guarded):
    """Flask-Login does not clear the session on login, so an anonymous
    visitor's token would otherwise go on being the token for the account they
    signed into -- which means anyone who could plant a session cookie would
    know the victim's token."""
    before = token_of(guarded)
    signed_in(guarded, "rotate@carleton.ca")
    assert token_of(guarded) != before


def test_the_token_changes_when_someone_signs_out(guarded):
    signed_in(guarded, "rotate2@carleton.ca")
    before = token_of(guarded)
    guarded.post("/logout", data={"csrf_token": before}, follow_redirects=True)
    assert token_of(guarded) != before


def test_the_token_is_never_put_in_a_url():
    """A token in a query string lands in server logs, in the Referer header
    of every outbound link and in the browser's history."""
    shim = read(os.path.join("static", "nexora-csrf.js"))
    assert "searchParams" not in shim
    for name in sorted(os.listdir(os.path.join(ROOT, "templates"))):
        if not name.endswith(".html"):
            continue
        body = read(os.path.join("templates", name))
        assert "csrf_token={{" not in body and "?csrf" not in body, name


def test_the_check_is_a_constant_time_comparison():
    """A token compared with `==` leaks its own prefix through timing. Cheap to
    get right and impossible to notice if it is wrong."""
    body = read("app.py")
    window = body[body.index("def _check_csrf_token("):][:2500]
    assert "hmac.compare_digest" in window


def test_asking_for_the_feed_link_twice_returns_the_same_link():
    """Create and rotate were the same POST, so "give me my link" was
    indistinguishable from "replace my link" -- and replacing it stops every
    calendar already subscribed from updating, silently, until the student
    pastes the new address in. The create is idempotent.
    """
    import app as nexora
    with nexora.app.test_client() as c:
        nexora.app.config["NEXORA_CSRF_ENABLED"] = False
        with nexora.app.app_context():
            nexora.db.drop_all()
            nexora.db.create_all()
        c.post("/signup", data={"name": "Feed", "email": "feed@carleton.ca",
                                "password": PASSWORD}, follow_redirects=True)

        empty = c.get("/api/calendar/feed").get_json()
        assert empty["url"] == "", "a GET must not mint the token"

        first = c.post("/api/calendar/feed").get_json()["url"]
        assert first, "the POST creates it"
        assert c.post("/api/calendar/feed").get_json()["url"] == first

        rotated = c.post("/api/calendar/feed", json={"rotate": True}).get_json()
        assert rotated["rotated"] is True
        assert rotated["url"] and rotated["url"] != first

        # and the GET now reads it back rather than creating a second one
        assert c.get("/api/calendar/feed").get_json()["url"] == rotated["url"]
