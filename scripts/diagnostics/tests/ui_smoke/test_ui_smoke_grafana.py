"""Live Grafana smoke: does a dashboard actually draw its panels, past Grafana's own login?

**Split out of `test_ui_smoke.py`** rather than written apart from it: that module sat at the
module-length ratchet's ceiling, and this tier is the self-contained half. It shares that
module's `McpClient` and wrapper path by importing them, exactly as `test_ui_smoke_helpers.py`
already does.

The tiers in `test_ui_smoke.py` stop at Grafana's login page, which proves ingress -> Authelia
-> backend and nothing about a dashboard. That gap is not incidental: dead Angular panels can
sit behind a 1/1 pod, and a login-page check cannot see them. This tier logs in and counts
rendered panels.

**No credential is typed anywhere.** Grafana logs in through Authelia's OIDC provider, so this
tier signs out and navigates to `/login/generic_oauth`, and the Authelia session `ui_mcp.sh`
already minted completes the round trip on its own.

The sign-out is not tidiness. Grafana's session cookie persists in the browser profile for
days, so reusing it would skip the Authelia hop on every run after the first and leave a tier
that claims to exercise OIDC while exercising nothing.

    uv run pytest -m ui -k grafana

That command is also how a Claude session verifies a Grafana board it changed — driving the
browser by hand still lands on Grafana's own login page, because the admin form stays on as
break-glass. See `docs/claude/claude-tooling.md` -> *The Grafana panel tier*.
"""

import time

import pytest


from diagnostics.grafana_panel_report import classify
from diagnostics.ui_login import AGENT_USER
from test_ui_smoke import WRAPPER, McpClient

pytestmark = pytest.mark.ui


@pytest.fixture(scope="module")
def domain() -> str:
    from lib import estate

    return estate.domain()


# Hardcoded for the reason `test_ui_smoke.SERVICES` is: deriving would enlist every new board into a
# suite CI never runs.
GRAFANA_DASHBOARDS = [
    # The first four were observed live.
    ("longhorn-storage", 13),
    ("claude-code-otel", 25),
    ("ddmlqvk12uozka", 18),  # traefik-custom
    # 4 panels, every one a `row`: it draws no panel header until a row is expanded, so 0 means
    # assert on rows instead.
    ("6L2GdB47z", 0),  # crowdsec-details-per-machine
    # The shape the four above do not have: no `row` at all, so
    # every panel must draw on load and `min_headers` is the board's whole panel count.
    # DECIDED: `speedtest-tracker` is not enrolled, and its `table` panel is not why
    # `exportarr-arr-stack` is. Two of the four boards above already carry a `table`
    # (claude-code-otel, traefik-custom), so `table` is not a new shape — flatness is.
    # speedtest-tracker is that same flat shape carrying only `stat` and `timeseries`, both
    # enrolled twice over, so under this list's own one-per-shape rule it adds nothing while
    # costing another board in the single browser the 2Gi limit bounds. Re-enrol it only
    # against a shape argument, not because it is unenrolled.
    # Enrol at 999 and read the observed count out of the failure (`the dashboard mounted but
    # drew N panel header(s)`) to re-measure this list; a derivation from the board's panel
    # count only holds while it carries no `row`.
    ("exportarr-arr-stack", 15),
]

_PANEL_SAMPLES = 6
_PANEL_SAMPLE_INTERVAL = 1.5
# The un-mounted signature is a client-side race that never resolves by waiting, only by navigating
# again.
_MOUNT_ATTEMPTS = 3

_PANEL_STATE_JS = """() => {
    const hdr = '[data-testid^="data-testid Panel header "]';
    return JSON.stringify({
      ready: document.readyState,
      path: location.pathname,
      testids: document.querySelectorAll('[data-testid]').length,
      headers: document.querySelectorAll(hdr).length,
      rows: document.querySelectorAll('[data-testid^="data-testid dashboard-row"]').length,
      statusError: document.querySelectorAll(
        '[data-testid="data-testid Panel status error"]').length,
      errorTexts: [...document.querySelectorAll(
        '[data-testid="data-testid Panel data error message"]')]
        .map(e => e.innerText.trim().slice(0, 120)),
      pluginNotFound: document.body.innerText.includes('Panel plugin not found'),
    });
}"""


class GrafanaPage:
    """A logged-in Grafana, wrapping the MCP client with the two things this tier needs.

    An evaluate that returns parsed JSON, and a navigate that survives the un-mounted race.
    """

    def __init__(self, client: McpClient, base: str) -> None:
        self.client = client
        self.base = base

    def evaluate(self, js: str):
        return self.client.evaluate(js)

    def _settle_on_grafana(self) -> str:
        """Navigate to Grafana and return once the page really is Grafana.

        `browser_navigate` returns before the document is necessarily the one asked for, and
        a `fetch('/login')` evaluated a moment too early POSTs to whatever origin the browser
        is still on — which answers 404 and reads exactly like a wrong password.
        """
        seen = "nothing"
        for _ in range(_MOUNT_ATTEMPTS):
            # Via about:blank: a stale coalesced connection produces the 421 the fetches below retry
            # past.
            self.client.navigate("about:blank")
            self.client.navigate(self.base + "/")
            for _ in range(_PANEL_SAMPLES):
                time.sleep(_PANEL_SAMPLE_INTERVAL)
                where = self.evaluate(
                    "() => JSON.stringify({host: location.host,"
                    " ready: document.readyState})"
                )
                seen = f"{where['host']} ({where['ready']})"
                if (
                    where["host"].startswith("grafana.")
                    and where["ready"] == "complete"
                ):
                    return seen
        raise AssertionError(
            f"never landed on Grafana to log in — the browser sat on {seen}. Landing on "
            f"auth.local.* means the Authelia session lapsed; re-mint it with "
            f"`uv run python scripts/diagnostics/ui_login.py`."
        )

    # `ui_mcp.sh` pins every `*.local.<domain>` to one VIP and certificate, so Chromium coalesces
    # HTTP/2 connections and Traefik answers 421; the browser drops it, so a retry works.
    _FETCH = """async (url, opt) => {
      for (let i = 0; i < 5; i++) {
        const r = await fetch(url, Object.assign({cache: 'no-store'}, opt));
        if (r.status !== 421) return r;
        await new Promise(done => setTimeout(done, 400));
      }
      return null;
    }"""

    def _signed_in_as(self):
        """The logged-in Grafana user's login name, or None when the session is anonymous."""
        return self.evaluate(
            "async () => { const fetchOk = %s;"
            " const r = await fetchOk('/api/user', {});"
            " if (!r || r.status !== 200) return JSON.stringify(null);"
            " return JSON.stringify((await r.json()).login); }" % self._FETCH
        )

    def role(self) -> str | None:
        """The signed-in user's role in the one Grafana organisation."""
        return self.evaluate(
            "async () => { const fetchOk = %s;"
            " const r = await fetchOk('/api/user/orgs', {});"
            " if (!r || r.status !== 200) return JSON.stringify(null);"
            " return JSON.stringify((await r.json())[0].role); }" % self._FETCH
        )

    def login(self) -> str:
        """Log in through Authelia and return the identity Grafana ended up with.

        **Unconditionally, even when the browser already holds a Grafana session.**
        `ui_mcp.sh`'s profile persists Grafana's session cookie and Grafana's default lifetime
        is days, so a reuse shortcut here would skip the Authelia round trip on every run
        after the first — leaving a tier that claims to exercise OIDC and does not, which is
        exactly how a broken login would go unnoticed. The hop costs one redirect chain,
        because the Authelia session is already held.
        """
        self._settle_on_grafana()
        self.client.navigate(self.base + "/logout")
        # A full navigation, not a fetch: only the browser can carry the Authelia cookie through the
        # 302 chain.
        self.client.navigate(self.base + "/login/generic_oauth")
        self._settle_on_grafana()
        who = self._signed_in_as()
        assert who, (
            "the Authelia OIDC round trip left Grafana with no session. Either the browser's "
            "Authelia cookie lapsed — re-mint it with `uv run python "
            "scripts/diagnostics/ui_login.py` — or the `grafana` client in Authelia and the "
            "GF_AUTH_GENERIC_OAUTH_* env have drifted apart."
        )
        return who

    def open_dashboard(self, uid: str, min_headers: int):
        """Navigate and sample until the page yields a verdict that is not a retry.

        `about:blank` first: navigating straight from one Grafana URL to another leaves the
        SPA on the old view, which reads as a dashboard that rendered someone else's panels.
        """
        last = None
        for _ in range(_MOUNT_ATTEMPTS):
            self.client.navigate("about:blank")
            self.client.navigate(f"{self.base}/d/{uid}/?from=now-6h&to=now")
            for _ in range(_PANEL_SAMPLES):
                time.sleep(_PANEL_SAMPLE_INTERVAL)
                last = classify(self.evaluate(_PANEL_STATE_JS), min_headers=min_headers)
                # Only a pass ends the sampling: a page part-way through loading looks like a broken
                # one.
                if last.ok:
                    return last
            assert last is not None
            if not last.worth_renavigating:
                return last
        return last


@pytest.fixture(scope="module")
def grafana(domain):
    """A Grafana logged in as `claude-agent`, which it maps to Viewer.

    Module-scoped for the same reason `browser` is: one Chromium and one login for the
    whole tier.
    """
    client = McpClient([str(WRAPPER)])
    try:
        client.call(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "ui-smoke-grafana", "version": "1"},
            },
        )
        client.notify("notifications/initialized")
        page = GrafanaPage(client, f"https://grafana.local.{domain}")
        assert page.login() == AGENT_USER, (
            "Grafana logged in as someone other than claude-agent — check "
            "GF_AUTH_GENERIC_OAUTH_LOGIN_ATTRIBUTE_PATH and the client's `profile` scope"
        )
        assert page.role() == "Viewer", "claude-agent can change Grafana"
        yield page
    finally:
        client.close()


@pytest.mark.parametrize(
    "uid,min_headers", GRAFANA_DASHBOARDS, ids=[u for u, _ in GRAFANA_DASHBOARDS]
)
def test_grafana_dashboard_renders_its_panels(grafana, uid, min_headers):
    """The claim the one_factor tier cannot make: this dashboard drew its panels.

    Readiness, the pod, the startup log and the `validate-grafana-dashboards` hook all read
    green when Grafana serves a dashboard whose panel type it no longer implements and the
    frontend simply draws nothing.
    """
    verdict = grafana.open_dashboard(uid, min_headers)
    assert verdict is not None, f"{uid}: no sample was taken at all"
    assert not verdict.retryable, (
        f"{uid}: the Grafana app never mounted across {_MOUNT_ATTEMPTS} navigations — "
        f"{verdict.detail}. That is normally the harness race, so a persistent one is "
        f"itself the finding."
    )
    assert verdict.ok, f"{uid}: {verdict.detail}"
