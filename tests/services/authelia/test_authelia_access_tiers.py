"""Every SSO service's Authelia policy is the `auth_tier` declared on its containers_list entry.

`template_filters/authelia_access.py` renders the rules from the entries themselves and refuses
an entry that attaches the middleware without declaring a tier. A rule joined to the inventory
by a hostname string would let a service ride the `*.local.<domain>` one_factor wildcard by
omission.

The filter is checked as a `..._is_clean` / `..._is_flagged` pair on hand-built entries, and
then against the real render: for every gated entry, the rendered rules must
resolve its LAN name, from an RFC1918 source, to the tier it declares. A census that found no
entries would pass that loop vacuously, so KNOWN_SSO names a set it must contain.
"""

import importlib.util
import ipaddress
import random
import re

import pytest
from lib import yaml_fast

from lib.container_entry import gated
from lib.json_types import as_object
from lib.render_guard import k8s_services
from lib.repo_paths import REPO
from _k8s_render import host_context, rendered_docs
from renderer.template_filters.authelia_access import AUTH_TIERS, authelia_service_rules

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
        "scrutiny",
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


def test_tiers_group_into_two_sorted_rules_is_clean():
    rules = authelia_service_rules(
        [
            _entry("beta"),
            _entry("shell", auth_tier="two_factor"),
            _entry("alpha"),
            {
                "name": "plain",
                "hostname": "plain",
                "auth_exempt": "fixture",
            },
            {"name": "helper"},
        ],
        DOMAIN,
        RFC1918,
    )
    assert rules == [
        {"domain": [f"shell.local.{DOMAIN}"], "policy": "two_factor"},
        {
            "domain": [f"alpha.local.{DOMAIN}", f"beta.local.{DOMAIN}"],
            "policy": "one_factor",
            "networks": RFC1918,
        },
    ]


def test_a_reordered_list_renders_identically():
    """The Secret must not churn — and roll Authelia — on a reorder of containers_list."""
    entries = [_entry(f"svc{i}", auth_tier=AUTH_TIERS[i % 2]) for i in range(12)]
    expected = authelia_service_rules(entries, DOMAIN, RFC1918)
    shuffled = list(entries)
    random.Random(2057).shuffle(shuffled)
    assert authelia_service_rules(shuffled, DOMAIN, RFC1918) == expected


def test_an_entry_without_auth_tier_is_flagged():
    entry = _entry("sonarr")
    del entry["auth_tier"]
    with pytest.raises(ValueError, match=r"'sonarr'.*no auth_tier"):
        authelia_service_rules([entry], DOMAIN, RFC1918)


def test_an_unknown_tier_is_flagged():
    with pytest.raises(ValueError, match=r"'sonarr'.*'bypass'"):
        authelia_service_rules([_entry("sonarr", auth_tier="bypass")], DOMAIN, RFC1918)


def test_a_tier_without_the_middleware_is_flagged():
    """A declared tier on an exempt entry gates nothing; refuse the lie."""
    with pytest.raises(ValueError, match=r"'jellyfin'.*not gated"):
        authelia_service_rules(
            [_entry("jellyfin", auth_exempt="apps")], DOMAIN, RFC1918
        )


def test_an_sso_entry_without_a_hostname_is_flagged():
    entry = _entry("sonarr")
    del entry["hostname"]
    with pytest.raises(ValueError, match=r"'sonarr'.*no hostname"):
        authelia_service_rules([entry], DOMAIN, RFC1918)


def _rendered_config():
    for role, _name, doc in rendered_docs():
        if role != "authelia" or doc.get("kind") != "Secret":
            continue
        raw = (doc.get("stringData") or {}).get("configuration.yml")
        if raw:
            config: dict = as_object(yaml_fast.safe_load(raw), "configuration.yml")
            return config
    raise AssertionError("authelia configuration.yml not found in the render")


def _rendered_rules():
    return _rendered_config()["access_control"]["rules"]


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


def test_every_sso_entry_resolves_to_its_declared_tier():
    rules = _rendered_rules()
    entries = _sso_entries()
    names = {c["name"] for c in entries}
    missing = KNOWN_SSO - names
    assert not missing, f"census lost {sorted(missing)}"
    assert len(entries) >= 24, len(entries)
    domain = next(d for r in rules for d in _domains(r) if d.startswith("*.local."))[
        len("*.local.") :
    ]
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


def test_the_wildcards_are_the_last_two_rules():
    """Specific rules must sort ahead of the wildcards or Authelia's first match hides them."""
    rules = _rendered_rules()
    tail = [r["domain"] for r in rules[-2:]]
    assert all(isinstance(d, str) and d.startswith("*.") for d in tail), tail
    assert not any(any(d.startswith("*.") for d in _domains(r)) for r in rules[:-2])


def test_the_one_factor_rule_is_scoped_like_the_wildcard_it_replaces():
    """A service gaining its own rule must not gain reach the wildcard withheld: the same
    RFC1918 `networks` list, so a non-LAN source still falls through to two_factor."""
    rules = _rendered_rules()
    wildcard = next(
        r for r in rules if _domains(r) == [f"*.local.{host_context()['domain']}"]
    )
    generated = next(
        r
        for r in rules
        if r["policy"] == "one_factor" and isinstance(r.get("domain"), list)
    )
    assert generated["networks"] == wildcard["networks"]
    assert wildcard["networks"] == RFC1918


def _karma_host(rules):
    domain = next(d for r in rules for d in _domains(r) if d.startswith("*.local."))[
        len("*.local.") :
    ]
    return f"karma.local.{domain}"


def test_an_admins_member_reaches_a_silence_ui_at_two_factor():
    """A silence-capable UI asks the `admins` group, claude-ui included, for a second
    factor rather than riding the `*.local` one_factor wildcard."""
    rules = _rendered_rules()
    host = _karma_host(rules)
    assert _policy(rules, host, "10.0.0.5", groups=("admins", "dev")) == "two_factor"


def test_a_user_outside_admins_is_denied_a_silence_ui():
    """claude-agent has no groups and holds a one_factor session. Without the `deny` rule
    it would skip the subject-scoped rule and fall through to the `*.local` wildcard."""
    # fact: k8s/roles/authelia/CLAUDE.md#A service's tier is `auth_tier` on its `containers_list` entry, and an entry without one fails the render
    # fact: k8s/roles/karma/CLAUDE.md#Notable
    rules = _rendered_rules()
    host = _karma_host(rules)
    assert _policy(rules, host, "10.0.0.5") == "deny"
    assert _policy(rules, host, "192.168.1.20", groups=("dev",)) == "deny"


def test_the_public_silence_ui_admits_admins_only_from_any_source():
    """Without the public `deny`, a non-admin falls through to the `*.<domain>` wildcard at
    two_factor and reaches the silence UI from the internet."""
    # fact: k8s/roles/authelia/CLAUDE.md#A service's tier is `auth_tier` on its `containers_list` entry, and an entry without one fails the render
    rules = _rendered_rules()
    host = _karma_host(rules).replace(".local.", ".", 1)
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


# What each account may do, by hostname: the two reads, then whether a write passes.
CLAUDE_REACH = {
    "homepage": ("one_factor", "one_factor", True),
    "zigbee2mqtt": ("deny", "deny", False),
    "bazarr": ("deny", "one_factor", False),
    "sonarr": ("deny", "one_factor", False),
    "radarr": ("deny", "one_factor", False),
    "lidarr": ("deny", "one_factor", False),
    "prowlarr": ("deny", "one_factor", False),
    "slskd": ("one_factor", "one_factor", False),
    "scrutiny": ("one_factor", "one_factor", False),
    "tft": ("one_factor", "one_factor", False),
    "longhorn": ("two_factor", "two_factor", False),
    "maintainerr": ("two_factor", "two_factor", False),
    "airflow": ("two_factor", "two_factor", False),
    "deploy": ("two_factor", "two_factor", False),
    "karma": ("deny", "two_factor", False),
}


@pytest.mark.parametrize("hostname", CLAUDE_REACH)
def test_claudes_accounts_reach_what_the_entry_declares(hostname):
    # fact: k8s/roles/authelia/CLAUDE.md#A service's tier is `auth_tier` on its `containers_list` entry, and an entry without one fails the render
    agent, tests, writes = CLAUDE_REACH[hostname]
    assert _claude_policy("claude-agent", hostname) == agent
    assert _claude_policy("claude-ui", hostname) == tests
    for user in ("claude-agent", "claude-ui"):
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            passed = _claude_policy(user, hostname, method, "/api/x") != "deny"
            assert passed is writes, (user, method)


@pytest.mark.parametrize(
    "hostname,path",
    [
        ("karma", "/alerts.json?"),
        ("slskd", "/hub/search/negotiate?negotiateVersion=1"),
        ("sonarr", "/signalr/messages/negotiate?access_token=x"),
    ],
)
def test_a_post_that_only_reads_passes_and_its_neighbour_does_not(hostname, path):
    assert _claude_policy("claude-ui", hostname, "POST", path) != "deny"
    assert _claude_policy("claude-ui", hostname, "POST", f"/proxy{path}") == "deny"


@pytest.mark.parametrize(
    "hostname,path",
    [("bazarr", "/api/system/settings"), ("maintainerr", "/API/settings/main")],
)
def test_a_closed_path_refuses_a_read(hostname, path):
    assert _claude_policy("claude-ui", hostname, path=path) == "deny"


def test_the_operator_keeps_each_services_tier_for_writes():
    """The rules name Claude's accounts, so no write of the operator's meets one."""
    rules, domain = _rendered_rules(), host_context()["domain"]
    for hostname, tier in (("sonarr", "one_factor"), ("longhorn", "two_factor")):
        host = f"{hostname}.local.{domain}"
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            assert (
                _policy(rules, host, "10.0.0.5", ("admins",), "operator", method)
                == tier
            )


@pytest.mark.parametrize(
    "overrides,message",
    [
        ({"auth_exempt": "apps"}, "not gated"),
        ({"claude_access": {"level": "closed", "post_reads": ["^/x$"]}}, "closed"),
    ],
)
def test_a_claude_access_that_changes_nothing_is_flagged(overrides, message):
    entry = _entry("svc", **{"claude_access": {"level": "read_only"}, **overrides})
    with pytest.raises(ValueError, match=message):
        _claude_rules_module().claude_rules(
            {
                "services": [entry],
                "domain": DOMAIN,
                "authelia_k8s_agent_user": "a",
                "authelia_k8s_claude_user": "t",
            },
            RFC1918,
        )


def test_the_lan_one_factor_oidc_policy_asks_for_two_factors_elsewhere():
    """Grafana's and Headlamp's sign-in has the tier of the route it leads to."""
    oidc = _rendered_config()["identity_providers"]["oidc"]
    clients = {c["client_id"]: c["authorization_policy"] for c in oidc["clients"]}
    assert clients["grafana"] == clients["headlamp"] == "lan_one_factor"
    policy = oidc["authorization_policies"]["lan_one_factor"]
    assert policy["default_policy"] == "two_factor"
    assert policy["rules"] == [{"policy": "one_factor", "networks": RFC1918}]
