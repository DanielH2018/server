#!/usr/bin/env python3
"""Mint a Playwright storage-state file holding a logged-in Authelia session.

A browser driven on this host cannot reach the homelab UIs the way a laptop does,
for two reasons this script exists to solve:

  1. Every `*.local.<domain>` route sits behind Authelia's `one_factor` policy
     (`k8s/roles/authelia/templates/config/configuration.yml.j2`), so an unauthenticated
     browser sees the login portal instead of the app.
  2. The browser pins `.local.<domain>` to the cluster edge, so a page load needs no DNS, as
     `observability.k8s_endpoint` does for curl. The pin is Chromium's
     `--host-resolver-rules`, which `ui_mcp.sh` supplies.

Rather than drive the login form in a browser, this posts straight to Authelia's
first-factor API and converts the returned session cookie into the JSON shape
Playwright's `storageState` expects. That keeps the auth step in Python — matching
every other script here — while the browsing itself stays entirely in Node's
`@playwright/mcp`, which runs the host's Google Chrome, so no second browser is installed.

`keepMeLoggedIn` is what makes the file worth saving. The session config sets
`inactivity: '5m'` and `expiration: '1h'`, so an ordinary login would go stale between
two idle minutes of a Claude session; `remember_me: '1M'` applies only when the login
asks for it. Without that flag this file would need re-minting continuously.

Usage:
    uv run python scripts/diagnostics/ui_login.py                  # mint (or refresh) the state file
    uv run python scripts/diagnostics/ui_login.py --check          # ask Authelia if the session still stands
    uv run python scripts/diagnostics/ui_login.py --two-factor     # a two_factor session, ~1h
    uv run python scripts/diagnostics/ui_login.py --path           # print the state file path
    uv run python scripts/diagnostics/ui_login.py --domain         # print the domain (ui_mcp.sh reads it)

The two tiers log in as DIFFERENT users, and neither is the operator. The one_factor tier is
`claude-agent`, or `claude-unix` for the UNIX user `claude`. The two_factor tier is `claude-ui`,
an Authelia identity that exists only for this script — its password and its TOTP shared secret
are both SOPS values, and the code is derived here rather than typed.

That split is what makes the two_factor tier unattended. code-server, n8n and longhorn are
`two_factor` (`k8s/roles/authelia/templates/config/configuration.yml.j2`), so a one_factor cookie
bounces off them, and a code read off the operator's phone would make
`test_two_factor_service_serves_its_own_ui` skip rather than run.

Deriving a code needs the shared secret readable, so the second factor is another value
under the same age key as the first. A dedicated user is what makes that an acceptable
trade: the operator's own enrollment is untouched, revoking Claude's reach into those three
services is deleting one block from `users_database.yml`, and rotating either credential is
a `secret.py set` plus a deploy. `authelia_k8s_claude_user` in the role defaults carries the
long form.

`--totp <code>` still accepts a typed code, as break-glass for a seeded secret that has
drifted from the row in Authelia's database.

The agent user `claude` has no age key, so it reads none of those SOPS values. Where
`~/.config/homelab-ui/credentials.json` exists, the one_factor tier takes the username, the
password and the domain from it: daniel-box's host package writes it as a 0600 file for
`claude-unix`. The file wins over SOPS, where every other UNIX user reads
`authelia_agent_password`. The two_factor tier never reads the file, because that account has no
TOTP registration.

A refused password is not posted again for REFUSED_HOLD seconds, and one UNIX user posts one
password at a time. Authelia bans an address after three refused passwords, and every session on
a host shares an address.

Exit 0 = a usable state file is on disk. Exit 1 = it is missing, expired or rejected.
"""

import base64
import fcntl
import hashlib
import hmac
import json
import os
import struct
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

from diagnostics.probe_lib import core
from lib import estate

from lib.cli_help import ArgumentParser
from lib.json_types import JsonObject, JsonValue, as_list, as_object

if TYPE_CHECKING:
    from _hashlib import HASH

# Mirrors `authelia_k8s_cookie_name` in the authelia role defaults; test_ui_login.py asserts they
# agree.
COOKIE_NAME = "authelia_session_k8s"

# Mirrors `authelia_k8s_claude_user` in the role defaults; test_ui_login.py asserts they agree.
CLAUDE_USER = "claude-ui"

# Mirrors `authelia_k8s_agent_user` in estate/vars.yml; test_ui_login.py asserts they agree.
AGENT_USER = "claude-agent"

# Stated explicitly, not left to defaults: a default that moved would desynchronise the two and
# Authelia would reject the login.
TOTP_ALGORITHM = hashlib.sha1
TOTP_DIGITS = 6
TOTP_PERIOD = 30


AGENT_CREDENTIALS_PATH = os.path.expanduser("~/.config/homelab-ui/credentials.json")


def agent_credentials(path: str = AGENT_CREDENTIALS_PATH) -> dict[str, str] | None:
    """The agent user's login file as a dict, or None when this account has none.

    Raises SystemExit when the file exists but is unreadable or lacks `username`, `password`
    or `domain`: falling back to SOPS would hide a bad render behind a decrypt error the agent
    can never satisfy.
    """
    try:
        with open(path) as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as err:
        raise SystemExit(
            f"could not read the homelab-ui login at {path}: {err}"
        ) from err
    missing = [k for k in ("username", "password", "domain") if not (data or {}).get(k)]
    if missing:
        raise SystemExit(f"{path} has no value for {', '.join(missing)}")
    return data


def lookup_domain(
    creds_path: str = AGENT_CREDENTIALS_PATH, group_vars_path: str | None = None
) -> str:
    """The LAN domain: from the agent's login file when it has one, else from inventory."""
    creds = agent_credentials(creds_path)
    return creds["domain"] if creds else estate.domain(group_vars_path)


def one_factor_login(
    creds: Mapping[str, str] | None, read_secret: Callable[[str], str]
) -> tuple[str, str]:
    """(username, password) for the one_factor tier: the agent's file wins over SOPS.

    The file holds `claude-unix`, and SOPS `claude-agent`. No tier signs in as the operator.
    """
    if creds is not None:
        return creds["username"], creds["password"]
    return AGENT_USER, read_secret("authelia_agent_password")


def tier_user(two_factor: bool, creds_path: str = AGENT_CREDENTIALS_PATH) -> str:
    """The Authelia account a tier's state file must hold."""
    if two_factor:
        return CLAUDE_USER
    creds = agent_credentials(creds_path)
    return creds["username"] if creds else AGENT_USER


def derive_totp(
    secret_b32: str,
    now: float,
    period: int = TOTP_PERIOD,
    digits: int = TOTP_DIGITS,
    algorithm: Callable[[], "HASH"] = TOTP_ALGORITHM,
) -> str:
    """Compute the RFC 6238 TOTP code for a base32 shared secret.

    Fifteen lines of stdlib HMAC rather than a dependency, because RFC 6238 publishes test
    vectors: `test_ui_login.py` checks this against them, which is a stronger proof than
    "the library is popular".

    Args:
        secret_b32: the shared secret, base32, with or without `=` padding.
        now: Unix seconds to derive the code for. Passed in rather than read, so the test
          can pin it to the RFC's timestamps.

    Returns:
        The code as a zero-padded string of `digits` characters.
    """
    padded = secret_b32.strip().upper()
    padded += "=" * (-len(padded) % 8)
    key = base64.b32decode(padded)
    counter = struct.pack(">Q", int(now) // period)
    digest = hmac.new(key, counter, algorithm).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10**digits)).zfill(digits)


# Authelia's own view of the session: needs no service up, so `--check` asks about the cookie alone.
STATE_ENDPOINT_PATH = "/api/state"

SECOND_FACTOR_PATH = "/api/secondfactor/totp"

# A `two_factor` route that `claude-ui` may open; `check` requests it so that Authelia judges the
# session as it judges a page load.
TWO_FACTOR_ROUTE = "longhorn"

# Not $CLAUDE_JOB_DIR/tmp: that is per-job and would re-mint a session on every new one.
STATE_DIR = os.path.expanduser("~/.claude/playwright")
STATE_FILE = "authelia-state.json"

# The two_factor session has its own file and never upgrades the default: `ui_mcp.sh` loads a jar
# unconditionally, so promoting it would give every page load admin-capable auth.
TWO_FACTOR_STATE_FILE = "authelia-state-2fa.json"

# A two_factor session is deliberately not remembered: `expiration: '1h'` and `inactivity: '5m'`
# keep an admin-capable cookie from lingering.
FIRST_FACTOR_LIFETIME = 29 * 24 * 3600
TWO_FACTOR_LIFETIME = 3600

TIMEOUT = 15

# Longer than Authelia's `regulation.find_time`, so one UNIX user has at most one refused password
# in a window; test_ui_login.py compares the two.
REFUSED_HOLD = 300
REFUSED_FILE = "authelia-refused-at"


def state_path(two_factor: bool = False, state_dir: str = STATE_DIR) -> str:
    return os.path.join(state_dir, TWO_FACTOR_STATE_FILE if two_factor else STATE_FILE)


def portal_host(domain: str) -> str:
    """Authelia's LAN portal — the `authelia_url` of the `local.<domain>` cookie."""
    return f"auth.local.{domain}"


def cookie_domain(domain: str) -> str:
    """The cookie domain, with a leading dot.

    The dot issues the cookie for the whole `local.<domain>` cookie-domain, so one login covers
    every service route, not just the portal it was minted at.
    """
    return f".local.{domain}"


def build_storage_state(cookie_value: str, domain: str, expires: int) -> JsonObject:
    """The `storageState` JSON Playwright loads. Pure — the unit test drives this directly."""
    return {
        "cookies": [
            {
                "name": COOKIE_NAME,
                "value": cookie_value,
                "domain": cookie_domain(domain),
                "path": "/",
                "expires": expires,
                "httpOnly": True,
                "secure": True,
                "sameSite": "Lax",
            }
        ],
        "origins": [],
    }


def parse_set_cookie(header_text: str) -> str | None:
    """Pull the Authelia session value out of a raw HTTP response-header block.

    Returns None when the header is absent, which is how a rejected login presents —
    Authelia answers 200 with `{"status":"KO"}` and sets no cookie, so a status-code
    check alone would read a bad password as success.
    """
    for line in header_text.splitlines():
        if not line.lower().startswith("set-cookie:"):
            continue
        value = line.split(":", 1)[1].strip()
        name, _, rest = value.partition("=")
        if name.strip() == COOKIE_NAME:
            return rest.split(";", 1)[0]
    return None


def http_status(header_text: str) -> str:
    """The status code in raw response headers, "" when the first line holds none."""
    return "".join(header_text.split("\n", 1)[0].split()[1:2])


def second_factor_refused(header_text: str) -> bool:
    """Whether the second-factor endpoint turned the code down, from its raw response headers."""
    return http_status(header_text) != "200"


def _curl(
    argv: list[str], stdin_text: str | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, input=stdin_text, capture_output=True, text=True, timeout=TIMEOUT
    )


def post_json(host: str, path: str, body: str, cookie: str | None = None) -> str:
    """POST JSON to the portal and return its raw response headers.

    Bodies and cookies go in on stdin, never in argv — a password or a session value in
    argv is visible in `ps` and in any shell history that captured the call.
    """
    with tempfile.TemporaryDirectory() as tmp:
        headers_path = os.path.join(tmp, "headers")
        argv = [
            "curl",
            "-sS",
            "--max-time",
            str(TIMEOUT),
            "--resolve",
            f"{host}:443:{estate.metallb_vip()}",
            "-D",
            headers_path,
            "-o",
            os.path.join(tmp, "body"),
            "-X",
            "POST",
            "-H",
            "Content-Type: application/json",
            "-H",
            f"Origin: https://{host}",
            "--data",
            "@-",
        ]
        stdin_text = body
        if cookie is not None:
            # curl reads its config from stdin too, so the body moves to a file to keep both off
            # argv.
            body_path = os.path.join(tmp, "post")
            fd = os.open(body_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(body)
            argv[argv.index("--data") + 1] = f"@{body_path}"
            argv += ["--config", "-"]
            stdin_text = f'cookie = "{COOKIE_NAME}={cookie}"\n'
        out = _curl(argv + [f"https://{host}{path}"], stdin_text=stdin_text)
        if out.returncode != 0:
            raise SystemExit(f"POST {path} failed: {out.stderr.strip()}")
        with open(headers_path) as f:
            return f.read()


def first_factor(
    host: str,
    user: str,
    password: str,
    remember: bool,
    state_dir: str,
    post: Callable[[str, str, str], str] = post_json,
    clock: Callable[[], float] = time.time,
) -> str:
    """Post one password to the portal and return the session cookie.

    REFUSED_FILE holds the time of the last refused password. Its lock makes sessions that
    start together take turns, so the second one reads what the first one recorded.

    Raises:
        SystemExit: Authelia issued no cookie, or refused a password less than REFUSED_HOLD
            seconds ago, in which case nothing is posted. An answer of 404 or 5xx judged no
            password, so it starts no hold.
    """
    fd = os.open(os.path.join(state_dir, REFUSED_FILE), os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(fd, "r+") as refused_at:
        fcntl.flock(refused_at, fcntl.LOCK_EX)
        wait = float(refused_at.read() or 0) + REFUSED_HOLD - clock()
        if wait > 0:
            raise SystemExit(
                f"authelia refused a login from this account, so none was tried; retry in "
                f"{int(wait) + 1}s"
            )
        body = json.dumps(
            {
                "username": user,
                "password": password,
                "keepMeLoggedIn": remember,
                "targetURL": f"https://{host}/",
            }
        )
        answer = post(host, "/api/firstfactor", body)
        status = http_status(answer)
        if status == "404" or status.startswith("5"):
            raise SystemExit(
                f"authelia answered {status}, so it judged no password; it may be restarting. "
                "Retry in a minute"
            )
        cookie = parse_set_cookie(answer)
        if cookie is None:
            refused_at.seek(0)
            refused_at.truncate()
            refused_at.write(str(clock()))
            raise SystemExit(
                f"authelia issued no session cookie — check {user}'s password "
                "in secrets/values/ (a wrong password still answers HTTP 200). A password "
                f"change that is still deploying refuses it too; retry in {REFUSED_HOLD}s"
            )
        return cookie


def mint(
    two_factor: bool = False, totp_code: str | None = None, state_dir: str = STATE_DIR
) -> str:
    """Log in and write the state file. Returns the path.

    A two_factor mint logs in as CLAUDE_USER, not as the operator, and upgrades that session
    through Authelia's second-factor endpoint. The code is derived from
    `authelia_claude_totp_secret` unless `totp_code` overrides it — see the module docstring
    for why that secret is readable here and what the dedicated identity buys.
    """
    two_factor = two_factor or totp_code is not None
    domain = lookup_domain()
    if two_factor:
        user = CLAUDE_USER
        password = core.sops_extract("authelia_claude_password")
        if totp_code is None:
            totp_code = derive_totp(
                core.sops_extract("authelia_claude_totp_secret"), time.time()
            )
    else:
        user, password = one_factor_login(agent_credentials(), core.sops_extract)
    host = portal_host(domain)

    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    # A two_factor session is deliberately short-lived; see TWO_FACTOR_LIFETIME.
    cookie = first_factor(host, user, password, not two_factor, state_dir)

    if two_factor:
        answer = post_json(
            host,
            SECOND_FACTOR_PATH,
            json.dumps({"token": totp_code, "targetURL": f"https://{host}/"}),
            cookie=cookie,
        )
        if second_factor_refused(answer):
            raise SystemExit(
                f"authelia refused {user}'s TOTP code, so no two_factor session was saved. It "
                f"accepts each code once: retry in {TOTP_PERIOD}s. If that fails too, the "
                "seeded secret has drifted from Authelia's own row"
            )
        # Authelia may raise the level on the existing session without a new Set-Cookie.
        cookie = parse_set_cookie(answer) or cookie

    # Expire a little early so a stale jar surfaces as a re-mint, not a mid-session redirect.
    lifetime = TWO_FACTOR_LIFETIME if two_factor else FIRST_FACTOR_LIFETIME
    state = build_storage_state(cookie, domain, int(time.time()) + lifetime)
    path = state_path(two_factor, state_dir)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(state, f, indent=2)
    return path


def local_state_problem(state: JsonObject | None, now: float) -> str | None:
    """What is wrong with the state file on its own terms, or None if nothing is.

    A cheap pre-filter, NOT the verdict. It answers "is this file shaped like a live
    session", which is a strictly weaker question than "does Authelia still accept it" —
    see check().
    """
    cookies = as_list((state or {}).get("cookies") or [], "state cookies")
    if not cookies:
        return "holds no cookies"
    expires = as_object(cookies[0], "state cookie").get("expires", 0)
    if isinstance(expires, bool) or not isinstance(expires, int | float):
        raise ValueError(f"state cookie expires: expected a number, got {expires!r}")
    remaining = expires - now
    if remaining <= 0:
        return f"expired {int(-remaining / 60)}m ago"
    return None


def classify_state(
    payload: JsonValue, user: str, required_level: int = 1
) -> tuple[bool, str]:
    """(valid, detail) from Authelia's /api/state body.

    `authentication_level` is the field that matters: 0 is an anonymous session, 1 is
    one_factor, 2 is two_factor. Authelia answers 200 with level 0 to a cookie it no longer
    honours, so the status code says nothing on its own.

    `required_level` is 2 for the two_factor jar. A level-1 cookie is perfectly valid and
    still cannot open code-server, n8n or longhorn, so checking only for "authenticated"
    would call a jar good that is about to bounce off the portal.

    `user` is the account the jar must hold, so a session left by another account is re-minted
    rather than browsed with.
    """
    if not isinstance(payload, dict):
        return False, "unreadable /api/state response"
    if payload.get("status") != "OK":
        return False, f"authelia reported status={payload.get('status')!r}"
    data = as_object(payload.get("data") or {}, "/api/state data")
    level = data.get("authentication_level")
    if not isinstance(level, int):
        return False, "no authentication_level in /api/state"
    if level < 1:
        return False, "cookie is no longer authenticated (authentication_level 0)"
    if data.get("username") != user:
        return False, f"session belongs to another account than {user}"
    if level < required_level:
        return False, (
            f"session is only one_factor (authentication_level {level}); the two_factor "
            f"services need a fresh `--two-factor` mint"
        )
    return True, f"authenticated (authentication_level {level})"


def mint_hint(two_factor: bool) -> str:
    """The flags that mint the tier being reported on.

    A function rather than an inline conditional so a test can hold it to naming the
    unattended path. Both tiers mint without a typed code, and a message still saying
    `--totp <code>` sends the reader to the phone they no longer need.
    """
    return "--two-factor" if two_factor else "no arguments"


def check(two_factor: bool = False, state_dir: str = STATE_DIR) -> int:
    """Report whether the saved cookie is one Authelia still accepts.

    The expiry stamped in the file is a *claim*, not a fact, and the two come apart in the
    cases that matter: restarting Authelia or rotating `authelia_secret` invalidates every
    live session while the local timestamp goes on reading valid for weeks. Trusting it
    fails open — the browser launches with a dead cookie and lands on the login portal,
    which presents as a puzzling blank page rather than as an auth error.

    So the timestamp is only ever a fast reject; the verdict comes from asking Authelia.
    An unreachable portal counts as invalid, which is the fail-closed direction: minting
    needs the same network the browsing does, so there is nothing useful to do with a
    session that cannot be confirmed.

    `/api/state` does not apply Authelia's `inactivity` limit; only a page load does, and it
    ends an idle session. The two_factor session is the one that limit binds, because it is
    not remembered. So its check loads a page first, and `/api/state` then reports what is
    left of the session. The page load also restarts the inactivity timer of a live one.
    """
    path = state_path(two_factor, state_dir)
    hint = mint_hint(two_factor)
    if not os.path.exists(path):
        sys.stderr.write(f"no state file at {path} — mint one by running with {hint}\n")
        return 1
    with open(path) as f:
        state = json.load(f)

    problem = local_state_problem(state, time.time())
    if problem is not None:
        print(f"{path} {problem} — re-mint with {hint}")
        return 1

    domain = lookup_domain()
    if two_factor:
        request_route(TWO_FACTOR_ROUTE, domain, state["cookies"][0]["value"])
    host = portal_host(domain)
    out = _curl(
        [
            "curl",
            "-sS",
            "--max-time",
            str(TIMEOUT),
            "--resolve",
            f"{host}:443:{estate.metallb_vip()}",
            "--config",
            "-",
            f"https://{host}{STATE_ENDPOINT_PATH}",
        ],
        stdin_text=f'cookie = "{COOKIE_NAME}={state["cookies"][0]["value"]}"\n',
    )
    if out.returncode != 0:
        print(f"could not reach the Authelia portal: {out.stderr.strip()} — re-mint")
        return 1
    try:
        payload = json.loads(out.stdout)
    except json.JSONDecodeError:
        payload = None

    valid, detail = classify_state(
        payload, tier_user(two_factor), required_level=2 if two_factor else 1
    )
    print(f"{detail} ({path})" if valid else f"{detail} — re-mint")
    return 0 if valid else 1


def classify_response(status: int, location: str | None) -> tuple[bool, str]:
    """Did the cookie actually reach the backend, or did Authelia intercept?

    Split out and pure because the distinction is the whole point of the check: a 302 to
    the portal is what an unauthenticated request looks like, and reading only the status
    code would score that as a reachable service.
    """
    if status == 302 and "auth.local." in (location or ""):
        return False, "redirected to the Authelia portal — cookie not accepted"
    if 200 <= status < 400:
        return True, f"reached the backend (HTTP {status})"
    return False, f"backend answered HTTP {status}"


def request_route(service: str, domain: str, cookie_value: str) -> tuple[int, str]:
    """Load one service's front page with a session cookie.

    Returns:
        The HTTP status and the redirect target, which is empty when there is none.

    Raises:
        SystemExit: the request got no HTTP answer.
    """
    host = f"{service}.local.{domain}"

    # Cookie via stdin config, never argv — same reasoning as the login above.
    out = _curl(
        [
            "curl",
            "-sS",
            "-o",
            os.devnull,
            "--max-time",
            str(TIMEOUT),
            "--resolve",
            f"{host}:443:{estate.metallb_vip()}",
            "-w",
            "%{http_code} %{redirect_url}",
            "--config",
            "-",
            f"https://{host}/",
        ],
        stdin_text=f'cookie = "{COOKIE_NAME}={cookie_value}"\n',
    )
    if out.returncode != 0:
        raise SystemExit(f"request to {service} failed: {out.stderr.strip()}")
    status, _, location = out.stdout.partition(" ")
    return int(status), location


def verify(service: str, two_factor: bool = False) -> int:
    """Fetch one service route with the saved cookie and report whether it got through."""
    path = state_path(two_factor)
    if not os.path.exists(path):
        raise SystemExit(f"no state file at {path} — mint one first")
    with open(path) as f:
        state = json.load(f)
    ok, detail = classify_response(
        *request_route(service, lookup_domain(), state["cookies"][0]["value"])
    )
    print(f"{service}: {detail}")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    """Parse args and mint, check, verify, or locate an Authelia session state file.

    With no inspection flag, mints a new session — two_factor when `--two-factor` or
    `--totp` is given, else one_factor. `--path` only prints the state file location;
    `--check` and `--verify` inspect an existing session without minting a new one. Returns
    the exit code of the action taken; a bare mint always returns 0.
    """
    parser = ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="ask Authelia whether the saved session is still honoured, without logging in",
    )
    parser.add_argument(
        "--path", action="store_true", help="print the state file path and exit"
    )
    parser.add_argument(
        "--domain",
        action="store_true",
        help="print the LAN domain and exit; ui_mcp.sh uses it to pin the browser's DNS",
    )
    parser.add_argument(
        "--verify",
        metavar="SERVICE",
        help="fetch <service>.local.<domain> with the saved cookie and report whether "
        "it reached the backend rather than the login portal",
    )
    parser.add_argument(
        "--totp",
        metavar="CODE",
        help="mint a two_factor session using this code instead of deriving one. "
        "Break-glass, for a seeded secret that has drifted from Authelia's own row",
    )
    parser.add_argument(
        "--two-factor",
        action="store_true",
        help="act on the two_factor state file — mint one for code-server / n8n / longhorn "
        "as the claude-ui user, or make --check / --verify / --path read that file",
    )
    args = parser.parse_args(argv)

    if args.path:
        print(state_path(args.two_factor))
        return 0
    if args.domain:
        print(lookup_domain())
        return 0
    if args.verify:
        return verify(args.verify, two_factor=args.two_factor)
    if args.check:
        return check(two_factor=args.two_factor)

    two_factor = args.two_factor or args.totp is not None
    path = mint(two_factor=two_factor, totp_code=args.totp)
    tier = "two_factor" if two_factor else "one_factor"
    print(
        f"minted a {tier} session as {tier_user(two_factor)}; "
        f"storage state written to {path}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
