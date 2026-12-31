"""Every host reports the *.ucf-dist and *.dpkg-dist copies an upgrade left pending under /etc.

ucf and dpkg keep a locally edited config file across an upgrade and leave the package's new
version beside it as *.ucf-dist or *.dpkg-dist. `ucf-dist-check.sh.j2` in the host-maintenance component counts them
every hour.

THE VERDICT IS THE COUNT OF COPIES OLDER THAN A DAY, aged by ctime. Only a find that cannot
read the directory fails the check's own unit.

Run: uv run pytest hosts/tests/host_checks/test_ucf_dist_check.py
"""

from _host_packages import listed_deadline
from _host_check_run import run_host_check
from _shell_render import rendered_shell_text

SCRIPT = rendered_shell_text("components", "host-maintenance", "ucf-dist-check.sh.j2")
DAY = 86400


def _run(tmp_path, clock_offset_s: int = 0) -> tuple[int, str, dict[str, str]]:
    """Run the check over `tmp_path/etc`, with `date +%s` reading `clock_offset_s` past its ctime.

    A file's ctime cannot be set from a test, so the stub moves the clock instead.
    """
    now = int(tmp_path.stat().st_ctime) + clock_offset_s
    return run_host_check(
        tmp_path,
        SCRIPT,
        "ucf-dist",
        {"date": f"echo {now}\n"},
        ETC_DIR=str(tmp_path / "etc"),
    )


def _plant(tmp_path, *names: str) -> None:
    for name in names:
        path = tmp_path / "etc" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n")


def test_an_etc_with_no_dist_copy_writes_success_1(tmp_path):
    _plant(tmp_path, "ssh/sshd_config", "ca-certificates.conf.dpkg-old")
    code, _, series = _run(tmp_path, clock_offset_s=2 * DAY)
    assert (code, series["homelab_check_success"]) == (0, "1")
    assert series["homelab_ucf_dist_pending_files"] == "0"
    assert series["homelab_check_deadline_seconds"] == listed_deadline("ucf-dist")


def test_a_dist_copy_older_than_a_day_writes_success_0_naming_it(tmp_path):
    _plant(tmp_path, "ssh/sshd_config.ucf-dist", "login.defs.dpkg-dist")
    code, out, series = _run(tmp_path, clock_offset_s=DAY + 60)
    assert (code, series["homelab_check_success"]) == (0, "0")
    assert series["homelab_ucf_dist_pending_files"] == "2"
    assert f"{tmp_path}/etc/ssh/sshd_config.ucf-dist" in out
    assert f"{tmp_path}/etc/login.defs.dpkg-dist" in out


def test_a_dist_copy_younger_than_a_day_is_not_pending(tmp_path):
    _plant(tmp_path, "default/grub.ucf-dist")
    code, _, series = _run(tmp_path, clock_offset_s=DAY - 60)
    assert (code, series["homelab_check_success"]) == (0, "1")


def test_an_unreadable_etc_writes_success_0(tmp_path):
    code, _, series = _run(tmp_path)
    assert (code, series["homelab_check_success"]) == (0, "0")
