"""The API server's OIDC trust in Authelia, and the names it has to keep in step.

Headlamp does not authorise anything under OIDC: it forwards the browser's `id_token` and the
API SERVER accepts or rejects it. So the trust lives in `hosts/components/k3s-server` (the
homelab-daniel-box package since H6.4a), one tree away from the workload that needs it, and its values are only correct relative to something outside this
role — the Authelia issuer hosts, the Authelia client id, and the group name
`k8s/roles/headlamp` binds. Each of those drifts silently: the login succeeds and the dashboard
renders an empty cluster, with nothing in any log.

The trust is an `AuthenticationConfiguration` file, not six `--kube-apiserver-arg=oidc-*`
flags, because Authelia mints a different `iss` per hostname and the flag takes one value.
That is why this file checks a rendered YAML document rather than an argument string, and
why two of the checks below are about the flags NOT being there.

The document is the component's own template rendered with the component's own defaults, the
inputs host mode gives it. Before H6.4a it came from `_setup_render`, the harness
`validate/render_lib/setup_plane.py` renders the setup plane with, and the keys lived in
`hosts/components/k3s-server/defaults/main.yml`.

See `hosts/components/k3s-server/component.yml` and `templates/authentication-config.yaml.j2`
for why each value is what it is.
"""

import functools

import jinja2
from _helpers import K8S_ROLES
from lib import yaml_fast
from lib.guard_jinja_env import make_env, register_ansible_filters
from lib.estate import shared_vars
from lib.json_types import as_object
from lib.repo_paths import K3S_SERVER
from renderer.renderer_lib import host as host_mode

HEADLAMP = K8S_ROLES / "headlamp"
DOMAIN = shared_vars()["domain"]

# Named rather than counted: a count of 2 passes while one host has been swapped for something else;
# BOTH must be trusted.
REQUIRED_ISSUER_HOSTS = frozenset({f"auth.local.{DOMAIN}", f"auth.{DOMAIN}"})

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


def _env() -> jinja2.Environment:
    return register_ansible_filters(make_env(undefined_cls=jinja2.StrictUndefined))


COMPONENT = K3S_SERVER
AUTH_CONFIG = "/var/lib/rancher/k3s/server/authentication-config.yaml"
SERVER_CONFIG = "/etc/rancher/k3s/config.yaml.d/50-homelab.yaml"


def _component_defaults() -> dict:
    """The component's `defaults:` map, which host mode layers beneath group_vars."""
    component: dict = as_object(
        yaml_fast.safe_load((COMPONENT / "component.yml").read_text()),
        "k3s-server component.yml",
    )
    return component["defaults"]


@functools.cache
def _shipped_auth_config() -> str:
    """The authentication config daniel-box's package ships, as host mode renders it."""
    package = host_mode.render_host("daniel-box")
    return package.files[AUTH_CONFIG][0].decode()


def _rendered_auth_config() -> dict:
    """The shipped `authentication-config.yaml` as the apiserver parses it."""
    return as_object(
        yaml_fast.safe_load(_shipped_auth_config()), "authentication-config.yaml"
    )


@functools.cache
def _shipped_apiserver_args() -> dict[str, str]:
    """The `kube-apiserver-arg` entries in the server's packaged flags, as name -> value.

    Since H6.4b the flags are `k3s_server_config`, which daniel-box's package renders into
    config.yaml.d, so the file the package ships is what k3s reads.
    """
    package = host_mode.render_host("daniel-box")
    config: dict = as_object(
        yaml_fast.safe_load(package.files[SERVER_CONFIG][0].decode()),
        "k3s server config",
    )
    return dict(arg.split("=", 1) for arg in config["kube-apiserver-arg"])


def _issuer_hosts(config: dict) -> set[str]:
    """The host of every trusted issuer URL. Empty means nothing is trusted."""
    return {
        url.removeprefix("https://")
        for entry in config.get("jwt") or []
        if (url := entry.get("issuer", {}).get("url", ""))
    }


def _username_prefixes_that_prefix(config: dict) -> list[str]:
    """Every username prefix that would actually prefix a username. Empty means disabled.

    `""` is the only value that disables prefixing under the structured config. A missing key
    is not in scope here — the apiserver rejects the file outright, so its own test asserts
    presence rather than folding it into this list.
    """
    return [
        prefix
        for entry in config.get("jwt") or []
        if (prefix := entry.get("claimMappings", {}).get("username", {}).get("prefix"))
    ]


def _missing_issuers(config: dict) -> list[str]:
    """Every required issuer host absent from the config. Empty means both are trusted."""
    return sorted(REQUIRED_ISSUER_HOSTS - _issuer_hosts(config))


def test_the_apiserver_is_pointed_at_the_authentication_config_file():
    """One flag, and it must name the path the role actually writes.

    A path mismatch is the worst failure available here: the apiserver refuses to start on a
    missing authentication config, and the k3s unit is Type=notify with TimeoutStartSec=0, so
    the restart hangs indefinitely rather than failing the play.
    """
    args = _shipped_apiserver_args()
    assert args.get("authentication-config") == AUTH_CONFIG
    assert _component_defaults()["k3s_authentication_config_path"] == AUTH_CONFIG


def test_the_oidc_flags_are_gone_now_that_a_config_file_configures_jwt():
    """The two mechanisms are mutually exclusive, not additive.

    "This flag is mutually exclusive with the --oidc-* flags if the file configures the JWT
    Token authenticator" (kube-apiserver flag reference). Passing both makes the apiserver
    refuse to start, which on this unit is the indefinite hang above. A re-added flag reads as
    a harmless belt-and-braces edit, which is exactly why this is a test.
    """
    present = set(_shipped_apiserver_args())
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
    assert _missing_issuers(_rendered_auth_config()) == []


def test_the_issuer_check_rejects_a_config_that_trusts_only_the_lan_name():
    """The rejecting half, and it reproduces the specific defect rather than a generic one.

    Without it the check above passes on a config with no `jwt` entries at all — a set
    difference against nothing is empty — and passes just as happily once `_issuer_hosts` has
    stopped matching the document's shape.
    """
    config = _rendered_auth_config()
    config["jwt"] = [
        entry for entry in config["jwt"] if "auth.local." in entry["issuer"]["url"]
    ]
    assert _missing_issuers(config) == [f"auth.{DOMAIN}"]


def test_every_issuer_url_is_exact_and_distinct():
    """`iss` is compared exactly, with no normalisation, and duplicate issuers fail the
    apiserver's own validation."""
    urls = [entry["issuer"]["url"] for entry in _rendered_auth_config()["jwt"]]
    assert len(urls) == len(set(urls)), f"duplicate issuer URLs: {urls}"
    for url in urls:
        assert url.startswith("https://"), f"{url} is not https; validation requires it"
        assert not url.endswith("/"), (
            f"{url} has a trailing slash; the `iss` claim does not, and the comparison is exact"
        )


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
    config = _rendered_auth_config()
    for entry in config["jwt"]:
        username = entry["claimMappings"]["username"]
        assert username["claim"] == _component_defaults()["k3s_oidc_username_claim"]
        assert "prefix" in username, (
            "prefix is required when claim is set; the apiserver rejects the file without it"
        )
    assert _username_prefixes_that_prefix(config) == []


def test_the_username_prefix_check_rejects_the_flag_paths_old_sentinel():
    """The rejecting half, and it reproduces the specific mistake this move invites.

    `-` is the value the six flags carried, so copying it across is the likely edit rather
    than a hypothetical one — and it reads as correct to anyone who remembers the flag. It
    produces usernames literally prefixed with a hyphen. The check must flag it, and must
    equally flag an ordinary prefix, or it is only testing that `""` equals itself.
    """
    for prefix in ("-", "oidc:", f"https://auth.{DOMAIN}#"):
        config = _rendered_auth_config()
        for entry in config["jwt"]:
            entry["claimMappings"]["username"]["prefix"] = prefix
        flagged = _username_prefixes_that_prefix(config)
        assert flagged == [prefix] * len(config["jwt"]), prefix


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
        _env()
        .from_string(headlamp["headlamp_k8s_oidc_issuer_url"])
        .render(domain=DOMAIN)
    )
    assert issuer.removeprefix("https://") in _issuer_hosts(_rendered_auth_config())
