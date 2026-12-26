"""Every staging opt-out flag defaults on, so prod keeps the feature it gates.

A cluster that runs a subset of prod switches a feature off where its backend or credential does
not exist. A flag that defaults off loses the feature on every cluster by omission, prod included.
What each flag gates stays in the flag's own module, such as `test_traefik_acme_optional.py`.
"""

import pytest

from lib.render_guard import load_yaml
from lib.repo_paths import K8S_ROLES


@pytest.mark.parametrize(
    ("role", "flag"),
    [
        ("traefik", "traefik_k8s_manage_acme"),
        ("traefik", "traefik_k8s_manage_livesync_gate"),
        ("traefik", "traefik_k8s_manage_crowdsec"),
        ("authelia", "authelia_k8s_manage_crowdsec"),
    ],
)
def test_prod_manages_the_feature(role: str, flag: str) -> None:
    assert load_yaml(K8S_ROLES / role / "defaults" / "main.yml")[flag] is True
