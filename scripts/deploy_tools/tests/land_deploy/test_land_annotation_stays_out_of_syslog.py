"""The `_no_syslog` fixture must actually keep land.sh's annotation out of syslog.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_annotation_stays_out_of_syslog.py

A redirect that stops taking effect — because a test module builds its own env from scratch,
or because `land.sh` stops reading the variable — fails OPEN: the run stays green and the
annotations quietly reach syslog again. So the assertions below are a pair: one that a socket
the variable names received land.sh's real annotation, one that the suite's variable never
names the host's socket.
"""

import os
import subprocess
from pathlib import Path

from lib import syslog_socket
from lib.proc_testing import fake_bin, path_with

_LAND_SH = Path(__file__).resolve().parents[2] / "land.sh"
_LAND_SH_CHECKOUT = _LAND_SH.resolve().parents[2]
_SENTINEL_PRIMARY = "primary-under-test"


def _stub_bin(tmp_path: Path) -> Path:
    """A `gh` that reports PR 939 already merged, and a `git` that only records being called.

    `Tools.gh_json` parses stdout with `json.loads`, so the stub answers in JSON: the bash
    `--jq` tab format made every run of this module die at the first `gh pr view` with
    "unparseable gh output", short of the already-merged path it exists to exercise.

    `{}` for every other read is what ends the run: `--arm-merge` no-ops on the MERGED PR,
    then the landing reads no merge commit and dies. That is before `fetch_branch`, so a git call
    recorded here would mean the landing went somewhere this test never intended it to.
    """
    (tmp_path / "gh-calls").touch()
    (tmp_path / "git-calls").touch()
    return fake_bin(
        tmp_path / "bin",
        gh=(
            "#!/bin/sh\n"
            f'printf "%s\\t%s\\n" "$PWD" "$*" >> "{tmp_path}/gh-calls"\n'
            'case "$*" in\n'
            '  *"--json state,title"*)\n'
            '    printf \'{"state":"MERGED","title":"Already merged"}\\n\' ;;\n'
            '  *"{headRefOid: "*)\n'
            '    printf \'{"headRefOid":"5d3c1b0a9f8e7d6c5b4a39281706f5e4"}\\n\' ;;\n'
            "  *)\n"
            "    printf '{}\\n' ;;\n"
            "esac\n"
        ),
        git=f'#!/bin/sh\nprintf "%s\\t%s\\n" "$PWD" "$*" >> "{tmp_path}/git-calls"\n',
    )


def _run_land(tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """One landing against the stubs, with `LAND_PRIMARY` aimed at the sentinel checkout."""
    bin_dir = _stub_bin(tmp_path)
    primary = tmp_path / _SENTINEL_PRIMARY
    primary.mkdir(exist_ok=True)
    env = {**os.environ, "PATH": path_with(bin_dir), "LAND_PRIMARY": str(primary)}
    # cwd is the stub tree, not the suite's own: land.sh's gh calls inherit the process cwd, so the
    # assertion would hold for the wrong reason.
    return subprocess.run(
        ["bash", str(_LAND_SH), "--pr", "939", "--arm-merge"],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_land_annotation_is_intercepted(tmp_path, syslog_received):
    """The redirected socket caught the landing line, so nothing reached the host's syslog.

    This is the non-vacuity half: an empty socket would mean either that land.sh never
    annotated (so the fixture proves nothing) or that the line went to the host's socket.
    Both are failures.
    """
    result = _run_land(tmp_path)

    assert "unparseable gh output" not in result.stderr, result.stderr
    assert "already merged; --arm-merge is a no-op" in result.stdout, result.stdout

    captured = syslog_received()
    assert captured.strip(), (
        "the redirected socket received nothing — either land.sh no longer annotates, or "
        "it ignored the variable and this run reached syslog"
    )
    assert "<13>landing-annotation[" in captured
    assert "event=landing" in captured
    assert "pr=939" in captured

    gh_calls = (tmp_path / "gh-calls").read_text().splitlines()
    assert gh_calls, (
        "the gh stub recorded nothing, so this proves nothing about where it ran"
    )
    pwds = {line.split("\t")[0] for line in gh_calls}
    assert pwds == {str(_LAND_SH_CHECKOUT)}, (
        f"every gh call must run in land.sh's own checkout, which it cds into; got {pwds}"
    )
    assert (tmp_path / "git-calls").read_text() == "", (
        "the landing reached git, which this module's stubs do not answer for"
    )


def test_the_suite_never_aims_syslog_at_the_hosts_socket():
    """The rejecting half: the autouse redirect is set, and not to the host's socket.

    If `_no_syslog` stopped setting the variable, every other test in the directory would go
    quietly back to writing syslog.
    """
    assert (
        os.environ.get(syslog_socket.SYSLOG_SOCKET_ENV, syslog_socket.SYSLOG_SOCKET)
        != syslog_socket.SYSLOG_SOCKET
    )
