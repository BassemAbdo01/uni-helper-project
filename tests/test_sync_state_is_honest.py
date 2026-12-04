"""The rail must not tell a student they have no data while showing them data.

`User.last_sync` is written only by `save_sync_result`, which only the `.ics`
calendar-feed paths call. The extension and Canvas write elsewhere. The rail
read that one column, so every student who connected the way the product tells
them to saw "Not synced -- Nexora has no course data yet" on every page, next
to their own courses.

What these pin is the INVARIANT -- "the app never claims to be empty while it
holds courses" -- and not which column answers it. A test written against
`User.last_sync` would have passed throughout the bug and would break the next
time a source is added, which is the lesson the model table and the
`15 requests` rate-limit test already taught.
"""

import os
import sys
from datetime import datetime, timedelta
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASSWORD = "correct-horse-battery"
EMPTY = "Nexora has no course data yet"


def signup(client, email):
    return client.post("/signup", data={"name": "Rail Student", "email": email,
                                        "password": PASSWORD},
                       follow_redirects=True)


def _user(nexora, email):
    return nexora.User.query.filter_by(email=email).first()


def add_course(nexora, user_id, code="SYSC2004", synced_at=None, ok=True):
    """A course imported by the extension, exactly as `_import_content` leaves it."""
    nexora.db.session.add(nexora.SyncedCourse(
        id=uuid4().hex, user_id=user_id, source_uid="ou:" + code,
        course_code=code, course_name="A real course", term="Fall 2026",
        last_sync_at=synced_at, last_sync_ok=ok,
        last_sync_state="ok" if ok else "error"))
    nexora.db.session.commit()


def test_an_account_with_nothing_still_says_so(client):
    """The empty state is correct and must survive: it is the one case where
    "no course data yet" is true, and it is what tells a new student to
    connect."""
    signup(client, "nothing@carleton.ca")
    body = client.get("/dashboard").get_data(as_text=True)
    assert EMPTY in body


def test_a_course_imported_by_the_extension_is_not_called_empty(client):
    """The reported bug, in one assertion.

    The extension stamps `SyncedCourse.last_sync_at` and never touches
    `User.last_sync`, so this is exactly the state a real Brightspace student
    is in after pressing Import.
    """
    import app as nexora
    signup(client, "extension@carleton.ca")
    with nexora.app.app_context():
        user = _user(nexora, "extension@carleton.ca")
        assert user.last_sync is None, "the extension must not be stamping this"
        add_course(nexora, user.id, synced_at=datetime.utcnow())

    body = client.get("/dashboard").get_data(as_text=True)
    assert EMPTY not in body
    assert "Not synced" not in body


def test_canvas_is_not_called_empty_either(client):
    """Canvas writes `CanvasAccount.last_sync`, a different column on a
    different table, and the rail could not see that one either."""
    import app as nexora
    signup(client, "canvas@carleton.ca")
    with nexora.app.app_context():
        user = _user(nexora, "canvas@carleton.ca")
        nexora.db.session.add(nexora.CanvasAccount(
            id=uuid4().hex, user_id=user.id, base_url="https://x.instructure.com",
            token_encrypted="x", last_sync=datetime.utcnow()))
        nexora.db.session.commit()

    body = client.get("/dashboard").get_data(as_text=True)
    assert EMPTY not in body


def test_a_failed_sync_does_not_read_as_a_successful_one(client):
    """`last_sync_at` is stamped on FAILURE too (`_record_sync_failure`), so
    the newest timestamp is not the newest success. The student still has
    their courses, so the app must not claim to be empty -- but it must not
    print a failed attempt as "Auto-sync <time>" either.

    The `last_sync_attempt` split: "it tried" and "it worked" are two facts.
    """
    import app as nexora
    signup(client, "failed@carleton.ca")
    when = datetime.utcnow()
    with nexora.app.app_context():
        user = _user(nexora, "failed@carleton.ca")
        add_course(nexora, user.id, synced_at=when, ok=False)
        seen = nexora._last_sync_seen(user)
        assert seen["at"] is None, "a failed attempt is not a successful sync"
        assert seen["courses"] == 1, "the courses are still there"

    body = client.get("/dashboard").get_data(as_text=True)
    assert EMPTY not in body


def test_the_newest_success_across_sources_wins(client):
    """Three sources, one answer. Whichever synced most recently is the one
    the student is told about -- they do not think in terms of which
    integration wrote which column."""
    import app as nexora
    signup(client, "both@carleton.ca")
    old = datetime.utcnow() - timedelta(days=3)
    new = datetime.utcnow()
    with nexora.app.app_context():
        user = _user(nexora, "both@carleton.ca")
        user.last_sync = old                     # the calendar feed, days ago
        nexora.db.session.commit()
        add_course(nexora, user.id, synced_at=new)   # the extension, just now
        seen = nexora._last_sync_seen(user)
        assert seen["at"] == new


def test_the_feed_alone_still_works(client):
    """The path that was never broken. A regression here would mean the fix
    replaced one source with another instead of reading all of them."""
    import app as nexora
    signup(client, "feedonly@carleton.ca")
    when = datetime.utcnow()
    with nexora.app.app_context():
        user = _user(nexora, "feedonly@carleton.ca")
        user.last_sync = when
        nexora.db.session.commit()
        assert nexora._last_sync_seen(user)["at"] == when

    assert EMPTY not in client.get("/dashboard").get_data(as_text=True)


def test_the_connect_page_does_not_say_never_to_an_extension_user(client):
    """The same defect's second home: "Where things stand" is a claim about
    the account, and it was reading the feed's column too."""
    import app as nexora
    signup(client, "connect@carleton.ca")
    with nexora.app.app_context():
        user = _user(nexora, "connect@carleton.ca")
        add_course(nexora, user.id, synced_at=datetime.utcnow())

    body = client.get("/connect-brightspace").get_data(as_text=True)
    assert "Last successful sync: Never" not in body
    assert "Not synchronized yet" not in body


def test_the_rail_is_never_the_reason_a_page_fails(client, monkeypatch):
    """It renders on every page in the app, so a broken read must degrade to
    the empty state rather than 500 the dashboard."""
    import app as nexora
    signup(client, "boom@carleton.ca")

    def explode(*_a, **_k):
        raise RuntimeError("the database is having a day")

    monkeypatch.setattr(nexora.db.session, "query", explode)
    assert client.get("/dashboard").status_code == 200
