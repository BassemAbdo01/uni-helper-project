"""Which component a grade item's NAME says it belongs to.

Every case here came off one shadow run against real courses, where the
figures were right and the mapping was not: an outline stating a Midterm, a
Final Exam, labs or assignments, beside a grade book publishing the same
assessments under names three characters different. Each one was reported as
"not covered by the outline", which is Nexora declining to count a mark the
student earned -- the safe direction, and still wrong.

The three rules, and the shape that forced each:

  * `FinalExam` is `Final Exam`                       -- the case boundary
  * `Midterm_Total` is the `Midterm`                  -- a roll-up's own word
  * `Lab 1 Assignment` is one of the `Lab Reports`    -- a numbered instance

And the rule under all three, which is why the numbered-instance test keys on
the NUMBER: `Lab Introduction Quiz` must stay uncovered. It begins with the
same word, carries a word after it, and is not a lab -- so a prefix test alone
cannot separate them, and getting it wrong is the "Labs 16/16" bug, where a
quiz answered a lab component for a student with no lab marks at all.

Every expectation below is a RELATIONSHIP between a name and a component, not
a number anybody wrote down.
"""
from tests.gradecases import category, definition, scheme, value


def _final(weight, name="Final Exam"):
    return {"name": name, "weight": weight, "category": "exam"}


CASES = [

    # ----------------------------------------------------------------- N1
    {
        "slug": "a_case_boundary_is_a_word_boundary",
        "title": "MATH1104F: FinalExam against an outline stating Final Exam",
        "course": "NAME1001A",
        "analysis": scheme([{"name": "Assignments", "weight": 30,
                             "category": "assignment"}, _final(70)]),
        # No categories at all, deliberately. A category called "Final" would
        # match "Final Exam" on its own and the case would pass with the case
        # boundary ignored -- which is exactly what the first version of this
        # fixture did, and a case that passes either way pins nothing.
        "definitions": [
            definition(1, "Assignment 1", category=0, weight=None, max_points=20.0),
            definition(2, "Assignment 2", category=0, weight=None, max_points=20.0),
            # As the grade book types it. The underscore came out for free; the
            # capital did not, so this matched nothing and the outline's own
            # final exam was reported as missing from the scheme.
            definition(9, "FinalExam", category=0, weight=None, max_points=100.0),
        ],
        "values": [value(1, 18.0, 20.0), value(2, 16.0, 20.0),
                   value(9, 71.0, 100.0)],
        # (90 + 80) / 2 = 85 on the assignments, 71 on the final.
        "expect": {
            "components": {"Assignments": {"percent": 85.0, "pending": False},
                           "Final Exam": {"percent": 71.0, "pending": False}},
            "uncovered_items": [],
        },
    },

    # ----------------------------------------------------------------- N2
    {
        "slug": "a_roll_up_names_the_assessment_not_a_component",
        "title": "SYSC2310: Midterm_Total, with no category to lean on",
        "course": "NAME1002A",
        "analysis": scheme([{"name": "Midterm Exam", "weight": 40,
                             "category": "exam"}, _final(60)]),
        "definitions": [
            # No category weight anywhere, which is what makes this the hard
            # case: the category tier cannot answer it, so the NAME has to.
            definition(1, "Mid_MCQ", category=0, weight=None, max_points=25.0),
            definition(2, "Mid_Last_Question", category=0, weight=None,
                       max_points=35.0),
            definition(3, "Midterm_Total", category=0, weight=None, max_points=60.0),
            definition(9, "Final Exam", category=0, weight=None, max_points=100.0),
        ],
        "values": [value(1, 25.0, 25.0), value(2, 23.0, 35.0),
                   value(3, 48.0, 60.0)],
        # The roll-up is 48/60 = 80. Its two parts are left for the model tier
        # to offer -- a string rule cannot know that "Mid" abbreviates
        # "Midterm" without also reaching things it must not reach.
        "expect": {
            "components": {"Midterm Exam": {"percent": 80.0, "pending": False},
                           "Final Exam": {"percent": None, "pending": True}},
            "uncovered_items": ["Mid_Last_Question", "Mid_MCQ"],
        },
    },

    # ----------------------------------------------------------------- N3
    {
        "slug": "a_numbered_instance_joins_its_family",
        "title": "BIOL1103: Lab N Assignment under Lab Reports, and the quizzes "
                 "that are not labs",
        "course": "NAME1003A",
        "analysis": scheme([{"name": "Lab Reports", "weight": 40, "category": "lab"},
                            _final(60)]),
        "definitions": [
            definition(1, "Lab 1 Assignment", category=1, weight=25, max_points=20.0),
            definition(2, "Lab 2 Assignment", category=1, weight=25, max_points=20.0),
            # The two that begin with the same word and are not labs. Neither
            # carries a number, which is the whole discriminator.
            definition(5, "Lab Introduction Quiz", category=0, weight=None,
                       max_points=5.0),
            definition(6, "Lab Plagiarism Quiz", category=0, weight=None,
                       max_points=5.0),
            definition(9, "Final Exam", category=2, weight=100, max_points=100.0),
        ],
        "values": [value(1, 18.0, 20.0), value(2, 15.0, 20.0),
                   value(5, 5.0, 5.0), value(6, 4.0, 5.0)],
        # (90 + 75) / 2 = 82.5, and the two quizzes stay out of it -- counting
        # them would invent a scheme, and both are perfect marks that would
        # flatter the component they do not belong to.
        "expect": {
            "components": {"Lab Reports": {"percent": 82.5, "pending": False,
                                           "based_on": 2, "of": 2},
                           "Final Exam": {"percent": None, "pending": True}},
            "uncovered_items": ["Lab Introduction Quiz", "Lab Plagiarism Quiz"],
        },
    },

    # ----------------------------------------------------------------- N4
    {
        "slug": "an_outline_names_the_group_more_fully",
        "title": "ECOR1034B: Assignment N under Mastering Engineering Assignments",
        "course": "NAME1004A",
        "analysis": scheme([{"name": "Mastering Engineering Assignments",
                             "weight": 25, "category": "assignment"},
                            _final(75)]),
        "definitions": [
            definition(1, "Assignment 1", category=1, weight=33, max_points=10.0),
            definition(2, "Assignment 2", category=1, weight=33, max_points=10.0),
            # A bracketed aside, and a number inside it. The FIRST number is
            # what names the series, or this would be the second midterm.
            definition(3, "Assignment 6 (Midterm 2 Practice)", category=1,
                       weight=34, max_points=10.0),
            # Not an assignment: no number, and a student would not call an
            # orientation page part of their grade.
            definition(7, "Introduction to Mastering Engineering (Bonus)",
                       category=0, weight=None, max_points=1.0),
            definition(9, "Final Exam", category=2, weight=100, max_points=100.0),
        ],
        "values": [value(1, 10.0, 10.0), value(2, 8.0, 10.0), value(3, 9.0, 10.0),
                   value(7, 1.0, 1.0)],
        # (100 + 80 + 90) / 3 = 90.
        "expect": {
            "components": {"Mastering Engineering Assignments":
                           {"percent": 90.0, "pending": False, "based_on": 3,
                            "of": 3},
                           "Final Exam": {"percent": None, "pending": True}},
            "uncovered_items": ["Introduction to Mastering Engineering (Bonus)"],
        },
    },

    # ----------------------------------------------------------------- N5
    {
        "slug": "a_number_in_front_still_changes_the_assessment",
        "title": "A Pre-lab Quizzes component beside Lab N Assignment",
        "course": "NAME1005A",
        "analysis": scheme([{"name": "Pre-lab Quizzes", "weight": 10,
                             "category": "quiz"},
                            {"name": "Lab Reports", "weight": 30, "category": "lab"},
                            _final(60)]),
        "definitions": [
            # "Lab 1 Assignment" reaches no component by name, so the family
            # tier decides it -- and its head, "lab", sits INSIDE "pre lab
            # quizzes" as well as at the front of "lab reports". The longer
            # component name is tried first, so a run-anywhere test files
            # every lab under the quizzes.
            definition(1, "Lab 1 Assignment", category=0, weight=None,
                       max_points=20.0),
            definition(2, "Lab 2 Assignment", category=0, weight=None,
                       max_points=20.0),
            definition(3, "Pre-lab Quiz 1", category=0, weight=None, max_points=5.0),
            definition(9, "Final Exam", category=0, weight=None, max_points=100.0),
        ],
        "values": [value(1, 20.0, 20.0), value(2, 20.0, 20.0),
                   value(3, 1.0, 5.0)],
        # The labs are perfect and the pre-lab quiz is 20%, so getting this
        # wrong swaps a 100 for a 20 on both components at once -- the
        # reported "Labs 16/16" bug facing either way.
        "expect": {
            "components": {"Lab Reports": {"percent": 100.0, "pending": False,
                                           "based_on": 2, "of": 2},
                           "Pre-lab Quizzes": {"percent": 20.0, "pending": False,
                                               "based_on": 1, "of": 1},
                           "Final Exam": {"percent": None, "pending": True}},
            "uncovered_items": [],
        },
    },

    # ----------------------------------------------------------------- N6
    {
        "slug": "genuinely_unrelated_items_stay_flagged",
        "title": "Safety training, integrity quizzes and attendance",
        "course": "NAME1006A",
        "analysis": scheme([{"name": "Assignments", "weight": 40,
                             "category": "assignment"}, _final(60)]),
        "definitions": [
            definition(1, "Assignment 1", category=1, weight=100, max_points=10.0),
            definition(4, "FED Student Health and Safety Awareness Training Quiz",
                       category=0, weight=None, max_points=1.0),
            definition(5, "Course Outline & Integrity Quiz", category=0,
                       weight=None, max_points=2.0),
            definition(6, "Tutorial Attendance", category=0, weight=None,
                       max_points=12.0),
            definition(7, "Pre-course Quiz_2026", category=0, weight=None,
                       max_points=5.0),
            definition(9, "Final Exam", category=2, weight=100, max_points=100.0),
        ],
        "values": [value(1, 9.0, 10.0), value(4, 1.0, 1.0), value(5, 2.0, 2.0),
                   value(6, 11.0, 12.0), value(7, 5.0, 5.0)],
        # Four perfect or near-perfect marks that are not part of the grade.
        # Counting any of them is how a scheme totals 105 instead of 100.
        "expect": {
            "components": {"Assignments": {"percent": 90.0, "pending": False}},
            "uncovered_items": ["Course Outline & Integrity Quiz",
                                "FED Student Health and Safety Awareness Training Quiz",
                                "Pre-course Quiz_2026", "Tutorial Attendance"],
        },
    },

    # ----------------------------------------------------------------- N7
    {
        "slug": "a_numbered_item_goes_to_its_own_numbered_component",
        "title": "MATH1005B: Test 1, 2 and 3 all filed under Test 1",
        "course": "NAME1007A",
        # Reported from a production --plan run. `_stem_tail` strips the
        # number on purpose, so that "Unit 2 Test" can find "Unit tests" --
        # and the cost is that all three of these stemmed to the identical
        # `test out of` and `_stems_match` answered every one of them with
        # the first component in the list. Two of these marks belonged to a
        # different assessment, and the three carry DIFFERENT maxima, so the
        # wrong one is not even arithmetically harmless.
        "analysis": scheme([{"name": "Test 1", "weight": 25, "category": "exam"},
                            {"name": "Test 2", "weight": 25, "category": "exam"},
                            {"name": "Test 3", "weight": 20, "category": "exam"},
                            _final(30)]),
        "definitions": [
            # "(out of N)" is how this grade book prices them. It has to come
            # off before the stem is built, and the item's OWN number must
            # survive -- the two halves of the same rule.
            definition(1, "Test 1 (out of 30)", category=0, weight=None,
                       max_points=30.0),
            definition(2, "Test 2 (out of 30)", category=0, weight=None,
                       max_points=30.0),
            definition(3, "Test 3 (out of 25)", category=0, weight=None,
                       max_points=25.0),
            definition(9, "Final Exam", category=0, weight=None, max_points=100.0),
        ],
        # Deliberately far apart, so filing one under another is visible in
        # the percentage rather than only in the mapping.
        "values": [value(1, 27.0, 30.0), value(2, 15.0, 30.0),
                   value(3, 5.0, 25.0)],
        "expect": {
            "components": {"Test 1": {"percent": 90.0, "pending": False,
                                      "based_on": 1, "of": 1},
                           "Test 2": {"percent": 50.0, "pending": False,
                                      "based_on": 1, "of": 1},
                           "Test 3": {"percent": 20.0, "pending": False,
                                      "based_on": 1, "of": 1},
                           "Final Exam": {"percent": None, "pending": True}},
            "uncovered_items": [],
        },
    },

    # ----------------------------------------------------------------- N8
    {
        "slug": "one_digit_and_two_digits_are_different_assessments",
        "title": "Lab 1 is not Lab 10, and Assignment 1 is not Assignment 12",
        "course": "NAME1008A",
        # The family tier had this too: `_assessment_stem("Lab 10")` is "lab",
        # so a numbered item reached a numbered component as though it were a
        # group. The longest component name is tried first, which is what
        # makes it land on the two-digit one -- "Lab 10" is longer than
        # "Lab 1", so EVERY lab was filed under Lab 10.
        "analysis": scheme([{"name": "Lab 1", "weight": 10, "category": "lab"},
                            {"name": "Lab 10", "weight": 10, "category": "lab"},
                            {"name": "Assignment 1", "weight": 15,
                             "category": "assignment"},
                            {"name": "Assignment 12", "weight": 15,
                             "category": "assignment"},
                            _final(50)]),
        "definitions": [
            definition(1, "Lab 1", category=0, weight=None, max_points=20.0),
            definition(2, "Lab 10", category=0, weight=None, max_points=20.0),
            definition(3, "Assignment 1", category=0, weight=None, max_points=40.0),
            definition(4, "Assignment 12", category=0, weight=None, max_points=40.0),
            definition(9, "Final Exam", category=0, weight=None, max_points=100.0),
        ],
        "values": [value(1, 20.0, 20.0), value(2, 10.0, 20.0),
                   value(3, 36.0, 40.0), value(4, 12.0, 40.0)],
        "expect": {
            "components": {"Lab 1": {"percent": 100.0, "pending": False},
                           "Lab 10": {"percent": 50.0, "pending": False},
                           "Assignment 1": {"percent": 90.0, "pending": False},
                           "Assignment 12": {"percent": 30.0, "pending": False},
                           "Final Exam": {"percent": None, "pending": True}},
            "uncovered_items": [],
        },
    },

    # ----------------------------------------------------------------- N9
    {
        "slug": "an_unnumbered_item_never_picks_a_numbered_component",
        "title": "A bare Midterm against a scheme holding Midterm 1 and 2",
        "course": "NAME1009A",
        # The direction that cannot be answered. A bare "Midterm" could be
        # either of them, and picking one files a real mark under an
        # assessment the student did not sit. So it stays uncovered and is
        # listed -- `_evaluate_pass_rules`' rule, where "cannot say" and "no"
        # must not share an answer.
        "analysis": scheme([{"name": "Midterm 1", "weight": 20, "category": "exam"},
                            {"name": "Midterm 2", "weight": 20, "category": "exam"},
                            _final(60)]),
        "definitions": [
            definition(1, "Midterm 1", category=0, weight=None, max_points=50.0),
            definition(2, "Midterm", category=0, weight=None, max_points=50.0),
            definition(9, "Final Exam", category=0, weight=None, max_points=100.0),
        ],
        "values": [value(1, 45.0, 50.0), value(2, 20.0, 50.0)],
        "expect": {
            "components": {"Midterm 1": {"percent": 90.0, "pending": False,
                                         "based_on": 1, "of": 1},
                           "Midterm 2": {"percent": None, "pending": True},
                           "Final Exam": {"percent": None, "pending": True}},
            "uncovered_items": ["Midterm"],
        },
    },

    # ---------------------------------------------------------------- N10
    {
        "slug": "a_group_component_still_takes_every_instance",
        "title": "Tests 1-4 under a component called Best 3 of 4 Tests",
        "course": "NAME1010A",
        # The counter-case, and the one that makes N7 and N8 safe to ship. A
        # component whose numbers describe a RULE is not a numbered instance:
        # reading the "4" as an index would stop every test but the fourth
        # reaching it, which is a scheme that silently never applies -- the
        # `multi_option_eligibility` failure by another road. Two numbers is
        # the signal, and a trailing one is not enough on its own, since
        # "Best 3 of 4" ends in a number too.
        #
        # Two things this case is NOT claiming. A bare "Best 3 of 4" names no
        # assessment at all, and no string rule connects it to a test -- that
        # is what `selection_rules` and `source_group` are for, and it has
        # never matched by name. And the figure below averages all FOUR,
        # because which three count is the scheme's own rule and not the name
        # matcher's business.
        "analysis": scheme([{"name": "Best 3 of 4 Tests", "weight": 40,
                             "category": "exam"}, _final(60)]),
        "definitions": [
            definition(1, "Test 1", category=0, weight=None, max_points=10.0),
            definition(2, "Test 2", category=0, weight=None, max_points=10.0),
            definition(3, "Test 3", category=0, weight=None, max_points=10.0),
            definition(4, "Test 4", category=0, weight=None, max_points=10.0),
            definition(9, "Final Exam", category=0, weight=None, max_points=100.0),
        ],
        "values": [value(1, 10.0, 10.0), value(2, 8.0, 10.0),
                   value(3, 6.0, 10.0), value(4, 4.0, 10.0)],
        # An unweighted average of the percentages, which is what separate
        # instances get: (100 + 80 + 60 + 40) / 4.
        "expect": {
            "components": {"Best 3 of 4 Tests": {"percent": 70.0, "pending": False,
                                                 "based_on": 4, "of": 4},
                           "Final Exam": {"percent": None, "pending": True}},
            "uncovered_items": [],
        },
    },

    # ---------------------------------------------------------------- N11
    {
        "slug": "an_abbreviation_is_the_same_word_as_its_expansion",
        "title": "BIOL1103: Lab N Assignment under a component called Laboratory",
        "course": "NAME1011A",
        # Reported from production. The grade book writes "Lab", the outline
        # writes "Laboratory", and no tier could see that those are one word:
        # the item stem is `lab assignment`, the component's is `laboratory`,
        # and `_stems_match` tests token boundaries rather than characters --
        # correctly, since that is what stops a Pre-Lab Quiz answering a lab
        # requirement. So four real marks were left out of a component worth
        # 40% of the course, and nothing said so.
        #
        # No categories, deliberately: a category called "Laboratory" matches
        # the component outright and the case would pass with the rule
        # removed, which is the trap two of these fixtures already fell into.
        "analysis": scheme([{"name": "Laboratory", "weight": 40,
                             "category": "lab"}, _final(60)]),
        "definitions": [
            definition(1, "Lab 1 Assignment", category=0, weight=None, max_points=10.0),
            definition(2, "Lab 2 Assignment", category=0, weight=None, max_points=10.0),
            definition(3, "Lab 3 Assignment", category=0, weight=None, max_points=10.0),
            # The counter-case, and what makes the rule safe to ship: the
            # pairs are a closed LIST, not a prefix rule. "lab" is a prefix of
            # "labelling" too, and a prefix rule would file this under the
            # laboratory component -- the "Labs 16/16" bug, which is what
            # `_stems_match`'s token boundaries exist to prevent.
            definition(4, "Labelling Exercise", category=0, weight=None, max_points=10.0),
            definition(9, "Final Exam", category=0, weight=None, max_points=100.0),
        ],
        "values": [value(1, 10.0, 10.0), value(2, 8.0, 10.0), value(3, 6.0, 10.0),
                   value(4, 5.0, 10.0)],
        # (100 + 80 + 60) / 3 -- separate instances average their
        # percentages, and the labelling exercise is not one of them.
        "expect": {
            "components": {"Laboratory": {"percent": 80.0, "pending": False,
                                          "based_on": 3, "of": 3},
                           "Final Exam": {"percent": None, "pending": True}},
            "uncovered_items": ["Labelling Exercise"],
        },
    },
    {
        "slug": "an_integrity_task_is_not_one_of_the_assignments",
        "title": "An academic-integrity declaration against an Assignments "
                 "component",
        "course": "NAME1012A",
        # The other direction of the `Pre-Lab Quiz` rule, and the shape a real
        # biology gradebook publishes: an integrity or plagiarism declaration
        # the student has to complete, published under the name of the thing
        # the outline actually prices. `_stems_match` refuses it because the
        # test is a PREFIX on a token boundary and never containment --
        # "assignment" sits inside "academic integrity assignment", and the
        # words in FRONT of it are what the assessment IS.
        #
        # The teeth: this case went red with containment in place of
        # `_stems_match`, which is `GRADE_RULES=legacy`'s rule and was the
        # shipped one. The quiz row is the second half of the shape and
        # reaches no component under either rule -- it is here because a
        # declaration is usually published beside one, not to pin anything.
        #
        # Deliberately uncategorised. Where the gradebook itself files the
        # declaration inside the graded category, the category tier does count
        # it, and that is Brightspace's own statement about where it belongs;
        # only the student's yes or no can overrule that, which is why no word
        # list for "integrity" exists anywhere in `app.py` -- the one in
        # `scripts/audit_model_mappings.py` only ever reports. A model's SURE
        # answer cannot do it either: see `_outline_names_the_item`.
        "analysis": scheme([{"name": "Assignments", "weight": 30,
                             "category": "assignment"}, _final(70)]),
        "definitions": [
            definition(1, "Assignment 1", category=0, weight=None, max_points=10.0),
            definition(2, "Assignment 2", category=0, weight=None, max_points=10.0),
            definition(3, "Academic Integrity Assignment", category=0,
                       weight=None, max_points=10.0),
            definition(4, "Academic Integrity Quiz", category=0, weight=None,
                       max_points=10.0),
            definition(9, "Final Exam", category=0, weight=None, max_points=100.0),
        ],
        "values": [value(1, 9.0, 10.0), value(2, 7.0, 10.0),
                   value(3, 10.0, 10.0), value(4, 10.0, 10.0)],
        # (90 + 70) / 2. Counting the declaration is (90 + 70 + 100) / 3 =
        # 86.67 -- a student told they are six points better off than they are
        # because they agreed not to plagiarise.
        "expect": {
            "components": {"Assignments": {"percent": 80.0, "pending": False,
                                           "based_on": 2, "of": 2},
                           "Final Exam": {"percent": None, "pending": True}},
            "uncovered_items": ["Academic Integrity Assignment",
                                "Academic Integrity Quiz"],
        },
    },
]
