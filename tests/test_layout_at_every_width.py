"""Nothing is cut off, and nothing is unreachable.

Reported from a 1009px-wide window and a 375px phone: the Study Tools
picker ran past its card and gave the whole page a horizontal scrollbar
with "Summary" off the edge; the course workspace's single column sized
itself to 391px inside a 375px viewport; the calendar toolbar squeezed six
buttons onto one row until each broke its own label in half; and a long
deadline title was cut mid-word with nothing to say it had been.

Three of the four are the same fault: a grid or flex item defaults to
`min-width:auto`, so it refuses to shrink below its own content, and a
`<select>` takes its intrinsic width from its LONGEST option.

These check the markup, because that is where the rules live. The widths
themselves were measured in a browser.
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATES = os.path.join(os.path.dirname(HERE), "templates")


def read(name):
    with open(os.path.join(TEMPLATES, name), encoding="utf-8") as fh:
        return fh.read()


def test_the_study_tool_picker_can_shrink():
    css = read("course_workspace.html")
    rule = re.search(r"\.tool-picker\{([^}]*)\}", css)
    assert rule, ".tool-picker lost its rule"
    assert "flex-wrap:wrap" in rule.group(1), (
        "five columns in one card can only overflow; the row has to wrap")
    select = re.search(r"\.tool-picker select\{([^}]*)\}", css)
    assert select and "min-width:0" in select.group(1), (
        "a <select> is sized by its longest option unless it is allowed to shrink")


def test_the_workspace_column_can_shrink_below_its_content():
    css = read("course_workspace.html")
    shell = re.search(r"\.shell\{display:grid;grid-template-columns:([^;]*);", css)
    assert shell, ".shell lost its grid"
    assert "minmax(0," in shell.group(1), (
        "a 1fr track still refuses to go below min-content: at 375px it sized "
        "itself to 391px and the page scrolled sideways")
    assert re.search(r"\.side,\.main\{min-width:0\}", css)
    mobile = re.search(r"@media\(max-width:1000px\)\{\.shell\{grid-template-columns:([^}]*)\}", css)
    assert mobile and "minmax(0," in mobile.group(1)


def test_the_calendar_toolbar_wraps_but_its_buttons_do_not():
    css = read("calendar.html")
    bar = re.search(r"\.monthnav\{([^}]*)\}", css)
    assert bar and "flex-wrap:wrap" in bar.group(1), (
        "the toolbar wraps; a button does not")
    buttons = re.search(r"\.monthnav a,\.monthnav button\{([^}]*)\}", css)
    assert buttons and "white-space:nowrap" in buttons.group(1), (
        '"Sync to Google / Calendar" over two lines is the squeeze, not a wrap')


def test_a_title_the_cell_cuts_is_still_readable():
    """`-webkit-box` is blockified inside a <button>, so -webkit-line-clamp
    clips without drawing an ellipsis. A title cut with no mark on it reads
    as the whole title."""
    page = read("calendar.html")
    assert 'title="{{ task.title }}"' in page, (
        "the full title has to be reachable where the cell shows two lines of it")
    assert ".ev strong.cut{" in page, "nothing marks a title as cut"
    assert "markCutTitles" in page, (
        "which titles are cut is measured, not guessed from a character count")
