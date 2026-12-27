"""Tests for scripts/docs/reference/hosts.py.

Run: uv run pytest scripts/docs/tests/test_gen_reference_hosts.py
"""

import re

from docs.reference import hosts as g


def test_every_live_host_names_its_package_with_a_nonzero_component_count():
    """Named members: a moved `hosts/` tree or `components` key fails here, not silently."""
    packages = {r["name"]: r["package"] for r in g.build_rows()}
    assert set(packages) == {"daniel-box", "daniel-pi0", "daniel-pi5", "daniel-server"}
    for name, package in packages.items():
        assert re.fullmatch(rf"`homelab-{name}` \([1-9]\d* components\)", package), name
