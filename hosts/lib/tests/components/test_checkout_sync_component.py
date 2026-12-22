"""The rendered `checkout-sync` component in daniel-box's package.

These tests hold what the plan fixes about the unit: the 10-minute monotonic timer, the run inside
the git-tree lock, the builder's token as a credential, the shared CI contexts and walk bound,
and the modules the script imports. The census row `component-timers-carry-a-contract` holds the
contract, and test_checkout_sync.py covers the script's behaviour.

Run: uv run pytest hosts/lib/tests/components/test_checkout_sync_component.py
"""

import pytest
from _checkout_package import render_daniel_box

from lib import yaml_fast
from lib.estate import REPO_INVENTORY
from lib.json_types import as_list, as_object
from lib.repo_paths import REPO
from lib.render_context import render_context
from renderer.renderer_lib import host as host_mode

UNITS = "/usr/lib/systemd/system"
LIB = "/usr/lib/homelab/checkout-sync"


@pytest.fixture(scope="module")
def package(tmp_path_factory) -> host_mode.Package:
    return render_daniel_box(
        tmp_path_factory.mktemp("checkout-sync"),
        "failure-alert",
        "host-lib",
        "checkout-sync",
    )


def _text(package: host_mode.Package, dst: str) -> str:
    return package.files[dst][0].decode()


def _box() -> dict:
    return render_context(None, "daniel-box", inventory=REPO_INVENTORY)


def test_the_timer_fires_every_10_minutes(package):
    timer = _text(package, f"{UNITS}/homelab-checkout-sync.timer")
    assert "OnBootSec=10min" in timer
    assert "OnUnitActiveSec=10min" in timer
    assert "homelab-checkout-sync.timer" in package.enable_links()


def test_the_service_runs_in_the_tree_lock_with_the_shared_ci_gate(package):
    box = _box()
    service = _text(package, f"{UNITS}/homelab-checkout-sync.service")
    assert f"User={box['sys_user']}\n" in service
    assert f"WorkingDirectory=/home/{box['sys_user']}/server\n" in service
    assert (
        f"ExecStart=/usr/bin/flock -n -E 75 {box['server_git_tree_lock']} " in service
    )
    assert f"{LIB}/checkout_sync.py\n" in service
    assert "SuccessExitStatus=75\n" in service
    assert "OnFailure=homelab-alert@%n.service\n" in service
    assert (
        "LoadCredential=github_token:/run/credstore/homelab_builder_github_token\n"
        in service
    )
    contexts = ",".join(box["ci_required_contexts"])
    assert f'Environment="CI_CONTEXTS={contexts}"\n' in service
    assert (
        f"Environment=CI_ANCESTOR_WALK_MAX={box['ci_ancestor_walk_max']}\n" in service
    )
    assert "homelab_builder_github_token" in package.credentials


def test_each_host_that_lists_the_component_lists_what_its_header_requires():
    listing = {}
    for path in sorted((REPO / "hosts").glob("*/package.yml")):
        spec = as_object(yaml_fast.safe_load(path.read_text()), "package.yml")
        components = as_list(spec.get("components") or [], "components")
        if "checkout-sync" in components:
            listing[path.parent.name] = set(components)
    assert set(listing) == {"daniel-box", "daniel-server"}
    for host, components in listing.items():
        assert {"secrets-unit", "failure-alert", "uv"} <= components, host


def test_the_script_ships_with_the_modules_it_imports(package):
    assert f"{LIB}/checkout_sync.py" in package.files
    for name in (
        "builder_ci_grade.py",
        "ci_verdict.py",
        "github_rest.py",
        "host_lib.py",
    ):
        assert f"/usr/lib/homelab/{name}" in package.files, name
