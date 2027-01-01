"""A landing asked for on another host runs on the landing host, and its log and code come back.

`ssh` is a stub that runs its command here, over a stub checkout whose `land.sh --detach` starts
the shell script a test names as the landing.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_remote.py
"""

import os
import re
import signal
import time
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from _land_fakes import Fakes, build_classifier, build_tools
from deploy_tools import land
from deploy_tools.land_lib import detach, land_probe, lock_files, options, remote
from deploy_tools.land_lib.outcome import VerdictFile
from lib.proc_testing import fake_bin, path_with, run, write_exec
from lib.repo_paths import REPO

_LAND_SH = """#!/usr/bin/env bash
here="$(cd "$(dirname "$0")/../.." && pwd)"
printf '%s\\n' "$@" > "$here/argv"
env > "$here/env"
[ -e "$here/refuse" ] && { cat "$here/refuse"; exit 75; }
log="$here/land999.log"
: > "$log"
setsid bash "$here/landing" >> "$log" 2>&1 < /dev/null &
echo $! > "$here/land999.pid"
echo "land --detach: running in background (pid $!)."
echo "  log:  $log"
echo "  wait: cc-wait land 999 --log $log"
"""
# `$cuts` is how many copies of the log lose their session after 40 bytes, and `$down` names the
# commands ssh does not reach the host for.
_SSH = """#!/usr/bin/env bash
command="${@: -1}"
[ -s "%(dir)s/down" ] && grep -qf "%(dir)s/down" <<< "$command" && exit 255
if [[ "$command" == *land-follow:* ]]; then
  cuts=$(cat "%(dir)s/cuts" 2>/dev/null || echo 0)
  if [ "$cuts" -gt 0 ]; then
    echo $((cuts - 1)) > "%(dir)s/cuts"
    sh -c "$command" 2> >(grep following >&2) | head -c 40
    exit 255
  fi
fi
exec sh -c "$command"
"""
_RESULT = "LAND-RESULT: verdict=settled cause= exit=0 pr=999 merge=abc next=done"
_VERDICT = "VERDICT: settled (PR #999, abc, tag(s) sonarr)"
_ENDS = f"""echo '== 1/5  resolving PR #999'
sleep 0.2
echo '{_RESULT}'
echo '{_VERDICT}'
echo %d > "$(dirname "$0")/land999.rc"
"""


@dataclass
class There:
    """The stub landing host: its checkout, and a landing asked of it from daniel-server."""

    checkout: Path
    tools: land.Tools
    calls: list

    def landing(self, script: str) -> None:
        (self.checkout / "landing").write_text(script)

    def set(self, name: str, text: str) -> None:
        (self.checkout / name).write_text(text)

    def argv(self) -> list[str]:
        return (self.checkout / "argv").read_text().splitlines()

    def env(self) -> dict[str, str]:
        lines = (self.checkout / "env").read_text().splitlines()
        return dict(line.split("=", 1) for line in lines if line.startswith("LAND_"))

    def land(self, *argv: str) -> int:
        fakes = Fakes(
            gh_views={"files,changedFiles,headRefOid": {"files": [], "changedFiles": 0}}
        )
        return land.main(
            ["--pr", "999", *argv], self.tools, build_classifier(fakes, self.calls)
        )

    def landed_here(self) -> bool:
        return any(name == "await_ci" for name, *_ in self.calls)


@pytest.fixture
def there(tmp_path, monkeypatch) -> There:
    checkout = tmp_path / "checkout"
    write_exec(checkout / "scripts/deploy_tools/land.sh", _LAND_SH)
    stubs = fake_bin(tmp_path / "bin", ssh=_SSH % {"dir": checkout})
    monkeypatch.setenv("PATH", path_with(stubs))
    locks = os.environ[lock_files.TURN_DIR_ENV]
    monkeypatch.delenv(lock_files.TURN_DIR_ENV)

    class Host(remote.LandingHost):
        def answers(self) -> bool:
            # A landing that stays here locks files of this test's own, not the host's.
            monkeypatch.setenv(lock_files.TURN_DIR_ENV, locks)
            return super().answers()

    tools, calls = build_tools(Fakes(derived=([], "pr")))
    host = Host(
        checkout=checkout, probe_tries=1, retry_s=0.05, give_up_s=0.5, stop_s=20
    )
    return There(
        checkout,
        replace(tools, hostname=lambda: "daniel-server", landing_host=host),
        calls,
    )


@pytest.mark.parametrize("code", [0, 77])
def test_a_landing_asked_for_elsewhere_gives_back_the_log_and_the_code(
    there, code, tmp_path, capsys
):
    there.landing(_ENDS % code)
    verdict = tmp_path / "999.verdict"
    argv = ["--arm-merge", "--await-merge"]
    assert there.land(*argv, "--verdict-file", str(verdict)) == code
    assert (there.checkout / "land999.log").read_text() in capsys.readouterr().out
    assert there.argv() == ["--pr", "999", *argv, "--detach"]
    assert not there.landed_here()
    written = VerdictFile.parse(verdict.read_text())
    assert (written.line, written.result) == (_VERDICT, _RESULT)


def test_a_lander_units_settings_travel_and_the_callers_own_paths_do_not(
    there, monkeypatch
):
    unit = REPO / "hosts/components/claude-code/templates/claude-land@.service.j2"
    names = re.findall(r"^Environment=(LAND_\w+)=", unit.read_text(), re.MULTILINE)
    assert "LAND_APPROVAL_PATHS" in names
    for name in names:
        monkeypatch.setenv(name, "9 'q'")
    monkeypatch.delenv(options.HERE_ENV)
    monkeypatch.setenv(options.PRIMARY_ENV, str(there.checkout))
    there.landing(_ENDS % 0)
    landing = remote.start(there.tools.landing_host, "999", ["--pr", "999"])
    assert isinstance(landing, remote.RemoteLanding)
    assert landing.copy().rc == 0
    sent = there.env()
    assert sent.pop(options.SENT_KNOBS_ENV).split(",") == [
        n for n in options.ENV_KNOBS if n in names
    ]
    # The local stub's `env` inherits this process's, so read the words themselves too.
    assert {w.partition("=")[0] for w in remote.settings(os.environ)} == {
        *names,
        options.SENT_KNOBS_ENV,
    }


def test_a_live_landing_is_refused_in_the_foreground_of_a_detached_request(
    there, tmp_path, capsys
):
    live = "VERDICT: refused (PR #999 — another landing of it is live)"
    there.set(
        "refuse", f"LAND-RESULT: verdict=refused cause=landing-live exit=75\n{live}\n"
    )
    verdict = tmp_path / "999.verdict"
    logs = tmp_path / "logs"
    asked = ["--detach", "--log-dir", str(logs), "--verdict-file", str(verdict)]
    assert there.land(*asked) == 75
    assert live in capsys.readouterr().out
    written = VerdictFile.parse(verdict.read_text())
    assert (written.line, written.cause) == (live, "landing-live")
    # `cc-wait land 999` reads the newest log, which stays an earlier landing's.
    assert list(logs.iterdir()) == []


def test_a_landing_host_that_is_down_leaves_the_landing_to_this_host(there, capsys):
    there.set("down", ".")
    there.land()
    assert there.landed_here()
    assert "does not answer over ssh; landing from this host" in capsys.readouterr().err


def test_a_start_the_landing_host_did_not_confirm_lands_nothing_here(there, capsys):
    there.set("down", "land.sh")
    assert there.land() == 75
    assert "VERDICT: handoff-timeout (PR #999" in capsys.readouterr().out
    assert not there.landed_here()


def test_a_cut_copy_goes_on_from_the_line_it_reached(there, capsys):
    there.landing(_ENDS % 0)
    there.set("cuts", "2")
    assert there.land() == 0
    cap = capsys.readouterr()
    assert (there.checkout / "land999.log").read_text() in cap.out
    assert cap.out.count(_VERDICT) == 1
    assert cap.err.count("connecting again") == 2


def test_a_landing_host_that_stops_answering_ends_the_copy_and_not_the_landing(
    there, capsys
):
    there.landing(f"echo land-follow: > '{there.checkout}/down'\n" + _ENDS % 0)
    there.set("cuts", "1")
    assert there.land() == 75
    out = capsys.readouterr().out
    assert "VERDICT: handoff-timeout (PR #999" in out
    assert "may still be running (pid " in out


@pytest.mark.parametrize(
    "ends, why",
    [
        ("kill -KILL $$", "died before it recorded an exit code"),
        ('rm "$(dirname "$0")/land999.log"; sleep 2', "lost its log"),
    ],
    ids=["killed", "log-gone"],
)
def test_a_landing_that_ends_without_a_code_is_refused(there, capsys, ends, why):
    there.landing(f"echo '== 1/5'\nsleep 0.2\n{ends}\n")
    assert there.land() == 1
    out = capsys.readouterr().out
    assert "VERDICT: refused (PR #999" in out and why in out


def test_a_stop_of_the_copy_stops_the_landing_and_returns_its_code(
    there, tmp_path, capsys
):
    # The landing stops this process, and once more as it unwinds, as `uv run` does.
    there.landing(
        f"""trap 'kill -TERM {os.getpid()}; echo "land: stopped by SIGTERM"
echo 143 > "$(dirname "$0")/land999.rc"; exit 143' TERM
echo '== 1/5'
kill -TERM {os.getpid()}
sleep 60 & wait
"""
    )
    verdict = tmp_path / "999.verdict"
    assert there.land("--verdict-file", str(verdict)) == 143
    assert "land: stopped by SIGTERM" in capsys.readouterr().out
    assert VerdictFile.parse(verdict.read_text()).line == (
        "STOPPED: rc=143 stopped by SIGTERM"
    )


def test_a_stop_while_a_copy_starts_ends_the_copy_and_the_landing(there):
    there.landing(
        """trap 'echo 143 > "$(dirname "$0")/land999.rc"; exit 143' TERM
echo '== 1/5'
sleep 60 & wait
"""
    )
    log = there.checkout / "land999.log"
    copies = []

    class Host(type(there.tools.landing_host)):
        def open(self, command):
            copies.append(super().open(command))
            while not log.read_text():
                time.sleep(0.01)
            signal.raise_signal(signal.SIGTERM)
            return copies[-1]

    host = Host(**vars(there.tools.landing_host))
    there.tools = replace(there.tools, landing_host=host)
    assert there.land() == 143
    # The second copy gets a stop too, while it prints the stopped landing's last lines.
    assert [copy.returncode is None for copy in copies] == [False, False]


def test_a_stop_that_cannot_reach_the_landing_says_it_may_still_run(there, capsys):
    there.landing(
        f"echo 'kill -' > '{there.checkout}/down'\nkill -TERM {os.getpid()}\nsleep 5\n"
    )
    assert there.land() == 128 + signal.SIGTERM
    assert "it may still be running (pid " in capsys.readouterr().err


# The threads are the xdist worker's; `land.sh --detach` forks single-threaded.
@pytest.mark.filterwarnings(
    "ignore:This process .* is multi-threaded:DeprecationWarning"
)
def test_a_detached_landing_leaves_a_log_here_that_cc_wait_reads_to_its_end(
    there, tmp_path, capsys
):
    # Refused so the fork creates no real scope when this suite runs inside a fan-out unit.
    fake_bin(tmp_path / "bin", busctl="#!/bin/sh\nexit 1\n")
    there.landing(_ENDS % 0)
    there.tools = replace(there.tools, fork=detach.fork)
    logs = tmp_path / "logs"
    # The fork closes the descriptor of pytest's capture, which the copy would print to.
    with capsys.disabled():
        assert there.land("--detach", "--log-dir", str(logs)) == 0
    log = land_probe.find_log("999", "", str(logs))
    reading = land_probe.read(log)
    for _ in range(300):
        if reading.state != land_probe.State.RUNNING:
            break
        run(["sleep", "0.1"], check=True)
        reading = land_probe.read(log)
    assert reading.state == land_probe.State.LANDED
    assert _VERDICT in reading.detail


def test_the_copy_compiles_under_a_hosts_own_python():
    """The repo's Python is newer than a host's, and the formatter writes its syntax."""
    system_python = Path("/usr/bin/python3")
    assert system_python.exists(), "no system python3 to stand for the landing host's"
    compiles = "import sys; compile(sys.argv[1], 'remote', 'exec')"
    run([str(system_python), "-c", compiles, remote._SCRIPT], check=True)


def test_the_start_reads_the_pid_and_the_log_that_detach_announces(capsys):
    log = Path("/tmp/homelab-landings-ubuntu/land999-1.log")
    detach.announce(41, log, "999")
    assert detach.announced(capsys.readouterr().out) == (41, log)
