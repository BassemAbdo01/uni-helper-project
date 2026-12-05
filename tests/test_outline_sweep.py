"""The outlines nobody asked Nexora to read.

A grading policy has only ever been produced by a student OPENING a course
workspace, which analyses a detected outline on its own. So a plainly-named
outline sitting in a course they had not opened was never read -- and with no
scheme there is no grade, no pass rules, and nowhere for a synced mark to go.
`remap_grade_items.py --plan` put a number on it against production: 74 of 90
courses with a grade book had no scheme, and 44 of those were exactly this.

What this file pins, in order of what it would cost to get wrong:

- **an unasked analysis never destroys a mark somebody typed.** The analysis's
  last act is to delete every `GradeEntry` for the course, which is right for
  one that was PRESSED and is the worst thing a sweep could do. This is the
  `auto` guard, now reached from a second direction.
- **it only reads a document something has vouched for.** `confident` means
  the title says what it is or the body parses as a grading scheme. An unasked
  analysis WRITES a grading policy, so where nothing can vouch the question
  belongs to a page the student is looking at.
- **it is asked once.** A sweep that retries spends the quota on the same
  outline every few hours for the rest of term.
- **two ceilings, bounding two different things.** The in-flight cap bounds
  database connections; the day's budget bounds the Gemini quota, which a free
  key runs out of first.
- **a waiting job is as live as a working one.** `_prune_analysis_jobs` filtered
  on `state != 'running'`, which would have deleted queued work as housekeeping
  -- silently, which reads as the sweep never having found the outline.
- **pressing Analyze claims the waiting job rather than duplicating it.** Two
  jobs for one course is two threads writing one profile, whichever finishes
  last winning.

Every analysis here runs on a clean table outline with no Gemini key, so
`_local_outline_analysis` takes the fast path: what is under test is the
queue, not the reading.
"""

import os
import sys
from datetime import datetime, timedelta
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASSWORD = "correct-horse-battery"
COURSE = "ELEC2501"
OTHER_COURSE = "SYSC2004"

OUTLINE = """ELEC 2501 Course Outline
Evaluation
Assignments (5)              15%
Laboratory work              15%
Midterm examination          25%
Final examination            45%
To pass the course a student must obtain at least 50% overall.
"""


def signup(client, email=None):
    res = client.post("/signup", data={
        "name": "B", "email": email or f"sw{uuid4().hex[:8]}@carleton.ca",
        "password": PASSWORD})
    assert res.status_code in (200, 302), res.status_code
    return client


def upload(client, text=OUTLINE, course=COURSE):
    res = client.post(f"/api/course/{course}/outline/upload", json={"text": text})
    assert res.status_code == 200, res.get_json()
    return res.get_json()["source_uid"]


def sweep(client):
    return client.post("/api/analysis/sweep")


def rearm(user_id):
    """Undo the back-off, so a test can sweep twice without waiting 3 hours."""
    import app as nexora
    with nexora.app.app_context():
        user = nexora.User.query.get(user_id)
        user.outline_sweep_at = None
        nexora.db.session.commit()


def seed_content(title, body, course=COURSE, content_type="resource"):
    """A content row as the SYNC would write it.

    Not through `/outline/upload`: that route records a decision -- the
    student handing Nexora this document -- and stamps `content_type`
    `outline`, which the finder treats as confident on its own. A test about
    what the finder VOUCHES for has to start from a row nobody vouched for.
    """
    import app as nexora
    with nexora.app.app_context():
        user = nexora.User.query.order_by(nexora.User.id.desc()).first()
        nexora.db.session.add(nexora.CourseContent(
            id=uuid4().hex, user_id=user.id, course_full=course, title=title,
            content_type=content_type, source_uid=uuid4().hex[:12],
            content_text=body))
        nexora.db.session.commit()


def seed_mark(name="Midterm", weight=25, score=27, out_of=30, course=COURSE):
    """A mark the student typed, with no outline profile behind it.

    The commonest shape of the thing an unasked analysis must not destroy: a
    calculator built by hand, which `GradeEntry` holds whether or not a policy
    exists.
    """
    import app as nexora
    with nexora.app.app_context():
        user = nexora.User.query.order_by(nexora.User.id.desc()).first()
        nexora.db.session.add(nexora.GradeEntry(
            id=uuid4().hex, user_id=user.id, course_full=course, name=name,
            weight=weight, category="exam", score=score, max_score=out_of))
        nexora.db.session.commit()
        return user.id


def marks_left(course=COURSE):
    import app as nexora
    with nexora.app.app_context():
        return [(g.name, g.score, g.max_score) for g in
                nexora.GradeEntry.query.filter_by(course_full=course)
                .filter(nexora.GradeEntry.score.isnot(None)).all()]


def jobs_for(course=COURSE):
    import app as nexora
    with nexora.app.app_context():
        return [(j.state, bool(j.auto), bool(j.guessed), j.started_at) for j in
                nexora.AnalysisJob.query.filter_by(course_full=course).all()]


def only_user_id():
    import app as nexora
    with nexora.app.app_context():
        return nexora.User.query.order_by(nexora.User.id.desc()).first().id


@pytest.fixture()
def student(client):
    return signup(client)


@pytest.fixture()
def no_drain(client):
    """Queue but never start, so the queue itself can be looked at.

    Takes `client` rather than standing beside it, because the `client`
    fixture writes app config of its own -- requested the other way round this
    ran first and was quietly undone, which is the trap
    `tests/test_background_analysis.py::threaded` already documents.
    """
    import app as nexora
    was = nexora.ANALYSIS_SWEEP_PER_REQUEST
    nexora.ANALYSIS_SWEEP_PER_REQUEST = 0
    yield client
    nexora.ANALYSIS_SWEEP_PER_REQUEST = was


@pytest.fixture()
def budget(client):
    """The day's ceiling, restored afterwards -- and the day's SPEND cleared.

    `SweepUsage` is keyed on the date and the suite shares one database, so
    without the wipe a test that spends the allowance changes the arithmetic
    of every later test in the file. The counter being durable is the whole
    point of it in production and is exactly what makes it leak here.
    """
    import app as nexora
    was = nexora.ANALYSIS_SWEEP_PER_DAY

    def clear():
        with nexora.app.app_context():
            nexora.SweepUsage.query.delete()
            nexora.db.session.commit()

    clear()
    yield lambda n: setattr(nexora, "ANALYSIS_SWEEP_PER_DAY", n)
    nexora.ANALYSIS_SWEEP_PER_DAY = was
    clear()


# ------------------------------------------------- it finds the outline

def test_a_plainly_named_outline_nobody_read_is_queued(student, no_drain):
    upload(student)
    body = sweep(student).get_json()
    assert body["ran"] is True
    assert body["queued"] == 1, body
    states = jobs_for()
    assert [s for s, *_ in states] == ["queued"], states


def test_a_queued_job_says_nobody_asked_and_nobody_chose(student, no_drain):
    """`auto` and `guessed` are what make the safety rules fire.

    `auto` is the entered-marks guard and the `needs_pick` branch; `guessed`
    is what sends the document to `_model_confirms_the_outline` instead of
    being trusted. A sweep that wrote them False would be claiming a student
    had picked this document and asked for this reading.
    """
    upload(student)
    sweep(student)
    (state, auto, guessed, started_at), = jobs_for()
    assert state == "queued"
    assert auto is True
    assert guessed is True


def test_a_waiting_job_holds_no_in_flight_slot(student, no_drain):
    """`started_at` stays None, and both ceilings depend on it.

    It is what makes a lost job detectable and what the in-flight cap counts,
    so a waiting row carrying a timestamp would occupy a connection slot it is
    not using and then be declared lost for not finishing work it never began.
    """
    upload(student)
    sweep(student)
    (_state, _auto, _guessed, started_at), = jobs_for()
    assert started_at is None


# ------------------------------------- the things it must refuse to read

def test_marks_entered_by_hand_stop_an_unasked_analysis(student, no_drain):
    """The worst thing a sweep could do, pinned from the sweep's side.

    An analysis deletes every `GradeEntry` for the course as its last act. A
    student can build a calculator by hand with no outline profile at all, so
    an analysis nobody asked for has to leave it alone -- and the mark itself
    is asserted, not just the refusal, because a test that only checked the
    count would pass against a sweep that queued the job and lost the mark.
    """
    upload(student)
    seed_mark()
    body = sweep(student).get_json()
    assert body["queued"] == 0, body
    assert "marks have been entered by hand" in body["skipped"], body
    assert jobs_for() == []
    assert marks_left() == [("Midterm", 27.0, 30.0)], marks_left()


def test_a_document_nothing_vouches_for_is_left_to_the_page(student, no_drain):
    """A weak title with no gradable body is a question, not an answer.

    "Essay outline template" is a real course file. Where nothing can vouch,
    the workspace asks the student which document it is, and that question
    belongs to a page they are looking at rather than to a sweep behind them.
    """
    seed_content("Outline",
                 "This page lists where to find things in the course. "
                 "Lectures are in the Lectures folder. Office hours are "
                 "posted on the home page. See the course website. " * 6)
    body = sweep(student).get_json()
    assert body["queued"] == 0, body
    assert "nothing has vouched for the document" in body["skipped"], body
    assert jobs_for() == []


def test_a_course_whose_policy_is_on_file_is_never_read_again(student, no_drain):
    upload(student)
    res = student.post(f"/api/course/{COURSE}/outline/analyze", json={})
    assert res.status_code == 200, res.get_json()
    import app as nexora
    with nexora.app.app_context():
        nexora.AnalysisJob.query.delete()
        nexora.db.session.commit()
    body = sweep(student).get_json()
    assert body["queued"] == 0, body
    assert "already analysed" in body["skipped"], body


def test_it_is_asked_once(student, no_drain):
    """A sweep that retries spends the quota on one outline for ever."""
    upload(student)
    assert sweep(student).get_json()["queued"] == 1
    uid = only_user_id()
    rearm(uid)
    body = sweep(student).get_json()
    assert body["queued"] == 0, body
    assert "already tried once" in body["skipped"], body
    assert len(jobs_for()) == 1


def test_the_helper_refuses_a_second_job_whatever_the_caller_asked(student, no_drain):
    """`_queue_outline_analysis` is safe on its own, not only through the sweep.

    Written because the rule had no teeth: `test_it_is_asked_once` passed with
    the per-course check deleted, since `_sweep_courses_for` filters the same
    courses out one level up. That makes the check defence in depth, and a
    rule nothing fails for is a rule nobody is keeping -- so what it actually
    guarantees is pinned where it lives. The script builds its own course
    list and calls this directly, and a caller that gets the list wrong has
    to get the safe answer by default: the entered-marks check is stated on
    the server for exactly this reason.
    """
    import app as nexora
    upload(student)
    uid = only_user_id()
    with nexora.app.app_context():
        first, _why = nexora._queue_outline_analysis(uid, COURSE)
        assert first is not None
        nexora.db.session.commit()
        again, why = nexora._queue_outline_analysis(uid, COURSE)
    assert again is None
    assert why == "already tried once"
    assert len(jobs_for()) == 1


def test_a_training_shell_never_spends_a_gemini_call(student, no_drain):
    """`is_hidden` is excluded, so an EHS module costs nothing.

    Nexora files training shells as non-academic on import. They have no
    outline, and asking a model about one is quota spent on a document that
    does not exist.
    """
    upload(student)
    import app as nexora
    with nexora.app.app_context():
        user = nexora.User.query.order_by(nexora.User.id.desc()).first()
        nexora.db.session.add(nexora.SyncedCourse(
            id=uuid4().hex, user_id=user.id, source_uid="ehs-1",
            course_code=COURSE, course_name="EHS training", term="Fall 2026",
            is_hidden=True))
        nexora.db.session.commit()
    body = sweep(student).get_json()
    assert body["queued"] == 0, body
    assert jobs_for() == []


# ------------------------------------------------------- the two ceilings

def test_the_days_budget_bounds_analyses_nobody_asked_for(student, budget):
    """The ceiling that matters, because a free key runs out of quota first.

    And it is SAID rather than left to be inferred from a zero: "nothing was
    waiting" and "the day's allowance is gone" want different things done.

    The allowance is SPENT rather than set to nothing, because those are two
    different states and only one of them happens in production: a ceiling of
    zero is the feature being switched off, and a ceiling reached at eight in
    the evening is this.
    """
    import app as nexora
    budget(1)
    with nexora.app.app_context():
        nexora._spend_sweep_budget()
    upload(student)
    body = sweep(student).get_json()
    assert body["queued"] == 1, body
    assert body["started"] == 0, body
    assert body["stopped"] == "budget", body
    assert [s for s, *_ in jobs_for()] == ["queued"]


def test_the_in_flight_cap_bounds_the_drain(student):
    """The ceiling on database connections, which is a different ceiling.

    Each analysis holds one for the minute it runs, so an unbounded drain
    turns a busy evening into an exhausted pool -- which breaks every page
    rather than slowing one.
    """
    import app as nexora
    was = nexora.ANALYSIS_JOB_MAX_RUNNING
    nexora.ANALYSIS_JOB_MAX_RUNNING = 0
    try:
        upload(student)
        body = sweep(student).get_json()
        assert body["queued"] == 1, body
        assert body["started"] == 0, body
        assert body["stopped"] == "busy", body
    finally:
        nexora.ANALYSIS_JOB_MAX_RUNNING = was


def test_a_charge_is_made_when_an_analysis_starts(student, budget):
    budget(5)
    import app as nexora
    upload(student)
    body = sweep(student).get_json()
    assert body["started"] == 1, body
    with nexora.app.app_context():
        assert nexora._sweep_budget_left() == 4


def test_pressing_analyze_does_not_charge_the_unasked_budget(student, no_drain, budget):
    """The ceiling is on analyses nobody asked for, and this one was asked for.

    Charging it would make a student's own click eat the allowance that exists
    to protect their click.
    """
    budget(5)
    import app as nexora
    upload(student)
    sweep(student)
    res = student.post(f"/api/course/{COURSE}/outline/analyze/start", json={})
    assert res.status_code == 202, res.get_json()
    with nexora.app.app_context():
        assert nexora._sweep_budget_left() == 5


# ------------------------------------------------ the queue as a data structure

def test_a_waiting_job_is_never_pruned(client):
    """`state != 'running'` would have thrown away work not yet done.

    A job is live while it waits as well as while it works; only a FINISHED
    one is a record to be kept three of. Pinned directly rather than through
    a page, because the deletion is housekeeping and would be silent.
    """
    import app as nexora
    signup(client)
    with nexora.app.app_context():
        user = nexora.User.query.order_by(nexora.User.id.desc()).first()
        waiting = nexora.AnalysisJob(id=uuid4().hex, user_id=user.id,
                                     course_full=COURSE, kind="outline",
                                     state="queued", started_at=None)
        nexora.db.session.add(waiting)
        for n in range(nexora.ANALYSIS_JOB_KEEP + 3):
            nexora.db.session.add(nexora.AnalysisJob(
                id=uuid4().hex, user_id=user.id, course_full=COURSE,
                kind="outline", state="done", http_status=200,
                created_at=datetime.utcnow() - timedelta(minutes=n + 1)))
        nexora.db.session.commit()
        nexora._prune_analysis_jobs(user.id, COURSE)
        nexora.db.session.commit()
        left = nexora.AnalysisJob.query.filter_by(course_full=COURSE).all()
    assert sum(1 for j in left if j.state == "queued") == 1, [j.state for j in left]
    assert sum(1 for j in left if j.state == "done") == nexora.ANALYSIS_JOB_KEEP


def test_pressing_analyze_claims_the_waiting_job_rather_than_duplicating_it(
        student, no_drain):
    """Two jobs for one course is two threads writing one profile.

    The live check only ever asked about `running`, so a waiting row was
    invisible to the route a student's own click goes through.
    """
    upload(student)
    assert sweep(student).get_json()["queued"] == 1
    res = student.post(f"/api/course/{COURSE}/outline/analyze/start", json={})
    assert res.status_code == 202, res.get_json()
    states = jobs_for()
    assert len(states) == 1, states
    assert states[0][0] in ("running", "done"), states


def test_a_claimed_job_stops_being_a_guess_when_the_student_names_it(student, no_drain):
    """A document the student picked must not be second-guessed.

    The queue wrote `guessed=True` because nobody had chosen. A uid arriving
    on the student's own POST is a choice, and left at the queue's value the
    confirmation step would go on asking about a document they had named.
    """
    uid = upload(student)
    sweep(student)
    res = student.post(f"/api/course/{COURSE}/outline/analyze/start",
                       json={"source_uid": uid})
    assert res.status_code == 202, res.get_json()
    (_state, auto, guessed, _started), = jobs_for()
    assert auto is False
    assert guessed is False


# ------------------------------------------------------ asking, and not asking

def test_three_tabs_run_one_sweep(student):
    """The stamp is written before the work, so a second request does nothing.

    Deliberately WITHOUT `no_drain`: with the queue left full the sweep is due
    again on purpose, which is the test below. What this pins is that having
    looked once, Nexora does not look again.
    """
    upload(student)
    first = sweep(student).get_json()
    assert first["ran"] is True and first["started"] == 1, first
    body = sweep(student).get_json()
    assert body["ran"] is False, body
    assert body["reason"] == "not_due", body


def test_a_sweep_that_finds_nothing_still_backs_off(client, no_drain):
    """"It tried and there was nothing" and "it never ran" are different facts.

    Without the stamp on the found-nothing path, a student whose courses hold
    no outline would be asked on every dashboard load, for ever -- which is
    exactly what `last_sync_attempt` exists to stop one feature over.
    """
    import app as nexora
    signup(client)
    assert sweep(client).get_json()["ran"] is True
    with nexora.app.app_context():
        user = nexora.User.query.order_by(nexora.User.id.desc()).first()
        assert user.outline_sweep_at is not None
    assert sweep(client).get_json()["ran"] is False


def test_the_page_is_still_asked_while_something_of_theirs_waits(student, no_drain):
    """The back-off stops Nexora LOOKING, not the queue from draining.

    A sweep that filled the queue and then ran out of the day's budget would
    otherwise leave it sitting for three hours.
    """
    import app as nexora
    upload(student)
    assert sweep(student).get_json()["queued"] == 1
    with nexora.app.app_context():
        user = nexora.User.query.order_by(nexora.User.id.desc()).first()
        assert nexora._outline_sweep_due(user) is True


def test_the_dashboard_only_asks_when_it_is_due(student, no_drain):
    """The page carries the ask, and only while there is something to ask for.

    `/dashboard` rather than `/`: the landing page is a different template
    and a test pointed at it passes on the absence of a block that was never
    going to be there.
    """
    upload(student)
    body = student.get("/dashboard").get_data(as_text=True)
    assert "/api/analysis/sweep" in body
    sweep(student)
    import app as nexora
    with nexora.app.app_context():
        user = nexora.User.query.order_by(nexora.User.id.desc()).first()
        nexora.AnalysisJob.query.delete()
        nexora.db.session.commit()
        assert nexora._outline_sweep_due(user) is False


# ---------------------------------------------------------------- on import

def test_a_sync_queues_without_starting_anything(client):
    """A first sync carries every course a student has ever taken.

    Starting an analysis per course would put twenty threads on Google at once
    on the one path that must not be slow, each holding a database connection
    for the minute it runs. So the import QUEUES and the drain happens where
    the student is.
    """
    import app as nexora
    signup(client)
    with nexora.app.app_context():
        user = nexora.User.query.order_by(nexora.User.id.desc()).first()
        result = nexora._import_content(user, {"course": COURSE, "items": [{
            "course": COURSE, "source_uid": "toc-1", "title": "ELEC 2501 Course Outline",
            "content_type": "outline", "content_text": OUTLINE}]})
        assert result["received"] == 1
        waiting = nexora.AnalysisJob.query.filter_by(state="queued").all()
        assert len(waiting) == 1, [(j.course_full, j.state) for j in
                                   nexora.AnalysisJob.query.all()]
        assert waiting[0].course_full == COURSE
        assert waiting[0].started_at is None


def test_a_failure_to_queue_never_fails_a_sync(client, monkeypatch):
    """The marks and the material landing is the job; this is decoration.

    An outline shape Nexora has never met must not take down the import that
    carries it.
    """
    import app as nexora
    signup(client)

    def boom(*_a, **_k):
        raise RuntimeError("an outline shape nobody has met")

    monkeypatch.setattr(nexora, "_sweep_outline_analyses", boom)
    with nexora.app.app_context():
        user = nexora.User.query.order_by(nexora.User.id.desc()).first()
        result = nexora._import_content(user, {"course": COURSE, "items": [{
            "course": COURSE, "source_uid": "toc-2", "title": "Lecture 1",
            "content_type": "lecture", "content_text": "x" * 400}]})
    assert result["received"] == 1
    assert nexora.CourseContent.query.filter_by(source_uid="toc-2").count() == 1
