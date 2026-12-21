"""Every shipped script finds the `hosts/lib/` modules it imports inside its own host package.

A script imports a module from beside it or from /usr/lib/homelab, where the `host-lib`
component installs the shared ones. The stdlib census stages every component at once, so it
cannot see a host package that lists an importer and leaves out `host-lib`.

Run: uv run pytest hosts/lib/tests/components/test_host_lib_component.py
"""

import ast
from pathlib import PurePosixPath

import pytest
from _checkout_package import render_daniel_box

from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode

HOSTS_LIB_MODULES = frozenset(p.stem for p in (REPO / "hosts" / "lib").glob("*.py"))
SHARED_DIR = PurePosixPath("/usr/lib/homelab")


def _imported(body: bytes) -> set[str]:
    """The top-level names `body` imports that are modules in `hosts/lib/`."""
    names = set()
    for node in ast.walk(ast.parse(body)):
        if isinstance(node, ast.Import):
            names |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names & HOSTS_LIB_MODULES


def unresolved(package: host_mode.Package) -> set[tuple[str, str]]:
    """Each (shipped `.py`, `hosts/lib/` module it imports) the package installs nowhere it looks.

    A module in a sub-package resolves through its entry script's directory, so every ancestor
    directory counts, as does /usr/lib/homelab.
    """
    found = set()
    for dst, (body, _mode) in package.files.items():
        if not dst.endswith(".py"):
            continue
        dirs = {*PurePosixPath(dst).parents, SHARED_DIR}
        for module in _imported(body):
            if not {str(d / f"{module}.py") for d in dirs} & package.files.keys():
                found.add((dst, module))
    return found


@pytest.mark.parametrize("host", ["daniel-box", "daniel-server", "daniel-pi"])
def test_each_host_package_ships_what_its_scripts_import_is_clean(host):
    package = host_mode.render_host(host)
    assert unresolved(package) == set()


def test_the_census_reads_the_host_lib_importers():
    package = host_mode.render_host("daniel-box")
    importers = {
        dst
        for dst, (body, _mode) in package.files.items()
        if dst.endswith(".py") and "host_lib" in _imported(body)
    }
    assert {
        "/usr/lib/homelab/checkout-sync/checkout_sync.py",
        "/opt/claude-restart/claude_restart.py",
        "/usr/lib/homelab/deploy-ui/deploy_ui.py",
    } <= importers


def test_a_package_that_lists_an_importer_without_host_lib_is_flagged(tmp_path):
    package = render_daniel_box(tmp_path, "failure-alert", "checkout-sync")
    assert unresolved(package) >= {
        ("/usr/lib/homelab/checkout-sync/checkout_sync.py", "host_lib"),
        ("/usr/lib/homelab/checkout-sync/checkout_sync.py", "ci_verdict"),
    }
