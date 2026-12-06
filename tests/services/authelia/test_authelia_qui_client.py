"""qui's Authelia OIDC login: the settings written once in each role, which fail silently apart.

A mismatch between the `qui` client and the qui Deployment shows up only as a refused login
behind a Ready pod and a green health gate.
"""

import pytest
from lib import yaml_fast
from lib.json_types import as_object
from _k8s_render import rendered_docs

QUI_REQUESTED_SCOPES = {"openid", "profile", "email"}


@pytest.fixture(scope="module")
def live():
    docs = list(rendered_docs())
    config: dict | None = None
    env = None
    for role, _name, doc in docs:
        if not isinstance(doc, dict):
            continue
        raw = (doc.get("stringData") or {}).get("configuration.yml")
        if role == "authelia" and raw:
            parsed: dict = as_object(yaml_fast.safe_load(raw), "configuration.yml")
            config = parsed
        if role == "qui" and doc.get("kind") == "Deployment":
            container = doc["spec"]["template"]["spec"]["containers"][0]
            env = {e["name"]: e for e in container["env"]}
    assert config is not None, "no rendered Authelia configuration.yml"
    assert env is not None, "no rendered qui Deployment"
    oidc = config["identity_providers"]["oidc"]
    clients = {c["client_id"]: c for c in oidc["clients"]}
    assert "qui" in clients, f"no `qui` OIDC client, found {sorted(clients)}"
    return clients["qui"], oidc, env


def test_qui_redirect_url_is_registered_on_the_client(live):
    """Authelia matches the redirect_uri exactly, and qui sends only QUI__OIDC_REDIRECT_URL."""
    client, _oidc, env = live
    assert env["QUI__OIDC_REDIRECT_URL"]["value"] in client["redirect_uris"]


def test_qui_client_grants_every_scope_qui_requests(live):
    """qui hard-codes its scopes; Authelia refuses an authorize call naming one not granted."""
    client, _oidc, _env = live
    assert QUI_REQUESTED_SCOPES <= set(client["scopes"])


def test_qui_client_admits_the_operator_alone(live):
    """qui holds one user account, so any Authelia user it admitted would act as the operator."""
    client, oidc, _env = live
    policy = oidc["authorization_policies"][client["authorization_policy"]]
    assert policy["default_policy"] == "deny"
    [rule] = policy["rules"]
    assert rule["subject"].startswith("user:")
