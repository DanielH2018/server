"""Every SSO service's Authelia policy is the `auth_tier` declared on its containers_list entry.

`template_filters/authelia_access.py` renders the rules from the entries themselves and refuses
an entry that attaches the middleware without declaring a tier. A rule joined to the inventory
by a hostname string would let a service ride the `*.local.<domain>` one_factor wildcard by
omission.

The filter's refusals are checked on hand-built entries, and its rules against the real render: for every gated entry, the rendered rules must
resolve its LAN name, from an RFC1918 source, to the tier it declares. A census that found no
entries would pass that loop vacuously, so KNOWN_SSO names a set it must contain.
"""

import importlib.util
import ipaddress
import re

import pytest
from _authelia_render import config
from lib.container_entry import gated
from lib.render_guard import k8s_services
from lib.repo_paths import REPO
from _k8s_render import host_context
from renderer.template_filters.authelia_access import authelia_service_rules

DOMAIN = "example.com"
RFC1918 = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]

# deploy, longhorn, code-server and n8n are the four two_factor services.
KNOWN_SSO = frozenset(
    {
        "deploy-ui",
        "longhorn-ui",
        "code-server",
        "n8n",
        "sonarr",
        "observability",
    }
)


def _entry(name, **overrides):
    entry = {
        "name": name,
        "hostname": name,
        "auth_tier": "one_factor",
    }
    entry.update(overrides)
    return entry


def test_an_entry_without_auth_tier_is_flagged():
    entry = _entry("sonarr")
    del entry["auth_tier"]
    with pytest.raises(ValueError, match=r"'sonarr'.*no auth_tier"):
        authelia_service_rules([entry], DOMAIN, RFC1918)


def test_a_tier_without_the_middleware_is_flagged():
    """A declared tier on an exempt entry gates nothing; refuse the lie."""
    with pytest.raises(ValueError, match=r"'jellyfin'.*not gated"):
        authelia_service_rules(
            [_entry("jellyfin", auth_exempt="apps")], DOMAIN, RFC1918
        )


def _rendered_rules():
    return config()["access_control"]["rules"]


def _domains(rule):
    """The rule's `domain` as a list, empty for a rule that names a `domain_regex`."""
    domain = rule.get("domain", [])
    return [domain] if isinstance(domain, str) else domain


def _matches(rule, host, source, groups=(), user=None, method="GET", path="/"):
    """Authelia's first-match test for one request: `*.x` matches any host ending in `.x`,
    `networks` scopes by source, `methods` and `resources` by the request, and a
    `group:` or `user:` subject matches only a user in one of the named groups or by name.

    The wildcard is a suffix match here. Every host the
    tests below resolve is either named exactly by a generated rule or is one label under
    the wildcard, so no verdict depends on whether Authelia matches deeper labels."""
    if "domain_regex" in rule:
        if not re.search(rule["domain_regex"], host):
            return False
    elif not any(
        host == d or (d.startswith("*.") and host.endswith(d[1:]))
        for d in _domains(rule)
    ):
        return False
    networks = rule.get("networks") or []
    if networks and not any(
        ipaddress.ip_address(source) in ipaddress.ip_network(n) for n in networks
    ):
        return False
    subjects = rule.get("subject") or []
    if isinstance(subjects, str):
        subjects = [subjects]
    identity = {f"user:{user}", *(f"group:{g}" for g in groups)}
    if subjects and identity.isdisjoint(subjects):
        return False
    if method not in rule.get("methods", [method]):
        return False
    resources = rule.get("resources")
    return resources is None or any(re.search(r, path) for r in resources)


def _policy(rules, host, source, groups=(), user=None, method="GET", path="/"):
    return next(
        (
            r["policy"]
            for r in rules
            if _matches(r, host, source, groups, user, method, path)
        ),
        "deny",
    )


def _sso_entries():
    return [c for c in k8s_services() if gated(c)]


def test_a_request_no_rule_matches_is_denied():
    assert config()["access_control"]["default_policy"] == "deny"


def test_every_sso_entry_resolves_to_its_declared_tier():
    rules = _rendered_rules()
    entries = _sso_entries()
    names = {c["name"] for c in entries}
    missing = KNOWN_SSO - names
    assert not missing, f"census lost {sorted(missing)}"
    assert len(entries) >= 24, len(entries)
    domain = host_context()["domain"]
    for entry in entries:
        host = f"{entry['hostname']}.local.{domain}"
        # As an `admins` member, so karma's subject-scoped rule yields its declared tier.
        assert (
            _policy(rules, host, "10.0.0.5", groups=("admins",)) == entry["auth_tier"]
        ), entry["name"]
        # The LAN tier is the LAN name's alone: the public name stays two_factor.
        assert (
            _policy(
                rules, f"{entry['hostname']}.{domain}", "1.2.3.4", groups=("admins",)
            )
            == "two_factor"
        )


def test_the_one_factor_rule_is_scoped_like_the_wildcard_it_replaces():
    """A service gaining its own rule must not gain reach the wildcard withheld: the same
    RFC1918 `networks` list, so a non-LAN source still falls through to two_factor."""
    rules = _rendered_rules()
    wildcard = next(
        r
        for r in rules
        if r["policy"] == "one_factor"
        and _domains(r) == [f"*.local.{host_context()['domain']}"]
    )
    generated = next(
        r
        for r in rules
        if r["policy"] == "one_factor" and isinstance(r.get("domain"), list)
    )
    assert generated["networks"] == wildcard["networks"]
    assert wildcard["networks"] == RFC1918


def test_a_user_outside_admins_is_denied_a_silence_ui():
    """claude-agent has no groups and holds a one_factor session. Without the `deny` rule
    it would skip the subject-scoped rule and fall through to the `*.local` wildcard."""
    # fact: k8s/roles/authelia/CLAUDE.md#A service's tier is `auth_tier` on its `containers_list` entry, and an entry without one fails the render
    # fact: k8s/roles/karma/CLAUDE.md#Notable
    rules = _rendered_rules()
    host = f"karma.local.{host_context()['domain']}"
    assert _policy(rules, host, "10.0.0.5") == "deny"
    assert _policy(rules, host, "192.168.1.20", groups=("dev",)) == "deny"


def test_the_public_silence_ui_admits_admins_only_from_any_source():
    """Without the public `deny`, a non-admin falls through to the `*.<domain>` wildcard at
    two_factor and reaches the silence UI from the internet."""
    # fact: k8s/roles/authelia/CLAUDE.md#A service's tier is `auth_tier` on its `containers_list` entry, and an entry without one fails the render
    rules = _rendered_rules()
    host = f"karma.{host_context()['domain']}"
    assert _policy(rules, host, "1.2.3.4", groups=("admins",)) == "two_factor"
    assert _policy(rules, host, "1.2.3.4", groups=("dev",)) == "deny"
    assert _policy(rules, host, "1.2.3.4") == "deny"


def test_the_ui_test_user_signs_in_on_lan_names_only():
    """Every public name refuses claude-ui, Karma's included, whose rule admits `admins`."""
    rules = _rendered_rules()
    domain = host_context()["domain"]
    admins = ("admins", "dev")
    for host in (domain, f"karma.{domain}", f"code-server.{domain}"):
        assert _policy(rules, host, "1.2.3.4", admins, "claude-ui") == "deny", host
    for name, tier in (("code-server", "two_factor"), ("sonarr", "one_factor")):
        host = f"{name}.local.{domain}"
        assert _policy(rules, host, "10.0.0.5", admins, "claude-ui") == tier, host


def _claude_rules_module():
    path = REPO / "k8s/roles/authelia/builder_lib/claude_rules.py"
    spec = importlib.util.spec_from_file_location("authelia_claude_rules", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _claude_policy(user, hostname, method="GET", path="/"):
    """The rendered policy for one of Claude's accounts on a `.local` name."""
    groups = ("admins", "dev") if user == "claude-ui" else ()
    host = f"{hostname}.local.{host_context()['domain']}"
    return _policy(_rendered_rules(), host, "10.0.0.5", groups, user, method, path)


CLAUDE_ACCOUNTS = ("claude-unix", "claude-agent", "claude-ui")

# What each of CLAUDE_ACCOUNTS may read, by hostname. `brand-new` has no entry.
CLAUDE_REACH = {
    "homepage": ("deny", "one_factor", "one_factor"),
    "artifacts": ("deny", "one_factor", "one_factor"),
    "grafana": ("deny", "one_factor", "one_factor"),
    "freshrss": ("one_factor", "one_factor", "one_factor"),
    "headlamp": ("one_factor", "one_factor", "one_factor"),
    "brand-new": ("one_factor", "one_factor", "one_factor"),
    "zigbee2mqtt": ("deny", "deny", "deny"),
    "sonarr": ("deny", "deny", "one_factor"),
    "radarr": ("deny", "deny", "one_factor"),
    "lidarr": ("deny", "deny", "one_factor"),
    "prowlarr": ("deny", "deny", "one_factor"),
    "slskd": ("one_factor", "one_factor", "one_factor"),
    "tft": ("one_factor", "one_factor", "one_factor"),
    "longhorn": ("two_factor", "two_factor", "two_factor"),
    "maintainerr": ("deny", "deny", "deny"),
    "airflow": ("two_factor", "two_factor", "two_factor"),
    "deploy": ("two_factor", "two_factor", "two_factor"),
    "karma": ("deny", "deny", "two_factor"),
}


@pytest.mark.parametrize("hostname", CLAUDE_REACH)
def test_claudes_accounts_reach_what_the_entry_declares(hostname):
    # fact: k8s/roles/authelia/CLAUDE.md#A service's tier is `auth_tier` on its `containers_list` entry, and an entry without one fails the render
    for user, read in zip(CLAUDE_ACCOUNTS, CLAUDE_REACH[hostname], strict=True):
        assert _claude_policy(user, hostname) == read, user
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            policy = _claude_policy(user, hostname, method, "/api/x")
            assert policy == "deny", (user, method)


def test_the_write_rule_names_claudes_accounts_only():
    """The operator writes where Claude's accounts do not."""
    host = f"freshrss.local.{host_context()['domain']}"
    write = (_rendered_rules(), host, "10.0.0.5", ("admins",))
    assert _policy(*write, "operator", "POST") == "one_factor"
    assert _policy(*write, "claude-ui", "POST") == "deny"


@pytest.mark.parametrize(
    "hostname,path",
    [
        ("karma", "/alerts.json?"),
        ("slskd", "/hub/search/negotiate?negotiateVersion=1"),
        ("sonarr", "/signalr/messages/negotiate?access_token=x"),
        ("grafana", "/api/ds/query?ds_type=prometheus"),
        ("grafana", "/ofrep/v1/evaluate/flags"),
        (
            "headlamp",
            "/clusters/main/apis/authorization.k8s.io/v1/selfsubjectaccessreviews",
        ),
    ],
)
def test_a_post_that_only_reads_passes_and_its_neighbour_does_not(hostname, path):
    assert _claude_policy("claude-ui", hostname, "POST", path) != "deny"
    assert _claude_policy("claude-ui", hostname, "POST", f"/proxy{path}") == "deny"


def test_a_post_that_only_reads_passes_for_the_accounts_that_read_the_app():
    query = ("grafana", "POST", "/api/ds/query")
    assert _claude_policy("claude-agent", *query) == "one_factor"
    assert _claude_policy("claude-unix", *query) == "deny"


def test_a_claude_access_on_an_exempt_entry_is_flagged():
    """The route of an exempt entry never asks Authelia, so its deny rule would close nothing."""
    entry = _entry("svc", auth_exempt="apps", claude_access={"level": "read_only"})
    with pytest.raises(ValueError, match="not gated"):
        _claude_rules_module().claude_rules(
            {
                "services": [entry],
                "domain": DOMAIN,
                "authelia_k8s_agent_user": "a",
                "authelia_k8s_claude_unix_user": "u",
                "authelia_k8s_claude_user": "t",
            },
            RFC1918,
        )


def test_the_lan_one_factor_oidc_policy_asks_for_two_factors_elsewhere():
    """Grafana's and Headlamp's sign-in has the tier of the route it leads to.

    Grafana's refuses `claude-unix` first, as its route does.
    """
    oidc = config()["identity_providers"]["oidc"]
    clients = {c["client_id"]: c["authorization_policy"] for c in oidc["clients"]}
    lan = {"policy": "one_factor", "networks": RFC1918}
    refused = {"policy": "deny", "subject": "user:claude-unix"}
    for client, rules in (("headlamp", [lan]), ("grafana", [refused, lan])):
        policy = oidc["authorization_policies"][clients[client]]
        assert policy == {"default_policy": "two_factor", "rules": rules}, client
