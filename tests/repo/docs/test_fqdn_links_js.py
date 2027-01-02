"""Tests for docs/assets/fqdn-links.js — the browser half of the route links.

The docs site answers on `docs.<domain>` and `docs.local.<domain>`, and the script recovers
the domain from whichever one the reader arrived on. `zensical build --strict` does not check a
link assembled at runtime. The real script runs under node against a stubbed DOM.
"""

import json
import shutil
import subprocess

import pytest

from lib.repo_paths import REPO

SCRIPT = REPO / "docs" / "assets" / "fqdn-links.js"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)

# A DOM with one span on the page and nothing else.
_HARNESS = """
const [hostname, dataHost] = process.argv.slice(1);
let replacement = null;
const span = {
  getAttribute: (k) => (k === "data-host" ? dataHost : null),
  replaceWith: (node) => { replacement = node; },
};
globalThis.document = {
  readyState: "complete",
  addEventListener: () => {},
  querySelectorAll: (selector) => (selector.indexOf("span") === 0 ? [span] : []),
  createElement: () => ({ href: null, textContent: null, target: null, rel: null }),
};
globalThis.window = { location: { hostname: hostname } };
require(SCRIPT_PATH);
console.log(JSON.stringify(replacement));
"""


def _linkify(hostname: str, data_host: str) -> dict | None:
    """The element the script produced for the span, or None if it left the span alone."""
    harness = _HARNESS.replace("SCRIPT_PATH", json.dumps(str(SCRIPT)))
    result = subprocess.run(
        ["node", "-e", harness, "--", hostname, data_host],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        pytest.fail(f"node failed: {result.stderr.strip()[:800]}")
    return json.loads(result.stdout.strip())


def test_the_public_docs_name_produces_a_public_link():
    link = _linkify("docs.example.com", "sonarr")
    assert link is not None
    assert link["href"] == "https://sonarr.example.com"
    assert link["textContent"] == "sonarr.example.com"


def test_the_lan_docs_name_produces_a_lan_link():
    """Both names must resolve to one domain, or one tier's links all break."""
    link = _linkify("docs.local.example.com", "sonarr.local")
    assert link is not None
    assert link["href"] == "https://sonarr.local.example.com"


def test_a_data_host_that_is_not_dns_labels_is_skipped():
    """The attribute becomes the href's authority, so a "/" or "@" in it would send the
    link somewhere other than the text it shows."""
    assert _linkify("docs.example.com", "evil.test/x#") is None
    assert _linkify("docs.example.com", "user@evil.test") is None
