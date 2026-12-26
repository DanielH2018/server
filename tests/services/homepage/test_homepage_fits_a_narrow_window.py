"""homepage's custom.css keeps the calendar and all its links visible at every window width.

Loads the rendered CSS in a real Chrome, in one frame per width. The markup is the Top Row of
gethomepage's page, and `_TAILWIND` holds the utility classes of it that set the layout.

Skipped where no Chrome is installed; CI runs it in the `hooks` job (tests/_chrome.py).

Run: uv run pytest tests/services/homepage/test_homepage_fits_a_narrow_window.py
"""

import html

import pytest

from _chrome import needs_chrome, page_result
from _homepage_config import custom_css

pytestmark = needs_chrome

PHONE, TABLET, DESKTOP = 390, 900, 1280
LINKS = 15

_TAILWIND = """
* { box-sizing: border-box; margin: 0; padding: 0; }
.grid { display: grid; grid-template-columns: minmax(0, 1fr); column-gap: 0.5rem; }
.block { display: block !important; }
.mt-3 { margin-top: 0.75rem; }
.service-card { position: relative; overflow: clip; }
@media (min-width: 48rem) { .grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (min-width: 64rem) {
  .cols-3 { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .cols-5 { grid-template-columns: repeat(5, minmax(0, 1fr)); }
}
"""

_MEASURE = """
const seen = {};
for (const frame of document.querySelectorAll("iframe")) {
  const box = (el) => el.getBoundingClientRect();
  const doc = frame.contentDocument;
  const links = [...doc.querySelectorAll("#my-calendar ~ li.service")].map(box);
  seen[frame.width] = {
    link_height: Math.min(...links.map((b) => b.height)),
    link_rows: new Set(links.map((b) => Math.round(b.top))).size,
    links_bottom: Math.max(...links.map((b) => b.bottom)),
    calendar_height: box(doc.querySelector("#my-calendar > .service-card")).height,
    services_top: box(doc.querySelector("#services li")).top,
    services_bottom: box(doc.querySelector("#services li:last-child")).bottom,
  };
}
document.querySelector("pre").textContent = JSON.stringify(seen);
"""


def _tile(content: str = "", height: int = 40, attrs: str = "") -> str:
    return (
        f'<li class="service"{attrs}><div class="service-card"><div class="service-title"'
        f' style="height: {height}px">{content}</div></div></li>'
    )


def _group(name: str, columns: int, tiles: str) -> str:
    return (
        f'<div class="services-group subgroup" id="{name}"><div class="block">'
        f'<ul class="grid cols-{columns} mt-3 services-list">{tiles}</ul></div></div>'
    )


@pytest.fixture(scope="module")
def seen(tmp_path_factory) -> dict[str, dict[str, float]]:
    """What a reader sees of the Top Row, by window width."""
    top_row = _group("services", 3, _tile(height=112) * 12) + _group(
        "calendar",
        5,
        _tile(height=292, attrs=' id="my-calendar"') + _tile("link") * LINKS,
    )
    frame = (
        f"<!doctype html><style>{_TAILWIND}{custom_css()}</style>"
        f'<div class="services-group"><div class="block"><div class="grid">{top_row}</div></div></div>'
    )
    frames = "".join(
        f'<iframe width="{width}" height="800" srcdoc="{html.escape(frame)}"></iframe>'
        for width in (PHONE, TABLET, DESKTOP)
    )
    page = tmp_path_factory.mktemp("narrow") / "frames.html"
    page.write_text(
        "<!doctype html><pre></pre>"
        f"{frames}<script>onload = () => {{ {_MEASURE} }}</script>"
    )
    return page_result(page)


@pytest.mark.parametrize("width", [PHONE, TABLET, DESKTOP])
def test_every_link_is_visible_in_rows_of_five(seen, width):
    measured = seen[str(width)]
    assert measured["link_rows"] == LINKS / 5, measured
    assert measured["link_height"] >= 40, measured


def test_a_phone_shows_the_calendar_and_the_links_before_the_services(seen):
    phone = seen[str(PHONE)]
    assert phone["calendar_height"] >= 292, phone
    assert phone["links_bottom"] <= phone["services_top"], phone


@pytest.mark.parametrize("width", [TABLET, DESKTOP])
def test_the_two_columns_end_level_where_they_sit_side_by_side(seen, width):
    measured = seen[str(width)]
    assert measured["links_bottom"] == pytest.approx(
        measured["services_bottom"], abs=1
    ), measured
