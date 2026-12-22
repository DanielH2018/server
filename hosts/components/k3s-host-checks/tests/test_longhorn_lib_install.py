"""The backup-health reader's libraries ship as `lib/` in daniel-box's package.

The package sits in `scripts/lib/longhorn_lib/` since H7.2e, so the reapers and `probe.py` import
the same modules from the checkout. A module added there and left off the component's `shared:`
entries imports fine here and kills the `*/10` timer on the host, so these tests read the rendered
package rather than the tree.

Run: uv run pytest hosts/components/k3s-host-checks/tests/test_longhorn_lib_install.py
"""

import subprocess
import sys

import pytest

from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode

INSTALL_DIR = "/usr/lib/homelab/longhorn-backup-health"
LIB = REPO / "scripts" / "lib" / "longhorn_lib"


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return host_mode.render_host("daniel-box")


def _shipped(package) -> set[str]:
    prefix = f"{INSTALL_DIR}/lib/longhorn_lib/"
    return {p.removeprefix(prefix) for p in package.files if p.startswith(prefix)}


def _missing(package, lib_modules: set[str]) -> set[str]:
    return lib_modules - _shipped(package)


def test_every_lib_module_ships_beside_the_reader(package):
    lib_modules = {p.name for p in LIB.glob("*.py")}
    # Named members, so a move that empties the glob fails here rather than passing on nothing.
    assert {"longhorn_backups.py", "longhorn_backup_health_logic.py"} <= lib_modules
    assert _missing(package, lib_modules) == set()
    assert f"{INSTALL_DIR}/longhorn_backup_health.py" in package.files
    assert "/usr/lib/homelab/host_lib.py" in package.files
    assert f"{INSTALL_DIR}/lib/k8s_objects.py" in package.files


def test_a_module_left_off_the_package_is_flagged(package):
    assert _missing(package, {"longhorn_not_shipped.py"}) == {"longhorn_not_shipped.py"}


def test_the_reader_imports_from_the_installed_layout(package, tmp_path):
    for path, (body, *_rest) in package.files.items():
        if not path.startswith((f"{INSTALL_DIR}/", "/usr/lib/homelab/host_lib.py")):
            continue
        target = tmp_path / path.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body if isinstance(body, bytes) else body.encode())
    install = tmp_path / INSTALL_DIR.lstrip("/")
    shared = tmp_path / "usr/lib/homelab"
    # -S and -I keep the venv's .pth and PYTHONPATH from merging scripts/lib/ into `lib`.
    result = subprocess.run(
        [
            sys.executable,
            "-S",
            "-I",
            "-c",
            f"import sys; sys.path[:0] = [{str(install)!r}, {str(shared)!r}]; "
            "import host_lib; from lib import k8s_objects; "
            "from lib.longhorn_lib import longhorn_cluster_state; "
            "print(k8s_objects.__file__); print(longhorn_cluster_state.__file__)",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [
        str(install / "lib" / "k8s_objects.py"),
        str(install / "lib" / "longhorn_lib" / "longhorn_cluster_state.py"),
    ]
