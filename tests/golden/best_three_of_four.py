"""A best-3-of-4 course with one test unwritten and the final not yet sat.

Reported 2026-12-03. What a student was shown, against what is true:

    current standing   42.75%        really ~91.7%
    required final     -0.45%        meaningless
    Tests card         "55.0 / 55.0, your average across all 4"

Every one of those follows from a single thing: Brightspace publishes the
unwritten final as `0 / 25`, and Nexora imported it as a real zero worth 55%
of the course. The student's written work is 21.5/30, 30/30 and 25/25.

The patterns it pins, none of which is about this course:

  * an item with a zero and no released grade is PENDING, never zero
  * best N of M does not drop anything until all M are in -- dropping early
    flatters a grade the student is about to be judged on
  * separate equally-weighted instances average PERCENTAGES; summing their
    points gives "55 / 55" the moment two tests are out of different totals
  * a bonus adds points and never joins the weight divided by
  * a component says what it is based on, so "90.6%" cannot be mistaken for a
    finished figure
"""

# Reconstructed from the scheme as reported, not the original PDF: the real
# one was described rather than sent. Every number and rule below is the
# student's own; only the prose around them is written here.
OUTLINE_TEXT = """
MATH 1004A - Calculus for Engineering or Physics
Fall 2026

Evaluation

    Tests (best 3 of 4)                      45%
    Final Examination                        55%
    Tutorial Attendance (bonus)              1%

Four term tests will be written. Your best three test marks count toward the
final grade; the lowest of the four is dropped at the end of the term. The
final examination is worth 55% and covers the whole course.

Tutorial attendance is worth a bonus of up to 1% and is added to your final
grade. It is not part of the 100%.

A grade of at least 50% overall is required to pass the course.
"""

COURSE = "MATH1004A"

# The outline's scheme. The four tests are gradebook items, not weighted
# components of their own: the 45% belongs to the best three of them, which is
# what the selection rule says.
ANALYSIS = {
    "confirmed": True,
    "total_weight": 100,
    "pass_mark": 50,
    "confidence": "high",
    "components": [
        {"name": "Tests", "weight": 45, "category": "test"},
        {"name": "Final Exam", "weight": 55, "category": "exam"},
        {"name": "Tutorial Attendance", "weight": 1, "category": "bonus"},
    ],
    "input_components": [
        {"name": "Tests", "weight": 45, "category": "test"},
        {"name": "Final Exam", "weight": 55, "category": "exam"},
        {"name": "Tutorial Attendance", "weight": 1, "category": "bonus"},
    ],
    "selection_rules": [{
        "type": "best_n_of_m",
        "keep": 3,
        "components": ["Test 1", "Test 2", "Test 3", "Test 4"],
        "output_component": "Tests",
    }],
    "pass_rules": [
        {"type": "overall_minimum", "required": 50, "scope": "course",
         "message": "At least 50% overall is required to pass."},
    ],
    "rules": ["Tutorial attendance is a bonus of up to 1% added to the final grade."],
    "grading_options": [],
    "ambiguities": [],
}

# Brightspace, as it actually sends it. The tests sit in a category weighted 45
# with NumberOfLowestToDrop = 1; the final is its own item weighted 55.
DEFINITIONS = [
    {"Id": 101, "Name": "Test 1", "CategoryId": 1, "GradeType": "Numeric",
     "MaxPoints": 30.0, "Weight": 15, "IsBonus": False,
     "ExcludeFromFinalGradeCalculation": False, "AssociatedTool": None},
    {"Id": 102, "Name": "Test 2", "CategoryId": 1, "GradeType": "Numeric",
     "MaxPoints": 30.0, "Weight": 15, "IsBonus": False,
     "ExcludeFromFinalGradeCalculation": False, "AssociatedTool": None},
    {"Id": 103, "Name": "Test 3", "CategoryId": 1, "GradeType": "Numeric",
     "MaxPoints": 25.0, "Weight": 15, "IsBonus": False,
     "ExcludeFromFinalGradeCalculation": False, "AssociatedTool": None},
    {"Id": 104, "Name": "Test 4", "CategoryId": 1, "GradeType": "Numeric",
     "MaxPoints": 30.0, "Weight": 15, "IsBonus": False,
     "ExcludeFromFinalGradeCalculation": False, "AssociatedTool": None},
    {"Id": 105, "Name": "Final Exam", "CategoryId": 2, "GradeType": "Numeric",
     "MaxPoints": 25.0, "Weight": 55, "IsBonus": False,
     "ExcludeFromFinalGradeCalculation": False, "AssociatedTool": None},
    {"Id": 106, "Name": "Tutorial Attendance", "CategoryId": 0,
     "GradeType": "Numeric", "MaxPoints": 8.0, "Weight": 1, "IsBonus": True,
     "ExcludeFromFinalGradeCalculation": False, "AssociatedTool": None},
]

_STAMP = "2026-11-02T18:30:00.000Z"


def _value(gid, points, out_of, displayed, released=None):
    return {"GradeObjectIdentifier": gid, "PointsNumerator": points,
            "PointsDenominator": out_of, "DisplayedGrade": displayed,
            "Comments": {"Text": "", "Html": ""},
            "ReleasedDate": released, "LastModified": _STAMP}


VALUES = [
    _value(101, 21.5, 30.0, "21.5 / 30"),
    _value(102, 30.0, 30.0, "30 / 30"),
    _value(103, 25.0, 25.0, "25 / 25"),
    # Test 4 has not been written. Brightspace sends no value row for it at
    # all, which is the easy case: nothing to mistake for a mark.
    #
    # The final HAS a row, reading 0 / 25, and it has not been sat. This is the
    # hard case and the one that broke everything: a zero that is not a mark.
    _value(105, 0.0, 25.0, ""),
    _value(106, 4.0, 8.0, "4 / 8"),
]

CATEGORIES = [
    {"Id": 1, "Name": "Tests", "Weight": 45, "MaxPoints": None,
     "NumberOfLowestToDrop": 1, "NumberOfHighestToDrop": 0,
     "ExcludeFromFinalGrade": False, "WeightDistributionType": 1},
    {"Id": 2, "Name": "Final Exam", "Weight": 55, "MaxPoints": None,
     "NumberOfLowestToDrop": 0, "NumberOfHighestToDrop": 0,
     "ExcludeFromFinalGrade": False, "WeightDistributionType": 1},
]

EXPECT = {
    # --- components -------------------------------------------------------
    # Tests: no drop, because Test 4 is not in yet. Average of the written
    # three, as percentages:
    #   21.5/30 = 71.6667, 30/30 = 100, 25/25 = 100
    #   (71.6667 + 100 + 100) / 3 = 90.5556
    # Summing points instead gives 76.5/85 = 90.0, and summing only the two
    # Brightspace had not provisionally dropped gives the reported 55/55.
    "components": {
        "Tests": {"percent": 90.56, "pending": False, "based_on": 3, "of": 4},
        "Final Exam": {"percent": None, "pending": True},
        "Tutorial Attendance": {"percent": 50.0, "pending": False,
                                "bonus": True},
    },
    # --- the course -------------------------------------------------------
    # earned  = 90.5556% x 45          = 40.75 points
    #         + bonus 50% x 1          =  0.50 points   (above the line)
    #         = 41.25
    # counted weight = 45 (Tests). The final is pending and the bonus is never
    # a denominator.
    #   41.25 / 45 x 100 = 91.67
    "current_on_completed": 91.67,
    "completed_weight": 45.0,
    "remaining_weight": 55.0,
    "official_grade": None,            # the final has not been written
    "official_status": "INCOMPLETE",
    # To pass at 50 overall: 50 - 41.25 = 8.75 points still needed, out of the
    # final's 55 -> 8.75 / 55 x 100 = 15.91
    "required_final": 15.91,
    # 41.25 + 55 = 96.25
    "max_with_perfect_final": 96.25,
    # --- what must never happen ------------------------------------------
    "never": {
        # The one that caused all of it.
        "final_counted_as_zero": False,
        # A weight is not a max score.
        "final_max_score_is_weight": False,
    },
    # Items Brightspace has that the outline does not account for. None here:
    # every row maps.
    "uncovered_items": [],
}

GOLDEN = {
    "slug": "best_three_of_four",
    "title": "Best 3 of 4, one test unwritten, final not sat",
    "course": COURSE,
    "outline_text": OUTLINE_TEXT,
    "analysis": ANALYSIS,
    "definitions": DEFINITIONS,
    "values": VALUES,
    "categories": CATEGORIES,
    "expect": EXPECT,
}
