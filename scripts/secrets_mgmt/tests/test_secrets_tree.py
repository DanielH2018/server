"""The committed `secrets/` tree: `secret.py check` over it, and the render that check reads.

CI's gate on the real files. A pull request that gives a secret another reader without running
`secret.py set` fails here, because the file is not encrypted to it. Nothing is decrypted.

Run: uv run pytest scripts/secrets_mgmt/tests/test_secrets_tree.py
"""

import pytest

from render_share import sharing_placeholder_renders
from renderer.renderer_lib import placeholders
from secrets_mgmt.cluster_use import cluster_use
from secrets_mgmt.secret import main


@pytest.fixture(autouse=True)
def _one_render():
    with sharing_placeholder_renders(placeholders):
        yield


def test_the_committed_files_pass_check(capsys):
    code = main(["check"])
    err = capsys.readouterr().err
    assert code == 0, err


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
        "google_assistant_service_account",
        "livesync_e2ee_passphrase",
        "mullvad_account",
        "pi_peer_backup_ssh_key",
    }
    assert not use.keys & use.whole
