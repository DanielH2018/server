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
# what three widget requests get. Prints the reloads and health probes each load made.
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
  setItem: (k, v) => {
    if (process.argv[2] === "blocked") throw new Error("storage is blocked");
    marks.set(k, v);
  },
  removeItem: (k) => marks.delete(k),
};
const settle = () => new Promise((done) => setImmediate(done));
(async () => {
  const seen = [];
  let clock = 0;
  for (const rounds of JSON.parse(process.argv[1])) {
    const load = { reloads: 0, probes: 0 };
    let [health, widget] = rounds[0];
    const win = { sessionStorage, location: { reload: () => load.reloads++ } };
    win.fetch = (path, init) => {
      if (path !== "/api/healthcheck") return answer[widget](init);
      load.probes++;
      return answer[health](init);
    };
    m.exports.signInOnce(win, () => clock);
    await settle();
    for ([health, widget] of rounds) {
      clock += 60 * 1000;
      for (let i = 0; i < 3; i++) await win.fetch("/api/widget").catch(() => {});
      await settle();
    }
    seen.push(load);
  }
  console.log(JSON.stringify(seen));
})();
"""

OK = ("ok", "ok")
SIGNED_OUT = ("signed out", "signed out")


def _loads(*loads: list[tuple[str, str]], storage: str = "open") -> list[dict]:
    return run_custom_js(_HARNESS, json.dumps(loads), storage)


def _reloads(*loads: list[tuple[str, str]], storage: str = "open") -> list[int]:
    return [load["reloads"] for load in _loads(*loads, storage=storage)]


@pytest.mark.parametrize("answer", ["signed out", "401"])
def test_a_tab_whose_sign_in_expires_goes_to_sign_in_once(answer):
    assert _reloads([OK, (answer, answer), (answer, answer)]) == [1]


def test_a_failed_sign_in_makes_no_reload_loop():
    assert _reloads([OK, SIGNED_OUT], [SIGNED_OUT], [SIGNED_OUT]) == [1, 0, 0]


def test_a_sign_in_that_expires_again_goes_to_sign_in_again():
    assert _reloads([OK, SIGNED_OUT], [OK, SIGNED_OUT]) == [1, 1]


@pytest.mark.parametrize(
    "outage", [("down", "down"), ("502", "502"), ("ok", "down"), ("ok", "401")]
)
def test_an_outage_or_a_widgets_own_401_keeps_the_page(outage):
    assert _reloads([OK, outage, outage]) == [0]


def test_a_burst_of_failures_adds_one_probe():
    [load] = _loads([OK, ("down", "down")])
    on_load, after_the_burst = 1, 1
    assert load["probes"] == on_load + after_the_burst


def test_blocked_storage_never_reloads_because_nothing_could_stop_the_second():
    assert _reloads([OK, SIGNED_OUT], storage="blocked") == [0]
