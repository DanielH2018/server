"""Guards on the weekly rkhunter scan's textfile verdict.

rkhunter-check.sh writes a textfile verdict and holds two properties. A test says "pushes DOWN"
for a run whose logged status is `down`:

A SCAN THAT DID NOT COMPLETE PUSHES DOWN. rkhunter exits 1 on a warning and on an error alike, so
the script reads completion from the log this run wrote, and a log left from last week reads as
no scan at all.

ANY WARNING, SUSPECT FILE OR POSSIBLE ROOTKIT PUSHES DOWN. The warnings every host raised
every week are allowlisted in rkhunter.conf.local, so a healthy week has none; the script's
`DECIDED:` marker has the evidence.

`test_aide_check.py` holds the write failure and the timer of both weekly scans.

Run: uv run pytest hosts/tests/host_checks/test_rkhunter_check.py
"""

import os

import pytest
from _host_packages import installed_check_list
from _helpers import REPO
from _shell_render import render_shell_script
from lib.proc_testing import fake_bin, run, write_exec
from _aide_check_run import _causes, _textfile, verdict_of

SCRIPT = ("components", "integrity-scans", "rkhunter-check.sh.j2")
LAST_WEEK = 1790733721

# The real library, so the scan writes its textfile under TEXTFILE_DIR, not the directory
# node_exporter scrapes.
REAL_CHECK_LIB = "/usr/lib/homelab/homelab-check-lib.sh"
CHECK_LIB = (
    REPO / "hosts" / "components" / "check-lib" / "files" / "homelab-check-lib.sh"
)
REAL_LOG = "RKHUNTER_LOG=/var/log/rkhunter.log"
REAL_RKHUNTER = "/usr/bin/nice -n19 /usr/bin/ionice -c3 /usr/bin/rkhunter"

# The account-change warning daniel-box logged the week the claude user was added.
WARNINGS = """\
[02:02:01]   Checking for passwd file changes                 [ Warning ]
[02:02:01] Warning: User 'claude' has been added to the passwd file.
"""


def _log(rootkits: str = "0", suspect: str = "0", warnings: str = "") -> str:
    """The tail of /var/log/rkhunter.log, shaped as daniel-server wrote it on 2026-09-30."""
    return (
        warnings
        + "[02:02:01] System checks summary\n"
        + "[02:02:01] =====================\n"
        + "[02:02:01] File properties checks...\n"
        + "[02:02:01] Files checked: 142\n"
        + (f"[02:02:01] Suspect files: {suspect}\n" if suspect else "")
        + "[02:02:01] Rootkit checks...\n"
        + "[02:02:01] Rootkits checked : 498\n"
        + (f"[02:02:01] Possible rootkits: {rootkits}\n" if rootkits else "")
        + "[02:02:01] The system checks took: 1 minute and 57 seconds\n"
        + "[02:02:01] Info: End date is Wed Sep 30 02:02:01 AM UTC 2026\n"
    )


STDOUT = "Warning: User 'claude' has been added to the passwd file.\n"
ERROR_STDOUT = "Invalid option specified: --bogus\n"


def _run_check(
    tmp_path,
    stdout: str,
    rc: int,
    log: str | None,
    stale_log: str | None = None,
):
    """Render rkhunter-check.sh and run it with rkhunter stubbed.

    The stub prints `stdout`, writes `log` to the log path when it is not None, and exits `rc`.
    `stale_log` is a log already on disk from the previous week's run, the one a failed run leaves behind. Only
    absolute paths are repointed. Returns (exit code, the verdict as a [status, message] pair
    read from the `status=` line the script logs, or [] when it logged none, logged lines,
    whether rkhunter ran).
    """
    body = render_shell_script(
        *SCRIPT,
        overrides={"domain": "example.test", "k3s_metallb_ingress_vip": "10.0.0.240"},
    )
    for needle in (REAL_LOG, REAL_RKHUNTER, REAL_CHECK_LIB):
        assert needle in body, (
            f"{needle} is no longer in rkhunter-check.sh; this harness repoints it"
        )

    log_path = tmp_path / "rkhunter.log"
    if stale_log is not None:
        log_path.write_text(stale_log)
        os.utime(log_path, (LAST_WEEK, LAST_WEEK))
    (tmp_path / "stdout").write_text(stdout)
    write_log = ""
    if log is not None:
        (tmp_path / "log-src").write_text(log)
        write_log = f"cp {tmp_path / 'log-src'} {log_path}\n"
    rkhunter = write_exec(
        tmp_path / "rkhunter",
        f'touch "$RKH_RAN"\n{write_log}cat {tmp_path / "stdout"}\nexit {rc}\n',
    )
    body = (
        body.replace(REAL_CHECK_LIB, str(CHECK_LIB))
        .replace(REAL_LOG, f"RKHUNTER_LOG={log_path}")
        .replace(REAL_RKHUNTER, str(rkhunter))
    )
    script = write_exec(tmp_path / "rkhunter-check.sh", body)
    ran = tmp_path / "ran"
    textfile_dir = tmp_path / "textfile"
    textfile_dir.mkdir(exist_ok=True)
    result = run(
        [str(script)],
        env={
            **os.environ,
            "TEXTFILE_DIR": str(textfile_dir),
            "CHECK_LIST": installed_check_list(tmp_path),
            "RKH_RAN": str(ran),
        },
        stub_bin=fake_bin(tmp_path / "bin"),
    )
    lines = result.stderr.splitlines()
    return result.returncode, verdict_of(lines), lines, ran.exists()


def test_a_clean_scan_pushes_up(tmp_path):
    """The accept half of the DOWN arms below: a scan with nothing to report must not page.

    It passes on a script without the DOWN arms, by design. It goes red if a new DOWN arm misfires on
    a clean log, such as the Suspect files count check or the first-warning lookup. Whether a
    real host's routine warnings are suppressed is rkhunter.conf.local's job, and a stubbed
    rkhunter cannot exercise it. Only a real scan on a host after the apply can.
    """
    code, pushed, _, _ = _run_check(tmp_path, "", rc=0, log=_log())
    assert pushed[0] == "up", pushed
    assert "0 warnings, 0 suspect files, 0 possible rootkits (exit 0" in pushed[1], (
        pushed[1]
    )
    assert code == 0


def test_a_warning_pushes_down_naming_the_first(tmp_path):
    """rkhunter exits 1 on a warning, and the scan still completed."""
    code, pushed, logged, _ = _run_check(
        tmp_path, STDOUT, rc=1, log=_log(warnings=WARNINGS)
    )
    assert pushed[0] == "down", pushed
    assert "1 warnings, 0 suspect files, 0 possible rootkits (exit 1" in pushed[1]
    assert "User 'claude' has been added to the passwd file." in pushed[1], pushed[1]
    assert code == 0
    assert "Warning: User 'claude' has been added to the passwd file." in logged


def test_each_verdict_is_written_to_the_textfile_with_the_tiles_deadline(tmp_path):
    """The liveness path that outlives Kuma: clean writes 1, a warning writes 0."""
    for name, rc, log, success, causes in (
        ("clean", 0, _log(), "1", []),
        ("warning", 1, _log(warnings=WARNINGS), "0", ["warning"]),
    ):
        root = tmp_path / name
        root.mkdir()
        _run_check(root, "", rc=rc, log=log)
        series = _textfile(root, "rkhunter-check")
        assert series["homelab_check_success"] == success, name
        assert series["homelab_check_deadline_seconds"] == "612000"
        assert _causes(root, "rkhunter-check") == causes, name


@pytest.mark.parametrize(
    ("counts", "reason"),
    [
        pytest.param({"suspect": "1"}, "suspect file found", id="suspect-file"),
        # No Warning line: with one, the warnings arm pushes down without the rootkit arm.
        pytest.param(
            {"rootkits": "1"}, "possible rootkit found", id="possible-rootkit"
        ),
    ],
)
def test_a_suspect_file_or_a_possible_rootkit_pushes_down(tmp_path, counts, reason):
    code, pushed, _, _ = _run_check(tmp_path, "", rc=1, log=_log(**counts))
    assert pushed[0] == "down", pushed
    assert reason in pushed[1], pushed[1]
    assert code == 0


@pytest.mark.parametrize(
    "stale_log",
    [
        pytest.param(None, id="no-log"),
        # A run that dies before rkhunter rewrites its log leaves last week's complete summary.
        pytest.param(_log(), id="last-weeks-log"),
    ],
)
def test_last_weeks_log_does_not_pass_for_this_run(tmp_path, stale_log):
    code, pushed, logged, _ = _run_check(
        tmp_path, ERROR_STDOUT, rc=1, log=None, stale_log=stale_log
    )
    assert pushed[0] == "down", pushed
    assert "rkhunter exited 1" in pushed[1]
    assert "wrote no summary" in pushed[1], pushed[1]
    assert "Invalid option specified: --bogus" in pushed[1], pushed[1]
    assert code == 0
    # The durable record of the verdict, which Loki keeps.
    assert any(line.startswith("status=down ") for line in logged), logged


def test_a_summary_missing_a_count_pushes_down(tmp_path):
    """A count the tile pages on is unreadable, so the scan cannot read as clean."""
    for missing in ({"rootkits": ""}, {"suspect": ""}):
        _, pushed, _, _ = _run_check(tmp_path, "", rc=0, log=_log(**missing))
        assert pushed[0] == "down", (missing, pushed)
        assert "lacks a Possible rootkits or Suspect files count" in pushed[1], pushed
