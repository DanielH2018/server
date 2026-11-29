"""The calendar column's track count follows the Services group's row count.

The two Top Row columns are separate grids, and `custom.css` squares their bottom edges by
cutting the calendar column into two tracks per Services row: the calendar spans all but the
last four, and the four tile rows below it take one each. A Services tile added without re-deriving the CSS
leaves an orphan on the last row and the calendar column a row short. Nothing logs it, and the
pod stays 1/1, so only this check or a look at the page catches it.

Paired, per the repo's red-proof rule.

Run: uv run pytest tests/services/homepage/test_homepage_calendar_tracks_follow_services_rows.py
"""

import re

from _homepage_config import custom_css, services_yaml, settings_yaml

TRACKS = re.compile(
    r"ul\.services-list:has\(> #my-calendar\)\s*\{[^}]*?grid-template-rows:\s*repeat\((\d+),"
)
SPAN = re.compile(r"#my-calendar\s*\{[^}]*?grid-row:\s*1\s*/\s*span\s*(\d+);")


def layout_problems(tiles: int, columns: int, css: str) -> list[str]:
    """What is wrong with a Services group of `tiles` tiles at `columns` columns beside `css`."""
    out = []
    if tiles % columns:
        out.append(
            f"{tiles} Services tiles at {columns} columns leaves an orphan on the last row"
        )
    rows = -(-tiles // columns)
    tracks, span = TRACKS.search(css), SPAN.search(css)
    if not tracks or not span:
        return out + [
            "custom.css no longer carries the calendar's track count and span"
        ]
    if int(tracks.group(1)) != 2 * rows:
        out.append(
            f"calendar has {tracks.group(1)} tracks; {rows} Services rows need {2 * rows}"
        )
    if int(span.group(1)) != 2 * rows - 4:
        out.append(
            f"calendar spans {span.group(1)} tracks; {rows} rows need {2 * rows - 4}"
        )
    return out


def _services_tiles() -> int:
    [top_row] = [entry["Top Row"] for entry in services_yaml() if "Top Row" in entry]
    [services] = [group["Services"] for group in top_row if "Services" in group]
    return len(services)


def test_the_deployed_layout_squares_the_two_columns():
    columns = settings_yaml()["layout"]["Top Row"]["Services"]["columns"]
    assert layout_problems(_services_tiles(), columns, custom_css()) == []


def test_the_named_rows_sit_below_the_links():
    """The admin row then the tool row close the column, named by id prefix.

    A named tile without the prefix renders icon-only, and one placed before a link splits the
    link rows around it.
    """
    [top_row] = [entry["Top Row"] for entry in services_yaml() if "Top Row" in entry]
    [calendar] = [group["Calendar"] for group in top_row if "Calendar" in group]
    ids = [next(iter(tile.values())).get("id", "") for tile in calendar]
    assert ids[0] == "my-calendar"
    assert ids[-7:] == [
        "calendar-named-grafana",
        "calendar-named-longhorn",
        "calendar-named-n8n",
        "calendar-named-code-server",
        "calendar-named-tool-deploy",
        "calendar-named-tool-artifacts",
        "calendar-named-tool-docs",
    ]
    assert not [i for i in ids[:-7] if i.startswith("calendar-named-")]


TOOL_SPAN = re.compile(
    r'li\.service\[id\^="calendar-named-tool-"\]\s*\{[^}]*?grid-column:\s*span\s*(\d+);'
)
GRID_COLUMNS = re.compile(
    r"ul\.services-list:has\(> #my-calendar\)\s*\{[^}]*?grid-template-columns:\s*repeat\((\d+),"
)


def test_the_tiles_below_the_calendar_fill_the_tracks_it_leaves():
    """The tiles under the calendar make full rows, one per track the calendar leaves.

    The other tiles fill rows of `columns`, and the tool tiles together span one full row of
    the wider CSS grid. A partial row leaves a hole, and a row with no track left overruns the
    column.
    """
    [top_row] = [entry["Top Row"] for entry in services_yaml() if "Top Row" in entry]
    [calendar] = [group["Calendar"] for group in top_row if "Calendar" in group]
    columns = settings_yaml()["layout"]["Top Row"]["Calendar"]["columns"]
    css = custom_css()
    tracks, span = TRACKS.search(css), SPAN.search(css)
    grid, tool_span = GRID_COLUMNS.search(css), TOOL_SPAN.search(css)
    assert tracks and span and grid and tool_span, (
        "custom.css no longer carries the calendar's tracks, span and tool-tile columns"
    )
    ids = [next(iter(tile.values())).get("id", "") for tile in calendar[1:]]
    tools = [i for i in ids if i.startswith("calendar-named-tool-")]
    others = len(ids) - len(tools)
    assert others % columns == 0, (
        f"{others} tiles at {columns} columns leaves a partial row"
    )
    assert len(tools) * int(tool_span.group(1)) == int(grid.group(1))
    free_tracks = int(tracks.group(1)) - int(span.group(1))
    assert others // columns + 1 == free_tracks


def test_a_tile_added_without_rederiving_the_css_is_flagged():
    problems = layout_problems(_services_tiles() + 1, 3, custom_css())
    assert any("orphan" in p for p in problems), problems
    assert any("tracks;" in p for p in problems), problems
