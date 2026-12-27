"""homepage's custom.js sends a signed-out tab to the sign-in page once, and never for an outage.

These run the rendered script under node with a fake window whose `fetch` answers as Authelia,
Homepage or a dead server does. Each load of the page shares one sessionStorage, as a tab does.

Skipped where node is absent, like test_homepage_reload_on_return.py.

Run: uv run pytest tests/services/homepage/test_homepage_signs_in_once.py
"""

import json

import pytest

from _custom_js import needs_node, run_custom_js

pytestmark = needs_node

# Each load is a list of rounds, a minute apart. A round is what the health route answers, then
# what three widget requests get. Prints the reloads each load made.
_HARNESS = """
const down = () => Promise.reject(new TypeError("Failed to fetch"));
const http = (status) => Promise.resolve({ type: "basic", status, ok: status === 200 });
const answer = {
  "signed out": (init) => init && init.redirect === "manual"
    ? Promise.resolve({ type: "opaqueredirect", status: 0, ok: false }) : down(),
  down, ok: () => http(200), 401: () => http(401), 502: () => http(502),
};
const marks = new Map();
const sessionStorage = {
  getItem: (k) => marks.get(k) ?? null,
  setItem: (k, v) => marks.set(k, v),
  removeItem: (k) => marks.delete(k),
};
const settle = () => new Promise((done) => setImmediate(done));
(async () => {
  const seen = [];
  let clock = 0;
  for (const rounds of JSON.parse(process.argv[1])) {
    let reloads = 0;
    let [health, widget] = rounds[0];
    const win = { sessionStorage, location: { reload: () => reloads++ } };
    win.fetch = (path, init) =>
      answer[path === "/api/healthcheck" ? health : widget](init);
    m.exports.signInOnce(win, () => clock);
    await settle();
    for ([health, widget] of rounds) {
      clock += 60 * 1000;
      for (let i = 0; i < 3; i++) await win.fetch("/api/widget").catch(() => {});
      await settle();
    }
    seen.push(reloads);
  }
  console.log(JSON.stringify(seen));
})();
"""

OK = ("ok", "ok")


def _reloads(*loads: list[tuple[str, str]]) -> list[int]:
    return run_custom_js(_HARNESS, json.dumps(loads))


@pytest.mark.parametrize("answer", ["signed out", "401"])
def test_a_failed_sign_in_makes_no_reload_loop(answer):
    expired = (answer, answer)
    assert _reloads([OK, expired], [expired], [expired]) == [1, 0, 0]


@pytest.mark.parametrize(
    "outage", [("down", "down"), ("502", "502"), ("ok", "down"), ("ok", "401")]
)
def test_an_outage_or_a_widgets_own_401_keeps_the_page(outage):
    assert _reloads([OK, outage, outage]) == [0]
