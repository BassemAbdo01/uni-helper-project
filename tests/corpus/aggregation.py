"""How several gradebook items become one component's figure.

Three rules, and the whole file is about choosing between them:

  * separate instances carrying equal weight AVERAGE their percentages --
    summing points makes a lab out of 50 count five times a lab out of 10
  * parts of ONE assessment that also has a total use the TOTAL, and never
    add the parts to it
  * a drop-lowest or best-of rule waits until every instance is marked

and one rule underneath all of them: an item the LMS publishes with no grade
released is PENDING, not a zero.
"""
from tests.gradecases import category, definition, scheme, value

FINAL_ONLY = {"name": "Final Exam", "weight": 0, "category": "exam"}


def _final(weight):
    return {"name": "Final Exam", "weight": weight, "category": "exam"}


CASES = [

    # ------------------------------------------------------------------ R2a
    {
        "slug": "equal_weight_instances_average_percentages",
        "title": "Three quizzes out of 10, 20 and 50 -- percentages, not points",
        "course": "AGGR1001A",
        "analysis": scheme([{"name": "Quizzes", "weight": 20, "category": "quiz"},
                            _final(80)]),
        "definitions": [
            definition(1, "Quiz 1", category=1, weight=6.67, max_points=10.0),
            definition(2, "Quiz 2", category=1, weight=6.67, max_points=20.0),
            definition(3, "Quiz 3", category=1, weight=6.66, max_points=50.0),
            definition(9, "Final Exam", category=2, weight=80, max_points=100.0),
        ],
        "values": [value(1, 8.0, 10.0), value(2, 10.0, 20.0), value(3, 50.0, 50.0)],
        "categories": [category(1, "Quizzes", 20), category(2, "Final Exam", 80)],
        # (80 + 50 + 100) / 3 = 76.6667.  Summing points is 68/80 = 85.0, which
        # is the same three marks weighted by how big each quiz happened to be.
        "expect": {
            "components": {
                "Quizzes": {"percent": 76.67, "pending": False, "based_on": 3, "of": 3},
                "Final Exam": {"percent": None, "pending": True},
            },
            "current_on_completed": 76.67,
            "completed_weight": 20.0, "remaining_weight": 80.0,
            "official_grade": None, "official_status": "INCOMPLETE",
            # (50 - 15.3333) / 80 x 100
            "required_final": 43.33,
            "max_with_perfect_final": 95.33,
            "uncovered_items": [],
        },
    },

    # ------------------------------------------------------------------ R2b
    {
        "slug": "parts_and_a_total_use_the_total",
        "title": "A midterm published as two parts and a total",
        "course": "AGGR1002A",
        "analysis": scheme([{"name": "Midterm", "weight": 30, "category": "exam"},
                            _final(70)]),
        "definitions": [
            definition(1, "Midterm Part A", category=1, weight=0, max_points=25.0),
            definition(2, "Midterm Part B", category=1, weight=0, max_points=35.0),
            definition(3, "Midterm Total", category=1, weight=None, max_points=60.0),
            definition(9, "Final Exam", category=2, weight=70, max_points=100.0),
        ],
        "values": [value(1, 25.0, 25.0), value(2, 23.0, 35.0), value(3, 48.0, 60.0)],
        "categories": [category(1, "Midterm", 30), category(2, "Final Exam", 70)],
        # The total is 48/60 = 80.0. Averaging the three percentages gives
        # 81.90 -- the student's part A counted twice, once on its own and
        # once inside the total.
        "expect": {
            "components": {
                "Midterm": {"percent": 80.0, "pending": False},
                "Final Exam": {"percent": None, "pending": True},
            },
            "current_on_completed": 80.0,
            "completed_weight": 30.0, "remaining_weight": 70.0,
            "required_final": 37.14, "max_with_perfect_final": 94.0,
        },
    },
    {
        "slug": "a_total_stands_while_a_part_is_unmarked",
        "title": "The total is marked and one part is not",
        "course": "AGGR1003A",
        "analysis": scheme([{"name": "Midterm", "weight": 30, "category": "exam"},
                            _final(70)]),
        "definitions": [
            definition(1, "Midterm Part A", category=1, weight=0, max_points=25.0),
            definition(2, "Midterm Part B", category=1, weight=0, max_points=35.0),
            definition(3, "Midterm Total", category=1, weight=None, max_points=60.0),
            definition(9, "Final Exam", category=2, weight=70, max_points=100.0),
        ],
        # Part B has no grade released. The TOTAL does, and it is the answer:
        # reading the parts leaves a 100% midterm from part A alone.
        "values": [value(1, 25.0, 25.0), value(2, 0.0, 35.0, displayed=""),
                   value(3, 48.0, 60.0)],
        "categories": [category(1, "Midterm", 30), category(2, "Final Exam", 70)],
        "expect": {
            "components": {"Midterm": {"percent": 80.0, "pending": False}},
            "current_on_completed": 80.0,
        },
    },
    {
        "slug": "three_instances_that_only_look_like_a_total",
        "title": "Quizzes out of 10, 20 and 30 -- the 30 is not their total",
        "course": "AGGR1013A",
        "analysis": scheme([{"name": "Quizzes", "weight": 20, "category": "quiz"},
                            _final(80)]),
        # 10 + 20 = 30, so the largest item is arithmetically indistinguishable
        # from the total of the other two. It is not one: all three are priced
        # by the gradebook as instances, which a part of one assessment never
        # is. Reading it as a total silently deletes two real marks and reports
        # the third as the component.
        "definitions": [
            definition(1, "Quiz 1", category=1, weight=6.67, max_points=10.0),
            definition(2, "Quiz 2", category=1, weight=6.67, max_points=20.0),
            definition(3, "Quiz 3", category=1, weight=6.66, max_points=30.0),
            definition(9, "Final Exam", category=2, weight=80, max_points=100.0),
        ],
        "values": [value(1, 8.0, 10.0), value(2, 15.0, 20.0), value(3, 27.0, 30.0)],
        "categories": [category(1, "Quizzes", 20), category(2, "Final Exam", 80)],
        # (80 + 75 + 90) / 3 = 81.67, on three marks. Treating Quiz 3 as the
        # total reports 90.0 on one, and says so: `of` would be 1.
        "expect": {
            "components": {
                "Quizzes": {"percent": 81.67, "pending": False,
                            "based_on": 3, "of": 3, "total_name": ""},
                "Final Exam": {"percent": None, "pending": True},
            },
            "current_on_completed": 81.67,
            "completed_weight": 20.0, "remaining_weight": 80.0,
            "official_grade": None, "official_status": "INCOMPLETE",
            # (50 - 16.3333) / 80 x 100
            "required_final": 42.08,
            "max_with_perfect_final": 96.33,
            "uncovered_items": [],
        },
    },
    {
        "slug": "priced_instances_are_never_read_as_a_total",
        "title": "Three quizzes whose marks AND maxima add up by coincidence",
        "course": "AGGR1014A",
        "analysis": scheme([{"name": "Quizzes", "weight": 20, "category": "quiz"},
                            _final(80)]),
        # The sharp version of the case above. Here the arithmetic agrees
        # twice over -- 10 + 20 = 30 and 8 + 15 = 23 -- so the corroboration
        # test cannot tell these three apart from a midterm published as two
        # parts and a total. The one thing that still can is that the
        # gradebook PRICES all three: a part of one assessment is weighted 0
        # or null, because the total is what carries the category's weight.
        "definitions": [
            definition(1, "Quiz 1", category=1, weight=6.67, max_points=10.0),
            definition(2, "Quiz 2", category=1, weight=6.67, max_points=20.0),
            definition(3, "Quiz 3", category=1, weight=6.66, max_points=30.0),
            definition(9, "Final Exam", category=2, weight=80, max_points=100.0),
        ],
        "values": [value(1, 8.0, 10.0), value(2, 15.0, 20.0), value(3, 23.0, 30.0)],
        "categories": [category(1, "Quizzes", 20), category(2, "Final Exam", 80)],
        # (80 + 75 + 76.6667) / 3 = 77.22, on three marks. Read as a total it
        # is 23/30 = 76.67 on one, and two real quizzes stop counting.
        "expect": {
            "components": {
                "Quizzes": {"percent": 77.22, "pending": False,
                            "based_on": 3, "of": 3, "total_name": ""},
            },
            "current_on_completed": 77.22,
            "completed_weight": 20.0, "remaining_weight": 80.0,
            "uncovered_items": [],
        },
    },
    {
        "slug": "an_unpriced_category_is_not_read_as_parts_of_one",
        "title": "A points-based category whose maxima add up by coincidence",
        "course": "AGGR1015A",
        "analysis": scheme([{"name": "Labs", "weight": 30, "category": "lab"},
                            _final(70)]),
        # A gradebook priced in POINTS states no percentage at all, so every
        # item here is weighted null -- and the weight test above cannot
        # separate them from a total and its parts. The maxima still add up
        # (25 + 35 = 60), which is the only shape the sum test looks for. What
        # settles it is that the marks do NOT: 20 + 28 = 48, against 52 on the
        # item that would have to be their total. A real total agrees with its
        # own parts.
        "definitions": [
            definition(1, "Lab 1", category=1, weight=None, max_points=25.0),
            definition(2, "Lab 2", category=1, weight=None, max_points=35.0),
            definition(3, "Lab 3", category=1, weight=None, max_points=60.0),
            definition(9, "Final Exam", category=2, weight=70, max_points=100.0),
        ],
        "values": [value(1, 20.0, 25.0), value(2, 28.0, 35.0), value(3, 52.0, 60.0)],
        "categories": [category(1, "Labs", None), category(2, "Final Exam", 70)],
        # (80 + 80 + 86.6667) / 3 = 82.22, on three labs. Read as a total it
        # is 52/60 = 86.67 and two labs stop counting.
        "expect": {
            "components": {
                "Labs": {"percent": 82.22, "pending": False,
                         "based_on": 3, "of": 3, "total_name": ""},
            },
            "current_on_completed": 82.22,
            "completed_weight": 30.0, "remaining_weight": 70.0,
        },
    },

    # ------------------------------------------------------------------- R1
    {
        "slug": "a_zero_with_no_grade_released_is_pending",
        "title": "An unmarked assignment published as 0 / 20",
        "course": "AGGR1004A",
        "analysis": scheme([{"name": "Assignments", "weight": 50, "category": "assignment"},
                            _final(50)]),
        "definitions": [
            definition(1, "Assignment 1", category=1, weight=16.7, max_points=20.0),
            definition(2, "Assignment 2", category=1, weight=16.7, max_points=20.0),
            definition(3, "Assignment 3", category=1, weight=16.6, max_points=20.0),
            definition(9, "Final Exam", category=2, weight=50, max_points=100.0),
        ],
        "values": [value(1, 20.0, 20.0), value(2, 18.0, 20.0),
                   value(3, 0.0, 20.0, displayed="")],
        "categories": [category(1, "Assignments", 50), category(2, "Final Exam", 50)],
        # (100 + 90) / 2 = 95.0, said to be based on 2 of 3. Counting the
        # placeholder zero gives 63.33 for work nobody has marked.
        "expect": {
            "components": {
                "Assignments": {"percent": 95.0, "pending": False,
                                "based_on": 2, "of": 3},
            },
            "current_on_completed": 95.0,
        },
    },
    {
        "slug": "a_zero_the_instructor_entered_is_a_mark",
        "title": "A real zero, and it must still count",
        "course": "AGGR1005A",
        "analysis": scheme([{"name": "Assignments", "weight": 50, "category": "assignment"},
                            _final(50)]),
        "definitions": [
            definition(1, "Assignment 1", category=1, weight=16.7, max_points=20.0),
            definition(2, "Assignment 2", category=1, weight=16.7, max_points=20.0),
            definition(3, "Assignment 3", category=1, weight=16.6, max_points=20.0),
            definition(9, "Final Exam", category=2, weight=50, max_points=100.0),
        ],
        # The counter-case to the one above, and the more important of the two:
        # a zero the instructor actually released comes with a displayed grade,
        # and a student who missed an assignment must not be shown a figure
        # that quietly leaves it out.
        "values": [value(1, 20.0, 20.0), value(2, 18.0, 20.0),
                   value(3, 0.0, 20.0, displayed="0 / 20")],
        "categories": [category(1, "Assignments", 50), category(2, "Final Exam", 50)],
        "expect": {
            "components": {
                "Assignments": {"percent": 63.33, "pending": False,
                                "based_on": 3, "of": 3},
            },
            "current_on_completed": 63.33,
        },
    },

    # ------------------------------------------------------------------- R3
    {
        "slug": "drop_lowest_waits_for_every_instance",
        "title": "Five labs, one unmarked, nothing dropped yet",
        "course": "AGGR1006A",
        "analysis": scheme([{"name": "Labs", "weight": 40, "category": "lab"},
                            _final(60)]),
        "definitions": [definition(i, "Lab %d" % i, category=1, weight=8,
                                   max_points=10.0) for i in range(1, 6)]
                       + [definition(9, "Final Exam", category=2, weight=60,
                                     max_points=100.0)],
        "values": [value(1, 9.0, 10.0), value(2, 8.0, 10.0), value(3, 7.0, 10.0),
                   value(4, 6.0, 10.0), value(5, 0.0, 10.0, displayed="")],
        "categories": [category(1, "Labs", 40, drop=1),
                       category(2, "Final Exam", 60)],
        # (90 + 80 + 70 + 60) / 4 = 75.0. Dropping the lowest of the four that
        # have happened gives 80.0 for a mark the student has not earned.
        "expect": {
            "components": {"Labs": {"percent": 75.0, "based_on": 4, "of": 5}},
            "current_on_completed": 75.0,
        },
    },
    {
        "slug": "drop_lowest_applies_once_they_are_all_in",
        "title": "Five labs, all marked, the lowest comes off",
        "course": "AGGR1007A",
        "analysis": scheme([{"name": "Labs", "weight": 40, "category": "lab"},
                            _final(60)]),
        "definitions": [definition(i, "Lab %d" % i, category=1, weight=8,
                                   max_points=10.0) for i in range(1, 6)]
                       + [definition(9, "Final Exam", category=2, weight=60,
                                     max_points=100.0)],
        "values": [value(1, 9.0, 10.0), value(2, 8.0, 10.0), value(3, 7.0, 10.0),
                   value(4, 6.0, 10.0), value(5, 5.0, 10.0)],
        "categories": [category(1, "Labs", 40, drop=1),
                       category(2, "Final Exam", 60)],
        # Every lab is in, so the 50 comes off: (90 + 80 + 70 + 60) / 4 = 75.0.
        # Keeping it would be 70.0, and dropping nothing at the end understates
        # the grade just as surely as dropping early flatters it.
        #
        # `based_on` is how many marks are IN, not how many survived the drop --
        # the student has five and one of them came off, and saying "based on 4
        # of 5" would read as a lab still outstanding.
        "expect": {
            "components": {"Labs": {"percent": 75.0, "based_on": 5, "of": 5,
                                    "pending": False}},
            "current_on_completed": 75.0,
        },
    },

    # ------------------------------------------------------------------- R4
    {
        "slug": "bonus_adds_points_and_is_never_a_denominator",
        "title": "A 5% bonus on top of a scheme that totals 100",
        "course": "AGGR1008A",
        "analysis": scheme([{"name": "Tests", "weight": 100, "category": "test"},
                            {"name": "Participation Bonus", "weight": 5,
                             "category": "bonus"}]),
        "definitions": [
            definition(1, "Tests", category=0, weight=100, max_points=100.0),
            definition(2, "Participation Bonus", category=0, weight=5,
                       max_points=5.0, bonus=True),
        ],
        "values": [value(1, 80.0, 100.0), value(2, 4.0, 5.0)],
        "categories": [],
        # 80% x 100 = 80 points, plus 80% of the 5-point bonus = 4, so 84.
        # Dividing by 105 gives 80.0 and charges the student for a bonus they
        # earned.
        "expect": {
            "components": {
                "Tests": {"percent": 80.0},
                "Participation Bonus": {"percent": 80.0, "bonus": True},
            },
            "completed_weight": 100.0,
            "current_on_completed": 84.0,
            "official_grade": 84.0,
        },
    },

    # --------------------------------------------------------------- flagging
    {
        "slug": "items_the_scheme_does_not_cover_are_flagged",
        "title": "A survey in the gradebook that the outline never mentions",
        "course": "AGGR1009A",
        "analysis": scheme([_final(100)]),
        "definitions": [
            definition(9, "Final Exam", category=0, weight=100, max_points=100.0),
            definition(8, "Participation Survey", category=0, weight=40,
                       max_points=10.0),
        ],
        "values": [value(9, 70.0, 100.0), value(8, 10.0, 10.0)],
        "categories": [],
        # Counting it invents a scheme the outline does not state; dropping it
        # loses a mark the student earned. Either way they are never told,
        # which is the part that makes it a trust problem rather than a bug.
        #
        # The survey carries a real weight on purpose. An item the course
        # prices at exactly 0 is the one case where neither harm applies --
        # it cannot move the grade by any amount, so it is not listed and
        # not asked about (`_item_is_weightless`, and the two cases below).
        "expect": {
            "components": {"Final Exam": {"percent": 70.0}},
            "official_grade": 70.0,
            "uncovered_items": ["Participation Survey"],
        },
    },
    {
        "slug": "a_zero_weight_item_is_not_asked_about",
        "title": "A pre-course quiz the course itself prices at nothing",
        "course": "AGGR1016A",
        "analysis": scheme([_final(100)]),
        "definitions": [
            definition(9, "Final Exam", category=0, weight=100, max_points=100.0),
            definition(8, "Pre-course Quiz", category=0, weight=0,
                       max_points=10.0),
        ],
        "values": [value(9, 70.0, 100.0), value(8, 10.0, 10.0)],
        "categories": [],
        # 0 and "no weight" are opposite facts and the code read them as one.
        # None is "Nexora could not work out what this is worth" and is a
        # reason to ASK; 0 is the course saying this cannot move the grade,
        # which settles it. Asking where a 0% quiz goes asks a student for a
        # decision that cannot have a consequence. Bassem's, 2026-12-24.
        "expect": {
            "components": {"Final Exam": {"percent": 70.0}},
            "official_grade": 70.0,
            "uncovered_items": [],
        },
    },
    {
        "slug": "a_points_only_gradebook_states_no_zero",
        "title": "Every item reads 0 because nothing is priced in percent",
        "course": "AGGR1017A",
        "analysis": scheme([_final(100)]),
        "definitions": [
            definition(9, "Final Exam", category=0, weight=0, max_points=100.0),
            definition(8, "Participation Survey", category=0, weight=0,
                       max_points=10.0),
        ],
        "values": [value(9, 70.0, 100.0), value(8, 10.0, 10.0)],
        "categories": [],
        # The precondition on the case above, and the whole of what makes it
        # safe. In a points-based book every item carries Weight 0 and the
        # number is a format, not a price -- so reading a bare 0 as "worth
        # nothing" would quietly drop the entire gradebook. A zero means zero
        # only where some OTHER item is a real number.
        # See `_gradebook_prices_anything`.
        "expect": {
            "components": {"Final Exam": {"percent": 70.0}},
            "official_grade": 70.0,
            "uncovered_items": ["Participation Survey"],
        },
    },
    {
        "slug": "a_similar_name_is_not_the_same_assessment",
        "title": "A Pre-Lab Quiz must not become the lab mark",
        "course": "AGGR1010A",
        "analysis": scheme([{"name": "Labs", "weight": 30, "category": "lab"},
                            _final(70)]),
        "definitions": [
            definition(1, "Pre-Lab Quiz", category=0, weight=1, max_points=16.0),
            definition(9, "Final Exam", category=2, weight=70, max_points=100.0),
        ],
        "values": [value(1, 16.0, 16.0)],
        "categories": [category(2, "Final Exam", 70)],
        # "lab" sits inside "pre lab quiz", so a substring match answers the
        # lab component with a quiz mark -- the same family as `\bfinal\b`
        # matching "Final Lab Exam". A word in front changes the assessment.
        "expect": {
            "components": {"Labs": {"percent": None, "pending": True},
                           "Final Exam": {"percent": None, "pending": True}},
            "uncovered_items": ["Pre-Lab Quiz"],
            "official_grade": None,
        },
    },
    {
        "slug": "an_excluded_item_is_not_averaged_in",
        "title": "A practice quiz the LMS excludes from its own calculation",
        "course": "AGGR1011A",
        "analysis": scheme([{"name": "Quizzes", "weight": 100, "category": "quiz"}]),
        "definitions": [
            definition(1, "Quiz 1", category=1, weight=50, max_points=10.0),
            definition(2, "Quiz 2", category=1, weight=50, max_points=10.0,
                       excluded=True),
        ],
        "values": [value(1, 8.0, 10.0), value(2, 2.0, 10.0)],
        "categories": [category(1, "Quizzes", 100)],
        "expect": {
            "components": {"Quizzes": {"percent": 80.0, "based_on": 1, "of": 1}},
            "official_grade": 80.0,
        },
    },
    {
        "slug": "a_pass_fail_item_never_becomes_a_percentage",
        "title": "A participation component marked Pass / Fail",
        "course": "AGGR1012A",
        "analysis": scheme([{"name": "Participation", "weight": 10,
                             "category": "participation"}, _final(90)]),
        "definitions": [
            definition(1, "Participation", category=0, weight=10,
                       max_points=0.0, kind="PassFail"),
            definition(9, "Final Exam", category=0, weight=90, max_points=100.0),
        ],
        "values": [value(1, 1.0, 1.0, displayed="Pass"), value(9, 80.0, 100.0)],
        "categories": [],
        # A percentage of a pass is meaningless, so the component carries no
        # figure and the standing is the 90 that can be measured.
        "expect": {
            "components": {"Participation": {"percent": None},
                           "Final Exam": {"percent": 80.0}},
            "current_on_completed": 80.0,
            "completed_weight": 90.0,
        },
    },
    {
        "slug": "a_part_the_gradebook_prices_is_not_a_part",
        "title": "Three quizzes out of 10, 20 and 30 where 10 + 20 = 30",
        "course": "AGGR1016A",
        # `_split_total_from_parts`'s second condition, which is the one doing
        # the dangerous work. Its first and third conditions are BOTH met
        # here: the maxima sum exactly (10 + 20 = 30) and the marks sum
        # exactly too (8 + 14 = 22). On arithmetic alone this is
        # indistinguishable from a midterm published as two parts and a
        # total, and reading it that way throws two real quizzes away.
        #
        # What separates them is that the gradebook PRICES each of these. A
        # part of one assessment is not priced -- its total carries the
        # weight -- and an instance of a group is. So the split stands down
        # and the three average, which is the answer three equally weighted
        # quizzes have.
        #
        # This is also the shape `scripts/audit_model_mappings.py` reports
        # rather than decides: a genuine parts-and-total course looks exactly
        # like this once Brightspace puts a weight on one part, and nothing
        # in the payload separates them. It flags that for the student
        # instead of guessing, and no rule in `app.py` reads the word
        # "total".
        "analysis": scheme([{"name": "Quizzes", "weight": 30, "category": "quiz"},
                            _final(70)]),
        "definitions": [
            definition(1, "Quiz 1", category=1, weight=33.33, max_points=10.0),
            definition(2, "Quiz 2", category=1, weight=33.33, max_points=20.0),
            definition(3, "Quiz 3", category=1, weight=33.34, max_points=30.0),
            definition(9, "Final Exam", category=2, weight=100, max_points=100.0),
        ],
        "values": [value(1, 8.0, 10.0), value(2, 14.0, 20.0), value(3, 22.0, 30.0)],
        "categories": [category(1, "Quizzes", 30), category(2, "Final Exam", 70)],
        # (80 + 70 + 73.3333) / 3 = 74.4444.  Treating Quiz 3 as the total is
        # 73.33 off ONE item, which is why `based_on` is pinned beside the
        # figure: the two numbers are close and the two readings are not.
        "expect": {
            "components": {
                "Quizzes": {"percent": 74.44, "pending": False,
                            "based_on": 3, "of": 3},
                "Final Exam": {"percent": None, "pending": True},
            },
            "current_on_completed": 74.44,
            "completed_weight": 30.0, "remaining_weight": 70.0,
            "uncovered_items": [],
        },
    },
]
