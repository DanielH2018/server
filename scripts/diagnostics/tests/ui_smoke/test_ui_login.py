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
import subprocess

import pytest


from diagnostics import ui_login

from lib.json_types import as_object_list
from lib.repo_paths import REPO as REPO_ROOT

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


def test_rejected_login_is_flagged():
    """Authelia answers 200 with {"status":"KO"} and sets no cookie on a bad password."""
    headers = "HTTP/2 200\r\ncontent-type: application/json\r\n"
    assert ui_login.parse_set_cookie(headers) is None


def test_an_unrelated_cookie_is_not_mistaken_for_the_session():
    headers = "HTTP/2 200\r\nset-cookie: some_other_cookie=zzz; Path=/\r\n"
    assert ui_login.parse_set_cookie(headers) is None


def test_cookie_attributes_are_stripped_from_the_value():
    headers = f"set-cookie: {ui_login.COOKIE_NAME}=v; Max-Age=60; SameSite=Lax\r\n"
    assert ui_login.parse_set_cookie(headers) == "v"


# classify_response: the backend vs. the portal


def test_backend_reached_is_accepted():
    assert ui_login.classify_response(200, "")[0] is True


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


def test_two_factor_session_is_accepted():
    assert _classify(_state(2))[0] is True


def test_two_factor_requirement_accepts_a_level_two_session():
    assert _classify(_state(2), required_level=2)[0] is True


def test_two_factor_requirement_rejects_a_one_factor_session():
    """The guard that keeps a valid-but-insufficient cookie from reading green.

    A level-1 session is genuinely authenticated and still bounces off code-server, n8n and
    longhorn, so `authenticated` alone is the wrong question for the two_factor jar.
    """
    valid, detail = _classify(_state(1), required_level=2)
    assert valid is False
    assert "one_factor" in detail


def test_the_two_tiers_never_share_a_state_file():
    """`ui_mcp.sh` loads a jar unconditionally, so an admin-capable session sharing the
    default path would put two_factor auth behind every ordinary page load."""
    assert ui_login.state_path(two_factor=True) != ui_login.state_path(two_factor=False)


def test_an_expired_two_factor_session_reports_minutes_not_days():
    """A two_factor session lives an hour, so a days-rounded message would read
    'expired 0d ago' for every real expiry and tell nobody anything."""
    state = ui_login.build_storage_state("tok", "example.com", 0)
    assert ui_login.local_state_problem(state, now=600) == "expired 10m ago"


def test_a_session_of_another_account_is_flagged():
    """A jar the operator's login left behind must be replaced, not browsed with."""
    valid, detail = _classify(_state(1, user="op"))
    assert valid is False
    assert ui_login.AGENT_USER in detail


def test_deauthenticated_cookie_is_flagged():
    """The whole point of asking Authelia.

    It answers HTTP 200 with level 0 to a cookie it no longer honours — after a restart or an
    authelia_secret rotation — while the expiry stamped in the local file goes on reading valid for
    weeks.
    """
    valid, detail = _classify(_state(0))
    assert valid is False
    assert "authentication_level 0" in detail


def test_non_ok_status_is_flagged():
    valid, detail = _classify(_state(1, status="KO"))
    assert valid is False
    assert "KO" in detail


def test_missing_authentication_level_is_flagged():
    valid, detail = _classify({"status": "OK", "data": {}})
    assert valid is False
    assert "authentication_level" in detail


def test_unparseable_body_is_flagged():
    """check() passes None when the response is not JSON — a captive portal or an error
    page must not read as a live session."""
    assert _classify(None)[0] is False


# local_state_problem: the cheap pre-filter, not the verdict


def test_a_dated_session_file_has_no_local_problem():
    state = ui_login.build_storage_state("tok", "example.com", 2000)
    assert ui_login.local_state_problem(state, now=1000) is None


def test_an_expired_session_file_is_flagged_locally():
    state = ui_login.build_storage_state("tok", "example.com", 1000)
    problem = ui_login.local_state_problem(state, now=1000 + 86400)
    assert problem is not None
    assert "expired" in problem


def test_a_cookieless_state_file_is_flagged_locally():
    problem = ui_login.local_state_problem({"cookies": []}, now=0)
    assert problem is not None
    assert "no cookies" in problem


def test_local_check_cannot_see_a_revoked_cookie():
    """Pins the reason check() calls Authelia at all.

    A cookie revoked server-side leaves a file this function is happy with, so passing here must
    never stand as the verdict.
    """
    state = ui_login.build_storage_state("revoked-server-side", "example.com", 2**31)
    assert ui_login.local_state_problem(state, now=0) is None
    assert _classify(_state(0))[0] is False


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


def test_storage_state_is_playwright_shaped():
    state = ui_login.build_storage_state("tok", "example.com", 1900000000)
    assert state["origins"] == []
    (cookie,) = as_object_list(state["cookies"], "cookies")
    assert cookie["name"] == ui_login.COOKIE_NAME
    assert cookie["value"] == "tok"
    assert cookie["secure"] is True
    assert cookie["httpOnly"] is True
    assert cookie["expires"] == 1900000000
    json.dumps(state)  # Playwright reads this off disk; it must serialise.


def test_cookie_is_scoped_to_the_whole_lan_cookie_domain():
    """The leading dot is what makes one login cover every service route.

    Without it the cookie would only be sent to the portal host itself.
    """
    state = ui_login.build_storage_state("tok", "example.com", 0)
    cookie = as_object_list(state["cookies"], "cookies")[0]
    assert cookie["domain"] == ".local.example.com"


def test_portal_host_is_the_authelia_url_of_the_lan_cookie():
    assert ui_login.portal_host("example.com") == "auth.local.example.com"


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


def test_derive_totp_rejects_a_shifted_counter():
    """The reject half: a code from the previous window must not equal this one.

    Without it, a `derive_totp` that ignored `now` entirely — returning a constant — would
    still satisfy a single-vector test.
    """
    for now, expected in RFC6238_SHA1_VECTORS:
        assert derive_totp_at(now - ui_login.TOTP_PERIOD) != expected


def test_derive_totp_accepts_an_unpadded_secret():
    """Authelia stores the shared secret unpadded, so padding must not be required."""
    padded = RFC6238_SECRET + "=" * (-len(RFC6238_SECRET) % 8)
    assert ui_login.derive_totp(RFC6238_SECRET, 59) == ui_login.derive_totp(padded, 59)


@pytest.mark.parametrize(
    "key,name",
    [
        ("authelia_k8s_claude_user", ui_login.CLAUDE_USER),
        ("authelia_k8s_agent_user", ui_login.AGENT_USER),
    ],
)
def test_each_login_name_matches_the_authelia_role_default(key, name):
    """Facts this script cannot derive at runtime, alongside the cookie name.

    A rename in the role leaves this script posting a username Authelia has no user for,
    which Authelia answers with HTTP 200 and no cookie — the same shape as a wrong password.
    """
    with open(AUTHELIA_DEFAULTS) as f:
        match = re.search(rf"^{key}:\s*(\S+)", f.read(), re.M)
    assert match, f"{key} not found in {AUTHELIA_DEFAULTS}"
    assert name == match.group(1)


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


def test_the_two_factor_hint_names_the_unattended_flag():
    assert ui_login.mint_hint(two_factor=True) == "--two-factor"


def test_no_hint_sends_the_reader_to_a_typed_code():
    """The reject half. `--totp` survives as break-glass and keeps its argparse help; what
    must not survive is a hint offering it as the way to mint."""
    for two_factor in (True, False):
        assert "--totp" not in ui_login.mint_hint(two_factor)


def test_an_insufficient_session_is_not_told_to_type_a_code():
    _, detail = _classify(_state(1), required_level=2)
    assert "--totp" not in detail
    assert "--two-factor" in detail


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
            {"username": "claude-agent", "password": "pw-1", "domain": "lan.example"},
        )
    )
    assert creds is not None
    assert ui_login.one_factor_login(creds, sops) == ("claude-agent", "pw-1")
    assert creds["domain"] == "lan.example"
    assert sops.asked == []


def test_an_account_without_a_login_file_logs_in_as_the_agent_from_sops(tmp_path):
    sops = _Sops({"authelia_agent_password": "pw-2"})
    creds = ui_login.agent_credentials(str(tmp_path / "absent.json"))
    assert creds is None
    assert ui_login.one_factor_login(creds, sops) == ("claude-agent", "pw-2")
    assert sops.asked == ["authelia_agent_password"]


def test_without_a_login_file_the_domain_comes_from_inventory_not_sops(
    monkeypatch, tmp_path
):
    group_vars = tmp_path / "all.yml"
    group_vars.write_text("domain: lan.example\n")

    def no_subprocess(argv, **_):
        raise AssertionError(f"ran {argv[0]}; the domain is an inventory value")

    monkeypatch.setattr(subprocess, "run", no_subprocess)
    absent = str(tmp_path / "absent.json")
    assert ui_login.lookup_domain(absent, str(group_vars)) == "lan.example"


def test_a_login_file_missing_a_key_is_refused_not_papered_over_with_sops(tmp_path):
    """Falling back to SOPS would turn a bad render into a decrypt error the agent cannot fix."""
    path = _login_file(tmp_path, {"username": "claude-agent", "domain": "lan.example"})
    with pytest.raises(SystemExit, match="password"):
        ui_login.agent_credentials(path)
