"""Must-pass rules, alternative schemes, and weights that do not total 100.

The rule every case here is about: **a requirement is answered only when the
answer is provable.** `passed` is True when the requirement cannot fail
whatever happens to the marks still outstanding, False when it cannot be met,
and None the rest of the time -- which is most of a term.

Scoring an unanswerable requirement as satisfied is the worse direction of the
same mistake as scoring it as failed. A student told they have met a
requirement they have not started will stop working on it.
"""
from tests.gradecases import category, definition, scheme, value


def _labs_and_final(labs=30, final=70, rules=None, **extra):
    return scheme([{"name": "Labs", "weight": labs, "category": "lab"},
                   {"name": "Final Exam", "weight": final, "category": "exam"}],
                  pass_rules=rules or [], **extra)


LABS_RULE = {"type": "component_minimum", "component": "Labs",
             "minimum_percent": 50, "scope": "component",
             "message": "At least 50% on the labs is required to pass."}

FOUR_LABS = [definition(i, "Lab %d" % i, category=1, weight=7.5,
                        max_points=10.0) for i in range(1, 5)]
FINAL_DEF = definition(9, "Final Exam", category=2, weight=70, max_points=100.0)
LAB_CATS = [category(1, "Labs", 30), category(2, "Final Exam", 70)]


CASES = [

    {
        "slug": "a_rule_with_no_marks_is_not_yet_known",
        "title": "A labs requirement before a single lab has been marked",
        "course": "RULE1001A",
        "analysis": _labs_and_final(rules=[LABS_RULE]),
        "definitions": FOUR_LABS + [FINAL_DEF],
        "values": [],
        "categories": LAB_CATS,
        # Nothing is marked, so the labs could finish anywhere from 0 to 100.
        # "Not yet known" is the only honest answer, and it is not the same
        # fact as either a pass or a fail.
        "expect": {
            "pass_rules": {"At least 50% on the labs is required to pass.": None},
            "components": {"Labs": {"percent": None, "pending": True}},
            "official_grade": None, "official_status": "INCOMPLETE",
        },
    },
    {
        "slug": "a_rule_already_met_beyond_doubt_is_met",
        "title": "Three of four labs at full marks",
        "course": "RULE1002A",
        "analysis": _labs_and_final(rules=[LABS_RULE]),
        "definitions": FOUR_LABS + [FINAL_DEF],
        "values": [value(1, 10.0, 10.0), value(2, 10.0, 10.0), value(3, 10.0, 10.0)],
        "categories": LAB_CATS,
        # The worst the labs can finish at is 300/4 = 75%, so the 50% is
        # already beyond reach of the one lab still outstanding. Saying "not
        # yet known" here would be the opposite failure: a requirement the
        # arithmetic has settled, reported as open.
        "expect": {
            "pass_rules": {"At least 50% on the labs is required to pass.": True},
            "components": {"Labs": {"percent": 100.0, "based_on": 3, "of": 4}},
        },
    },
    {
        "slug": "a_rule_that_can_no_longer_be_met_fails",
        "title": "Three of four labs at 10%",
        "course": "RULE1003A",
        "analysis": _labs_and_final(rules=[LABS_RULE]),
        "definitions": FOUR_LABS + [FINAL_DEF],
        "values": [value(1, 1.0, 10.0), value(2, 1.0, 10.0), value(3, 1.0, 10.0)],
        "categories": LAB_CATS,
        # Full marks on the last lab finishes at (30 + 100) / 4 = 32.5%, so
        # the requirement cannot be met. That is a real answer and the student
        # is entitled to it now rather than in April.
        "expect": {
            "pass_rules": {"At least 50% on the labs is required to pass.": False},
            "components": {"Labs": {"percent": 10.0, "based_on": 3, "of": 4}},
        },
    },
    {
        "slug": "a_threshold_nexora_cannot_read_is_not_a_threshold_of_zero",
        "title": "A requirement whose minimum is missing from the analysis",
        "course": "RULE1004A",
        "analysis": _labs_and_final(rules=[{
            "type": "component_minimum", "component": "Labs",
            "scope": "component",
            "message": "A minimum on the labs is required to pass."}]),
        "definitions": FOUR_LABS + [FINAL_DEF],
        "values": [value(i, 10.0, 10.0) for i in range(1, 5)],
        "categories": LAB_CATS,
        # The outline states a minimum and the analysis did not capture the
        # number. Treating the absence as 0 makes the rule unfailable and
        # reports it SATISFIED -- a claim about a requirement nobody read.
        "expect": {
            "pass_rules": {"A minimum on the labs is required to pass.": None},
            "components": {"Labs": {"percent": 100.0}},
        },
    },
    {
        "slug": "a_rule_naming_nothing_in_the_scheme_is_never_enforced",
        "title": "A requirement about a component the scheme does not have",
        "course": "RULE1005A",
        "analysis": _labs_and_final(rules=[{
            "type": "component_minimum", "component": "Studio Portfolio",
            "minimum_percent": 60, "scope": "component",
            "message": "At least 60% on the studio portfolio is required."}]),
        "definitions": FOUR_LABS + [FINAL_DEF],
        "values": [value(i, 10.0, 10.0) for i in range(1, 5)],
        "categories": LAB_CATS,
        # Enforcing a rule Nexora could not bind can only ever fail a student
        # for a requirement nobody can evaluate.
        "expect": {
            "pass_rules": {
                "At least 60% on the studio portfolio is required.": None},
        },
    },
    {
        "slug": "a_group_requirement_waits_for_its_members",
        "title": "A combined midterm-and-final minimum with the final unsat",
        "course": "RULE1006A",
        "analysis": scheme(
            [{"name": "Midterm", "weight": 30, "category": "exam"},
             {"name": "Final Exam", "weight": 70, "category": "exam"}],
            pass_rules=[{
                "type": "group_minimum", "components": ["Midterm", "Final Exam"],
                "minimum_percent": 50, "scope": "group",
                "message": "At least 50% across the midterm and final is required."}]),
        "definitions": [
            definition(1, "Midterm", category=0, weight=30, max_points=50.0),
            definition(9, "Final Exam", category=0, weight=70, max_points=100.0),
        ],
        "values": [value(1, 40.0, 50.0)],
        "categories": [],
        # The midterm is 80% of 30 of the 100 the group covers, so the group
        # can finish anywhere from 24% to 94%. Neither answer is available.
        "expect": {
            "pass_rules": {
                "At least 50% across the midterm and final is required.": None},
            "components": {"Midterm": {"percent": 80.0},
                           "Final Exam": {"percent": None, "pending": True}},
        },
    },
    {
        "slug": "an_overall_minimum_is_not_answered_from_part_of_a_term",
        "title": "An overall pass mark with most of the course outstanding",
        "course": "RULE1007A",
        "analysis": scheme(
            [{"name": "Quiz", "weight": 10, "category": "quiz"},
             {"name": "Final Exam", "weight": 90, "category": "exam"}],
            pass_rules=[{"type": "overall_minimum", "minimum_percent": 50,
                         "message": "At least 50% overall is required to pass."}]),
        "definitions": [
            definition(1, "Quiz", category=0, weight=10, max_points=10.0),
            definition(9, "Final Exam", category=0, weight=90, max_points=100.0),
        ],
        "values": [value(1, 10.0, 10.0)],
        "categories": [],
        # 10 points earned out of a possible 100: the course can still finish
        # anywhere from 10 to 100.
        "expect": {
            "pass_rules": {"At least 50% overall is required to pass.": None},
            "official_grade": None, "official_status": "INCOMPLETE",
            "current_on_completed": 100.0, "completed_weight": 10.0,
        },
    },

    {
        "slug": "an_overall_minimum_can_be_settled_before_the_term_ends",
        "title": "An overall pass mark the student can no longer miss",
        "course": "RULE1007B",
        "analysis": scheme(
            [{"name": "Term Work", "weight": 60, "category": "assignment"},
             {"name": "Final Exam", "weight": 40, "category": "exam"}],
            pass_rules=[{"type": "overall_minimum", "minimum_percent": 50,
                         "message": "The total course grade must be 50% or higher."}]),
        "definitions": [
            definition(1, "Term Work", category=0, weight=60, max_points=50.0),
            definition(9, "Final Exam", category=0, weight=40, max_points=100.0),
        ],
        "values": [value(1, 50.0, 50.0)],
        "categories": [],
        # 60 of the course's 100 points are already earned, so a zero on the
        # final still finishes at 60. The requirement CANNOT fail, which is a
        # different fact from "nobody has looked" -- and this is the pair for
        # `an_overall_minimum_is_not_answered_from_part_of_a_term` above,
        # where the same rule with the same engine stays None because the
        # floor is 10. Without both, "True" could be read as a rule with no
        # data in it being reported satisfied, which is the worst thing this
        # engine can do to someone.
        "expect": {
            "pass_rules": {"The total course grade must be 50% or higher.": True},
            "official_grade": None, "official_status": "INCOMPLETE",
            "completed_weight": 60.0,
        },
    },

    # ------------------------------------------------------- several schemes
    {
        "slug": "two_schemes_both_complete_and_the_better_one_wins",
        "title": "A midterm-weighting choice, with everything marked",
        "course": "RULE1008A",
        "analysis": scheme(
            [{"name": "Midterm", "weight": 40, "category": "exam"},
             {"name": "Final Exam", "weight": 60, "category": "exam"}],
            grading_options=[
                {"option_name": "Midterm 40% and final 60%",
                 "components": [{"name": "Midterm", "weight": 40},
                                {"name": "Final Exam", "weight": 60}]},
                {"option_name": "Midterm 20% and final 80%",
                 "components": [{"name": "Midterm", "weight": 20},
                                {"name": "Final Exam", "weight": 80}]},
            ]),
        "definitions": [
            definition(1, "Midterm", category=0, weight=40, max_points=50.0),
            definition(9, "Final Exam", category=0, weight=60, max_points=100.0),
        ],
        "values": [value(1, 45.0, 50.0), value(9, 70.0, 100.0)],
        "categories": [],
        # 90% and 70%: 36 + 42 = 78 under the first, 18 + 56 = 74 under the
        # second. The official grade is the better of the two.
        "expect": {
            "scheme_standings": {"Midterm 40% and final 60%": 78.0,
                                 "Midterm 20% and final 80%": 74.0},
            "official_grade": 78.0,
        },
    },
    {
        "slug": "two_schemes_report_their_own_standing_while_incomplete",
        "title": "Both schemes open, neither settled",
        "course": "RULE1009A",
        "analysis": scheme(
            [{"name": "Midterm", "weight": 40, "category": "exam"},
             {"name": "Final Exam", "weight": 60, "category": "exam"}],
            grading_options=[
                {"option_name": "Midterm 40% and final 60%",
                 "components": [{"name": "Midterm", "weight": 40},
                                {"name": "Final Exam", "weight": 60}]},
                {"option_name": "Midterm 20% and final 80%",
                 "components": [{"name": "Midterm", "weight": 20},
                                {"name": "Final Exam", "weight": 80}]},
            ]),
        "definitions": [
            definition(1, "Midterm", category=0, weight=40, max_points=50.0),
            definition(9, "Final Exam", category=0, weight=60, max_points=100.0),
        ],
        "values": [value(1, 45.0, 50.0)],
        "categories": [],
        # "The greater of the two" cannot be applied until the work is done, so
        # each scheme reports the standing of what HAS been marked -- 90% in
        # both, since the midterm is all either of them can see. A figure that
        # divided by the whole scheme would read 36 and 18 for a student on 90.
        "expect": {
            "scheme_standings": {"Midterm 40% and final 60%": 90.0,
                                 "Midterm 20% and final 80%": 90.0},
            "official_grade": None, "official_status": "INCOMPLETE",
        },
    },

    # ------------------------------------------------------------- the total
    {
        "slug": "weights_that_do_not_sum_to_one_hundred",
        "title": "A scheme totalling 90, with both components marked",
        "course": "RULE1010A",
        "analysis": scheme([{"name": "Midterm", "weight": 30, "category": "exam"},
                            {"name": "Final Exam", "weight": 60,
                             "category": "exam"}]),
        "definitions": [
            definition(1, "Midterm", category=0, weight=30, max_points=100.0),
            definition(9, "Final Exam", category=0, weight=60, max_points=100.0),
        ],
        "values": [value(1, 75.0, 100.0), value(9, 85.0, 100.0)],
        "categories": [],
        # 22.5 + 51 = 73.5 points out of the 90 the scheme actually states.
        # Dividing by 100 would report 73.5 for a student on 81.67, which is a
        # whole letter grade, and the scheme not adding up is the student's to
        # know about rather than Nexora's to paper over.
        "expect": {
            "official_grade": 81.67,
            "completed_weight": 90.0, "remaining_weight": 0.0,
            "current_on_completed": 81.67,
        },
    },
]
