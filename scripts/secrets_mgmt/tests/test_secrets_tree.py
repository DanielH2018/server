"""The render that `secret.py check` compares the committed `secrets/` tree with.

The `secret-values` hook runs `secret.py check` on the real files, in a commit and in CI's hooks
job. This module holds the members that render must name.

Run: uv run pytest scripts/secrets_mgmt/tests/test_secrets_tree.py
"""

import pytest

from render_share import sharing_placeholder_renders
from renderer.renderer_lib import placeholders
from secrets_mgmt.cluster_use import cluster_use


@pytest.fixture(autouse=True)
def _one_render():
    with sharing_placeholder_renders(placeholders):
        yield


def test_the_real_render_names_its_known_members():
    """Non-vacuity for every set `check` compares against.

    `domain` is published and must not be a secret; `email` stays one. The whole-value keys are
    each `render_sops_manifests` entry's.
    """
    use = cluster_use()
    assert {
        "email",
        "peanut_password",
        "peanut_username",
        "nut_ha_password",
    } <= use.keys
    assert "domain" not in use.keys
    assert "email" in use.standalone
    assert use.whole == {
        "authelia_oidc_rsa_key_content",
        "flux_github_app_id",
        "flux_github_app_installation_id",
        "flux_github_app_private_key",
        "livesync_e2ee_passphrase",
        "mullvad_account",
    }
    assert not use.keys & use.whole
