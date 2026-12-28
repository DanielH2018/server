"""Headlamp's OIDC login: the branch, the flags, and the two hostnames it serves.

Headlamp does not authorise anything under OIDC — it forwards the browser's `id_token` and the
API SERVER decides — so every value here is correct only relative to something outside this
role. `hosts/tests/k3s/test_k3s_oidc_trusts_authelia.py` owns the API server's half.

`test_k8s_manifests_rbac.py` owns the RBAC grants these logins land on.
"""

from lib import yaml_fast
from lib.json_types import as_object
from _k8s_render import render_role_template, rendered_docs


def _headlamp_pod_spec() -> dict:
    doc: dict = as_object(
        yaml_fast.safe_load(render_role_template("headlamp", "deployment.yaml")),
        "headlamp deployment.yaml",
    )
    return doc["spec"]["template"]["spec"]


# Named, because a missing flag never errors: without `-oidc-scopes=...groups` the RBAC group
# subject matches nothing, without `-oidc-use-pkce` the exchange fails. `-oidc-callback-url` is
# deliberately absent so Headlamp derives it per request.
OIDC_ARG_NAMES = frozenset(
    {
        "-oidc-client-id",
        "-oidc-idp-issuer-url",
        "-oidc-scopes",
        "-oidc-use-pkce",
        "-oidc-auto-login",
    }
)


def _oidc_arg_names(args: list[str]) -> set[str]:
    return {arg.split("=", 1)[0] for arg in args if arg.startswith("-oidc-")}


def test_headlamp_browses_as_the_signed_in_user_not_its_serviceaccount():
    """The role's own defaults, so a default turned off fails too.

    Headlamp accepts both flag sets at once, and then the ServiceAccount token stays in force
    for API calls behind a sign-in button, which is worse than either state alone.
    """
    args = _headlamp_pod_spec()["containers"][0]["args"]
    assert "-unsafe-use-service-account-token" not in args
    assert _oidc_arg_names(args) == OIDC_ARG_NAMES


def test_headlamp_never_passes_its_client_secret_as_an_argument():
    """An argument is part of the pod spec, and this cluster's read-only ServiceAccount can
    read Deployments — so a secret passed as `-oidc-client-secret=...` is readable by anything
    that can `kubectl get deploy`. It arrives as an env var from a Secret instead.
    """
    spec = _headlamp_pod_spec()
    container = spec["containers"][0]
    assert not [a for a in container["args"] if a.startswith("-oidc-client-secret")]
    (env,) = [
        e for e in container["env"] if e["name"] == "HEADLAMP_CONFIG_OIDC_CLIENT_SECRET"
    ]
    assert env["valueFrom"]["secretKeyRef"] == {
        "name": "headlamp-oidc",
        "key": "client_secret",
    }
    assert "value" not in env


def _authelia_oidc_provider() -> dict:
    """The rendered Authelia `identity_providers.oidc` block.

    The config is a YAML document inside a Secret's `stringData`, so it is loaded twice.
    """
    for role, _name, doc in rendered_docs():
        if role != "authelia" or not isinstance(doc, dict):
            continue
        raw = (doc.get("stringData") or {}).get("configuration.yml")
        if raw:
            config: dict = as_object(yaml_fast.safe_load(raw), "configuration.yml")
            return (config.get("identity_providers") or {}).get("oidc") or {}
    return {}


def test_every_lifespan_a_client_names_is_defined():
    """Authelia refuses to start on a client `lifespan` that `lifespans.custom` does not hold."""
    oidc = _authelia_oidc_provider()
    named = {
        client["client_id"]: client["lifespan"]
        for client in oidc["clients"]
        if "lifespan" in client
    }
    assert "headlamp" in named
    assert set(named.values()) <= set(oidc["lifespans"]["custom"]), named
