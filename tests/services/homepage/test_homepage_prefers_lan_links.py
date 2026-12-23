"""homepage's custom.js opens a service on its `.local.` name only while the LAN answers.

These run the rendered script under node with a fake document and a fake fetch. Each step sets
how the LAN probe ends, returns to the tab, then clicks the link and records its href.

Skipped where node is absent, like test_homepage_reload_on_return.py.

Run: uv run pytest tests/services/homepage/test_homepage_prefers_lan_links.py
"""

import json

import pytest

from _custom_js import needs_node, run_custom_js
from _homepage_config import domain, tiles

pytestmark = needs_node

_HARNESS = """
const [href, steps] = JSON.parse(process.argv[1]);
const handlers = {};
const doc = {
  visibilityState: "visible",
  addEventListener: (type, f) => (handlers[type] ||= []).push(f),
};
const link = { href, closest: () => link };
let answer = steps[0];
const fetch = () => {
  if (answer === "down") return Promise.reject(new TypeError("unreachable"));
  if (answer === "pending") return new Promise(() => {});
  return Promise.resolve({ ok: answer === "lan" });
};
(async () => {
  const seen = [];
  m.exports.preferLan(doc, fetch);
  for (const [i, step] of steps.entries()) {
    answer = step;
    if (i > 0) handlers.visibilitychange.forEach((f) => f());
    await new Promise(setImmediate);
    handlers.click.forEach((f) => f({ target: link }));
    seen.push(link.href);
  }
  console.log(JSON.stringify(seen));
})();
"""


def _hrefs(href: str, *steps: str) -> list[str]:
    """The link's href after each step: the probe ends `lan`, `error`, `down` or `pending`."""
    return run_custom_js(_HARNESS, json.dumps([href, steps]))


def test_a_link_takes_the_lan_name_and_keeps_its_path():
    assert _hrefs(f"https://qui.{domain()}/dashboard", "lan") == [
        f"https://qui.local.{domain()}/dashboard"
    ]


@pytest.mark.parametrize("probe", ["down", "error", "pending"])
def test_a_link_stays_public_without_an_answer_from_the_lan(probe):
    href = f"https://jellyfin.{domain()}/"
    assert _hrefs(href, probe) == [href]


def test_leaving_the_lan_restores_the_public_link():
    href = f"https://jellyfin.{domain()}/"
    assert _hrefs(href, "lan", "pending")[-1] == href


@pytest.mark.parametrize("label", ["n8n", "longhorn.local"])
def test_a_link_with_one_working_name_is_left_alone(label):
    href = f"https://{label}.{domain()}/"
    assert _hrefs(href, "lan", "down") == [href, href]


def test_a_link_to_another_site_is_left_alone():
    assert _hrefs("https://github.com/", "lan") == ["https://github.com/"]


def test_the_public_only_exception_matches_a_tile():
    assert f"https://n8n.{domain()}/" in {body.get("href") for _, body in tiles()}
