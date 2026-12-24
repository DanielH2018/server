"""homepage's custom.css shows the picked day's week and the next one, wherever today is.

Loads the rendered CSS in a real Chrome over one copy of the month grid per picked day. The
markup and class names are those of gethomepage's `src/widgets/calendar/monthly.jsx`.

Skipped where no Chrome is installed; CI runs it in the `hooks` job (tests/_chrome.py).

Run: uv run pytest tests/services/homepage/test_homepage_calendar_shows_two_weeks.py
"""

import pytest

from _chrome import needs_chrome, page_result
from _homepage_config import custom_css

pytestmark = needs_chrome

GRID = range(1, 43)
TODAY = 25

_VISIBLE = """
const shown = {};
for (const grid of document.querySelectorAll("[data-picked]"))
  shown[grid.dataset.picked] = [...grid.children].flatMap(
    (day, i) => (getComputedStyle(day).display === "none" ? [] : [i + 1]));
document.querySelector("pre").textContent = JSON.stringify(shown);
"""


def _day(position: int, picked: int | None) -> str:
    classes = "h-9 relative w-10 flex items-center justify-center flex-col rounded-md"
    if position == picked:
        classes += " text-black-500 bg-black/10 dark:bg-white/10"
    if position == TODAY:
        classes += " text-black-500 bg-black/20! dark:bg-black/20!"
    else:
        classes += " calendar-day-hover cursor-pointer"
    return f'<button class="{classes}">{position}</button>'


@pytest.fixture(scope="module")
def visible(tmp_path_factory) -> dict[str, list[int]]:
    """The grid positions left on show, by the picked position; `None` is a pick off the grid."""
    grids = "".join(
        f'<li id="my-calendar"><div data-picked="{picked}"'
        ' class="flex justify-between flex-wrap pb-1">'
        f"{''.join(_day(position, picked) for position in GRID)}</div></li>"
        for picked in [None, *GRID]
    )
    page = tmp_path_factory.mktemp("calendar") / "grids.html"
    page.write_text(
        f"<!doctype html><style>{custom_css()}</style><pre></pre>{grids}"
        f"<script>{_VISIBLE}</script>"
    )
    return page_result(page)


def test_every_picked_day_shows_its_week_and_the_next(visible):
    expected = {}
    for picked in GRID:
        first = (picked - 1) // 7 * 7 + 1
        expected[str(picked)] = [day for day in GRID if first <= day < first + 14]
    assert {k: v for k, v in visible.items() if k != "None"} == expected


def test_a_pick_missing_from_the_grid_shows_its_first_two_weeks(visible):
    assert visible["None"] == list(range(1, 15))
