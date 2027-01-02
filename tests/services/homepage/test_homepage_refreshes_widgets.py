"""homepage's custom.js refreshes every widget on a timer, and restarts the calendar with it.

A widget with no timer of its own fetches again when `focus` fires on the window. The calendar
drops an old event only when its tile mounts again, which Homepage does when the tile's name
changes. These run the rendered script under node, with a page that fetches as Homepage does.

Skipped where node is absent, like tests/repo/docs/test_fqdn_links_js.py.

Run: uv run pytest tests/services/homepage/test_homepage_refreshes_widgets.py
"""

import json

from _custom_js import needs_node, run_custom_js
from _homepage_config import tiles

pytestmark = needs_node

# Each focus asks for the tile list and a calendar feed, as Homepage does. `log` holds the order
# in which the feed's answer and each tile list's names reach the page.
_HARNESS = """
const [calendar, id] = JSON.parse(process.argv[1]);
const log = [], win = new EventTarget();
let tick, every_s, hidden = false;
win.setInterval = (f, ms) => { tick = f; every_s = ms / 1000; };
win.setTimeout = setTimeout;
const list = [{ name: "Top Row", services: [], groups: [
  { name: "Links", services: [{ name: "Other", id: "other" }, { name: calendar, id }], groups: [] },
] }];
win.fetch = async (path) => {
  if (path !== "/api/services") await new Promise((r) => setTimeout(r, 300));
  return new Response(JSON.stringify(path === "/api/services" ? list : "feed"));
};
m.exports.refreshWidgets(win);
win.addEventListener("focus", () => {
  if (hidden) return;
  win.fetch("/api/services").then((r) => r.json())
    .then((got) => log.push(got[0].groups[0].services.map((t) => t.name)));
  win.fetch("/api/services/proxy?group=Calendar&service=" + calendar + "&index=0&endpoint=x")
    .then((r) => r.json()).then(() => log.push("feed"));
});
const wait = () => new Promise((r) => setTimeout(r, 700));
const focus = () => win.dispatchEvent(new Event("focus"));
"""


def _run(body: str):
    [(name, tile)] = [
        (name, tile)
        for name, tile in tiles()
        if tile.get("widget", {}).get("type") == "calendar"
    ]
    return run_custom_js(
        f"{_HARNESS}(async () => {{ {body} }})();",
        json.dumps([name, tile["id"]]),
    )


def test_each_timed_refresh_renames_the_calendar_alone_after_its_feed_arrives():
    body = """
    tick(); await wait(); tick(); await wait();
    console.log(JSON.stringify([every_s, log]));
    """
    renamed, plain = ["Other", "Calendar "], ["Other", "Calendar"]
    assert _run(body) == [300, ["feed", renamed, "feed", plain]]


def test_a_focus_between_refreshes_keeps_the_calendars_name():
    body = """
    focus(); await wait(); tick(); await wait(); focus(); await wait();
    console.log(JSON.stringify(log.filter((entry) => entry !== "feed").map((t) => t[1])));
    """
    assert _run(body) == ["Calendar", "Calendar ", "Calendar "]


def test_a_tab_hidden_at_the_refresh_renames_the_calendar_when_shown():
    body = """
    hidden = true; tick(); tick(); hidden = false; focus(); await wait();
    console.log(JSON.stringify(log));
    """
    assert _run(body) == ["feed", ["Other", "Calendar "]]
