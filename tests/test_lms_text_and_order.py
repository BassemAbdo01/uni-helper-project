"""LMS text is text, and "newest first" means newest first.

Brightspace and Canvas hand over titles HTML-escaped, because on their own
pages the string is going into a document. Nexora stored the escaped string
and printed it through Jinja, which escapes it again, so students read
"Lab 3 &#160;&amp; 4" on the dashboard, in Recent updates, on every card and
in every list. The extension had a replace chain for six entities, which is
why `&amp;` was half-readable and `&#160;` was not.

And Recent updates sorted on the DAY plus the title, so four notices posted
on the same morning came out in reverse alphabetical order.
"""
import os
import sys
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as nexora  # noqa: E402

ORIGIN = "https://learn.school.ca"


def stamp(hours_ago):
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture()
def synced(client):
    client.post("/signup", data={"name": "S", "email": f"ent{uuid4().hex[:6]}@carleton.ca",
                                 "password": "entities-pass-1"})
    token = client.post("/api/sync/extension-key").get_json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    client.post("/api/sync/courses", headers=headers, json={"courses": [
        {"source_uid": "1", "course_code": "SYSC2310", "course_name": "Digital &amp; Logic",
         "term": "Fall 2026"},
    ]})
    return headers


def push(client, headers, items, course="SYSC2310"):
    r = client.post("/api/sync/content", headers=headers,
                    json={"course": course, "items": items})
    assert r.status_code == 200, r.get_json()


def _user(client):
    with nexora.app.app_context():
        return nexora.User.query.order_by(nexora.User.id.desc()).first()


# ---------------------------------------------------------------- decoding

def test_a_title_the_lms_escaped_is_stored_as_text(client, synced):
    push(client, synced, [{"content_type": "announcement",
                           "title": "Lab 3 &#160;&amp; 4 &mdash; moved",
                           "source_uid": "a", "published_at": stamp(3),
                           "source_url": f"{ORIGIN}/d2l/lms/news/main.d2l?ou=2"}])
    with nexora.app.app_context():
        row = nexora.CourseContent.query.filter_by(source_uid="a").first()
    assert row.title == "Lab 3 & 4 \u2014 moved"


def test_every_numeric_and_named_form_is_decoded():
    """A hand-written list of six entities is not a decoder."""
    assert nexora._lms_text("A &amp; B") == "A & B"
    assert nexora._lms_text("A &#38; B") == "A & B"
    assert nexora._lms_text("A &#x26; B") == "A & B"
    assert nexora._lms_text("Caf&eacute;") == "Caf\u00e9"
    assert nexora._lms_text("5 &gt; 3 &lt; 7") == "5 > 3 < 7"


def test_a_non_breaking_space_becomes_an_ordinary_one():
    """The only thing NBSP does in a title is defeat strip() and every
    whitespace rule downstream."""
    assert nexora._lms_text("&#160;Week 1&#160;") == "Week 1"
    assert nexora._lms_text("Lab&#160;&#160;3") == "Lab 3"


def test_text_that_is_not_escaped_is_left_exactly_alone():
    for value in ("Q1 & Q2", "50% of the grade", "a<b", "Tom's notes", "R&D"):
        assert nexora._lms_text(value) == value


def test_a_course_name_is_decoded_too(client, synced):
    with nexora.app.app_context():
        row = nexora.SyncedCourse.query.filter_by(course_code="SYSC2310").first()
    assert row.course_name == "Digital & Logic"


def test_a_module_name_is_decoded_too(client, synced):
    push(client, synced, [{"content_type": "lecture", "title": "01 Slides",
                           "source_uid": "m", "module_name": "Week 1 &#8211; Intro"}])
    with nexora.app.app_context():
        row = nexora.CourseContent.query.filter_by(source_uid="m").first()
    assert row.module_name == "Week 1 \u2013 Intro"


def test_a_deadline_title_is_decoded_too(client, synced):
    push(client, synced, [{"content_type": "assignment", "title": "Lab 3 &amp; 4 report",
                           "source_uid": "d1",
                           "due_at": f"{(date.today() + timedelta(days=4)).isoformat()}T03:59:00Z"}])
    with nexora.app.app_context():
        titles = [t.title for t in nexora.Task.query.filter(
            nexora.Task.source_uid.like("ext:%")).all()]
    assert any("Lab 3 & 4 report" == t for t in titles), titles


def test_the_decoded_title_is_what_the_page_shows(client, synced):
    push(client, synced, [{"content_type": "announcement", "title": "Lab 3 &#160;&amp; 4",
                           "source_uid": "p", "published_at": stamp(2),
                           "source_url": f"{ORIGIN}/d2l/lms/news/main.d2l?ou=2"}])
    body = client.get("/dashboard").get_data(as_text=True)
    assert "Lab 3 &amp; 4" in body          # Jinja's own escaping, once
    assert "&#160;" not in body
    assert "&amp;amp;" not in body


# ------------------------------------------- a re-decode is not an update

def test_reading_a_row_properly_is_not_an_update_anyone_is_told_about(client, synced):
    """The first sync after this rule ships rewrites every title carrying an
    entity, which is the point. Announcing each one would put "Lab 3 & 4
    updated" in front of every student for work that did not move -- and a
    row in academic_update for each, which is the table that filled the
    database once already."""
    push(client, synced, [{"content_type": "announcement", "title": "Lab 3 and 4",
                           "source_uid": "r", "published_at": stamp(5)}])
    with nexora.app.app_context():
        row = nexora.CourseContent.query.filter_by(source_uid="r").first()
        row.title = "Lab 3 &#160;&amp; 4"            # as an older build stored it
        nexora.db.session.commit()
        before = nexora.AcademicUpdate.query.count()
    push(client, synced, [{"content_type": "announcement", "title": "Lab 3 &#160;&amp; 4",
                           "source_uid": "r", "published_at": stamp(5)}])
    with nexora.app.app_context():
        row = nexora.CourseContent.query.filter_by(source_uid="r").first()
        assert row.title == "Lab 3 & 4"              # fixed
        assert nexora.AcademicUpdate.query.count() == before   # silently


def test_a_real_change_is_still_announced(client, synced):
    push(client, synced, [{"content_type": "announcement", "title": "Lab 3 and 4",
                           "source_uid": "q", "published_at": stamp(5)}])
    with nexora.app.app_context():
        row = nexora.CourseContent.query.filter_by(source_uid="q").first()
        row.title = "Lab 3 &amp; 4"
        nexora.db.session.commit()
        before = nexora.AcademicUpdate.query.count()
    push(client, synced, [{"content_type": "announcement", "title": "Lab 3 &amp; 4 CANCELLED",
                           "source_uid": "q", "published_at": stamp(5)}])
    with nexora.app.app_context():
        assert nexora.AcademicUpdate.query.count() > before


# ----------------------------------------------- a row written before this

def test_a_stored_entity_still_reads_properly_without_a_sync():
    """A course whose term has ended may never sync again."""
    assert nexora._as_lms_text("Lab 3 &#160;&amp; 4") == "Lab 3 & 4"
    assert nexora._as_lms_text("Lab 3 & 4") == "Lab 3 & 4"
    assert nexora.app.jinja_env.filters["lms"] is nexora._as_lms_text


# ------------------------------------------------------------ newest first

def test_updates_posted_on_one_day_are_newest_first(client, synced):
    """The day is what gets printed; the instant is what orders."""
    push(client, synced, [
        {"content_type": "announcement", "title": "Alpha notice",
         "source_uid": "n1", "published_at": stamp(9)},
        {"content_type": "announcement", "title": "Zulu notice",
         "source_uid": "n2", "published_at": stamp(8)},
        {"content_type": "announcement", "title": "Mike notice",
         "source_uid": "n3", "published_at": stamp(7)},
    ])
    with nexora.app.app_context():
        titles = [u["title"] for u in nexora._recent_updates(_user(client), limit=4)]
    assert titles == ["Mike notice", "Zulu notice", "Alpha notice"]


def test_an_older_day_still_comes_after_a_newer_one(client, synced):
    push(client, synced, [
        {"content_type": "announcement", "title": "Zulu from yesterday",
         "source_uid": "o1", "published_at": stamp(30)},
        {"content_type": "announcement", "title": "Alpha from today",
         "source_uid": "o2", "published_at": stamp(2)},
    ])
    with nexora.app.app_context():
        titles = [u["title"] for u in nexora._recent_updates(_user(client), limit=4)]
    assert titles[0] == "Alpha from today"


def test_an_unparseable_stamp_does_not_invent_a_position():
    old = nexora._published_instant("")
    assert old == nexora._published_instant("not a date")
    assert old < nexora._published_instant("2020-01-01")
