"""The artifacts peer sync reads down once its peer has failed a streak of runs, and up again.

`sync-artifacts` runs every 5 minutes on daniel-box and pulls daniel-server's artifact tree. That
host is not always on, so one failed run is ordinary. The script runs for real here, with `rsync`
stubbed as an exported bash function: bash resolves a function name before it searches PATH.
"""

import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from _host_packages import installed_check_list
from _helpers import REPO, load_defaults
from _setup_render import CLAUDE_CODE
from _shell_render import render_shell_script
from lib.estate import shared_vars
from lib.proc_testing import run as launch

CHECK_LIB = (
    REPO / "hosts" / "components" / "check-lib" / "files" / "homelab-check-lib.sh"
)
TEMPLATE = ("components", "claude-code", "sync-artifacts.sh.j2")

DEFAULTS = load_defaults(CLAUDE_CODE)
THRESHOLD = DEFAULTS["claude_code_artifacts_sync_alert_after_failures"]
PEER_SOURCE = shared_vars()["artifacts_peer_sources"][0]
PEER = PEER_SOURCE["name"]
PEER_SSH = PEER_SOURCE["ssh_target"]
PEER_STARS = PEER_SOURCE["stars_path"]

# The stub file says `fail` to fail every call, `push-fail` to fail only the star push.
RSYNC_STUB = (
    'printf "%s\\n" "$*" >>"$SYNC_ARTIFACTS_CALLS"; '
    'case "$(cat "$SYNC_ARTIFACTS_STUB")" in fail) return 1 ;; '
    'push-fail) [[ "$*" == *"$SYNC_ARTIFACTS_STARS"* ]] && return 1 ;; esac; return 0'
)


@dataclass
class _Runner:
    """`run(outcome)` -> CompletedProcess, plus readers for what the run left behind."""

    execute: Callable[..., subprocess.CompletedProcess]
    journal: Path
    calls: Path
    stars: Path
    prom: Path

    def __call__(self, outcome: str, **env: str) -> subprocess.CompletedProcess:
        return self.execute(outcome, **env)

    def verdict_lines(self) -> list[str]:
        """The `<status> <report>` text of every verdict line the script logged."""
        return [
            line.split("status=", 1)[1]
            for line in self.journal.read_text().splitlines()
            if "status=" in line
        ]

    def verdicts(self) -> list[str]:
        return [line.split(" ", 1)[0] for line in self.verdict_lines()]

    def last_verdict(self) -> str:
        return self.verdict_lines()[-1]

    def rsync_calls(self) -> list[str]:
        return self.calls.read_text().splitlines()


def _runner(tmp_path: Path) -> _Runner:
    """A rendered sync script plus `run(outcome)` -> CompletedProcess."""
    script = tmp_path / "sync-artifacts.sh"
    stars = tmp_path / "stars.txt"
    script.write_text(
        render_shell_script(
            *TEMPLATE,
            overrides={
                "artifacts_peer_dir": str(tmp_path / "peer"),
                "artifacts_stars_dir": str(stars.parent),
                "artifacts_stars_name": stars.name,
            },
        )
    )
    (tmp_path / "peer" / PEER).mkdir(parents=True)
    stub = tmp_path / "outcome"
    journal = tmp_path / "journal"
    journal.touch()
    calls = tmp_path / "rsync-calls"
    calls.touch()
    textfile = tmp_path / "textfile"
    textfile.mkdir()

    def run(outcome: str, **extra_env: str) -> subprocess.CompletedProcess:
        stub.write_text(outcome)
        proc = launch(
            ["bash", str(script)],
            env={
                "PATH": os.environ["PATH"],
                "SYNC_ARTIFACTS_STATE_DIR": str(tmp_path),
                "SYNC_ARTIFACTS_STUB": str(stub),
                "SYNC_ARTIFACTS_CHECK_LIB": str(CHECK_LIB),
                "TEXTFILE_DIR": str(textfile),
                "CHECK_LIST": installed_check_list(tmp_path),
                "SYNC_ARTIFACTS_CALLS": str(calls),
                "SYNC_ARTIFACTS_STARS": str(stars),
                "BASH_FUNC_rsync%%": f"() {{ {RSYNC_STUB}; }}",
                **extra_env,
            },
        )
        with journal.open("a") as lines:
            lines.write(proc.stderr)
        return proc

    return _Runner(run, journal, calls, stars, textfile / "sync-artifacts.prom")


def test_the_verdict_goes_down_at_the_threshold_and_stays_down_past_it(tmp_path):
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`sync-artifacts`, a mirror of another host's tree)
    run = _runner(tmp_path)
    for _ in range(THRESHOLD + 3):
        run("fail")
    assert run.verdicts() == ["up"] * (THRESHOLD - 1) + ["down"] * 4
    assert run.last_verdict() == f"down {PEER} failed {THRESHOLD + 3} consecutive runs"


def test_a_recovery_resets_the_streak(tmp_path):
    """Without the reset, the first failure after an outage reads as a whole new outage."""
    run = _runner(tmp_path)
    for outcome in ["fail"] * THRESHOLD + ["ok", "fail"]:
        run(outcome)
    assert run.verdicts()[-3:] == ["down", "up", "up"]


def test_the_star_list_is_pushed_to_the_peer_after_the_pull(tmp_path):
    """The peer prunes its own tree, so it keeps a starred artifact only once the list lands."""
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`sync-artifacts`, a mirror of another host's tree)
    run = _runner(tmp_path)
    run.stars.write_text(f"{PEER}/plan.html\n")
    assert run("ok").returncode == 0
    pull, push = run.rsync_calls()
    assert f"{PEER_SSH}:" in pull and "--delete" in pull, pull
    assert push.endswith(f"{run.stars} {PEER_SSH}:{PEER_STARS}"), push


def test_a_failed_star_push_counts_toward_the_streak(tmp_path):
    """Until the push lands, the peer's prune can delete what was starred, so it is not a success."""
    run = _runner(tmp_path)
    run.stars.write_text(f"{PEER}/plan.html\n")
    run("push-fail")
    assert f"{PEER} failed (consecutive run 1)" in run.journal.read_text()


def _series(prom: Path) -> dict[str, str]:
    """`name{labels}` -> value for every sample line of a check file."""
    lines = prom.read_text().splitlines()
    return dict(line.rsplit(" ", 1) for line in lines if not line.startswith("#"))


def test_the_textfile_follows_the_logged_verdict_and_carries_the_derived_deadline(
    tmp_path,
):
    """The ArtifactsSync* rules page on this file, so it must say what the journal line says."""
    run = _runner(tmp_path)
    for _ in range(THRESHOLD - 1):
        assert run("fail").returncode == 0
    assert _series(run.prom)['homelab_check_success{check="sync-artifacts"}'] == "1"
    assert run("fail").returncode == 0
    series = _series(run.prom)
    assert series['homelab_check_success{check="sync-artifacts"}'] == "0"
    # */5 renders two periods plus 300s.
    assert series['homelab_check_deadline_seconds{check="sync-artifacts"}'] == "900"
