"""How big a grade item is, and what Nexora is allowed to do about it.

Two questions that were one predicate until BIOL1103 showed what that costs:

  * is this item big enough to ASK the student where it goes?
  * is it big enough to WITHHOLD the course's whole figure until they answer?

The second is far stricter, because the two failure modes are not symmetric:
asking costs a line on a page, withholding costs the student the feature. The
case below is the one that forced the split -- two orientation quizzes, 23 and
22 points, no course weight anywhere, and no grade on the page for any of it.

**Points are not weight.** A 23-point orientation quiz and a 23-point lab
report are the same number, and nothing in a gradebook says which is which.
Bassem's, 2026-12-09.
"""
from tests.gradecases import category, definition, scheme, value


CASES = [

    # ----------------------------------------------------------------- W1
    {
        "slug": "points_are_not_weight",
        "title": "BIOL1103A: unweighted orientation quizzes must not withhold the grade",
        "course": "WGHT2001A",
        "analysis": scheme([
            {"name": "Labs", "weight": 40, "category": "lab"},
            {"name": "Midterm", "weight": 25, "category": "exam"},
            {"name": "Final Exam", "weight": 35, "category": "exam"},
        ]),
        "categories": [
            category(1, "Labs", 40.0),
            # The shape that matters: a category stating NO weight of its
            # own, so `_derive_course_weights` rightly invents nothing and
            # every item inside it carries `course_weight` None.
            category(9, "Course Orientation", None),
        ],
        "definitions": [
            definition(11, "Lab 1", category=1, weight=33.33, max_points=10.0),
            definition(12, "Lab 2", category=1, weight=33.33, max_points=10.0),
            definition(13, "Lab 3", category=1, weight=33.34, max_points=10.0),
            definition(20, "Midterm", category=0, weight=25, max_points=50.0),
            definition(30, "Final Exam", category=0, weight=35, max_points=100.0),
            # The two from the real course. Together they are a fifth of the
            # gradebook's maximum points and none of its weight.
            definition(91, "Lab Introduction Quiz", category=9, weight=None,
                       max_points=23.0),
            definition(92, "Lab Plagiarism Quiz", category=9, weight=None,
                       max_points=22.0),
        ],
        "values": [value(11, 9.0, 10.0), value(12, 8.0, 10.0),
                   value(13, 10.0, 10.0), value(20, 40.0, 50.0),
                   value(91, 23.0, 23.0), value(92, 22.0, 22.0)],
        "expect": {
            # 90, 80, 100 unweighted -> 90 on the labs; 80 on the midterm.
            "components": {"Labs": {"percent": 90.0, "pending": False},
                           "Midterm": {"percent": 80.0, "pending": False},
                           "Final Exam": {"pending": True}},
            # Both quizzes are outside the scheme and stay outside it -- the
            # mark is never quietly counted. What changes is what Nexora is
            # entitled to conclude from their SIZE.
            "uncovered_items": {
                "Lab Introduction Quiz": {"must_place": False,
                                          "blocks_grade": False},
                "Lab Plagiarism Quiz": {"must_place": False,
                                        "blocks_grade": False},
            },
            # The load-bearing line. Before the split, 23 points of the
            # gradebook's 225 read as 10% of the course, both quizzes were
            # recorded `unplaced`, and this course reported no figure at all.
            "scheme_incomplete": None,
            "current_on_completed": 86.15,
        },
    },

]
