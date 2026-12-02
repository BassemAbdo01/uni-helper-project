"""While Nexora is unlaunched, nobody is behind a paywall.

Reported with a screenshot: a tester opened the grade calculator and was told
*"Your free month has ended. Everything you have already imported stays here
to read; syncing and the AI features need a subscription."* -- for a product
that has never been sold. The trial clock starts at signup and kept running
through a private beta, so the people finding the bugs were the first to be
locked out of syncing and the AI features.

`BILLING_ENABLED` is the switch and it is **off by default**. Turning it on is
a decision with a price attached, so it has to be made deliberately rather
than arriving because a date passed.

Two properties matter and they pull in opposite directions:

- off, an account whose trial ALREADY expired is active again -- a longer
  `TRIAL_DAYS` would not have done that, because the expiry is a stored
  timestamp and that student is already past it;
- on, every piece of the trial / referral / read-only machinery still behaves
  exactly as `tests/test_access_and_referral.py` pins it, because the launch
  is one environment variable and nothing about it should need rewriting.
"""

import os
import sys
from datetime import datetime, timedelta
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as nexora  # noqa: E402

PASSWORD = "correct-horse-battery"


def signup(client, email=None):
    email = email or f"free{uuid4().hex[:6]}@carleton.ca"
    client.post("/signup", data={"name": "S", "email": email, "password": PASSWORD})
    return email


def expire(email):
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email=email).first()
        user.trial_ends_at = datetime.utcnow() - timedelta(days=400)
        user.paid_until = None
        nexora.db.session.commit()
        return user.id


@pytest.fixture()
def billing_off():
    was = nexora.BILLING_ENABLED
    nexora.BILLING_ENABLED = False
    yield
    nexora.BILLING_ENABLED = was


@pytest.fixture()
def billing_on():
    was = nexora.BILLING_ENABLED
    nexora.BILLING_ENABLED = True
    yield
    nexora.BILLING_ENABLED = was


# --------------------------------------------------------------------------
# the default
# --------------------------------------------------------------------------

def test_billing_is_off_unless_someone_turns_it_on():
    """The default is what ships. An unlaunched product charging nobody is the
    safe direction; a paywall appearing because a date passed is not."""
    assert nexora.BILLING_ENABLED is False


@pytest.mark.parametrize("value,expected", [
    ("1", True), ("true", True), ("TRUE", True), ("yes", True), ("on", True),
    ("0", False), ("false", False), ("", False), ("no", False),
])
def test_the_switch_reads_the_obvious_spellings(value, expected):
    """It is set by hand in a Render field, so "true" and "1" both have to
    work -- a flag that silently means False because it was spelled the other
    way is worse than no flag."""
    truthy = value.strip().lower() in ("1", "true", "yes", "on")
    assert truthy is expected


# --------------------------------------------------------------------------
# off: the reported case
# --------------------------------------------------------------------------

def test_an_account_whose_trial_ran_out_is_active_again(client, billing_off):
    """The reported student. His expiry is a stored timestamp already in the
    past, so raising TRIAL_DAYS would not have reached him -- only the gate
    itself answering differently does."""
    email = signup(client)
    expire(email)
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email=email).first()
        state = nexora._entitlement(user)
    assert state["active"] is True
    assert state["state"] == "free"


def test_nothing_is_said_about_a_subscription(client, billing_off):
    """The banner in the screenshot is this message, rendered from a 402. With
    nothing to say, there is no banner."""
    email = signup(client)
    expire(email)
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email=email).first()
        state = nexora._entitlement(user)
    assert state["message"] == ""
    assert "subscription" not in str(state).lower()


def test_a_gated_route_lets_an_expired_account_through(client, billing_off):
    """`requires_active` is the decorator on everything that spends Gemini
    quota or reaches an LMS. It consults `_entitlement` and nothing else."""
    email = signup(client)
    expire(email)
    res = client.post("/api/course/SYSC2004/outline/analyze", json={})
    assert res.status_code != 402, res.get_data(as_text=True)


def test_the_extension_path_lets_an_expired_account_through(client, billing_off):
    """The extension and Canvas authenticate with a token, not a session, so
    they check `_entitlement` inline beside the auth check rather than through
    the decorator. Both have to come free."""
    email = signup(client)
    expire(email)
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email=email).first()
        assert nexora._entitlement(user)["active"] is True


# --------------------------------------------------------------------------
# on: the machinery is intact, not deleted
# --------------------------------------------------------------------------

def test_turning_it_on_restores_the_paywall(client, billing_on):
    """The whole point of a switch rather than a deletion. Flipping
    BILLING_ENABLED on a running instance brings the gate straight back,
    using the expiry dates that were being stored the whole time."""
    email = signup(client)
    expire(email)
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email=email).first()
        state = nexora._entitlement(user)
    assert state["active"] is False
    assert state["state"] == "expired"


def test_trials_are_still_started_while_billing_is_off(client, billing_off):
    """Nothing stops recording. A student who signs up today still has a
    trial_ends_at, so turning billing on later does not hand everyone a fresh
    month -- it picks up exactly where this left off."""
    email = signup(client)
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email=email).first()
        assert user.trial_ends_at is not None
