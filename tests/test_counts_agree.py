"""A number beside a list counts the rows in that list.

Reported from production: the Lectures tab's stat read 32 above a list of
31, and the extension found 39 courses where the dashboard showed 37. Both
are the same shape of bug -- a count taken from the bucket a list was built
from rather than from the list itself -- and both are indistinguishable
from losing a row.
"""
import os
import re
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as nexora  # noqa: E402


@pytest.fixture()
def synced(client):
    client.post("/signup", data={"name": "S", "email": f"cnt{uuid4().hex[:6]}@carleton.ca",
                                 "password": "counts-pass-1"})
    token = client.post("/api/sync/extension-key").get_json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    client.post("/api/sync/courses", headers=headers, json={"courses": [
        {"source_uid": "1", "course_code": "SYSC2310", "course_name": "Digital",
         "term": "Fall 2026"},
    ]})
    return headers


def material(client, headers, items):
    r = client.post("/api/sync/content", headers=headers,
                    json={"course": "SYSC2310", "items": items})
    assert r.status_code == 200, r.get_json()


def a_mixed_course():
    """Every section of the Lectures tab, plus the shapes that move between
    them: a recording by word, a recording by extension, a lab, a bare link
    that no positive signal claims, and a week module that must not promote
    its contents."""
    out = []
    for n in range(1, 6):
        out.append({"content_type": "lecture", "title": f"Lecture {n:02d} Slides",
                    "source_uid": f"s{n}", "module_name": "Lectures",
                    "file_ext": "pptx"})
    out.append({"content_type": "lecture", "title": "Lecture 3 Recording",
                "source_uid": "r1", "module_name": "Lectures"})
    out.append({"content_type": "lecture", "title": "Lecture 4 capture",
                "source_uid": "r2", "module_name": "Lectures", "file_ext": "mp4"})
    out.append({"content_type": "lecture", "title": "Lab 2 handout",
                "source_uid": "l1", "module_name": "Labs"})
    out.append({"content_type": "resource", "title": "Tutorial 1",
                "source_uid": "l2", "module_name": "Tutorials"})
    out.append({"content_type": "lecture", "title": "Piazza",
                "source_uid": "o1", "module_name": "Week 1"})
    out.append({"content_type": "lecture", "title": "Academic Integrity Policy",
                "source_uid": "o2", "module_name": "Week 1"})
    out.append({"content_type": "resource", "title": "Java Install Guide",
                "source_uid": "o3", "module_name": "Resources"})
    return out


def _panel(body, name):
    """The markup of one tab panel, so a count is checked against the rows
    that panel actually renders and not against the whole page."""
    start = body.index('data-panel="%s"' % name)
    end = body.index("</article>", start)
    return body[start:end]


def test_the_lectures_stat_counts_the_rows_the_tab_renders(client, synced):
    material(client, synced, a_mixed_course())
    body = client.get("/course/SYSC2310?tab=overview").get_data(as_text=True)
    panel = _panel(body, "lectures")
    shown = len(re.findall(r'<a class="item"', panel))
    stat = re.search(r'<div class="stat"><small>Lectures</small><strong>(\d+)</strong>', body)
    assert stat, "the Lectures stat is not on the page"
    assert shown, "the Lectures tab rendered no rows at all"
    assert int(stat.group(1)) == shown, (
        "the stat says %s and the tab shows %s rows" % (stat.group(1), shown))


def test_every_stat_names_a_tab_that_exists(client, synced):
    """A stat labelled "Resources" pointed at no tab, and the rows it counted
    are rendered under Lectures by a different number."""
    material(client, synced, a_mixed_course())
    body = client.get("/course/SYSC2310").get_data(as_text=True)
    labels = set(re.findall(r'<div class="stat"><small>([^<]+)</small>', body))
    tabs = {t.strip().lower() for t in re.findall(r'data-tab="[^"]*"[^>]*>([^<]+)</a>', body)}
    assert labels, "no stats were rendered"
    for label in labels:
        assert label.lower() in tabs, "%s is a stat for no tab (tabs: %s)" % (label, sorted(tabs))


def test_each_section_heading_counts_its_own_rows(client, synced):
    material(client, synced, a_mixed_course())
    body = client.get("/course/SYSC2310?tab=overview").get_data(as_text=True)
    panel = _panel(body, "lectures")
    # Each heading, then the rows between it and the next heading.
    chunks = re.split(r'<div class="matgroup"><span>([^<]+)</span><em>(\d+)</em></div>', panel)
    assert len(chunks) > 1, "no section headings were rendered"
    for i in range(1, len(chunks), 3):
        heading, claimed, rest = chunks[i], int(chunks[i + 1]), chunks[i + 2]
        rows = len(re.findall(r'<a class="item"', rest))
        assert claimed == rows, "%s says %s and shows %s" % (heading, claimed, rows)


def test_nothing_is_lost_between_the_buckets_and_the_groups(client, synced):
    """Whatever the sectioning decides, every synced row is still on the
    page: the section can only ever MOVE a row, never hide one."""
    items = a_mixed_course()
    material(client, synced, items)
    body = client.get("/course/SYSC2310?tab=overview").get_data(as_text=True)
    panel = _panel(body, "lectures")
    assert len(re.findall(r'<a class="item"', panel)) == len(items)


def test_the_dashboard_accounts_for_every_course_it_imported(client, synced):
    """39 found, 37 shown.

    They may differ -- a training shell is kept out of the course list -- but
    every imported course has to be ACCOUNTED FOR on the page: as a card, or
    in the list of what was filed as non-academic, which carries its own
    count and a Put back button. A course that is simply absent is
    indistinguishable from one that failed to import.
    """
    r = client.post("/api/sync/courses", headers=synced, json={"courses": [
        {"source_uid": "1", "course_code": "SYSC2310", "course_name": "Digital",
         "term": "Fall 2026"},
        {"source_uid": "b", "course_code": "MATH1004", "course_name": "Calculus",
         "term": "Fall 2026"},
        {"source_uid": "c", "course_code": "", "course_name": "WHMIS Safety Training",
         "term": "Fall 2026"},
        {"source_uid": "d", "course_code": "", "course_name": "AODA Training Module",
         "term": "Fall 2026"},
    ]})
    assert r.get_json()["found"] == 4
    with nexora.app.app_context():
        stored = nexora.SyncedCourse.query.count()
        hidden = nexora.SyncedCourse.query.filter_by(is_hidden=True).count()
    assert stored == 4, "a course with no row is never scraped again"
    assert hidden == 2, "the two training shells were not recognised"
    body = client.get("/dashboard").get_data(as_text=True)
    # The hidden ones are disclosed, by count, with a way back.
    listed = re.search(r"<summary>(\d+) filed as non-academic</summary>", body)
    assert listed, "nothing on the page accounts for the courses that were hidden"
    assert "Put back" in body
    for name in ("WHMIS Safety Training", "AODA Training Module"):
        assert name in body, "%s is hidden AND unaccounted for" % name
    assert int(listed.group(1)) == hidden, (
        "the page says %s were filed away and %s were" % (listed.group(1), hidden))


def test_putting_one_shell_back_puts_one_back(client, synced):
    """Every training shell carries the OTHER placeholder, so a restore keyed
    on the code put all of them back -- a button that does more than it says."""
    client.post("/api/sync/courses", headers=synced, json={"courses": [
        {"source_uid": "c", "course_code": "", "course_name": "WHMIS Safety Training",
         "term": "Fall 2026"},
        {"source_uid": "d", "course_code": "", "course_name": "AODA Training Module",
         "term": "Fall 2026"},
    ]})
    with nexora.app.app_context():
        assert nexora.SyncedCourse.query.filter_by(is_hidden=True).count() == 2
    r = client.post("/api/course/OTHER/visibility",
                    json={"action": "restore", "uid": "c"})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["restored"] == 1
    with nexora.app.app_context():
        back = nexora.SyncedCourse.query.filter_by(is_hidden=False).all()
        still = nexora.SyncedCourse.query.filter_by(is_hidden=True).all()
    assert [c.source_uid for c in still] == ["d"]
    assert "c" in [c.source_uid for c in back]


def test_a_restore_for_a_row_that_is_not_yours_is_refused(client, synced):
    client.post("/api/sync/courses", headers=synced, json={"courses": [
        {"source_uid": "c", "course_code": "", "course_name": "WHMIS Safety Training",
         "term": "Fall 2026"}]})
    r = client.post("/api/course/OTHER/visibility",
                    json={"action": "restore", "uid": "somebody-elses-row"})
    assert r.status_code == 404
    with nexora.app.app_context():
        assert nexora.SyncedCourse.query.filter_by(is_hidden=True).count() == 1
