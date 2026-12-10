"""A sync that fails twice in a row has to say something different.

Bassem's, 2026-12-09: "if a sync fails twice in a row, show the specific
reason and one concrete fix, never a repeated 'sign in' prompt."

The second time a student is handed the same instruction, the instruction is
the problem. So the count is kept on the account, and the sentence shown is
chosen by it: `_SYNC_TROUBLE` the first time, `_SYNC_TROUBLE_AGAIN` after --
which never says "sign in again", because by then they have.

Three rules the counting rests on:

  * a DIFFERENT failure resets the run. Two different problems in a row is
    not one problem happening twice, and escalating on the count alone would
    tell a student that signing in has not helped when nobody asked them to.
  * only a SUCCESS clears it. The run is about consecutive failures.
  * nothing is said on the first one. A sync that fails once and works on the
    retry is ordinary, and an alarm on every one of those is how a student
    learns to ignore the one that matters.

The extension classifies (it is the only thing that can see a missing tab or
a refused permission); the server writes the sentence, which is the rule the
whole extension follows -- and here it also means the wording can be fixed on
a deploy rather than waiting on a Web Store review.
"""
import os
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as nexora  # noqa: E402

PASSWORD = "correct-horse-battery"


@pytest.fixture()
def account(client):
    email = "sync%s@carleton.ca" % uuid4().hex[:6]
    client.post("/signup", data={"name": "S", "email": email,
                                 "password": PASSWORD})
    with nexora.app.app_context():
        uid = nexora.User.query.filter_by(email=email).first().id
    token = client.post("/api/sync/extension-key").get_json()["token"]
    return {"id": uid, "token": token}


def fail(client, account, code, message="it did not work"):
    res = client.post("/api/sync/failed", json={"code": code, "message": message},
                      headers={"Authorization": "Bearer " + account["token"]})
    assert res.status_code == 200, res.get_data(as_text=True)[:200]
    return res.get_json()["trouble"]


def user(account):
    with nexora.app.app_context():
        return nexora.db.session.get(nexora.User, account["id"])


# --------------------------------------------------------------------------
# the second time is a different sentence
# --------------------------------------------------------------------------

def test_the_first_failure_is_not_announced(client, account):
    """One failure is a retry. The sentences come back to the extension so
    its own popup can say something useful, and the website is told not to
    show anything yet."""
    first = fail(client, account, "expired")
    assert first["streak"] == 1
    assert first["repeated"] is False
    assert first["show"] is False
    assert first["reason"] and first["fix"]


def test_the_second_failure_stops_asking_them_to_sign_in(client, account):
    """The whole point. They did what the first message said; it did not
    work; repeating it is the app not listening."""
    fail(client, account, "expired")
    again = fail(client, account, "expired")

    assert again["streak"] == 2
    assert again["repeated"] is True
    assert again["show"] is True
    assert "sign in again" not in (again["reason"] + again["fix"]).lower()
    # And it is specific about what is actually happening, rather than
    # louder about the same guess.
    assert again["reason"] != nexora._SYNC_TROUBLE["expired"][0]


def test_every_code_has_a_second_sentence_that_does_not_repeat_the_first():
    """A table with a gap in it would quietly fall back to the generic pair
    for exactly the failure somebody bothered to name."""
    for code, (reason, fix) in nexora._SYNC_TROUBLE.items():
        assert code in nexora._SYNC_TROUBLE_AGAIN, code
        again_reason, again_fix = nexora._SYNC_TROUBLE_AGAIN[code]
        assert again_reason != reason and again_fix != fix, code
        assert again_reason and again_fix


def test_an_unknown_failure_still_counts(client, account):
    """A code nobody has written a sentence for still happened, and has now
    happened twice. The honest answer is that it is unknown and repeating."""
    fail(client, account, "something-new")
    again = fail(client, account, "something-new")

    assert again["streak"] == 2
    assert again["reason"] == nexora._SYNC_TROUBLE_FALLBACK_AGAIN[0]


# --------------------------------------------------------------------------
# what a run of failures is, and is not
# --------------------------------------------------------------------------

def test_a_different_failure_starts_a_new_run(client, account):
    """Two different problems in a row is not one problem twice."""
    fail(client, account, "expired")
    other = fail(client, account, "no_tab")

    assert other["streak"] == 1
    assert other["show"] is False


def test_a_sync_that_works_clears_it(client, account):
    """The run is consecutive failures, so the only thing that ends one is a
    sync succeeding."""
    fail(client, account, "expired")
    fail(client, account, "expired")
    assert user(account).sync_fail_count == 2

    res = client.post("/api/sync/courses",
                      json={"courses": [{"code": "SYSC2310A", "name": "Digital",
                                         "source_uid": "ou:1"}]},
                      headers={"Authorization": "Bearer " + account["token"]})
    assert res.status_code == 200

    settled = user(account)
    assert settled.sync_fail_count == 0
    with nexora.app.app_context():
        assert nexora._sync_trouble(settled) is None


def test_the_rail_says_it_on_every_page(client, account):
    """A sync that has not worked since Tuesday and one that is not due until
    tomorrow print the same "last synced" line, so the rail could never say
    that syncing was BROKEN. Read in the context processor for the reason
    `sync_seen` is: the rail is on every page."""
    fail(client, account, "no_tab")
    body = client.get("/dashboard").get_data(as_text=True)
    assert nexora._SYNC_TROUBLE_AGAIN["no_tab"][0] not in body

    fail(client, account, "no_tab")
    body = client.get("/dashboard").get_data(as_text=True)
    assert nexora._SYNC_TROUBLE_AGAIN["no_tab"][0] in body
    assert nexora._SYNC_TROUBLE_AGAIN["no_tab"][1] in body


def test_the_extension_classifies_and_the_server_writes_the_sentence():
    """The rule the whole extension follows. It reports a CODE, and nothing
    in it decides what a student is told -- so the wording can be corrected
    on a deploy rather than waiting on a Web Store review."""
    source = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "extension", "background.js"),
        encoding="utf-8").read()
    assert "/api/sync/failed" in source
    assert "function troubleCode" in source
    for _code, (reason, _fix) in nexora._SYNC_TROUBLE_AGAIN.items():
        assert reason[:40] not in source
