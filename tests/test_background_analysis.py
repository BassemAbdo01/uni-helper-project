"""An analysis that outlives the request that asked for it.

Reading an outline is 37-60 seconds of sequential Gemini calls. Done inside
the request, that is a minute in which the student must not refresh, navigate
away or lose their connection: a reload abandoned the work, the quota had
already been spent on it, and the page came back with no sign that anything
had ever been tried. CLAUDE.md has said for as long as the `gthread` comment
has existed that the real fix is to run the analysis outside the request and
let the browser ask -- this is that, and these tests are mostly about the
awkward parts of it rather than about the analysis, which is unchanged.

What the file is really pinning, in order of how much it would cost to get
wrong:

- **the cheap refusals stay instant.** "You have no outline" and "Nexora has
  to fetch this from Brightspace" are two queries, and the second one starts
  an extension round trip the page has to drive. Putting either behind a job
  would make the commonest first-sync path wait a minute for an answer the
  server already had.
- **one analysis per course.** Two clicks, or two open tabs, would spend the
  quota twice and have both workers write the same profile -- whichever
  finished last winning, invisibly.
- **a lost job reads as stopped, never as a bad outline.** A worker killed by
  a deploy never reaches its `except`. The row would claim to be running for
  ever and the page would spin for ever, and the one thing a student must not
  be told is that their own document could not be read.
- **both roads run one analysis.** The synchronous route and the worker call
  the same function, so they cannot come to different conclusions about one
  outline -- the rule the whole grading engine is built on.

`NEXORA_ANALYSIS_BACKGROUND` is off for the suite (`tests/conftest.py`), so
the dispatch runs inline and assertions are not racing a thread. This module
turns it back on for the two tests that are about the thread itself, because
a mechanism whose only appearance in a suite is being switched off is not
tested.
"""

import inspect
import json
import os
import re
import sys
import threading
import time
from datetime import datetime, timedelta
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASSWORD = "correct-horse-battery"
COURSE = "ELEC2501"

# A clean table, so `_local_outline_analysis` takes the fast path and the whole
# test runs with no network and no key. What is under test is the plumbing, and
# a test that needed Gemini would be a test that passes when quota allows.
OUTLINE = """ELEC 2501 Circuits and Signals
Evaluation
Assignments (5)              15%
Laboratory work              15%
Midterm examination          25%
Final examination            45%
To pass the course a student must obtain at least 50% overall.
"""


def signup(client, email=None):
    return client.post("/signup", data={
        "name": "B", "email": email or f"bg{uuid4().hex[:8]}@carleton.ca",
        "password": PASSWORD})


def upload(client, text=OUTLINE, course=COURSE):
    res = client.post(f"/api/course/{course}/outline/upload", json={"text": text})
    assert res.status_code == 200, res.get_json()
    return res.get_json()["source_uid"]


def start(client, course=COURSE, **payload):
    return client.post(f"/api/course/{course}/outline/analyze/start", json=payload)


def status(client, course=COURSE, job=None):
    url = f"/api/course/{course}/outline/analyze/status"
    if job:
        url += f"?job={job}"
    return client.get(url)


def seen(client, job_id, course=COURSE):
    return client.post(f"/api/course/{course}/outline/analyze/seen", json={"job": job_id})


def jobs(course=COURSE):
    import app as nexora
    with nexora.app.app_context():
        return nexora.AnalysisJob.query.filter_by(course_full=course).all()


@pytest.fixture()
def student(client):
    signup(client)
    return client


@pytest.fixture()
def threaded(client):
    """A client with the dispatch the suite otherwise switches off.

    It takes `client` rather than standing beside it, because the `client`
    fixture sets this flag to False itself -- requested the other way round it
    ran second and quietly undid the thing the test was about, so the one test
    here that asserts `start` does not wait was passing against an inline
    dispatch.
    """
    import app as nexora
    nexora.app.config["NEXORA_ANALYSIS_BACKGROUND"] = True
    yield client
    nexora.app.config["NEXORA_ANALYSIS_BACKGROUND"] = False


def wait_for(client, want=("done", "failed"), seconds=20, course=COURSE):
    deadline = time.time() + seconds
    while time.time() < deadline:
        body = status(client, course).get_json()
        if body.get("state") in want:
            return body
        time.sleep(0.05)
    pytest.fail(f"job never reached {want}: {status(client, course).get_json()}")


# ------------------------------------------- the answers that cost nothing

def test_no_outline_is_answered_at_once_and_starts_nothing(student):
    """A student with nothing on file must not wait on a worker to hear it.

    And no row may be written: a job created for work that was never going to
    happen is a row the status route would later find and report, so the page
    would come back to an analysis that does not exist.
    """
    res = start(student)
    assert res.status_code == 404
    assert "could not find a course outline" in res.get_json()["error"]
    assert jobs() == []


def test_a_document_that_has_to_be_fetched_first_starts_nothing(student):
    """`needs_content` is Nexora asking the EXTENSION for the file.

    The page drives that round trip and then asks again, so the answer has to
    arrive immediately. Behind a job it would be a minute of spinner before
    the fetch the student is waiting on even began.
    """
    import app as nexora
    with nexora.app.app_context():
        user = nexora.User.query.first()
        nexora.db.session.add(nexora.CourseContent(
            id=uuid4().hex, user_id=user.id, course_full=COURSE,
            source_uid="topic-1", title="Course Outline", content_type="outline",
            content_text="see the attached pdf"))
        nexora.db.session.commit()
    res = start(student, source_uid="topic-1")
    assert res.status_code == 409
    assert res.get_json()["needs_content"] is True
    assert jobs() == []


def test_an_auto_analysis_over_entered_marks_starts_nothing(student):
    """The guard that stops an unasked-for analysis deleting typed marks.

    It has to run before the job, not inside it: a worker that got as far as
    checking would already have been started, and `start` would have told the
    page an analysis was under way.
    """
    import app as nexora
    uid = upload(student)
    with nexora.app.app_context():
        user = nexora.User.query.first()
        nexora.db.session.add(nexora.GradeEntry(
            id=uuid4().hex, user_id=user.id, course_full=COURSE,
            name="Midterm", weight=25, score=27, max_score=30))
        nexora.db.session.commit()
    res = start(student, source_uid=uid, auto=True)
    assert res.status_code == 409
    assert res.get_json()["skipped"] == "entered_marks"
    assert jobs() == []


def test_a_missing_row_is_a_404_rather_than_a_crash(student):
    """Asked before `row.title` is read.

    An auto-analysis whose row has gone -- deleted, or re-imported under
    another uid between the page rendering and the call -- used to reach the
    entered-marks branch with `row` None and 500. A student with marks typed
    in and no outline is exactly the account that hits it.
    """
    import app as nexora
    with nexora.app.app_context():
        user = nexora.User.query.first()
        nexora.db.session.add(nexora.GradeEntry(
            id=uuid4().hex, user_id=user.id, course_full=COURSE,
            name="Midterm", weight=25, score=27, max_score=30))
        nexora.db.session.commit()
    res = start(student, source_uid="gone-away", auto=True)
    assert res.status_code == 404, res.get_json()


# ------------------------------------------------------ start, poll, finish

def test_start_hands_back_something_to_come_back_to(student):
    upload(student)
    res = start(student)
    assert res.status_code == 202, res.get_json()
    body = res.get_json()
    assert body["job_id"]
    assert body["state"] in ("running", "done")
    assert len(jobs()) == 1


def test_the_finished_analysis_is_the_job_s_result(student):
    upload(student)
    job = start(student).get_json()["job_id"]
    body = status(student, job=job).get_json()
    assert body["state"] == "done"
    assert body["status"] == 200
    weights = {c["name"]: c["weight"] for c in body["result"]["analysis"]["components"]}
    assert weights == {"Assignments": 15.0, "Lab": 15.0, "Midterm": 25.0, "Final Exam": 45.0}


def test_the_analysis_survives_a_refresh_with_no_job_id(student):
    """The reason any of this exists.

    A reloaded page has no memory of the id it was handed, so the row is the
    only thing that remembers -- and the status route answers about the newest
    job for the course when it is asked without one. Without this the whole
    feature is a progress bar that a refresh throws away, which is what was
    already there.
    """
    upload(student)
    start(student)
    body = status(student).get_json()           # no job id at all, as a fresh page asks
    assert body["state"] == "done"
    assert body["result"]["analysis"]["components"]


def test_a_course_with_no_analysis_is_idle_rather_than_an_error(student):
    """Every page load asks this. "Nothing is happening" is an answer."""
    body = status(student).get_json()
    assert body == {"state": "idle"}


def test_the_profile_is_written_by_the_job_exactly_as_the_route_writes_it(student):
    """The job is not a preview: it saves the grading policy.

    So after it finishes the course has a scheme and the grade sheet has its
    rows, with nothing else for the page to do but read them.
    """
    import app as nexora
    upload(student)
    start(student)
    with nexora.app.app_context():
        user = nexora.User.query.first()
        profile = nexora.CourseOutlineProfile.query.filter_by(
            user_id=user.id, course_full=COURSE).first()
        assert profile is not None
        assert json.loads(profile.grading_json)["confirmed"] is False
        rows = nexora.GradeEntry.query.filter_by(user_id=user.id, course_full=COURSE).all()
        assert {r.name for r in rows} >= {"Assignments", "Midterm", "Final Exam"}


# ---------------------------------------------------------- one job, one quota

def test_a_second_ask_joins_the_first(threaded):
    """Two clicks must not buy two analyses.

    The quota is the scarce resource and both workers write the same profile,
    so the loser's answer is overwritten with no trace. The second ask is told
    about the first job instead.
    """
    import app as nexora
    client = threaded
    signup(client)
    upload(client)
    release, calls = threading.Event(), []

    def slow(user_id, course, row, guessed, auto=False):
        calls.append(course)
        release.wait(10)
        return {"ok": True, "analysis": {"components": []}, "fallback": False}, 200

    original = nexora._analyze_outline_row
    nexora._analyze_outline_row = slow
    try:
        first = start(client).get_json()
        for _ in range(100):                     # the thread has to have begun
            if calls:
                break
            time.sleep(0.02)
        second = start(client).get_json()
        assert second["job_id"] == first["job_id"]
        assert second.get("joined") is True
        release.set()
        wait_for(client)
        assert len(calls) == 1, "the analysis ran twice"
        assert len(jobs()) == 1
    finally:
        release.set()
        nexora._analyze_outline_row = original


def test_the_background_thread_really_does_the_work(threaded):
    """The dispatch the rest of the suite switches off.

    With it on, `start` returns before the analysis has finished and the
    result arrives later on a thread of its own -- which is the entire claim
    this feature makes.
    """
    client = threaded
    signup(client)
    upload(client)
    body = start(client).get_json()
    assert body["state"] == "running", "start should not have waited for the analysis"
    finished = wait_for(client, ("done",))
    assert finished["job_id"] == body["job_id"]
    assert finished["result"]["analysis"]["components"]


# --------------------------------------------------- a job that cannot finish

def test_a_lost_job_is_reported_as_stopped_not_as_a_bad_outline(student):
    """A worker killed by a deploy never reaches its `except`.

    So the row goes on claiming to be running and the page spins for ever.
    What the student is told matters as much as that it is told at all: the
    server stopped, nothing was saved, run it again. Never that their outline
    could not be read -- Nexora never got far enough to know.
    """
    import app as nexora
    upload(student)
    with nexora.app.app_context():
        user = nexora.User.query.first()
        nexora.db.session.add(nexora.AnalysisJob(
            id=uuid4().hex, user_id=user.id, course_full=COURSE, kind="outline",
            state="running", content_id="whatever",
            started_at=datetime.utcnow() - timedelta(hours=2)))
        nexora.db.session.commit()
    body = status(student).get_json()
    assert body["state"] == "failed"
    assert body["result"]["reason"] == "lost"
    assert body["result"]["retryable"] is True
    assert "restarted" in body["result"]["error"]
    assert "Nothing was saved" in body["result"]["error"]


def test_a_lost_job_is_stamped_so_nothing_reads_it_as_running_again(student):
    """"Could not be done" written down as itself.

    The stamp is the only place anyone can ever learn that the worker stopped
    rather than that the work failed -- the `reminder_state` rule. Left
    unstamped, every later visit would re-derive "lost" from the clock and the
    row would never finish.
    """
    import app as nexora
    upload(student)
    with nexora.app.app_context():
        user = nexora.User.query.first()
        job_id = uuid4().hex
        nexora.db.session.add(nexora.AnalysisJob(
            id=job_id, user_id=user.id, course_full=COURSE, kind="outline",
            state="running", content_id="whatever",
            started_at=datetime.utcnow() - timedelta(hours=2)))
        nexora.db.session.commit()
    status(student)
    with nexora.app.app_context():
        job = nexora.AnalysisJob.query.get(job_id)
        assert job.state == "failed"
        assert job.finished_at is not None
        assert job.error == "lost"


def test_a_lost_job_does_not_block_the_next_one(student):
    """Starting again is the whole recovery.

    The one-job-per-course rule is what would otherwise trap the student: a
    row stuck on `running` for ever would have every later ask join a worker
    that no longer exists.
    """
    import app as nexora
    uid = upload(student)
    with nexora.app.app_context():
        user = nexora.User.query.first()
        nexora.db.session.add(nexora.AnalysisJob(
            id=uuid4().hex, user_id=user.id, course_full=COURSE, kind="outline",
            state="running", content_id="whatever",
            started_at=datetime.utcnow() - timedelta(hours=2)))
        nexora.db.session.commit()
    res = start(student, source_uid=uid)
    assert res.status_code == 202
    assert res.get_json().get("joined") is not True
    assert status(student).get_json()["state"] == "done"


def test_an_analysis_that_raises_is_a_finished_job(student, monkeypatch):
    """A crash has to end the job, or the page waits on nothing.

    And the message is the retryable one, because an exception here is about
    Nexora and not about the document.
    """
    import app as nexora
    upload(student)

    def boom(*a, **k):
        raise RuntimeError("gemini said no")

    monkeypatch.setattr(nexora, "_analyze_outline_row", boom)
    start(student)
    body = status(student).get_json()
    assert body["state"] == "failed"
    assert body["status"] == 500
    assert body["result"]["retryable"] is True


def test_a_result_that_cannot_be_read_back_is_not_half_an_analysis(student):
    """A corrupt row is reported, never handed to the page.

    Half an analysis rendered as a grading policy is the one outcome worse
    than an error: it has a Confirm button under it.
    """
    import app as nexora
    upload(student)
    start(student)
    with nexora.app.app_context():
        job = nexora.AnalysisJob.query.filter_by(course_full=COURSE).first()
        job.result_json = "{not json"
        nexora.db.session.commit()
    body = status(student).get_json()
    assert body["state"] == "failed"
    assert "run it again" in body["result"]["error"].lower()


# --------------------------------------------------------------- the invariants

def test_a_job_belongs_to_one_student(client):
    """Asked for by id, so the id must not be enough.

    An analysis carries the outline's title and the whole grading scheme read
    out of it, which is the student's private record.
    """
    import app as nexora
    signup(client, "owner-bg@carleton.ca")
    upload(client)
    job_id = start(client).get_json()["job_id"]
    client.post("/logout")
    signup(client, "other-bg@carleton.ca")
    body = status(client, job=job_id).get_json()
    assert body == {"state": "idle"}, "another student's analysis was served"


def test_the_table_grows_with_analyses_not_with_page_views(student):
    """`academic_update` reached 96% of the database by writing a row per sync.

    The result is the big field here, so the same mistake would be expensive.
    Finished jobs are pruned to the newest few per course on each start, which
    is enough for a reload to find the answer.
    """
    import app as nexora
    uid = upload(student)
    for _ in range(6):
        start(student, source_uid=uid)
    assert len(jobs()) <= nexora.ANALYSIS_JOB_KEEP + 1, [j.state for j in jobs()]
    assert status(student).get_json()["state"] == "done", "the newest answer was pruned"


def test_both_roads_run_the_same_analysis(student):
    """One definition, for the reason every grade screen has one.

    The synchronous route and the worker must call the same function. Two
    copies of this could legitimately come to different conclusions about one
    outline, which is the failure the whole grading engine is arranged to
    avoid.
    """
    import app as nexora
    assert "_analyze_outline_row(" in inspect.getsource(nexora.analyze_course_outline)
    assert "_analyze_outline_row(" in inspect.getsource(nexora._run_analysis_job)
    # The docstring says `current_user` in so many words, so it is the CODE
    # that has to be read. A check that passes because of a comment is not a
    # check.
    body = inspect.getsource(nexora._analyze_outline_row)
    body = body.split('"""', 2)[-1]
    assert "current_user" not in body, "the worker has no signed-in user"
    assert "request." not in body, "the worker has no request"


def test_polling_does_not_spend_the_ai_allowance(student):
    """`ai_limit` on the start, never on the status.

    Starting an analysis is what spends the shared Gemini quota. Charging a
    student for asking whether their own analysis has finished would make the
    allowance run out faster the longer Google took -- and the reported
    lock-out that raised `AI_LIMIT` in the first place was someone retrying a
    feature that was not working.
    """
    import app as nexora
    source = inspect.getsource(nexora)

    def decorators(name):
        before = source[:source.index(f"\ndef {name}(")]
        return re.findall(r"^@(\S+)", before.rsplit("\n\n", 1)[-1], re.M)

    assert "ai_limit" in decorators("start_outline_analysis")
    assert "ai_limit" not in decorators("outline_analysis_status")
    assert "login_required" in decorators("outline_analysis_status")


def test_the_number_of_analyses_in_flight_is_bounded(student):
    """Running inside the request used to bound this for free.

    Gunicorn serves 2 x 8 threads, so sixteen was the most that could ever be
    waiting on Google at once. A thread per analysis removes that bound, and
    each one holds a database connection for the minute it runs -- so an
    unbounded version turns a busy evening into an exhausted pool, which
    breaks every page rather than slowing one. Refused plainly and
    retryably: nothing was spent, and nothing is wrong with their outline.
    """
    import app as nexora
    uid = upload(student)
    with nexora.app.app_context():
        user = nexora.User.query.first()
        for _ in range(nexora.ANALYSIS_JOB_MAX_RUNNING):
            nexora.db.session.add(nexora.AnalysisJob(
                id=uuid4().hex, user_id=user.id, course_full="OTHER" + uuid4().hex[:4],
                kind="outline", state="running", content_id="x",
                started_at=datetime.utcnow()))
        nexora.db.session.commit()
    res = start(student, source_uid=uid)
    assert res.status_code == 503
    assert res.get_json()["reason"] == "busy"
    assert res.get_json()["retryable"] is True


def test_a_slot_held_by_a_job_that_died_is_not_held_for_ever(student):
    """The cap counts from `started_at`, not from the state alone.

    Rows left `running` by a deploy would otherwise fill the cap permanently
    and nobody could analyse anything again -- a protection that fails closed
    for ever is worse than no protection.
    """
    import app as nexora
    uid = upload(student)
    with nexora.app.app_context():
        user = nexora.User.query.first()
        for _ in range(nexora.ANALYSIS_JOB_MAX_RUNNING + 4):
            nexora.db.session.add(nexora.AnalysisJob(
                id=uuid4().hex, user_id=user.id, course_full="OTHER" + uuid4().hex[:4],
                kind="outline", state="running", content_id="x",
                started_at=datetime.utcnow() - timedelta(hours=3)))
        nexora.db.session.commit()
    assert start(student, source_uid=uid).status_code == 202


def test_a_stopped_analysis_is_reported_once_and_then_not_again(student):
    """Both halves of one rule, and neither works without the other.

    Silence about a job that ended while nobody was watching is
    indistinguishable from never having tried -- and the quota was already
    spent. An error repeated on every visit for the rest of term is noise,
    and noise is how a real one comes to be ignored. `unseen` is cleared as
    the outcome is handed over, so the request that is told it is news is the
    only one that gets it.
    """
    import app as nexora
    upload(student)
    with nexora.app.app_context():
        user = nexora.User.query.first()
        nexora.db.session.add(nexora.AnalysisJob(
            id=uuid4().hex, user_id=user.id, course_full=COURSE, kind="outline",
            state="running", content_id="whatever",
            started_at=datetime.utcnow() - timedelta(hours=2)))
        nexora.db.session.commit()
    first = status(student).get_json()
    assert first["unseen"] is True
    assert seen(student, first["job_id"]).status_code == 200
    again = status(student).get_json()
    assert again["unseen"] is False
    assert again["state"] == "failed", "the outcome itself is never deleted"


def test_the_acknowledgement_is_a_post_and_the_status_route_only_reads(student):
    """A GET reports; anything that writes says so in its method.

    Stamping `seen` inside the status GET was the shorter version, and it is
    exactly the pattern this codebase has twice paid to remove -- `/logout`
    and `/api/calendar/feed` were both state-changing GETs, and SameSite
    deliberately allows a cross-site top-level one. Here an `<img>` tag could
    silence one message a student should have been shown. Small; the lesson
    is not.
    """
    import app as nexora
    upload(student)
    job_id = start(student).get_json()["job_id"]
    status(student)
    status(student)
    with nexora.app.app_context():
        assert nexora.AnalysisJob.query.get(job_id).seen is False, \
            "reading the status must not record anything"
    assert seen(student, job_id).status_code == 200
    assert status(student).get_json()["unseen"] is False
    rules = [r for r in nexora.app.url_map.iter_rules()
             if r.endpoint == "acknowledge_outline_analysis"]
    assert rules and "GET" not in rules[0].methods


def test_another_students_analysis_cannot_be_acknowledged(client):
    """The receipt silences a message, so it is a write like any other."""
    signup(client, "ack-owner@carleton.ca")
    upload(client)
    job_id = start(client).get_json()["job_id"]
    client.post("/logout")
    signup(client, "ack-other@carleton.ca")
    assert seen(client, job_id).status_code == 404


def test_the_new_column_is_in_the_migration_map():
    """`create_all()` never adds a column to a table that already exists.

    The table is new, so production builds it whole -- but a database that
    ran the commit adding the table before the one adding this column gets
    `no such column` on SQLite and takes every query against it down on
    Postgres. Found exactly that way on a developer's database rather than
    by reading the rule.
    """
    import app as nexora
    source = inspect.getsource(nexora.ensure_schema_columns)
    assert '"analysis_job"' in source
    assert '"seen"' in source


# ------------------------------------------------------------- what the page does

def workspace_source():
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(os.path.dirname(here), "templates", "course_workspace.html"),
              encoding="utf-8") as handle:
        return handle.read()


def test_the_workspace_starts_the_analysis_and_then_asks_about_it():
    """And it no longer waits on the synchronous route.

    Both still exist -- the grade calculator's intake needs the finished
    analysis back from one request -- but this page is the one where the wait
    is unprompted, because it analyses a detected outline on its own.
    """
    text = workspace_source()
    assert "analysisUrl('/start')" in text
    assert "analysisUrl('/status')" in text
    script = text[text.index("async function analyzeOutline"):]
    script = script[:script.index("function showOutlineError")]
    assert "outline/analyze'" not in script, "the page should not post to the blocking route"


def test_the_page_picks_a_running_analysis_back_up_with_no_job_id():
    """A reloaded page has no memory of the id it was handed.

    So the reattach asks without one and the server answers about the newest
    job for the course. This is the whole feature from the student's side:
    everything else is plumbing for it.
    """
    text = workspace_source()
    reattach = text[text.index("The reason the analysis moved off the request"):]
    reattach = reattach[:reattach.index("showOutlineError(e,'')")]
    assert "analysisUrl('/status')" in reattach
    assert "?job=" not in reattach, "the reattach must not need an id it does not have"
    assert "if(body.state==='running')" in reattach.replace(" ", ""), \
        "only a job still under way is picked up and polled"
    assert "'done'" not in reattach, \
        "a job that already succeeded must not send a page that just opened to another tab"


def test_the_waiting_time_is_the_servers_count_not_the_pages():
    """A page opened halfway through must not restart the clock.

    Telling a student their minute-old analysis has just begun is the same
    class of wrong as a countdown measured on the server's day -- the number
    describes the page's life rather than the thing it claims to describe.
    """
    text = workspace_source()
    poll = text[text.index("async function pollAnalysis"):]
    poll = poll[:poll.index("function applyAnalysisResult")]
    assert "body.waited_seconds" in poll
    assert "esc(body.source_title)" in poll, "the title comes from a scraped document"


def test_a_document_brightspace_will_not_give_up_does_not_loop():
    """`needs_content` the second time is not an invitation to fetch again."""
    text = workspace_source()
    fn = text[text.index("async function analyzeOutline"):]
    fn = fn[:fn.index("function showOutlineError")]
    assert fn.count("startAnalysis(uid,auto)") == 2
    assert fn.count("requestLectureFromExtension") == 1


def test_the_page_speaks_up_only_about_an_outcome_nobody_saw():
    text = workspace_source()
    reattach = text[text.index("The reason the analysis moved off the request"):]
    reattach = reattach[:reattach.index("showOutlineError(e,'')")]
    assert "body.state==='failed'&&body.unseen" in reattach.replace(" ", "")


def test_the_page_records_the_receipt_without_letting_it_matter():
    """A failed read receipt must never become the error message itself.

    The worst a lost one costs is the same note shown once more, which is
    nothing beside a page that reports a network blip instead of the analysis
    the student was waiting for.
    """
    text = workspace_source()
    fn = text[text.index("function applyAnalysisResult"):]
    fn = fn[:fn.index("async function analyzeOutline")]
    assert "analysisUrl('/seen')" in fn
    assert ".catch(()=>{})" in fn


def test_the_automatic_read_no_longer_waits_for_a_grading_scale():
    """The client-side copy of a gate the server dropped.

    `/outline/analyze` stopped answering 428 when CLAUDE.md recorded that
    analysis does not require a saved scale, and no route has returned
    `setup_required` since. This page kept the guard, and the only thing it
    still did was skip the automatic read for every account that had never
    been to Settings -- which is every NEW account, on the one visit where
    reading the outline unasked is worth most. Confirmed in the browser: a
    student with no scale now lands on a course and finds the policy waiting
    to be confirmed.
    """
    text = workspace_source()
    auto = text[text.index("nexora-outline-auto:"):]
    auto = auto[:auto.index("})();")]
    assert "GRADING_SCALE_CONFIGURED" not in auto


def test_the_page_does_not_claim_the_scale_is_a_prerequisite():
    """It said "Set up your grading scale FIRST ... before it can analyze a
    course outline", on the first screen of every new account, over a button
    that already worked. A page claiming a prerequisite the app does not have
    is a false claim like any other."""
    text = workspace_source()
    banner = text[text.index('id="gradingScaleRequiredBanner"'):]
    banner = banner[:banner.index("</div></div>")]
    assert "before it can analyze" not in banner
    assert "reads your outline without it" in banner


def test_the_banner_can_hold_a_sentence_at_any_width():
    """`auto 1fr auto` with a button in that last column, in a ~230px card.

    The sentence got about forty pixels and rendered one word per line, and
    no media query fires because the VIEWPORT is wide while the CONTAINER is
    not -- the same trap as `.official-status` one tab over, found the same
    way, by looking at it.
    """
    text = workspace_source()
    rule = re.search(r"\.outline-required\{([^}]*)\}", text)
    assert rule and "grid-template-columns:auto minmax(0,1fr)" in rule.group(1)
    actions = re.search(r"\.outline-required-actions\{([^}]*)\}", text)
    assert actions and "grid-column:1/-1" in actions.group(1)


def test_the_status_route_is_a_get_that_creates_nothing(student):
    """Safe as a GET for the reason the calendar feed's GET was not.

    That one minted a credential. This answers about work that already
    exists, so a prefetch or a crawler costs nothing and a page can ask on
    every load.
    """
    import app as nexora
    before = len(jobs())
    assert status(student).status_code == 200
    assert len(jobs()) == before
    rules = [r for r in nexora.app.url_map.iter_rules()
             if r.endpoint == "outline_analysis_status"]
    assert rules and "POST" not in rules[0].methods
