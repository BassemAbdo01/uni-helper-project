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

def test_a_deterministic_policy_does_not_advertise_ai_verification(client):
    """The reported defect, end to end."""
    import app as nexora
    signup(client, "det@carleton.ca")
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="det@carleton.ca").first()
        analysis = dict(BASE)
        analysis.update(nexora._record_analysis_provenance(dict(BASE), True, True))
        _profile(nexora, user.id, analysis)

    body = client.get("/course/SYSC2004?tab=grades").get_data(as_text=True)
    assert AI_CLAIM not in body
    assert "No AI model was involved" in body


def test_a_pipeline_policy_still_says_what_it_did(client):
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
    assert AI_CLAIM in body


def test_an_analysis_saved_before_this_existed_claims_nothing(client):
    """Every policy already in the database has no provenance recorded. The
    template's default has to be true of all of them, which means it can
    describe no process at all."""
    import app as nexora
    signup(client, "old@carleton.ca")
    with nexora.app.app_context():
        user = nexora.User.query.filter_by(email="old@carleton.ca").first()
        _profile(nexora, user.id, dict(BASE))     # no notice, no verification

    body = client.get("/course/SYSC2004?tab=grades").get_data(as_text=True)
    assert AI_CLAIM not in body
    assert "fact extraction" not in body
    assert "Review every component and rule" in body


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
