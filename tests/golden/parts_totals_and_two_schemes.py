"""A gradebook with exam PARTS beside a TOTAL, no lab marks yet, and two
alternative schemes.

Reported 2026-12-03 against a real Fall 2026 account. What a student was
shown, against what is true:

    Midterm      empty (0 / 20)      really 96.67%, stated plainly as 87/90
    Labs         "16 / 16  100%"     really nothing at all -- that is the
                                     Pre-Lab Quiz, a different assessment
    Assignments  summed points       really the average of the percentages
    Midterm max  20                  that is its WEIGHT
    Final max    55                  that is its WEIGHT

Five separate patterns, none of them about this course:

  * **parts beside a total.** `Mid_MCQ` and `Mid_Last_Question` carry zero
    weight and `Midterm_Total` carries the mark. Adding the parts to the total
    counts the midterm twice; ignoring the total loses it entirely.
  * **a component with no items is pending**, and must never be filled by the
    nearest-looking row. "Pre-Lab Quiz" shares a word with "Labs" and is not a
    lab.
  * **separate equally-weighted instances average percentages.** Six
    assignments at ~1.67 each, out of 20, 30, 40, 40, 45 and 35 points.
    Summing points weights the big ones more than the outline does.
  * **a zero with no grade released is pending.** Assignment 5 reads `0 / 35`
    and has not been marked.
  * **an item the outline does not cover is flagged, never silently counted
    or silently dropped.** Nothing in this outline accounts for the Pre-course
    Quiz or the Pre-Lab Quiz, and Nexora may not invent a home for either.

The outline is the real PDF, in `sysc2310_outline.txt`. One thing about it is
worth knowing before reading the expected analysis: **its weight table does
not survive text extraction.** The only place the weights appear is inside a
worked example --

    "a student who gets 38/75 for midterm and final, 10/15 on the labs,
     2/10 on the assignments will pass the course"

-- so 15, 10 and 75 have to be read out of a sentence about somebody else's
marks. That is not a quirk of one PDF; a scheme stated only in prose is
common, and it is why `_scheme_is_uncorroborated` passes here (15, 10 and 75
are all present in the source) while a table-driven reader finds nothing.

The outline also does NOT mention a pre-course quiz or its penalty. The
student says there is one, worth a 2% penalty if it is not completed. Nexora
cannot apply a rule that is not in the document it was given, and must not
invent one: the item is flagged as uncovered and the student is asked.
"""
import os

_HERE = os.path.dirname(os.path.abspath(__file__))

with open(os.path.join(_HERE, "sysc2310_outline.txt"), encoding="utf-8") as fh:
    OUTLINE_TEXT = fh.read()

COURSE = "SYSC2310A"

ANALYSIS = {
    "confirmed": True,
    "total_weight": 100,
    "pass_mark": 50,
    "confidence": "medium",
    "components": [
        {"name": "Labs", "weight": 15, "category": "lab"},
        {"name": "Assignments", "weight": 10, "category": "assignment"},
        {"name": "Midterm", "weight": 20, "category": "exam"},
        {"name": "Final Exam", "weight": 55, "category": "exam"},
    ],
    "input_components": [
        {"name": "Labs", "weight": 15, "category": "lab"},
        {"name": "Assignments", "weight": 10, "category": "assignment"},
        {"name": "Midterm", "weight": 20, "category": "exam"},
        {"name": "Final Exam", "weight": 55, "category": "exam"},
    ],
    # "The greater of the two will be considered your final grade."
    "grading_options": [
        {"option_name": "Midterm 20% and final 55%", "components": [
            {"name": "Labs", "weight": 15}, {"name": "Assignments", "weight": 10},
            {"name": "Midterm", "weight": 20}, {"name": "Final Exam", "weight": 55}]},
        {"option_name": "Midterm 25% and final 50%", "components": [
            {"name": "Labs", "weight": 15}, {"name": "Assignments", "weight": 10},
            {"name": "Midterm", "weight": 25}, {"name": "Final Exam", "weight": 50}]},
    ],
    "selection_rules": [],
    # Both the labs and the assignments drop their lowest, and neither may do
    # it until every instance is in.
    "drop_rules": [
        {"component": "Labs", "drop": 1},
        {"component": "Assignments", "drop": 1},
    ],
    "derived_components": [
        {"name": "Midterm and Final combined",
         "components": ["Midterm", "Final Exam"]},
    ],
    "pass_rules": [
        {"type": "overall_minimum", "required": 50, "scope": "course",
         "message": "At least 50% overall is required to pass."},
        {"type": "component_minimum", "component": "Labs", "required": 50,
         "scope": "component",
         "message": "At least 50% on the lab component is required to pass."},
        {"type": "group_minimum", "component": "Midterm and Final combined",
         "components": ["Midterm", "Final Exam"], "required": 50,
         "scope": "group",
         "message": "At least 50% on the combination of midterm and final "
                    "exams is required to pass."},
    ],
    "rules": [
        "Your lowest lab grade is dropped at the end of the semester.",
        "The lowest assignment grade is dropped at the end of the semester.",
        "Each assignment quiz grade is multiplied by the detailed-solution "
        "upload, which scores 0 or 1; not uploading gives 0 for that "
        "assignment.",
    ],
    "ambiguities": [],
}

# Brightspace, exactly as the gradebook shows it. Note what is NOT here:
# there is no lab row of any kind, and no final exam row.
DEFINITIONS = [
    {"Id": 201, "Name": "Pre-course Quiz_2026", "CategoryId": 0,
     "GradeType": "Numeric", "MaxPoints": 12.0, "Weight": 0, "IsBonus": False,
     "ExcludeFromFinalGradeCalculation": False, "AssociatedTool": None},
    {"Id": 210, "Name": "Assignment 0: What do you know about Digital Design?",
     "CategoryId": 1, "GradeType": "Numeric", "MaxPoints": 20.0, "Weight": 1.67,
     "IsBonus": False, "ExcludeFromFinalGradeCalculation": False,
     "AssociatedTool": None},
    {"Id": 211, "Name": "Assignment 1: Number systems and Radix Complement",
     "CategoryId": 1, "GradeType": "Numeric", "MaxPoints": 30.0, "Weight": 1.67,
     "IsBonus": False, "ExcludeFromFinalGradeCalculation": False,
     "AssociatedTool": None},
    {"Id": 212, "Name": "Assignment 2: Boolean Algebra and Logic Gates",
     "CategoryId": 1, "GradeType": "Numeric", "MaxPoints": 40.0, "Weight": 1.67,
     "IsBonus": False, "ExcludeFromFinalGradeCalculation": False,
     "AssociatedTool": None},
    {"Id": 213, "Name": "Assignment 3:Gate-level implementation and minimization_V2",
     "CategoryId": 1, "GradeType": "Numeric", "MaxPoints": 40.0, "Weight": 1.67,
     "IsBonus": False, "ExcludeFromFinalGradeCalculation": False,
     "AssociatedTool": None},
    {"Id": 214, "Name": "Assignment 4: Combinational circuits",
     "CategoryId": 1, "GradeType": "Numeric", "MaxPoints": 45.0, "Weight": 1.66,
     "IsBonus": False, "ExcludeFromFinalGradeCalculation": False,
     "AssociatedTool": None},
    {"Id": 215, "Name": "Assignment 5: Sequential circuits",
     "CategoryId": 1, "GradeType": "Numeric", "MaxPoints": 35.0, "Weight": 1.66,
     "IsBonus": False, "ExcludeFromFinalGradeCalculation": False,
     "AssociatedTool": None},
    {"Id": 220, "Name": "Pre-Lab Quiz", "CategoryId": 0, "GradeType": "Numeric",
     "MaxPoints": 16.0, "Weight": 1, "IsBonus": False,
     "ExcludeFromFinalGradeCalculation": False, "AssociatedTool": None},
    # The midterm, in three rows: two parts carrying no weight, and the total.
    {"Id": 230, "Name": "Mid_MCQ", "CategoryId": 2, "GradeType": "Numeric",
     "MaxPoints": 60.0, "Weight": 0, "IsBonus": False,
     "ExcludeFromFinalGradeCalculation": False, "AssociatedTool": None},
    {"Id": 231, "Name": "Mid_Last_Question", "CategoryId": 2,
     "GradeType": "Numeric", "MaxPoints": 30.0, "Weight": 0, "IsBonus": False,
     "ExcludeFromFinalGradeCalculation": False, "AssociatedTool": None},
    {"Id": 232, "Name": "Midterm_Total", "CategoryId": 2, "GradeType": "Numeric",
     "MaxPoints": 90.0, "Weight": None, "IsBonus": False,
     "ExcludeFromFinalGradeCalculation": False, "AssociatedTool": None},
]

_STAMP = "2026-11-02T18:30:00.000Z"


def _value(gid, points, out_of, displayed, released=None):
    return {"GradeObjectIdentifier": gid, "PointsNumerator": points,
            "PointsDenominator": out_of, "DisplayedGrade": displayed,
            "Comments": {"Text": "", "Html": ""},
            "ReleasedDate": released, "LastModified": _STAMP}


VALUES = [
    _value(201, 12.0, 12.0, "12 / 12"),
    _value(210, 20.0, 20.0, "20 / 20"),
    _value(211, 30.0, 30.0, "30 / 30"),
    _value(212, 40.0, 40.0, "40 / 40"),
    _value(213, 34.0, 40.0, "34 / 40"),
    _value(214, 45.0, 45.0, "45 / 45"),
    # Not marked yet. Brightspace shows "0 / 35" and "0 %", which is
    # indistinguishable from a real zero unless the released date is read.
    _value(215, 0.0, 35.0, ""),
    _value(220, 16.0, 16.0, "16 / 16"),
    _value(230, 57.0, 60.0, "57 / 60"),
    _value(231, 30.0, 30.0, "30 / 30"),
    _value(232, 87.0, 90.0, "87 / 90"),
]

CATEGORIES = [
    {"Id": 1, "Name": "Assignments", "Weight": 10, "MaxPoints": None,
     "NumberOfLowestToDrop": 1, "NumberOfHighestToDrop": 0,
     "ExcludeFromFinalGrade": False, "WeightDistributionType": 1},
    {"Id": 2, "Name": "Midterm", "Weight": 20, "MaxPoints": None,
     "NumberOfLowestToDrop": 0, "NumberOfHighestToDrop": 0,
     "ExcludeFromFinalGrade": False, "WeightDistributionType": 1},
]

EXPECT = {
    "components": {
        # Nothing has been posted. It is not zero and it is not the Pre-Lab
        # Quiz; it is not known.
        "Labs": {"percent": None, "pending": True},
        # Five of six are marked, Assignment 5 is not, so nothing is dropped.
        # Percentages, not points:
        #   100 + 100 + 100 + 85 + 100 = 485, / 5 = 97.0
        # Points would give (20+30+40+34+45) / (20+30+40+40+45) = 169/175
        #   = 96.57, which weights the 45-point assignment more than the
        #   outline's equal 1.67 does.
        "Assignments": {"percent": 97.0, "pending": False,
                        "based_on": 5, "of": 6},
        # The total, alone. 87/90 = 96.6667. Adding the parts would give
        # (57+30+87) / (60+30+90) = 174/180 = 96.67 by luck here, and double
        # counts in general.
        "Midterm": {"percent": 96.67, "pending": False},
        "Final Exam": {"percent": None, "pending": True},
    },
    # Scheme 1 (Midterm 20, Final 55):
    #   earned = 97.0% x 10 = 9.70  +  96.6667% x 20 = 19.3333  =  29.0333
    #   counted weight = 30  ->  96.78%
    # Scheme 2 (Midterm 25, Final 50):
    #   earned = 9.70 + 96.6667% x 25 = 24.1667  =  33.8667
    #   counted weight = 35  ->  96.76%
    # Labs and the final are pending in both, so neither scheme is settled and
    # the official grade is not yet a number.
    "scheme_standings": {
        "Midterm 20% and final 55%": 96.78,
        "Midterm 25% and final 50%": 96.76,
    },
    "official_grade": None,
    "official_status": "INCOMPLETE",
    # --- the pass rules ---------------------------------------------------
    # All three are unanswerable today, and `_evaluate_pass_rules` is
    # tri-state for exactly this: None is "cannot say", and only False fails a
    # course. A labs rule reading False because no lab has been marked would
    # tell a student on track that they have failed.
    "pass_rules": {
        "At least 50% overall is required to pass.": None,
        "At least 50% on the lab component is required to pass.": None,
        "At least 50% on the combination of midterm and final exams is "
        "required to pass.": None,
    },
    # --- items the outline does not account for ---------------------------
    # Flagged, so the student can say where they belong. Never silently
    # counted, never silently dropped.
    #
    # `Pre-course Quiz_2026` is NOT here, and that is the point: this
    # gradebook prices other items in percent (1.67, 30, ...) and prices
    # that one at 0, so the course has said it cannot move the grade by any
    # amount. There is nowhere it needs to go, and asking a student where it
    # goes asks for a decision that cannot have a consequence. It was on
    # this list, in production, on Bassem's own account, 2026-12-24.
    # See `_item_is_weightless` and `_gradebook_prices_anything`.
    "uncovered_items": ["Pre-Lab Quiz"],
    "never": {
        "labs_filled_from_a_similar_name": False,
        "midterm_parts_added_to_total": False,
        "midterm_max_score_is_weight": False,
        "assignment_5_counted_as_zero": False,
    },
}

GOLDEN = {
    "slug": "parts_totals_and_two_schemes",
    "title": "Exam parts beside a total, no lab marks, two schemes",
    "course": COURSE,
    "outline_text": OUTLINE_TEXT,
    "analysis": ANALYSIS,
    "definitions": DEFINITIONS,
    "values": VALUES,
    "categories": CATEGORIES,
    "expect": EXPECT,
}
