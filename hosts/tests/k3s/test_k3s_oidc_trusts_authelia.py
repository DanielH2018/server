"""The API server's OIDC trust in Authelia, and the names it has to keep in step.

Headlamp does not authorise anything under OIDC: it forwards the browser's `id_token` and the
API SERVER accepts or rejects it. The trust's values are only correct relative to something outside
`hosts/components/k3s-server`: the Authelia issuer hosts, the Authelia client id, and the group
name `k8s/roles/headlamp` binds. Each of those drifts silently: the login succeeds and the
dashboard renders an empty cluster, with nothing in any log.

The trust is an `AuthenticationConfiguration` file, not six `--kube-apiserver-arg=oidc-*`
flags, because Authelia mints a different `iss` per hostname and the flag takes one value.
`hosts/components/k3s-server/component.yml` and `templates/authentication-config.yaml.j2` say why
each value is what it is.
"""

import functools

import jinja2
from _helpers import K8S_ROLES
from _host_packages import shipped_text
from lib import yaml_fast
from lib.guard_jinja_env import make_env
from lib.estate import shared_vars
from lib.json_types import as_object
from lib.repo_paths import K3S_SERVER

HEADLAMP = K8S_ROLES / "headlamp"
DOMAIN = shared_vars()["domain"]

# `iss` is compared exactly, so a trailing slash or another scheme refuses every token.
ISSUER_URLS = [f"https://auth.{DOMAIN}", f"https://auth.local.{DOMAIN}"]

# kube-apiserver refuses to start when a JWT-configuring `--authentication-config` is passed with
# any of these, and on this Type=notify unit a refusal is an indefinite hang.
MUTUALLY_EXCLUSIVE_FLAGS = frozenset(
    {
        "oidc-issuer-url",
        "oidc-client-id",
        "oidc-username-claim",
        "oidc-username-prefix",
        "oidc-groups-claim",
        "oidc-groups-prefix",
        "oidc-signing-algs",
        "oidc-ca-file",
        "oidc-required-claim",
    }
)


AUTH_CONFIG = "/var/lib/rancher/k3s/server/authentication-config.yaml"
SERVER_CONFIG = "/etc/rancher/k3s/config.yaml.d/50-homelab.yaml"


def _component_defaults() -> dict:
    """The component's `defaults:` map, which host mode layers beneath group_vars."""
    component: dict = as_object(
        yaml_fast.safe_load((K3S_SERVER / "component.yml").read_text()),
        "k3s-server component.yml",
    )
    return component["defaults"]


@functools.cache
def _rendered_auth_config() -> dict:
    """The authentication config daniel-box's package ships, as the apiserver parses it."""
    return as_object(
        yaml_fast.safe_load(shipped_text("daniel-box", AUTH_CONFIG)),
        "authentication-config.yaml",
    )


def test_the_oidc_flags_are_gone_now_that_a_config_file_configures_jwt():
    """The two mechanisms are mutually exclusive, not additive.

    "This flag is mutually exclusive with the --oidc-* flags if the file configures the JWT
    Token authenticator" (kube-apiserver flag reference). Passing both makes the apiserver
    refuse to start, which on this unit is the indefinite hang above. A re-added flag reads as
    a harmless belt-and-braces edit, which is exactly why this is a test.
    """
    config: dict = as_object(
        yaml_fast.safe_load(shipped_text("daniel-box", SERVER_CONFIG)),
        "k3s server config",
    )
    present = {arg.split("=", 1)[0] for arg in config["kube-apiserver-arg"]}
    assert "authentication-config" in present
    assert present & MUTUALLY_EXCLUSIVE_FLAGS == set()


def test_the_config_declares_the_stable_authentication_config_schema():
    """A v1beta1 apiVersion parses and is then rejected by a v1-only apiserver, and the
    rejection is a refusal to start rather than a warning."""
    config = _rendered_auth_config()
    assert config["apiVersion"] == "apiserver.config.k8s.io/v1"
    assert config["kind"] == "AuthenticationConfiguration"


def test_both_authelia_issuers_are_trusted():
    """The reason this is a file rather than a flag.

    Authelia derives `iss` from the host the request arrived on, so Headlamp's two routes mint
    two different issuers. Trusting only one of them is the failure: the login completes
    at Authelia and the API server refuses the token.
    """
    urls = [entry["issuer"]["url"] for entry in _rendered_auth_config()["jwt"]]
    assert sorted(urls) == ISSUER_URLS


def test_every_issuer_names_the_client_id_as_its_audience():
    """Authelia's default `id_token_audience_mode: specification` puts only the client id in
    `aud`, and `audiences` is required and must be non-empty."""
    client_id = shared_vars()["headlamp_k8s_oidc_client_id"]
    for entry in _rendered_auth_config()["jwt"]:
        assert entry["issuer"]["audiences"] == [client_id], entry["issuer"]["url"]


def test_username_prefixing_is_disabled_with_an_empty_string_not_a_hyphen():
    """The one field whose meaning differs from the flags it replaces.

    `--oidc-username-prefix=-` was a sentinel meaning "no prefix", because the flag path
    prefixed the username with the issuer URL plus `#` for any claim other than `email`. The
    structured config does no implicit prefixing and honours no sentinel: `prefix` is required
    whenever `claim` is set, and `""` is what disables it. Carrying the `-` across would
    produce usernames literally prefixed with a hyphen — subjects that read as a bug in every
    audit log and that `kubectl auth can-i --as=<user>` cannot test.
    """
    for entry in _rendered_auth_config()["jwt"]:
        username = entry["claimMappings"]["username"]
        assert username["claim"] == _component_defaults()["k3s_oidc_username_claim"]
        assert username["prefix"] == ""


def test_every_issuer_prefixes_groups_so_none_reads_as_a_built_in_one():
    for entry in _rendered_auth_config()["jwt"]:
        groups = entry["claimMappings"]["groups"]
        assert groups["claim"] == _component_defaults()["k3s_oidc_groups_claim"]
        assert groups["prefix"] and not groups["prefix"].startswith("system:")


def test_headlamp_sends_logins_to_an_issuer_the_apiserver_trusts():
    """Headlamp reads its issuer ONCE at start and uses it for every request, so this single
    value decides where both routes' logins go. An issuer the apiserver does not trust is a
    login that completes at Authelia and is then refused — with the dashboard rendered and
    every call Forbidden.
    """
    headlamp: dict = as_object(
        yaml_fast.safe_load((HEADLAMP / "defaults" / "main.yml").read_text()),
        "headlamp defaults/main.yml",
    )
    issuer = (
        make_env(undefined_cls=jinja2.StrictUndefined)
        .from_string(headlamp["headlamp_k8s_oidc_issuer_url"])
        .render(domain=DOMAIN)
    )
    assert issuer in ISSUER_URLS
