"""A node with a graceful node shutdown reports whether kubelet holds its delay lock.

kubelet logs its failure to take logind's shutdown delay lock once per start and logs nothing on
success, so an alert on that line cannot resolve after a fix. `kubelet-shutdown-lock-check.sh`
in the k3s-server component reads the lock itself, and THE VERDICT IS THE LOCK. A `kubelet` shutdown lock in `delay` mode writes success 1; any other
lock list, or a systemd-inhibit that cannot list, writes 0. Neither fails the unit.

Run: uv run pytest hosts/tests/host_checks/test_kubelet_shutdown_lock_check.py
"""

from _host_packages import listed_deadline
from _host_check_run import run_host_check
from _shell_render import rendered_shell_text

SCRIPT = rendered_shell_text(
    "components", "k3s-server", "kubelet-shutdown-lock-check.sh.j2"
)

# `systemd-inhibit --list --no-legend` on daniel-server with kubelet's lock held.
UNATTENDED = (
    "Unattended Upgrades Shutdown 0   root 1062    unattended-upgr shutdown "
    "Stop ongoing upgrades or perform upgrades before shutdown delay\n"
)
KUBELET = (
    "kubelet                      0   root 3464872 k3s-agent       shutdown "
    "Kubelet needs time to handle node shutdown                delay\n"
)


def _run(tmp_path, listed: str, rc: int = 0) -> tuple[int, dict[str, str]]:
    """Run the check with `systemd-inhibit --list` printing `listed` and exiting `rc`."""
    (tmp_path / "listed").write_text(listed)
    stubs = {"systemd-inhibit": f'cat "{tmp_path / "listed"}"\nexit {rc}\n'}
    code, _, series = run_host_check(tmp_path, SCRIPT, "kubelet-shutdown-lock", stubs)
    return code, series


def test_a_held_kubelet_delay_lock_writes_success_1(tmp_path):
    code, series = _run(tmp_path, UNATTENDED + KUBELET)
    assert (code, series["homelab_check_success"]) == (0, "1")
    assert series["homelab_check_deadline_seconds"] == listed_deadline(
        "kubelet-shutdown-lock"
    )


def test_no_kubelet_lock_writes_success_0(tmp_path):
    code, series = _run(tmp_path, UNATTENDED)
    assert (code, series["homelab_check_success"]) == (0, "0")


def test_a_kubelet_lock_in_block_mode_writes_success_0(tmp_path):
    code, series = _run(tmp_path, KUBELET.replace("delay\n", "block\n"))
    assert (code, series["homelab_check_success"]) == (0, "0")


def test_a_systemd_inhibit_that_cannot_list_writes_success_0(tmp_path):
    code, series = _run(tmp_path, "Failed to connect to bus", rc=1)
    assert (code, series["homelab_check_success"]) == (0, "0")
