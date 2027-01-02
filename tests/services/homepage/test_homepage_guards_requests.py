"""homepage's custom.js draws no error on a page about to be replaced, and signs in once.

A widget draws a failed request as an error, and Firefox fails every unfinished request the moment
a reload starts. These run the rendered script under node with a fake window whose `fetch` answers
as Authelia, Homepage or a dead server does, and whose reload fails what is unfinished.

Skipped where node is absent, like tests/repo/docs/test_fqdn_links_js.py.

Run: uv run pytest tests/services/homepage/test_homepage_guards_requests.py
"""

import json

import pytest

from _custom_js import needs_node, run_custom_js

pytestmark = needs_node

# `load(health, widget)` is one load of the page in one tab. `health` and `widget` name what the
# health route and a widget's request get, and either can change later. `ask()` is a widget's
# request, and its `state` is what the widget shows.
_HARNESS = """
const marks = new Map();
const sessionStorage = {
  getItem: (k) => marks.get(k) ?? null,
  setItem: (k, v) => marks.set(k, v),
  removeItem: (k) => marks.delete(k),
};
const settle = async () => { for (let i = 0; i < 20; i++) await new Promise(setImmediate); };
function load(health, widget) {
  const page = { health, widget, reloads: 0, asked: 0 };
  let clock = 0, timers = [], unfinished = [];
  const cut = () => new Promise((_, no) => unfinished.push(() => no(new TypeError("cut off"))));
  const down = () => Promise.reject(new TypeError("Failed to fetch"));
  const http = (status) =>
    Promise.resolve({ type: "basic", status, ok: status === 200, json: async () => status });
  const answer = {
    "signed out": (init) => init && init.redirect === "manual"
      ? Promise.resolve({ type: "opaqueredirect", status: 0, ok: false }) : down(),
    ok: () => http(200), 401: () => http(401), 502: () => http(502),
    down, slow: cut,
  };
  const win = {
    sessionStorage,
    setTimeout: (f, ms, ...args) => timers.push({ at: clock + ms, f: () => f(...args) }),
    location: { reload: () => { page.reloads++; unfinished.forEach((f) => f()); } },
    fetch: (path, init) => {
      if (path === "/api/healthcheck") return answer[page.health](init);
      page.asked++;
      return answer[page.widget](init);
    },
  };
  m.exports.guardRequests(win);
  page.wait = async (seconds) => {
    await settle();
    for (let i = 0; i < seconds; i++) {
      clock += 1000;
      const due = timers.filter((t) => t.at <= clock);
      timers = timers.filter((t) => t.at > clock);
      due.forEach((t) => t.f());
      await settle();
    }
  };
  page.ask = () => {
    const request = { state: "last good" };
    win.fetch("/api/widget").then((r) => r.json())
      .then((v) => (request.state = v), () => (request.state = "error"));
    return request;
  };
  return page;
}
const print = (value) => console.log(JSON.stringify(value));
"""


def _run(body: str, *args: str):
    return run_custom_js(f"{_HARNESS}(async () => {{ {body} }})();", *args)


def test_a_request_the_trip_to_sign_in_cuts_off_stays_pending():
    body = """
    const page = load("ok", "slow");
    await page.wait(1);
    const unfinished = page.ask();
    page.health = page.widget = "signed out";
    page.ask();
    await page.wait(5);
    print([page.reloads, unfinished.state]);
    """
    assert _run(body) == [1, "last good"]


def test_a_request_that_failed_once_is_sent_again():
    body = """
    const page = load("ok", "down");
    const request = page.ask();
    page.widget = "ok";
    await page.wait(1);
    print([page.reloads, request.state]);
    """
    assert _run(body) == [0, 200]


@pytest.mark.parametrize("answer", ["signed out", "401"])
def test_a_failed_sign_in_makes_no_reload_loop(answer):
    body = """
    const seen = [];
    let page = load("ok", "ok");
    await page.wait(1);
    for (let i = 0; i < 3; i++) {
      page.health = page.widget = process.argv[1];
      const request = page.ask();
      await page.wait(5);
      seen.push([page.reloads, request.state === "last good"]);
      page = load(process.argv[1], process.argv[1]);
    }
    print(seen);
    """
    assert _run(body, answer) == [[1, True], [0, False], [0, False]]


@pytest.mark.parametrize(
    ("health", "widget", "shown"),
    [
        ("down", "down", "error"),
        ("slow", "down", "error"),
        ("502", "502", 502),
        ("ok", "down", "error"),
        ("ok", "401", 401),
    ],
)
def test_an_outage_or_a_widgets_own_401_is_shown_and_keeps_the_page(
    health, widget, shown
):
    body = """
    const [health, widget] = JSON.parse(process.argv[1]);
    const page = load("ok", "ok");
    await page.wait(1);
    Object.assign(page, { health, widget });
    const request = page.ask();
    await page.wait(15);
    print([page.reloads, request.state]);
    """
    assert _run(body, json.dumps([health, widget])) == [0, shown]
