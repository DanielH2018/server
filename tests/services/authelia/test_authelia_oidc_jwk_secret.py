"""authelia's OIDC signing key lives in Secret authelia-oidc-jwk, behind authelia_k8s_manage_oidc.

The key is a multi-line PEM block, so no Flux placeholder can carry it, and target slice R2's
PR 7 moved it out of authelia-config. Three things have to agree for the portal to start:

- The builder writes `oidc-jwk-secret.yaml` only with the lever on. With the file missing,
  the Deployment would mount a Secret no deploy wrote.
- The Deployment's volume, mount and `X_AUTHELIA_CONFIG_FILTERS` follow the same lever.
- With the filter on, Authelia runs Go templating over the whole configuration.yml, so a real
  value holding `{{` would stop it starting. `cluster_vars.py write` refuses such a value, and
  `scripts/secrets_mgmt/tests/test_cluster_vars_write.py` holds that refusal.
"""

import pytest
from _k8s_render import render_role_template, render_texts

LEVER = "authelia_k8s_manage_oidc"
JWK_SECRET = "oidc-jwk-secret.yaml"


def _files(lever: bool) -> set[str]:
    """The files authelia renders at `lever`."""
    texts = render_texts({LEVER: lever}, only=frozenset({"authelia"}))
    return {name for _role, name, _text in texts}


def test_the_lever_on_renders_the_jwk_secret():
    files = _files(True)
    assert JWK_SECRET in files
    assert "config-secret.yaml" in files


def test_the_lever_off_leaves_the_jwk_secret_out():
    files = _files(False)
    assert JWK_SECRET not in files
    assert "config-secret.yaml" in files


# `-e authelia_k8s_manage_oidc=false` arrives as a string, which the builder reads as `| bool` does.
@pytest.mark.parametrize("off_value", [False, "false"])
def test_the_deployment_mounts_the_jwk_secret_only_with_the_lever_on(off_value):
    on = render_role_template("authelia", "deployment.yaml")
    off = render_role_template("authelia", "deployment.yaml", {LEVER: off_value})
    for marker in ("secretName: authelia-oidc-jwk", "X_AUTHELIA_CONFIG_FILTERS"):
        assert marker in on
        assert marker not in off
