"""Live UI smoke: does a service's page actually render, behind a real login?

**Deselected by default.** These need things a GitHub runner does not have — the host's age
key (the fixture reads `domain` from SOPS), LAN reachability of the MetalLB ingress VIP, and
the Node `@playwright/mcp` install — so `addopts` carries `-m 'not ui'`. Everything imported
here is stdlib or pytest, so collection itself cannot fail on a machine with no browser.
`tests/leakguard.py` exempts the `ui` marker from its PATH shims, because the `domain`
fixture below decrypts SOPS before anything renders.

    uv run pytest -m ui                      # run them
    uv run pytest -m ui -k homepage          # one service

They drive `ui_mcp.sh` over its MCP stdio interface rather than binding a browser in Python.
That keeps the repo to ONE Chromium — the Node one `@playwright/mcp` already installs — and
it exercises the surface Claude actually uses, so a break in the wrapper's DNS pin, its
session minting, or its launch config fails here rather than silently degrading a session.

**What these assert, precisely.** That the route serves the app's own HTML: ingress →
Authelia → backend → a page with the expected title at the expected path. That is strictly
weaker than "the logged-in UI works", because several services carry their OWN login behind
Authelia — FreshRSS lands on `/i/`, karakeep on `/signin`. So
the expectations below pin the EXACT title rather than a substring of the service name:
`FreshRSS` alone also matches `Login · FreshRSS`, which is how a broken app scores green.

What this catches that `probe.py health <svc>` cannot: readiness flips a Deployment to
Available before anything renders, which is how 19 dead Grafana panels sat behind a 1/1 pod.
Those panels are the tier this module does NOT hold: `test_ui_smoke_grafana.py` logs into
Grafana and counts what a dashboard drew.
"""

import json
import re
import subprocess
import time

import pytest
from lib.repo_paths import REPO as REPO_ROOT
from lib.proc_testing import run

pytestmark = pytest.mark.ui

WRAPPER = REPO_ROOT / "scripts" / "diagnostics" / "ui_mcp.sh"

# Hardcoded, not derived from containers_list: deriving would enlist every new service into a suite
# CI never runs.
SERVICES = [
    # DECIDED: homepage's expectation stays `My Awesome Homepage`; do NOT relax it to
    # `Homepage`. `Homepage` is the app's OWN fallback — `initialSettings.title || "Homepage"`
    # at `src/pages/index.jsx:410` in gethomepage/homepage v1.13.2, the revision this cluster
    # runs — so seeing it means the page rendered with NO settings at all, which is the
    # failure this entry exists to catch. The live pod's
    # `__NEXT_DATA__.props.pageProps.initialSettings.title` reads `My Awesome Homepage`, and
    # `title:` at `k8s/roles/homepage/templates/config/settings.yaml.j2:2` is what puts it
    # there. A `Homepage` failure is not a stale expectation: relaxing this line or deleting that
    # setting would make the check permanently green on the broken state.
    #
    # The MECHANISM behind a `Homepage` failure here is not an
    # unreadable config Secret: the image bakes a config-less render of `/` (`en.json` reads
    # `"initialSettings":{}`), and upstream re-renders only for a browser whose stored
    # `/api/hash` value mismatches the pod's. This suite drives a FRESH Chromium with no
    # localStorage, so it never triggered that re-render and saw the baked page. The
    # `lifecycle.postStart` hook in the homepage role revalidates at startup; that is what
    # makes this entry deterministic rather than dependent on someone's browser having visited.
    ("homepage", "My Awesome Homepage", "/"),
    ("freshrss", "Login · FreshRSS", "/i/"),
    # `/login` is Grafana's own page behind one_factor, so it proves ingress, Authelia and backend,
    # but not that any dashboard renders.
    ("grafana", "Grafana", "/login"),
]

# `two_factor` in Authelia turns a one_factor cookie away at the portal. Sonarr is `one_factor`,
# but its entry's `claude_access` admits `claude-ui` alone.
# The fixture mints its own `claude-ui` session from a SOPS TOTP secret, so these run unattended.
TWO_FACTOR_SERVICES = [
    ("sonarr", "Series - Sonarr", "/"),
    ("longhorn", "Longhorn", "/#/dashboard"),
    ("code-server", "code-server login", "/login"),
    ("n8n", "n8n.io - Workflow Automation", "/"),
    ("deploy", "Deploy queue", "/"),
    # Jupyter's own token login, behind Authelia.
    ("jupyter", "Jupyter Server", "/login"),
]

# Panels fill from async `/api/*` fetches, so the first read lands on an empty div.
_PANEL_ATTEMPTS = 8
_PANEL_INTERVAL = 0.75

MINT_HINT = "mint one with `uv run python scripts/diagnostics/ui_login.py --two-factor`"


_EVALUATE_ATTEMPTS = 3
_EVALUATE_RETRY_INTERVAL = 0.5
_TITLE_SETTLE_ATTEMPTS = 4
_TITLE_SETTLE_INTERVAL = 0.75


class McpClient:
    """A minimal JSON-RPC-over-stdio MCP client — enough to navigate and read the page."""

    def __init__(self, argv: list[str]) -> None:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        # `PIPE` guarantees all three; the asserts narrow `IO[str] | None` once, here.
        assert proc.stdin and proc.stdout and proc.stderr
        self.proc = proc
        self.stdin = proc.stdin
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self._id = 0

    def _write(self, payload: dict) -> None:
        self.stdin.write(json.dumps(payload) + "\n")
        self.stdin.flush()

    def notify(self, method: str) -> None:
        self._write({"jsonrpc": "2.0", "method": method})

    def call(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        want = self._id
        self._write(
            {"jsonrpc": "2.0", "id": want, "method": method, "params": params or {}}
        )
        # The server interleaves notifications with replies, so read until the id matches.
        while True:
            line = self.stdout.readline()
            if not line:
                raise AssertionError(
                    f"{WRAPPER.name} exited during {method}: {self.stderr.read().strip()}"
                )
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == want:
                if "error" in msg:
                    raise AssertionError(f"{method} failed: {msg['error']}")
                return msg["result"]

    def navigate(self, url: str) -> tuple[str, bool]:
        """Go to a URL; return the server's text report and whether it flagged an error."""
        result = self.call(
            "tools/call", {"name": "browser_navigate", "arguments": {"url": url}}
        )
        text = "\n".join(
            block.get("text", "")
            for block in result.get("content") or []
            if block.get("type") == "text"
        )
        return text, bool(result.get("isError"))

    def evaluate(self, js: str):
        """Run JS in the page and return its parsed result.

        **A reply with no result block is retried, not reported.** The server answers an
        evaluate with the code it ran plus a `### Result` section, and occasionally —
        shortly after a navigation — it returns the echo alone. That is the transport having
        a moment, not the page saying anything, so treating it as a verdict fails a service
        that is fine.
        """
        last = ""
        for attempt in range(_EVALUATE_ATTEMPTS):
            if attempt:
                time.sleep(_EVALUATE_RETRY_INTERVAL)
            result = self.call(
                "tools/call",
                {"name": "browser_evaluate", "arguments": {"function": js}},
            )
            last = "\n".join(
                block.get("text", "")
                for block in result.get("content") or []
                if block.get("type") == "text"
            )
            # Only the "### Result" block: the rest is the echoed code.
            match = re.search(r"### Result\n(.*?)(?=\n### |\Z)", last, re.S)
            if match:
                value = json.loads(match.group(1).strip())
                return json.loads(value) if isinstance(value, str) else value
        raise AssertionError(
            f"browser_evaluate returned no result in {_EVALUATE_ATTEMPTS} attempts:\n"
            f"{last[:400]}"
        )

    def settled_title(self, expected: str) -> str:
        """The page title once it stops changing, or the last one seen.

        A single-page app can pass through a title of its own before applying its
        configured one — homepage momentarily reads `Homepage` before `My Awesome
        Homepage`, and the navigate report captures whichever moment it caught. Reading once
        therefore fails a service whose title is correct half a second later.
        """
        last = ""
        for attempt in range(_TITLE_SETTLE_ATTEMPTS):
            if attempt:
                time.sleep(_TITLE_SETTLE_INTERVAL)
            last = self.evaluate("() => JSON.stringify(document.title)")
            if last == expected:
                return last
        return last

    def close(self) -> None:
        """Shut the wrapper down and close every pipe it was given.

        All three, not just stdin: `filterwarnings = ["error"]` turns the ResourceWarning an
        unclosed `stdout`/`stderr` raises at GC into a teardown ERROR on the LAST test of the
        run, which reads as that dashboard having failed rather than as a leaked file object.
        """
        for pipe in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            if pipe is None:
                continue
            try:
                pipe.close()
            except OSError:
                pass
        self.proc.terminate()
        try:
            self.proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()


def http_status(report: str) -> int | None:
    """The status Playwright reported, or None when it reported none (a 200 is not always printed).

    Checked before the title so a mid-rollout 404 says `HTTP 404` rather than making someone work
    backwards from a missing title.
    """
    for line in report.splitlines():
        if "HTTP status:" in line:
            return int(line.split("HTTP status:", 1)[1].strip())
    return None


def page_title(report: str) -> str | None:
    """The title Playwright reported, or None when the page carried none — which is what
    Traefik's 404 looks like, and the reason a missing title must never pass."""
    for line in report.splitlines():
        if "Page Title:" in line:
            return line.split("Page Title:", 1)[1].strip()
    return None


@pytest.fixture(scope="module")
def domain() -> str:
    from lib import estate

    return estate.domain()


@pytest.fixture(scope="module")
def browser():
    """One browser for the whole module.

    Module-scoped on purpose: `ui_mcp.sh` re-validates the Authelia session on every launch,
    so a function-scoped fixture would hit the first-factor endpoint once per service and
    pay a Chromium start each time.
    """
    client = McpClient([str(WRAPPER)])
    try:
        client.call(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "ui-smoke", "version": "1"},
            },
        )
        client.notify("notifications/initialized")
        yield client
    finally:
        # Unconditional: a failed handshake must not strand a Chromium.
        client.close()


def assert_serves_ui(
    report, is_error, domain, service, title, path, remint, observed_title=None
):
    """The four claims both tiers make, in the order that gives the best failure message.

    `observed_title` is the title read back after the page settled. It supersedes the one in
    the navigate report, which is whatever the title happened to be at load-complete — an
    app that sets its own title during hydration is still mid-change at that moment.
    """
    assert not is_error, f"{service}: navigation reported an error:\n{report}"
    assert "auth.local." not in report, (
        f"{service}: landed on the Authelia portal, so the session cookie was not accepted. "
        f"Re-mint it with `{remint}`."
    )
    status = http_status(report)
    assert status is None or status < 400, (
        f"{service}: the route answered HTTP {status}. A 404 here usually means the pod is "
        f"mid-rollout rather than that the route is wrong — check `probe.py health {service}`."
    )
    seen = page_title(report) if observed_title is None else observed_title
    assert seen == title, (
        f"{service}: expected the page titled {title!r}, got {seen!r}. "
        f"An absent title means Traefik answered rather than the app. A title that is the "
        f"app's OWN config-less default means the app rendered without its config — read the "
        f"config in, restart the pod, and do NOT relax this expectation to the default. "
        f"Read the comment beside {service!r} in SERVICES before changing the expected string."
    )
    assert f"Page URL: https://{service}.local.{domain}{path}" in report, (
        f"{service}: expected to land on {path!r}; the app redirected somewhere else."
    )


@pytest.mark.parametrize(
    "service,title,path", SERVICES, ids=[s for s, _, _ in SERVICES]
)
def test_service_serves_its_own_ui(browser, domain, service, title, path):
    report, is_error = browser.navigate(f"https://{service}.local.{domain}/")
    assert_serves_ui(
        report,
        is_error,
        domain,
        service,
        title,
        path,
        remint="uv run python scripts/diagnostics/ui_login.py",
        observed_title=browser.settled_title(title),
    )


def test_a_route_with_no_backend_is_not_scored_as_a_rendered_ui(browser, domain):
    """The rejecting half, and the reason the assertions above check a title at all.

    An unrouted host still resolves — the wrapper's resolver rule maps the whole
    `*.local.<domain>` space to the ingress VIP — so Traefik answers with a 404 carrying no
    title. Navigation therefore 'succeeds', and a suite that only checked for an error would
    score this as a healthy service.
    """
    report, is_error = browser.navigate(f"https://no-such-service.local.{domain}/")
    assert not is_error, "expected Traefik to answer rather than the navigation to fail"
    assert page_title(report) is None, (
        f"expected no title from an unrouted host, got {page_title(report)!r}"
    )


@pytest.fixture(scope="module")
def two_factor_browser(domain):
    """A browser carrying a two_factor session, minting one when none is live.

    A two_factor session lasts about an hour, so its absence is the normal state of this
    machine rather than a regression. It is not a reason to skip: the tier logs in as
    `claude-ui`, whose password and TOTP secret are both SOPS values, so this fixture mints
    on demand. A skip means the mint itself failed — the portal was unreachable, or the
    seeded secret and Authelia's own row disagree.

    **The gate is a real browse, not `/api/state`.** `ui_login.py --check --two-factor` and
    a real browse can disagree: the check can report the session live while all three
    navigations land on the portal — three failures where three skips are the truth. Asking
    the browser to fetch a `two_factor` route is the same question the tests ask, so the
    guard and the assertions cannot disagree by construction.

    The `--check` call survives as a cheap pre-filter only — it decides whether to mint,
    not whether to run.
    """

    # Through `uv run`, not the shebang: ui_login imports core, which uses PEP 758 syntax Ubuntu's
    # 3.12 cannot parse.
    def ui_login(*args):
        return run(
            [
                "uv",
                "run",
                "--directory",
                str(REPO_ROOT),
                "python",
                "scripts/diagnostics/ui_login.py",
                *args,
            ],
            timeout=300,
        )

    if ui_login("--check", "--two-factor").returncode != 0:
        minted = ui_login("--two-factor")
        if minted.returncode != 0:
            pytest.skip(
                f"could not mint a two_factor session: "
                f"{(minted.stderr or minted.stdout).strip()} — {MINT_HINT}"
            )

    client = McpClient([str(WRAPPER), "--two-factor"])
    try:
        try:
            client.call(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "ui-smoke-2fa", "version": "1"},
                },
            )
        except AssertionError as exc:
            if "two_factor session" not in str(exc):
                raise
            pytest.skip(f"the wrapper found no live two_factor session — {MINT_HINT}")
        client.notify("notifications/initialized")

        canary = "longhorn"
        report, _ = client.navigate(f"https://{canary}.local.{domain}/")
        if "auth.local." in report:
            pytest.skip(
                f"the two_factor session no longer opens {canary} — {MINT_HINT}"
            )

        yield client
    finally:
        client.close()


@pytest.mark.parametrize(
    "service,title,path",
    TWO_FACTOR_SERVICES,
    ids=[s for s, _, _ in TWO_FACTOR_SERVICES],
)
def test_two_factor_service_serves_its_own_ui(
    two_factor_browser, domain, service, title, path
):
    """Same four claims as the one_factor tier, plus the fact that the second factor worked.

    Reaching any of these at all requires `authentication_level 2`.
    """
    report, is_error = two_factor_browser.navigate(f"https://{service}.local.{domain}/")
    assert_serves_ui(
        report,
        is_error,
        domain,
        service,
        title,
        path,
        # A two_factor session lapses after about an hour, so this is the usual reason.
        remint="uv run python scripts/diagnostics/ui_login.py --two-factor",
        observed_title=two_factor_browser.settled_title(title),
    )


def test_authelia_refuses_a_write_from_claudes_test_account(two_factor_browser, domain):
    """A page load passes and a POST does not, on an app whose entry says `read_only`.

    The POST names a path Longhorn does not serve, so a rule that let it through changes nothing.
    """
    report, is_error = two_factor_browser.navigate(f"https://longhorn.local.{domain}/")
    assert not is_error and "auth.local." not in report, report
    status = two_factor_browser.evaluate(
        "async () => JSON.stringify((await fetch('/claude-write-check',"
        " {method: 'POST'})).status)"
    )
    assert status == 403, (
        f"longhorn answered the POST with {status}, not Authelia's 403"
    )


def test_jupyter_api_reaches_jupyter_when_the_lab_sends_its_token_header(
    two_factor_browser, domain
):
    """An API call carrying JupyterLab's `Authorization: token` header gets past Authelia.

    The lab's front end sends that header on every API call. Authelia's forward-auth refuses
    the unknown scheme with a 401 before Jupyter sees the request, and the lab renders a
    blank page while its login page still passes the title check. Jupyter itself answers a
    token it does not know, or no credential at all, with a 403 whose body is JSON holding
    `message` and `reason`. Authelia's and Traefik's own 403s are plain text, so the body,
    not the status, shows the request reached Jupyter.
    """
    report, is_error = two_factor_browser.navigate(
        f"https://jupyter.local.{domain}/login"
    )
    assert not is_error, f"jupyter: navigation reported an error:\n{report}"
    assert "auth.local." not in report, (
        f"jupyter: landed on the Authelia portal — re-mint the session with `{MINT_HINT}`."
    )
    answer = two_factor_browser.evaluate(
        "async () => { const r = await fetch('/api/kernelspecs', "
        "{headers: {Authorization: 'token not-the-lab-token'}}); "
        "return JSON.stringify({status: r.status, body: await r.text()}); }"
    )
    status, body = answer["status"], answer["body"]
    assert status == 403, (
        f"jupyter: /api/kernelspecs answered {status}, expected Jupyter's own 403. A 401 is "
        f"Authelia refusing the `Authorization: token` header, so the route no longer "
        f"deletes it before the `authelia` middleware (k8s/roles/jupyterlab/builder.py)."
    )
    try:
        refusal = json.loads(body)
    except json.JSONDecodeError:
        refusal = None
    assert isinstance(refusal, dict) and {"message", "reason"} <= refusal.keys(), (
        f"jupyter: the 403 came from something in front of Jupyter, not Jupyter: {body[:200]!r}. "
        f"Check the route's Authelia access rule and middlewares."
    )


def settled_rows(browser, selector: str, interval: float = _PANEL_INTERVAL) -> int:
    """Rows matching `selector` once the panel's fetch has landed, or 0 if it never does."""
    js = f"() => JSON.stringify(document.querySelectorAll({selector!r}).length)"
    rows = 0
    for attempt in range(_PANEL_ATTEMPTS):
        if attempt:
            time.sleep(interval)
        rows = browser.evaluate(js)
        if rows:
            return rows
    return rows


# The `Locks:` line, which the page draws from every answered `/api/inflight`, whatever the queue
# holds. A line of the queue itself is drawn only while no landing is in flight.
INFLIGHT_LINES = "#inflight > .runs > p"


def test_deploy_ui_renders_a_panel_not_just_its_shell(two_factor_browser, domain):
    """deploy.local drew a row its own API produced, not just its static headings.

    The `deploy` entry in `TWO_FACTOR_SERVICES` checks the title, which `deploy_ui.html`
    ships as literal markup, and so does every panel heading. A daemon answering
    `{"unavailable": ...}` on every panel still passes it. This asserts the in-flight
    panel's `Locks:` line, which exists only if `/api/inflight` answered and the page
    rendered it.
    """
    report, is_error = two_factor_browser.navigate(f"https://deploy.local.{domain}/")
    assert not is_error, f"deploy: navigation reported an error:\n{report}"
    assert "auth.local." not in report, (
        f"deploy: landed on the Authelia portal — re-mint the session with `{MINT_HINT}`."
    )
    rows = settled_rows(two_factor_browser, INFLIGHT_LINES)
    assert rows >= 1, (
        f"deploy: expected the in-flight panel to render, saw {rows} lines. Zero means "
        f"the panel rendered `unavailable` while the page's title and headings still say "
        f"`Deploy queue`. Check `curl -s http://10.0.0.215:8790/api/inflight` from daniel-box."
    )
