#!/usr/bin/env python3
"""Every `k8s/services.yml` entry must name a role, k8s/roles/<name>/, or it deploys nothing.

Run: uv run pytest tests/deploy/test_containers_list_roles_exist.py
"""

from _helpers import K8S_ROLES
from lib.render_guard import k8s_services


def test_entry_resolves_to_a_deployable_role() -> None:
    names = {entry["name"] for entry in k8s_services()}
    assert "traefik" in names
    missing = sorted(name for name in names if not (K8S_ROLES / name).is_dir())
    assert not missing, f"k8s services with no role directory: {missing}"
