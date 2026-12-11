"""daniel-server's dev tooling moves into its package, and `/usr/bin/uv` reaches both cluster hosts (H7.61).

The `uv`, `vale`, `flux` and `dyff` components put the homelab-tools binaries on PATH. The worktree holder scan's
half of the row is `hosts/tests/repo_crons/test_worktree_holders_install.py`.

Run: uv run pytest hosts/lib/tests/host_baselines/test_server_dev_tooling.py
"""

import pytest

from renderer.renderer_lib import host as host_mode

HOST = "daniel-server"


@pytest.fixture(scope="module")
def server() -> host_mode.Package:
    return host_mode.render_host(HOST)


@pytest.fixture(scope="module")
def box() -> host_mode.Package:
    return host_mode.render_host("daniel-box")


def _wrapper_execs(package: host_mode.Package, tool: str) -> bool:
    body, mode, *_ = package.files[f"/usr/bin/{tool}"]
    return mode == 0o755 and f'exec /usr/lib/homelab/bin/{tool} "$@"' in body.decode()


def test_uv_reaches_both_hosts(server, box):
    assert _wrapper_execs(server, "uv")
    assert _wrapper_execs(box, "uv")
    assert "homelab-tools" in server.depends and "homelab-tools" in box.depends


def test_vale_reaches_daniel_server(server):
    assert _wrapper_execs(server, "vale")


def test_flux_reaches_both_hosts(server, box):
    assert _wrapper_execs(server, "flux")
    assert _wrapper_execs(box, "flux")


def test_dyff_reaches_both_hosts(server, box):
    assert _wrapper_execs(server, "dyff")
    assert _wrapper_execs(box, "dyff")
