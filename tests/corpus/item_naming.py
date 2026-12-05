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
]
