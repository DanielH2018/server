"""The weekly Claude Code update leaves a working launcher and a verdict, whatever happens.

The shipped script runs under bash with the real check library. A stub `claude` stands in for
each installed version, laid out as the native installer does: a link in `~/.local/bin` to a file
per version.

Run: uv run pytest hosts/tests/host_checks/test_claude_update.py
"""

import os
import re
import sys
from datetime import UTC, date, datetime, time

import pytest
from _host_packages import installed_check_list
from _helpers import REPO
from _host_packages import package, shipped_text
from _shell_render import rendered_shell_text
from deploy_tools.promote_lib.reboot_window import read_schedule
from deploy_tools.promotion_window import window
from dev.fanout_lib.update_wait import UPDATE_LOCK, WAIT_S
from lib.proc_testing import fake_bin, run, write_exec

SCRIPT = rendered_shell_text("components", "claude-code", "claude-update.sh.j2")
AGENT_SCRIPT = rendered_shell_text(
    "components", "claude-code", "claude-update-agent.sh.j2"
)
CHECK_LIB_DIR = REPO / "hosts" / "components" / "check-lib" / "files"
UNITS = "/usr/lib/systemd/system"

MOVE = 'ln -sfn "$HOME/.local/share/claude/versions/2.0.0" "$HOME/.local/bin/claude"\n'
SAY_UPDATED = "echo Successfully updated from 1.0.0 to version 2.0.0\n"
# What `claude update` does in each failure, after which 1.0.0 must still be the version.
FAILURES = {
    "exits non-zero": "echo network down\nexit 1\n",
    "moved the launcher, then failed": MOVE + "exit 1\n",
    "says nothing was updated, and exits 0": "echo Another Claude process is updating\n",
    "installed a version that does not start": MOVE + SAY_UPDATED,
}


def _run(
    tmp_path,
    update: str,
    *,
    new: str = "echo 2.0.0\n",
    limit_s: int = 2,
    env: dict[str, str] | None = None,
    **stubs: str,
):
    """Run the script with `update` as 1.0.0's update command and `new` as version 2.0.0.

    `limit_s` replaces the script's own limits, and `stubs` are further commands on its PATH.

    Returns the finished process, the check file's series and the version the launcher starts.
    """
    home = tmp_path / "home"
    versions = home / ".local" / "share" / "claude" / "versions"
    launcher = home / ".local" / "bin" / "claude"
    launcher.parent.mkdir(parents=True)
    versions.mkdir(parents=True)
    write_exec(
        versions / "1.0.0",
        f'#!/bin/bash\n[[ "$1" == --version ]] && {{ echo 1.0.0; exit 0; }}\n{update}',
    )
    write_exec(versions / "2.0.0", f"#!/bin/bash\n{new}")
    launcher.symlink_to(versions / "1.0.0")
    results = tmp_path / "textfile"
    results.mkdir()
    done = run(
        ["bash", str(write_exec(tmp_path / "claude-update", SCRIPT))],
        env={
            **os.environ,
            "HOME": str(home),
            "HOMELAB_LIB_DIR": str(CHECK_LIB_DIR),
            "TEXTFILE_DIR": str(results),
            "CHECK_LIST": installed_check_list(tmp_path),
            **(env or {}),
        },
        # The limits are real time, so a stub enforces a short one with the real `timeout`.
        stub_bin=fake_bin(
            tmp_path / "bin",
            timeout=f'shift 3\nexec /usr/bin/timeout {limit_s} "$@"\n',
            **stubs,
        ),
    )
    lines = (results / "claude-update.prom").read_text().splitlines()
    series = dict(line.rsplit(" ", 1) for line in lines if not line.startswith("#"))
    return done, series, launcher.resolve().name


SUCCESS = 'homelab_check_success{check="claude-update"}'


def test_an_update_reports_both_versions(tmp_path):
    done, series, version = _run(tmp_path, MOVE + SAY_UPDATED)
    assert (done.returncode, series[SUCCESS], version) == (0, "1", "2.0.0")
    assert "status=up was 1.0.0, is 2.0.0" in done.stderr


@pytest.mark.parametrize(
    "said",
    [
        pytest.param("Claude Code is up to date (1.0.0)", id="already-the-newest"),
        pytest.param(
            "The stable channel is at 0.9.0, which is below your minimumVersion setting (1.0.0). Staying on 1.0.0.",
            id="channel-behind-the-minimum",
        ),
    ],
)
def test_a_version_that_is_already_the_newest_reads_up(tmp_path, said):
    _, series, version = _run(tmp_path, f'echo "{said}"\nexit 0\n')
    assert (series[SUCCESS], version) == ("1", "1.0.0")


@pytest.mark.parametrize("update", FAILURES.values(), ids=FAILURES)
def test_a_failed_update_keeps_the_version_it_found(tmp_path, update):
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-update`, the weekly update of Claude Code)
    # fact: hosts/components/claude-code/CLAUDE.md#Autonomous-role contract (`claude-update`, the weekly update of Claude Code)
    done, series, version = _run(tmp_path, update, new="exit 126\n")
    assert (done.returncode, series[SUCCESS], version) == (0, "0", "1.0.0")
    assert "status=down" in done.stderr


def test_an_update_that_hangs_is_cut_off_with_a_verdict(tmp_path):
    done, series, version = _run(tmp_path, MOVE + "sleep 60\n")
    assert (done.returncode, series[SUCCESS], version) == (0, "0", "1.0.0")
    assert "exit 124" in done.stderr


def test_a_new_version_that_hangs_at_start_is_taken_back(tmp_path):
    _, series, version = _run(tmp_path, MOVE + SAY_UPDATED, new="sleep 60\n")
    assert (series[SUCCESS], version) == ("0", "1.0.0")


def test_two_runs_and_the_wait_between_them_end_inside_the_units_limit():
    limits = dict(re.findall(r"^(\w+)=(\d+)$", SCRIPT, re.M))
    calls = re.findall(r'timeout -k (\d+) "\$(\w+)" "\$LAUNCHER"', SCRIPT)
    assert len(calls) == SCRIPT.count('"$LAUNCHER" --version') + 1 == 3
    unit = shipped_text("daniel-server", f"{UNITS}/homelab-claude-update.service")
    urls = re.findall(r'PROM_URLS=([^"]+)"', unit)[0].split()
    queries = len(urls) * int(limits["QUERY_LIMIT_S"])
    updates = sum(int(kill) + int(limits[name]) for kill, name in calls)
    # A batch waits out one run, because the script drops the lock before its second.
    assert queries + updates < 300 < WAIT_S
    [limit] = re.findall(r"^TimeoutStartSec=(\d+)min$", unit, re.M)
    assert 2 * 300 + 60 <= int(limit) * 60


FIRST = {
    "CLAUDE_UPDATE_AFTER": "daniel-box",
    "CLAUDE_UPDATE_PROM_URLS": "http://a http://b",
}
# What Prometheus answers for a comparison that holds, and for one that is false or has no series.
HOLDS = '{"data":{"result":[{"metric":{},"value":[1,"1"]}]}}'
EMPTY = '{"data":{"result":[]}}'


def test_a_good_run_on_the_first_host_lets_the_update_run(tmp_path):
    asked = """*'origin="daniel-box"'*http://b/*"""
    curl = f"case \"$*\" in {asked}) echo '{HOLDS}' ;; *) exit 7 ;; esac\n"
    _, series, version = _run(tmp_path, MOVE + SAY_UPDATED, env=FIRST, curl=curl)
    assert (series[SUCCESS], version) == ("1", "2.0.0")


@pytest.mark.parametrize(
    "curl", [f"echo '{EMPTY}'\n", "exit 7\n"], ids=["no good run", "no answer"]
)
def test_without_a_good_run_on_the_first_host_nothing_changes(tmp_path, curl):
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-update`, the weekly update of Claude Code)
    done, series, version = _run(tmp_path, MOVE + SAY_UPDATED, env=FIRST, curl=curl)
    assert (done.returncode, series[SUCCESS], version) == (0, "0", "1.0.0")
    assert "not updated" in done.stderr


def test_the_lock_a_batch_waits_for_is_held_only_while_the_update_runs(tmp_path):
    lock = tmp_path / "home" / UPDATE_LOCK
    read = "import sys; from lib.flock import holder_pid; print(holder_pid(sys.argv[1]) is not None)"
    probe = f"PYTHONPATH={REPO}/scripts {sys.executable} -c '{read}' {lock}\n"
    # The process the update leaves behind outlives the run, and must not keep the lock.
    leftover = "sleep 5 >/dev/null 2>&1 &\n"
    done, _, _ = _run(tmp_path, probe + leftover + MOVE + SAY_UPDATED, limit_s=60)
    assert done.stdout.splitlines()[0] == "True"
    assert run(["flock", "-n", str(lock), "true"]).returncode == 0


def _slot(host: str) -> time:
    timer = shipped_text(host, f"{UNITS}/homelab-claude-update.timer")
    (slot,) = re.findall(r"^OnCalendar=Sun \*-\*-\* (\S+) UTC$", timer, re.M)
    return time.fromisoformat(slot)


def test_daniel_server_updates_after_daniel_box_and_clear_of_the_reboot():
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-update`, the weekly update of Claude Code)
    for host in ("daniel-box", "daniel-server"):
        assert "homelab-claude-update.timer" in package(host).enable_links()
        sunday = datetime.combine(date(2026, 12, 27), _slot(host), UTC)
        assert window(read_schedule(REPO), 0, sunday) is None
    assert _slot("daniel-box") < _slot("daniel-server")
    after = "\nEnvironment=CLAUDE_UPDATE_AFTER=daniel-box\n"
    unit = f"{UNITS}/homelab-claude-update.service"
    assert after in shipped_text("daniel-server", unit)
    assert "CLAUDE_UPDATE_AFTER" not in shipped_text("daniel-box", unit)


# What util-linux's runuser does with `-u <user> -- <command>`, minus the change of user.
RUNUSER = 'shift 3\nexec "$@"\n'


def _agent_run(
    tmp_path, install: str, *, operator: str = "2.0.0", runuser: str = RUNUSER
):
    """Run the agent's half with `install` as what the agent's 1.0.0 does for `claude install`.

    The script gets the PATH its unit sets and no other, so a command that PATH lacks is missing
    here too. `runuser` is the stub for /usr/sbin/runuser, which is off that PATH.

    Returns the finished process and the version the agent's launcher starts.
    """
    stub = write_exec(tmp_path / "runuser", f"#!/bin/bash\n{runuser}")
    script = AGENT_SCRIPT.replace("/usr/sbin/runuser", str(stub))
    unit = shipped_text("daniel-box", f"{UNITS}/homelab-claude-update.service")
    [path] = re.findall(r"^Environment=PATH=(.+)$", unit, re.M)
    homes = {"/home/ubuntu": tmp_path / "operator", "/var/lib/claude": tmp_path}
    for shipped, home in homes.items():
        script = script.replace(f"{shipped}/", f"{home}/").replace(
            f"home={shipped}\n", f"home={home}\n"
        )
        (home / ".local/bin").mkdir(parents=True)
    versions = tmp_path / ".local/share/claude/versions"
    versions.mkdir(parents=True)
    write_exec(versions / "2.0.0", "echo '2.0.0 (Claude Code)'\n")
    write_exec(
        versions / "1.0.0",
        f'[ "$1" = --version ] && {{ echo "1.0.0 (Claude Code)"; exit 0; }}\n{install}',
    )
    launcher = tmp_path / ".local/bin/claude"
    launcher.symlink_to(versions / "1.0.0")
    (homes["/home/ubuntu"] / ".local/bin/claude").symlink_to(
        tmp_path / "versions" / operator
    )
    done = run(
        ["bash", str(write_exec(tmp_path / "claude-update-agent", script))],
        env={**os.environ, "PATH": path},
    )
    return done, launcher.resolve().name


# What `claude install <version>` does in the agent's home, seen from its launcher.
INSTALL = 'ln -sfn "$HOME/.local/share/claude/versions/$2" "$HOME/.local/bin/claude"\n'


def test_the_agent_gets_the_version_the_operator_runs(tmp_path):
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-update`, the weekly update of Claude Code)
    # fact: hosts/components/claude-code/CLAUDE.md#Autonomous-role contract (`claude-update`, the weekly update of Claude Code)
    done, version = _agent_run(tmp_path, INSTALL)
    assert (done.returncode, version) == (0, "2.0.0"), done.stderr


@pytest.mark.parametrize("install", ["exit 1\n", "exit 0\n"], ids=["fails", "no-op"])
def test_an_agent_left_on_another_version_fails_the_unit(tmp_path, install):
    done, version = _agent_run(tmp_path, install)
    assert (done.returncode, version) == (1, "1.0.0")


@pytest.mark.parametrize(
    ("runuser", "said"),
    [
        pytest.param("exit 1\n", "could not run a command as claude", id="no-runuser"),
        pytest.param(RUNUSER, "{launcher} is not a link", id="not-a-link"),
    ],
)
def test_the_failure_says_whether_the_agent_or_its_launcher_is_at_fault(
    tmp_path, runuser, said
):
    launcher = tmp_path / ".local/bin/claude"
    # `_agent_run` links the launcher, so the stub puts a file there when the script starts.
    replace = f"rm -f {launcher}; touch {launcher}\n"
    done, _ = _agent_run(tmp_path, INSTALL, runuser=replace + runuser)
    said = said.format(launcher=launcher)
    assert (done.returncode, done.stderr) == (1, f"claude-update-agent: {said}\n")


def test_an_operator_launcher_that_names_no_version_installs_nothing(tmp_path):
    done, version = _agent_run(tmp_path, INSTALL, operator="claude;id")
    assert (done.returncode, version) == (1, "1.0.0")


def test_the_agents_batches_wait_for_the_agents_install(tmp_path):
    lock = tmp_path / UPDATE_LOCK
    read = "import sys; from lib.flock import holder_pid; sys.exit(holder_pid(sys.argv[1]) is None)"
    probe = f"PYTHONPATH={REPO}/scripts {sys.executable} -c '{read}' {lock} || exit 9\n"
    done, version = _agent_run(tmp_path, probe + INSTALL)
    assert (done.returncode, version) == (0, "2.0.0"), done.stderr


def test_the_update_covers_the_operators_copy_and_the_agents():
    for host in ("daniel-box", "daniel-server"):
        unit = shipped_text(host, f"{UNITS}/homelab-claude-update.service")
        assert "\nUser=ubuntu\n" in unit
        assert "\nExecStartPost=+/usr/lib/homelab/claude-update-agent\n" in unit
    phone = shipped_text("daniel-box", f"{UNITS}/homelab-claude-rc.service")
    assert re.findall(r"^User=(.+)$", phone, re.M)[0] in ("ubuntu", "claude")
