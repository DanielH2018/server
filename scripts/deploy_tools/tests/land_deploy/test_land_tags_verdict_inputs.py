#!/usr/bin/env python3
"""`land_tags.plane_note` on a rotation: which changed secrets have a copy no deploy reaches.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_tags_verdict_inputs.py
"""

from pathlib import Path

import pytest


from deploy_tools.land_lib import land_tags
from lib import secret_store
from lib.git_testing import commit, init_repo
from lib.role_paths import VALUES_PATH


@pytest.fixture
def rotation(tmp_path):
    """`rotation(*names)`: (repo, the PR's files, its range) after one commit rotated `names`.

    A k8s role reads `pod_token` and `sonarr_api_key`, daniel-box's package reads `box_token`,
    and nothing reads `ui_login`. The ciphertexts are stand-ins.
    """
    repo = init_repo(tmp_path / "repo")

    def sealed(value: str, *names: str) -> dict[str, str]:
        return {
            f"{VALUES_PATH}{name}{secret_store.SUFFIX}": f"{name}=ENC[{value}]\n"
            for name in names
        }

    readers = {
        "k8s/roles/sonarr/templates/secret.yaml.j2": "{{ pod_token }} {{ sonarr_api_key }}\n",
        "hosts/daniel-box/package.yml": "credentials:\n  - box_token\n",
    }
    held = sealed("old", "pod_token", "sonarr_api_key", "box_token", "ui_login")
    old = commit(repo, "before", **readers, **held)

    def rotate(*names: str) -> tuple[Path, list[str], str]:
        files = sealed("new", *names)
        return repo, list(files), f"{old}..{commit(repo, 'after', **files)}"

    return rotate


def test_a_rotation_names_only_the_secrets_no_deploy_reaches(rotation):
    repo, files, range_ = rotation("pod_token", "sonarr_api_key", "ui_login")
    note = land_tags.plane_note(files, range_, repo=repo)
    assert (
        "`sonarr_api_key`: no deploy reaches its copy in Maintainerr's Sonarr" in note
    )
    assert "`ui_login`: no file in the tree reads it" in note
    assert "docs/deploy/secret-rotation.md" in note
    assert "pod_token" not in note


@pytest.mark.parametrize("range_", ["", "0000000..1111111"], ids=["none", "unreadable"])
def test_without_a_range_git_can_read_every_touched_secret_is_named(rotation, range_):
    repo, files, _ = rotation("pod_token")
    note = land_tags.plane_note(files, range_, repo=repo)
    assert "`pod_token`: not compared with the value before it" in note
