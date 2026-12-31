"""`ui_login.py`: minting the Authelia session a headless browser browses with.

Every rule here is an accept/reject pair. Both failure modes this script guards against are
invisible from the passing side alone: Authelia answers HTTP 200 to a *wrong* password, and
answers HTTP 302 to an *unauthenticated* request. A check that only ever sees the good case
would score both as success.
"""

import base64
import json
import os
import re
import stat
import subprocess

import pytest


from diagnostics import ui_login

from lib.json_types import as_object_list
from lib.render_context import render_context
from lib.repo_paths import K8S_ROLES, REPO as REPO_ROOT

AUTHELIA_DEFAULTS = os.path.join(
    REPO_ROOT, "k8s", "roles", "authelia", "defaults", "main.yml"
)


def test_cookie_name_matches_the_authelia_role_default():
    """The one fact this script cannot derive at runtime.

    A rename in the role would otherwise leave the browser holding a cookie Authelia stopped issuing
    — which presents as a silent redirect to the login portal, not as an error.
    """
    with open(AUTHELIA_DEFAULTS) as f:
        match = re.search(r"^authelia_k8s_cookie_name:\s*(\S+)", f.read(), re.M)
    assert match, f"authelia_k8s_cookie_name not found in {AUTHELIA_DEFAULTS}"
    assert ui_login.COOKIE_NAME == match.group(1)


# parse_set_cookie: a successful login vs. a rejected one


def test_session_cookie_is_extracted():
    headers = (
        "HTTP/2 200\r\n"
        "content-type: application/json\r\n"
        f"set-cookie: {ui_login.COOKIE_NAME}=abc123; Path=/; HttpOnly; Secure\r\n"
    )
    assert ui_login.parse_set_cookie(headers) == "abc123"


def test_an_unrelated_cookie_is_not_mistaken_for_the_session():
    headers = "HTTP/2 200\r\nset-cookie: some_other_cookie=zzz; Path=/\r\n"
    assert ui_login.parse_set_cookie(headers) is None


# classify_response: the backend vs. the portal


def test_portal_redirect_is_flagged():
    """The case that makes a status-code-only check useless.

    302 to the portal is exactly what an unauthenticated request looks like, and 3xx would otherwise
    read as success.
    """
    ok, detail = ui_login.classify_response(
        302, "https://auth.local.example.com/?rd=..."
    )
    assert ok is False
    assert "portal" in detail


def test_a_non_portal_redirect_is_still_a_reachable_backend():
    """Plenty of apps 302 to their own login or dashboard; only the Authelia portal means
    the cookie failed."""
    assert (
        ui_login.classify_response(302, "https://sonarr.local.example.com/login")[0]
        is True
    )


def test_server_error_is_flagged():
    ok, detail = ui_login.classify_response(502, "")
    assert ok is False
    assert "502" in detail


# classify_state: does Authelia still honour the cookie


def _state(level, status="OK", user=ui_login.AGENT_USER):
    return {"status": status, "data": {"authentication_level": level, "username": user}}


def _classify(payload, required_level=1):
    return ui_login.classify_state(payload, ui_login.AGENT_USER, required_level)


def test_one_factor_session_is_accepted():
    valid, detail = _classify(_state(1))
    assert valid is True
    assert "1" in detail


def test_the_two_tiers_never_share_a_state_file():
    """`ui_mcp.sh` loads a jar unconditionally, so an admin-capable session sharing the
    default path would put two_factor auth behind every ordinary page load."""
    assert ui_login.state_path(two_factor=True) != ui_login.state_path(two_factor=False)


@pytest.mark.parametrize(
    ("payload", "required_level", "phrase"),
    [
        pytest.param(_state(1), 2, "only one_factor", id="too-low-for-two-factor"),
        pytest.param(_state(1, user="op"), 1, "another account", id="operator-session"),
        pytest.param(_state(0), 1, "authentication_level 0", id="dropped-by-authelia"),
        pytest.param(_state(1, status="KO"), 1, "KO", id="status-not-ok"),
        pytest.param({"status": "OK"}, 1, "no authentication_level", id="no-level"),
        pytest.param(None, 1, "unreadable", id="body-is-not-json"),
    ],
)
def test_a_session_that_does_not_open_the_tier_is_refused(
    payload, required_level, phrase
):
    """Authelia answers HTTP 200 even to a cookie it no longer honours."""
    valid, detail = _classify(payload, required_level)
    assert valid is False
    assert phrase in detail


# check and mint on the two_factor tier


@pytest.fixture
def two_factor_jar(tmp_path):
    """The two_factor state file, holding a session whose own expiry is far off."""
    jar = tmp_path / ui_login.TWO_FACTOR_STATE_FILE
    jar.write_text(
        json.dumps(ui_login.build_storage_state("saved", "example.com", 2**40))
    )
    return jar


@pytest.mark.parametrize("idle,exit_code", [(True, 1), (False, 0)])
def test_the_two_factor_check_refuses_only_an_idle_session(
    monkeypatch, two_factor_jar, idle, exit_code
):
    """`/api/state` answers level 2 for an idle session until a page load ends it."""
    level = 2

    def portal(argv, **_):
        nonlocal level
        if argv[-1].endswith(ui_login.STATE_ENDPOINT_PATH):
            body = json.dumps(_state(level, user=ui_login.CLAUDE_USER))
        elif idle:
            level = 0
            body = "302 https://auth.local.example.com/?rd=x"
        else:
            body = "200 "
        return subprocess.CompletedProcess(argv, 0, stdout=body, stderr="")

    monkeypatch.setattr(subprocess, "run", portal)
    assert (
        ui_login.check(two_factor=True, state_dir=str(two_factor_jar.parent))
        == exit_code
    )


def _portal_answering_the_code_with(status):
    """A `subprocess.run` that decrypts any secret and answers both login requests."""

    def run(argv, **_):
        if argv[0] == "sops":
            return subprocess.CompletedProcess(argv, 0, RFC6238_SECRET, "")
        if argv[-1].endswith(ui_login.SECOND_FACTOR_PATH):
            line, value = f"HTTP/2 {status}", "two"
        else:
            line, value = "HTTP/2 200", "one"
        with open(argv[argv.index("-D") + 1], "w") as f:
            f.write(f"{line}\r\nset-cookie: {ui_login.COOKIE_NAME}={value}\r\n")
        return subprocess.CompletedProcess(argv, 0, "", "")

    return run


def _saved_cookie(jar):
    return json.loads(jar.read_text())["cookies"][0]["value"]


def test_a_refused_code_leaves_the_saved_session_alone(monkeypatch, two_factor_jar):
    """Authelia answers 403 to a code it has already accepted, and the login stays one_factor."""
    monkeypatch.setattr(subprocess, "run", _portal_answering_the_code_with(403))
    with pytest.raises(SystemExit, match="refused claude-ui's TOTP code"):
        ui_login.mint(two_factor=True, state_dir=str(two_factor_jar.parent))
    assert _saved_cookie(two_factor_jar) == "saved"


def test_an_accepted_code_saves_the_two_factor_session(monkeypatch, two_factor_jar):
    monkeypatch.setattr(subprocess, "run", _portal_answering_the_code_with(200))
    ui_login.mint(two_factor=True, state_dir=str(two_factor_jar.parent))
    assert _saved_cookie(two_factor_jar) == "two"


@pytest.fixture
def two_factor_mint(monkeypatch, tmp_path):
    """A mint into a new directory: its state file, and the (argv, stdin) of both POSTs."""
    answer = _portal_answering_the_code_with(200)
    posts = []

    def portal(argv, input=None, **_):
        if argv[0] == "curl":
            posts.append((" ".join(argv), input))
        return answer(argv)

    monkeypatch.setattr(subprocess, "run", portal)
    return ui_login.mint(totp_code="typed-code", state_dir=str(tmp_path / "new")), posts


def test_the_state_file_is_readable_by_its_owner_alone(two_factor_mint):
    assert stat.S_IMODE(os.stat(two_factor_mint[0]).st_mode) == 0o600


def test_no_login_secret_reaches_curls_argv(two_factor_mint):
    """`ps` shows an argv to every user."""
    (login, body), (code, config) = two_factor_mint[1]
    assert json.loads(body)["password"] == RFC6238_SECRET
    assert f"{ui_login.COOKIE_NAME}=one" in config
    for secret in (RFC6238_SECRET, "typed-code", ui_login.COOKIE_NAME):
        assert secret not in login + code


def test_a_two_factor_session_is_not_remembered(two_factor_mint):
    """Authelia would keep a remembered one, an admin-capable cookie, for a month."""
    assert json.loads(two_factor_mint[1][0][1])["keepMeLoggedIn"] is False


def test_storage_state_is_playwright_shaped():
    state = ui_login.build_storage_state("tok", "example.com", 1900000000)
    assert state["origins"] == []
    (cookie,) = as_object_list(state["cookies"], "cookies")
    assert cookie["name"] == ui_login.COOKIE_NAME
    assert cookie["value"] == "tok"
    # The leading dot sends the cookie to every service route, not to the portal host alone.
    assert cookie["domain"] == ".local.example.com"
    assert cookie["secure"] is True
    assert cookie["httpOnly"] is True
    assert cookie["expires"] == 1900000000
    json.dumps(state)  # Playwright reads this off disk; it must serialise.


# derive_totp: the RFC's own vectors, and the parameters both sides must agree on

# RFC 6238 Appendix B. Its SHA1 vectors use the ASCII seed "12345678901234567890"; encoding
# it here rather than pasting the base32 keeps the provenance visible, and keeps gitleaks from
# reading a high-entropy literal as a real credential. The RFC prints 8-digit codes, so these
# assert against `digits=8` — the vector is the point, not the width `claude-ui` uses.
RFC6238_SECRET = base64.b32encode(b"12345678901234567890").decode()
RFC6238_SHA1_VECTORS = [
    (59, "94287082"),
    (1111111109, "07081804"),
    (1111111111, "14050471"),
    (1234567890, "89005924"),
    (2000000000, "69279037"),
    (20000000000, "65353130"),
]


def derive_totp_at(now):
    return ui_login.derive_totp(RFC6238_SECRET, now, digits=8)


def test_derive_totp_matches_the_rfc6238_vectors():
    for now, expected in RFC6238_SHA1_VECTORS:
        assert derive_totp_at(now) == expected, f"wrong code at t={now}"


def test_derive_totp_accepts_an_unpadded_secret():
    """Authelia stores the secret unpadded, and base32 of 16 bytes ends in padding."""
    padded = base64.b32encode(b"1234567890123456").decode()
    unpadded = padded.rstrip("=")
    assert unpadded != padded
    assert ui_login.derive_totp(unpadded, 59) == ui_login.derive_totp(padded, 59)


@pytest.mark.parametrize(
    "key,name",
    [
        ("authelia_k8s_claude_user", ui_login.CLAUDE_USER),
        ("authelia_k8s_agent_user", ui_login.AGENT_USER),
    ],
)
def test_each_login_name_matches_the_one_authelia_renders(key, name):
    """Facts this script cannot derive at runtime, alongside the cookie name.

    A rename in the role leaves this script posting a username Authelia has no user for,
    which Authelia answers with HTTP 200 and no cookie — the same shape as a wrong password.
    """
    assert name == render_context(K8S_ROLES / "authelia", strict=True)[key]


def test_totp_parameters_match_the_seed_init_container():
    """The derivation and the registration must use one set of TOTP parameters.

    They are stated on both sides rather than defaulted, so this is what holds them
    together: a code derived at a different period or width is simply rejected, with
    nothing in the failure naming the mismatch.
    """
    builder = os.path.join(REPO_ROOT, "k8s", "roles", "authelia", "builder.py")
    with open(builder) as f:
        seed = f.read()
    assert "authelia storage user totp generate" in seed, (
        "the seed-claude-totp init container is gone; derive_totp now has nothing to "
        "agree with"
    )
    assert f"--digits {ui_login.TOTP_DIGITS}" in seed
    assert f"--period {ui_login.TOTP_PERIOD}" in seed
    assert "--algorithm SHA1" in seed
    assert ui_login.TOTP_ALGORITHM().name == "sha1"


# The agent user's login file: the account with no age key

CLAUDE_CODE_DEFAULTS = os.path.join(
    REPO_ROOT, "hosts", "components", "claude-code", "defaults", "main.yml"
)


def test_the_login_file_path_matches_the_claude_code_role_default():
    """The role writes the file where this script looks: under the agent's home, so `~`."""
    with open(CLAUDE_CODE_DEFAULTS) as f:
        match = re.search(
            r'^claude_code_homelab_ui_credentials:\s*"\{\{ claude_code_agent_user_home \}\}/(\S+)"',
            f.read(),
            re.M,
        )
    assert match, "claude_code_homelab_ui_credentials not found, or not home-relative"
    assert ui_login.AGENT_CREDENTIALS_PATH == os.path.expanduser("~/" + match.group(1))


class _Sops:
    """A stand-in for core.sops_extract that records which keys were asked for."""

    def __init__(self, values):
        self.values = values
        self.asked = []

    def __call__(self, key):
        self.asked.append(key)
        return self.values[key]


def _login_file(tmp_path, contents):
    path = tmp_path / "credentials.json"
    path.write_text(json.dumps(contents))
    return str(path)


def test_the_login_file_is_read_and_sops_is_not_asked(tmp_path):
    """The agent has no age key, so any sops call would fail it before the login."""
    sops = _Sops({})
    creds = ui_login.agent_credentials(
        _login_file(
            tmp_path,
            {"username": "claude-unix", "password": "pw-1", "domain": "lan.example"},
        )
    )
    assert creds is not None
    assert ui_login.one_factor_login(creds, sops) == ("claude-unix", "pw-1")
    assert creds["domain"] == "lan.example"
    assert sops.asked == []


def test_an_account_without_a_login_file_logs_in_as_the_agent_from_sops(tmp_path):
    sops = _Sops({"authelia_agent_password": "pw-2"})
    creds = ui_login.agent_credentials(str(tmp_path / "absent.json"))
    assert creds is None
    assert ui_login.one_factor_login(creds, sops) == ("claude-agent", "pw-2")
    assert sops.asked == ["authelia_agent_password"]


def test_a_saved_session_must_hold_the_login_files_account(tmp_path):
    """`--check` refuses a jar of another account, so the wrapper mints a new one."""
    path = _login_file(
        tmp_path,
        {"username": "claude-unix", "password": "pw-1", "domain": "lan.example"},
    )
    user = ui_login.tier_user(False, path)
    assert ui_login.classify_state(_state(1, user=user), user)[0] is True
    assert (
        ui_login.classify_state(_state(1, user=ui_login.AGENT_USER), user)[0] is False
    )
    absent = str(tmp_path / "absent.json")
    assert ui_login.tier_user(False, absent) == ui_login.AGENT_USER


def test_a_refused_password_is_posted_again_only_after_the_hold(tmp_path):
    """Authelia bans an address that several sessions share after three refusals."""
    refusal, restarting = "HTTP/2 401\r\n", "HTTP/2 502\r\n"
    session = f"HTTP/2 200\r\nset-cookie: {ui_login.COOKIE_NAME}=abc\r\n"
    posts = []

    def login(answer, now):
        def post(_host, path, _body):
            posts.append(path)
            return answer

        return ui_login.first_factor(
            "auth.example",
            "claude-unix",
            "pw-1",
            True,
            str(tmp_path),
            post=post,
            clock=lambda: now,
        )

    with pytest.raises(SystemExit, match="answered 502"):
        login(restarting, 999)
    with pytest.raises(SystemExit, match="issued no session cookie"):
        login(refusal, 1000)
    with pytest.raises(SystemExit, match="none was tried"):
        login(session, 1000 + ui_login.REFUSED_HOLD - 1)
    assert len(posts) == 2
    assert login(session, 1000 + ui_login.REFUSED_HOLD) == "abc"


def test_the_hold_outlasts_the_window_authelia_counts_refusals_in():
    config = K8S_ROLES / "authelia" / "templates" / "config" / "configuration.yml.j2"
    window = re.search(r"^  find_time: (\d+)$", config.read_text(), re.M)
    assert window, "regulation.find_time not found, or no longer in seconds"
    assert ui_login.REFUSED_HOLD > int(window.group(1))


def test_a_login_file_missing_a_key_is_refused_not_papered_over_with_sops(tmp_path):
    """Falling back to SOPS would turn a bad render into a decrypt error the agent cannot fix."""
    path = _login_file(tmp_path, {"username": "claude-unix", "domain": "lan.example"})
    with pytest.raises(SystemExit, match="password"):
        ui_login.agent_credentials(path)
