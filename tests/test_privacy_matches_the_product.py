"""The privacy policy has to describe what the app and the extension do.

The Chrome Web Store listing links to this page and a reviewer reads it
without an account, but that is the smaller reason. The larger one is rule 3:
nothing on the site may claim something the app does not do today, and a
privacy policy is the one page where the gap between the claim and the code is
a legal problem as well as a trust problem.

The audit found four statements that had stopped being true: it did not
mention that grades are synced, it said "Nothing is granted at install" while
the manifest grants Nexora's own origin, it was missing the `notifications`
permission, and it said lecture text is sent "only" for files the student asks
about when the sync fetches short ones by itself.

**These pin the relationship, not the wording.** The permission test reads
`manifest.json` and insists every permission in it is explained, so adding one
to the extension fails this suite until the page says what it is for -- which
is the only version of this test that still works in a year.
"""

import io
import json
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(path):
    return io.open(os.path.join(ROOT, path), encoding="utf-8").read()


@pytest.fixture()
def policy(client):
    return client.get("/privacy").get_data(as_text=True)


def test_every_permission_the_extension_asks_for_is_explained(policy):
    """The invariant. `notifications` was in the manifest and not on the page;
    this fails the next time that happens, for any permission."""
    manifest = json.loads(read("extension/manifest.json"))
    missing = [p for p in manifest.get("permissions", [])
               if p.lower() not in policy.lower()]
    assert not missing, (
        "these are requested by the extension and not explained on /privacy: %s"
        % ", ".join(missing))


def test_the_page_does_not_claim_nothing_is_granted_at_install(policy):
    """`host_permissions` grants Nexora's own origin at install, and a
    `content_scripts` entry runs there at document_start. Both are reasonable;
    saying they do not exist is not."""
    assert "Nothing is granted at install" not in policy
    manifest = json.loads(read("extension/manifest.json"))
    assert manifest.get("host_permissions"), \
        "if this is ever empty the policy's wording should be revisited"


def test_it_says_that_marks_are_synced(policy):
    """The most sensitive thing Nexora collects, and the list left it out.

    Checked by meaning rather than by one phrase, because the sentence will be
    reworded and the fact will not change.
    """
    assert re.search(r"\b(mark|grade)s?\b", policy, re.I), \
        "the extension posts grade definitions, values and categories"
    extension_section = policy[policy.index("What the browser extension does"):]
    extension_section = extension_section[:extension_section.index("Permissions")]
    assert re.search(r"\b(your own marks|grade items|marks)\b",
                     extension_section, re.I), \
        "the Brightspace list, not only the Canvas paragraph, has to say it"


def test_the_extension_really_does_read_grades(client):
    """The other half of the claim above: a policy that over-discloses is also
    wrong. This pins that the disclosure matches the scraper."""
    worker = read("extension/background.js")
    assert "/grades/" in worker
    assert "myGradeValues" in worker
    assert "/api/sync/grades" in worker


def test_lecture_text_is_not_claimed_to_be_request_only(policy):
    """`needs_content` fetches a short item's body during an ordinary sync.
    The page used to say text is sent "only" for files the student asks
    about."""
    assert "only</strong> for the specific" not in policy


def test_the_last_updated_date_is_not_older_than_the_policy_text(client):
    """A policy dated months before the behaviour it describes is its own
    false claim. This pins that the date moved when the content did -- not a
    specific date, which would need editing every time."""
    import app as nexora
    source = read("app.py")
    window = source[source.index('render_template("privacy.html"'):][:200]
    stated = re.search(r'updated="([^"]+)"', window)
    assert stated, "the privacy route should still pass an explicit date"
    assert "2026" in stated.group(1)
    assert "August" not in stated.group(1), (
        "the policy was rewritten in December (grades, notifications, install "
        "permissions); the date has to move with it")


def test_the_page_still_offers_a_way_out_and_a_person_to_write_to(policy):
    """Pre-existing guarantees these edits must not have trampled."""
    import app as nexora
    assert "Export or delete" in policy
    assert nexora.SUPPORT_EMAIL in policy
