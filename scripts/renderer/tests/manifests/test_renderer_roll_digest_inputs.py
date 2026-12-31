"""A Job that carries `roll_digest8` is renamed by every change that rolls its role's pod.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_roll_digest_inputs.py
"""

from pathlib import Path

import pytest
from _helpers import rotate_secret
from _role_copy import manifest_docs, render_role_copy

from lib.tag_kinds import PRECHECK, VERIFY


def _rotate(key: str):
    return lambda role: rotate_secret(role.parents[2], key)


def _append(name: str):
    def edit(role: Path) -> None:
        path = role / name
        path.write_text(path.read_text() + "\n# edited\n")

    return edit


# A moved key in each role's Secrets, and an edited ConfigMap where its pod mounts one.
CHANGES = {
    "crowdsec-key": ("crowdsec", _rotate("crowdsec_k8s_agent_password")),
    "crowdsec-configmap": ("crowdsec", _append("files/remote_allowlist.py")),
    "pihole-key": ("pihole", _rotate("pihole_password")),
    "pihole-configmap": ("pihole", _append("templates/config/pihole-dnsmasq.conf.j2")),
    "qbittorrent-key": ("qbittorrent", _rotate("wireguard_interface_private_key")),
    "qbittorrent-configmap": ("qbittorrent", _append("files/netns-reset.sh")),
    "sonarr-key": ("sonarr", _rotate("sonarr_api_key")),
    "lidarr-key": ("lidarr", _rotate("lidarr_api_key")),
}


def _job_names(tree: Path, role: str, edit=None) -> set[str]:
    kinds = render_role_copy(tree, role, edit).kinds
    return {
        doc["metadata"]["name"]
        for kind in (PRECHECK, VERIFY)
        for doc in manifest_docs(kinds.get(kind, {}))
        if doc["kind"] == "Job"
    }


@pytest.mark.parametrize("case", CHANGES)
def test_a_change_that_rolls_the_pod_renames_every_job(case, tmp_path):
    """Each rolls the pod through `checksum/restart` and leaves the Deployment's text alone."""
    role, edit = CHANGES[case]
    before = _job_names(tmp_path / "a", role)
    after = _job_names(tmp_path / "b", role, edit)
    assert before
    assert len(after) == len(before)
    assert before.isdisjoint(after)
