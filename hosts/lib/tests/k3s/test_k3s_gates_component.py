"""The `k3s-gates` component: every node a k3s Plan selects ships the gate script.

The k3s-agent Plan's `prepare` runs /host/usr/lib/homelab/k3s_gates.py on daniel-server.

Run: uv run pytest hosts/lib/tests/k3s/test_k3s_gates_component.py
"""

import os
import subprocess
import sys

import _host_packages
import pytest

from renderer.renderer_lib import host as host_mode


@pytest.fixture(scope="module")
def server() -> host_mode.Package:
    return _host_packages.package("daniel-server")


def test_the_shipped_gates_import_from_the_package_layout_alone(server, tmp_path):
    for dst, (body, _mode) in server.files.items():
        if dst.startswith("/usr/lib/homelab/") and dst.endswith(".py"):
            target = tmp_path / dst.removeprefix("/usr/lib/homelab/")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
    # `-S` drops the venv's `.pth`, so only the files the package installs beside the script resolve
    # its imports.
    unset = {"PYTHONPATH", "PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX"}
    env = {k: v for k, v in os.environ.items() if k not in unset}
    proc = subprocess.run(
        [sys.executable, "-S", str(tmp_path / "k3s_gates.py"), "--help"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    # aide-check pages on a cache file the script writes into the package's tree.
    assert not list(tmp_path.rglob("__pycache__"))
