"""The deploy page laid out at phone sizes in a real Chrome.

Each size is a frame of that size, because a frame's media queries read its own width and height.
The page's reads answer from the bodies below, so nothing here needs the daemon. Skipped where no
Chrome is installed; a GitHub runner has one.
"""

import html
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from test_deploy_ui_page_js import PAGE, STAGES, _change, _inflight, _row, _run

CHROME = next(
    (
        found
        for name in ("google-chrome", "chromium", "chromium-browser")
        if (found := shutil.which(name))
    ),
    None,
) or next(
    (
        str(shell)
        for shell in sorted(
            Path.home().glob(
                ".cache/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell"
            )
        )
    ),
    None,
)

pytestmark = pytest.mark.skipif(CHROME is None, reason="no Chrome is installed")

UPRIGHT = ["360x740", "390x844", "430x932"]
SIDEWAYS = ["740x360", "844x390", "932x430"]
DESKTOP = "1280x900"

TITLE = (
    "Move the example exporter to its own namespace and keep its alert rule beside it"
)
WAITS_ON = "the turn, held by PR #9001's serial landing"

# Runs inside each frame, then hands the frame's measurements to the page around it.
_MEASURE = """
setTimeout(() => {
  const root = document.documentElement, shown = e => e.getClientRects().length > 0;
  const all = s => [...document.querySelectorAll(s)].filter(shown);
  const name = e => (e.textContent.trim() || e.className).slice(0, 30);
  parent.done(SIZE, {
    sideways: root.scrollWidth - root.clientWidth,
    cut: all('main *').filter(e => e.getBoundingClientRect().right > innerWidth + 1).map(name),
    small: all('button:not(.head)').filter(e => e.getBoundingClientRect().height < 32).map(name),
    sorts: all('.sorts button').map(name),
    headers: all('#changes th').length,
    bare: all('td[data-l]').filter(e => !e.textContent.trim()).map(e => e.dataset.l),
    waits: all('#changes td span[title*=turn]').map(e => getComputedStyle(e, '::after').content),
  });
}, 300);
"""


def _bodies() -> dict:
    landings = [_row("9001", "turn", state="testing"), _row("9004", "waiting", 1)]
    inflight = _inflight([row | {"title": TITLE} for row in landings]) | {
        "locks_watched": ["tree.lock"],
        "runs": [_run("land", "9001", 4321), _run("lock", "", 9)],
    }
    row = _change("9004", "landing", 40, TITLE) | {
        "key": "pr:9004",
        "state": "ahead",
        "label": "ahead",
        "waits_on": WAITS_ON,
        "branch": "worktree-fanout-9004-move-example-exporter",
    }
    failed = row | {
        "key": "pr:9003",
        "pr": "9003",
        "label": "deploy-failed",
        "tone": "bad",
        "waits_on": "the operator, to apply it by hand",
        "needs_action": True,
        "dismiss": "9003",
    }
    return {
        "/api/inflight": inflight,
        "/api/changes": {"changes": [row, failed], "stages": STAGES},
        "/api/landings": {"landings": []},
        "/api/games": {"games": []},
    }


@pytest.fixture(scope="module")
def measured(tmp_path_factory) -> dict[str, dict]:
    """What each size of the page measures, by size."""
    reads = f"""<script>const BODIES = {json.dumps(_bodies())};
      window.fetch = async path => ({{json: async () => BODIES[path]}});</script>"""
    frames = []
    for size in [*UPRIGHT, *SIDEWAYS, DESKTOP]:
        width, height = size.split("x")
        measure = f"<script>const SIZE = '{size}';{_MEASURE}</script></main>"
        page = PAGE.read_text().replace("<body>", f"<body>{reads}")
        page = html.escape(page.replace("</main>", measure))
        frames.append(
            f'<iframe width={width} height={height} srcdoc="{page}"></iframe>'
        )
    host = tmp_path_factory.mktemp("phone") / "sizes.html"
    host.write_text(
        "<!doctype html><pre></pre><script>const all = {};"
        "window.done = (size, m) => { all[size] = m;"
        " document.querySelector('pre').textContent = JSON.stringify(all); };</script>"
        + "".join(frames)
    )
    assert CHROME
    out = subprocess.run(
        [CHROME, "--headless", "--no-sandbox", "--disable-gpu", "--dump-dom"]
        + [f"--user-data-dir={host.parent / 'profile'}", "--virtual-time-budget=2000"]
        + [host.as_uri()],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    found = re.search(r"<pre>(\{.*?\})</pre>", out.stdout, re.S)
    assert found, out.stderr[-2000:]
    return json.loads(html.unescape(found.group(1)))


@pytest.mark.parametrize("size", [*UPRIGHT, *SIDEWAYS])
def test_a_phone_shows_every_row_whole_with_buttons_a_finger_can_hit_is_clean(
    measured, size
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    page = measured[size]
    assert page["sideways"] == 0 and page["cut"] == []
    assert page["small"] == [] and page["bare"] == []


@pytest.mark.parametrize("size", [UPRIGHT[0], SIDEWAYS[1]])
def test_a_phone_reaches_the_sorts_and_the_text_a_mouse_would_hover_for_is_clean(
    measured, size
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    page = measured[size]
    assert page["headers"] == 0 and page["sorts"] == ["change", "stage", "in state"]
    # The computed value names the attribute's text on some Chrome versions and attr() on others.
    assert len(page["waits"]) == 1 and page["waits"][0] != "none"


def test_a_desktop_window_keeps_its_table_header_and_no_phone_controls_is_clean(
    measured,
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    page = measured[DESKTOP]
    assert page["headers"] == 7 and page["sorts"] == []
    assert page["waits"] == ["none"]
