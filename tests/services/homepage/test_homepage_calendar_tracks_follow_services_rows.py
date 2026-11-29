"""The calendar column's track count follows the Services group's row count.

The two Top Row columns are separate grids, and `custom.css` squares their bottom edges by
cutting the calendar column into two tracks per Services row: the bookmark rows below the
calendar take one track each, and the calendar spans the rest. A Services tile or a bookmark
added without re-deriving the CSS leaves an orphan on the last row and the calendar column the
wrong height. Nothing logs it, and the pod stays 1/1, so only this check or a look at the page
catches it.

Paired, per the repo's red-proof rule.

Run: uv run pytest tests/services/homepage/test_homepage_calendar_tracks_follow_services_rows.py
"""

import re

from _homepage_config import custom_css, services_yaml, settings_yaml

TRACKS = re.compile(
    r"ul\.services-list:has\(> #my-calendar\)\s*\{[^}]*?grid-template-rows:\s*repeat\((\d+),"
)
SPAN = re.compile(r"#my-calendar\s*\{[^}]*?grid-row:\s*1\s*/\s*span\s*(\d+);")


def layout_problems(
    tiles: int, columns: int, bookmarks: int, bookmark_columns: int, css: str
) -> list[str]:
    """What is wrong with the two Top Row groups beside `css`.

    Args:
        tiles: the Services group's tile count.
        columns: the Services group's column count.
        bookmarks: the Calendar group's tile count, the calendar itself excluded.
        bookmark_columns: the Calendar group's column count.
        css: the rendered `custom.css`.
    """
    out = []
    if tiles % columns:
        out.append(
            f"{tiles} Services tiles at {columns} columns leaves an orphan on the last row"
        )
    if bookmarks % bookmark_columns:
        out.append(
            f"{bookmarks} bookmarks at {bookmark_columns} columns leaves an orphan on the last row"
        )
    rows = -(-tiles // columns)
    bookmark_rows = -(-bookmarks // bookmark_columns)
    tracks, span = TRACKS.search(css), SPAN.search(css)
    if not tracks or not span:
        return out + [
            "custom.css no longer carries the calendar's track count and span"
        ]
    if int(tracks.group(1)) != 2 * rows:
        out.append(
            f"calendar has {tracks.group(1)} tracks; {rows} Services rows need {2 * rows}"
        )
    if int(span.group(1)) != 2 * rows - bookmark_rows:
        out.append(
            f"calendar spans {span.group(1)} tracks; {rows} Services rows and"
            f" {bookmark_rows} bookmark rows need {2 * rows - bookmark_rows}"
        )
    return out


def _groups() -> tuple[int, int, int, int]:
    """Services tiles, Services columns, bookmarks and Calendar columns, as deployed."""
    [top_row] = [entry["Top Row"] for entry in services_yaml() if "Top Row" in entry]
    [services] = [group["Services"] for group in top_row if "Services" in group]
    [calendar] = [group["Calendar"] for group in top_row if "Calendar" in group]
    layout = settings_yaml()["layout"]["Top Row"]
    return (
        len(services),
        layout["Services"]["columns"],
        len(calendar) - 1,
        layout["Calendar"]["columns"],
    )


def test_the_deployed_layout_squares_the_two_columns():
    assert layout_problems(*_groups(), custom_css()) == []


def test_a_tile_added_without_rederiving_the_css_is_flagged():
    tiles, columns, bookmarks, bookmark_columns = _groups()
    problems = layout_problems(
        tiles + 1, columns, bookmarks, bookmark_columns, custom_css()
    )
    assert any("orphan" in p for p in problems), problems
    assert any("tracks;" in p for p in problems), problems


def test_a_bookmark_row_added_without_rederiving_the_css_is_flagged():
    tiles, columns, bookmarks, bookmark_columns = _groups()
    problems = layout_problems(
        tiles, columns, bookmarks + bookmark_columns, bookmark_columns, custom_css()
    )
    assert any("bookmark rows need" in p for p in problems), problems
