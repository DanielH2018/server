"""homepage's custom.js refreshes every widget on a timer, without reloading the page.

A widget with no timer of its own fetches again when `focus` fires on the window. These run the
rendered script under node against a real EventTarget, whose dispatched events are untrusted as
a browser's are.

Skipped where node is absent, like test_homepage_reload_on_return.py.

Run: uv run pytest tests/services/homepage/test_homepage_refreshes_widgets.py
"""

from _custom_js import needs_node, run_custom_js
from _homepage_config import widgets_yaml

pytestmark = needs_node

_HARNESS = """
const seen = { every_s: 0, focuses: 0, reloads: 0 };
const win = new EventTarget();
let clock = 0, tick;
win.location = { reload: () => seen.reloads++ };
win.setInterval = (f, ms) => { tick = f; seen.every_s = ms / 1000; };
win.addEventListener("focus", () => seen.focuses++);
const doc = Object.assign(new EventTarget(), { visibilityState: "visible" });
m.exports.reloadOnReturn(doc, win, () => clock);
m.exports.refreshWidgets(win);
for (let i = 0; i < 3; i++) { clock += seen.every_s * 1000; tick(); }
console.log(JSON.stringify(seen));
"""


def test_every_tick_fires_focus_and_none_reloads_the_page():
    assert run_custom_js(_HARNESS) == {"every_s": 300, "focuses": 3, "reloads": 0}


def test_the_weather_cache_expires_before_the_next_refresh():
    [weather] = [w["openmeteo"] for w in widgets_yaml() if "openmeteo" in w]
    assert weather["cache"] * 60 < run_custom_js(_HARNESS)["every_s"]
