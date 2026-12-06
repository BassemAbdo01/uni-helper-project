"""The policy panel may only describe the checks that actually ran.

`course_workspace.html` carried one fixed sentence under every grading policy:

    "Nexora ran independent fact extraction, policy compilation, adversarial
     verification, and mathematical checks."

True of the three-stage pipeline and of nothing else. The same line appeared
over a scheme that `_local_outline_analysis` produced with no model involved
at all, and over one the pipeline produced and then lost to the parser on the
plausibility check.

This is the screen where a student signs off on how their grade will be
calculated. A confident, specific claim about how carefully their outline was
read is exactly the thing that stops someone checking the rules underneath --
so when it is false it does the most damage of any sentence in the app.

**2026-12-06: the screen now makes no such claim at all.** The first fix was
to tell the truth about the process -- "No AI model was involved" over a
deterministic parse, the pipeline's own sentence over a pipeline one. It was
still Nexora describing its own machinery to someone who had asked what their
grade was, so all of it came off the page: the accuracy notice, the
"read by a smaller model" line, the confidence score and the
verification-pass chip. One sentence replaces them, and it says the only
thing a student can act on -- these are Nexora's words for their outline, so
the outline is what to check them against.

That makes the invariant here stronger and simpler, and the tests below pin
the stronger one: whatever the provenance, the screen claims no process. A
claim that is never made can never be the wrong one. The provenance is still
RECORDED -- `_record_analysis_provenance` is unchanged and its own tests are
untouched -- because a bug report needs to know which path produced a policy.
"""

import json
import os
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASSWORD = "correct-horse-battery"
AI_CLAIM = "adversarial verification"


def signup(client, email="prov@carleton.ca"):
    return client.post("/signup", data={"name": "Prov Student", "email": email,
                                        "password": PASSWORD},
                       follow_redirects=True)


def _profile(nexora, user_id, analysis, course="SYSC2004"):
    nexora.db.session.add(nexora.CourseOutlineProfile(
        id=uuid4().hex, user_id=user_id, course_full=course,
        outline_title="SYSC 2004 outline",
        grading_json=json.dumps(analysis), pass_mark=50))
    nexora.db.session.commit()


BASE = {
    "components": [{"name": "Final Exam", "weight": 100, "category": "final"}],
    "pass_mark": 50,
}


# ---------------------------------------------------------------- the helper

def test_the_deterministic_fast_path_says_no_model_was_involved():
    """The parser was confident, so no Gemini call was made. Claiming AI
    stages here is inventing a process."""
    import app as nexora
    out = nexora._record_analysis_provenance(dict(BASE), True, True)
    assert out["verification"]["method"] == "deterministic"
    assert out["verification"]["passes"] == 0
    assert AI_CLAIM not in out["accuracy_notice"]
    assert "No AI model was involved" in out["accuracy_notice"]


def test_a_fallback_after_the_pipeline_does_not_claim_the_pipeline():
    """The pipeline ran and its answer was not used. What is on screen came
    from the parser, so that is what the sentence has to describe."""
    import app as nexora
    out = nexora._record_analysis_provenance(dict(BASE), True, False)
    assert out["verification"]["method"] == "deterministic_fallback"
    assert AI_CLAIM not in out["accuracy_notice"]
    assert "no AI cross-checking" in out["accuracy_notice"]


def test_the_pipeline_keeps_its_own_record():
    """The honest case must survive: when the three stages really did run,
    the panel should still say so."""
    import app as nexora
    pipeline = dict(BASE)
    pipeline["verification"] = {"passes": 3, "auditor_approved": True,
                                "deterministic_issues": [], "evidence_count": 9}
    pipeline["accuracy_notice"] = (
        "AI interpretation cannot be guaranteed 100% accurate. Nexora used "
        "independent fact extraction, policy compilation, adversarial "
        "verification, and deterministic checks.")
    out = nexora._record_analysis_provenance(pipeline, False, False)
    assert out["verification"]["passes"] == 3
    assert AI_CLAIM in out["accuracy_notice"]


def test_it_never_downgrades_a_truer_record():
    """`setdefault`, not assignment, on the pipeline branch: this may only
    ever fill a gap, never replace a specific answer with a vaguer one."""
    import app as nexora
    pipeline = dict(BASE)
    pipeline["accuracy_notice"] = "A very specific true thing."
    out = nexora._record_analysis_provenance(pipeline, False, False)
    assert out["accuracy_notice"] == "A very specific true thing."


# ------------------------------------------------------------- on the screen

PROCESS_WORDS = ("adversarial verification", "fact extraction",
                 "policy compilation", "smaller model",
                 "cannot be guaranteed", "Verification passes",
                 "No AI model was involved")


def _claims(body):
    return [word for word in PROCESS_WORDS if word in body]


def test_a_deterministic_policy_claims_no_process(client):
    """The reported defect, end to end -- and the stronger answer to it.

    The original fix put "No AI model was involved" here, which is true and
    still a sentence about Nexora rather than about their grade. The screen
    now says nothing either way, so there is no claim to get wrong.
    """
    import app as nexora
    signup(client, "det@carleton.ca")
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="det@carleton.ca").first()
        analysis = dict(BASE)
        analysis.update(nexora._record_analysis_provenance(dict(BASE), True, True))
        _profile(nexora, user.id, analysis)

    body = client.get("/course/SYSC2004?tab=grades").get_data(as_text=True)
    assert not _claims(body)


def test_a_pipeline_policy_claims_no_process_either(client):
    """The case the old sentence was TRUE of, and the one that decides this.

    A true claim about three verification passes is the most tempting one to
    keep and does the most damage: it is specific, confident and arrives at
    the moment a student is deciding whether to check the rules underneath.
    The notice is on the row and is not read by this screen.
    """
    import app as nexora
    signup(client, "pipe@carleton.ca")
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="pipe@carleton.ca").first()
        analysis = dict(BASE)
        analysis["accuracy_notice"] = (
            "Nexora used independent fact extraction, policy compilation, "
            "adversarial verification, and deterministic checks.")
        analysis["verification"] = {"passes": 3}
        _profile(nexora, user.id, analysis)

    body = client.get("/course/SYSC2004?tab=grades").get_data(as_text=True)
    assert not _claims(body)


def test_an_analysis_saved_before_this_existed_claims_nothing(client):
    """Every policy already in the database has no provenance recorded, so
    whatever this screen says has to be true of all of them."""
    import app as nexora
    signup(client, "old@carleton.ca")
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="old@carleton.ca").first()
        _profile(nexora, user.id, dict(BASE))     # no notice, no verification

    body = client.get("/course/SYSC2004?tab=grades").get_data(as_text=True)
    assert not _claims(body)
    # What replaced all of it: not a description of a process, but the one
    # thing the student can act on.
    assert "Check it against the document" in body


def test_an_unverified_policy_does_not_advertise_a_pass_it_never_made(client):
    """The chip defaulted to 1. A deterministic parse makes none, so it was
    printing a verification pass that had not happened."""
    import app as nexora
    signup(client, "chip@carleton.ca")
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="chip@carleton.ca").first()
        analysis = nexora._record_analysis_provenance(dict(BASE), True, True)
        analysis["confirmed"] = False
        _profile(nexora, user.id, analysis)

    body = client.get("/course/SYSC2004?tab=grades").get_data(as_text=True)
    assert "Verification passes" not in body
