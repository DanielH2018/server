#!/usr/bin/env python3
"""Run github-interaction-limit.sh for real against a stubbed GitHub, reading its stderr.

Same harness shape as test_github_ruleset_drift.py, for the same reason: what breaks in a
re-arm cron is its BRANCHING — whether a PUT that never happened can read as "armed". Every case
drives the rendered script; curl and sudo are shadowed on PATH, and the curl stub records the
method and body it was called with so the tests can see WHAT was sent, not only what came back.
"""

import json
import os
import re
import subprocess

from _host_packages import installed_check_list
from _helpers import load_defaults
from _ruleset_drift import textfile_series
from _shell_render import render_shell_script
from lib.proc_testing import fake_bin, path_with, write_exec
from lib.repo_paths import REPO

ROLE = REPO / "hosts" / "components" / "github-checks"
TEMPLATE = ("components", "github-checks", "github-interaction-limit.sh.j2")
CHECK_LIB = "/usr/lib/homelab/homelab-check-lib.sh"
REAL_CHECK_LIB = REPO / "hosts/components/check-lib/files/homelab-check-lib.sh"
CRON_PATH_LINE = "export PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
REPOS = load_defaults(ROLE)["github_interaction_limit_repos"]


def _limit_body(limit, expires_at="2027-03-06T06:50:00Z"):
    """The object the endpoint returns after a PUT, in its documented shape."""
    return json.dumps(
        {"limit": limit, "origin": "repository", "expires_at": expires_at}
    )


def _run(
    tmp_path,
    curl_body=None,
    curl_rc=0,
    *,
    limit="collaborators_only",
    logged_in=True,
    failing_repo=None,
):
    """Render, stub, run. Returns (exit_code, status, message, curl_argv).

    `curl_argv` holds every curl call's arguments in order. `failing_repo` makes only the calls
    for that repo exit 22, as a 403 does.
    """
    body = render_shell_script(*TEMPLATE, overrides={"github_interaction_limit": limit})

    assert CHECK_LIB in body, "the script no longer sources homelab-check-lib.sh"
    body = body.replace(CHECK_LIB, str(REAL_CHECK_LIB))

    binstub = tmp_path / "bin"
    binstub.mkdir(parents=True, exist_ok=True)
    assert CRON_PATH_LINE in body, (
        "the cron PATH reset changed shape — this harness prepends its stub dir to that exact "
        "line, and without it the curl stub is never reached"
    )
    body = body.replace(
        CRON_PATH_LINE, f"export PATH={binstub}:/usr/local/bin:/usr/bin:/bin"
    )

    script = write_exec(tmp_path / "github-interaction-limit.sh", body)

    # `-sf` turns an HTTP error into a non-zero rc, so a 403 from a token without the scope and a
    # transport failure arrive alike.
    argv_out = tmp_path / "curl.argv"
    fake_bin(
        binstub,
        curl=(
            "#!/usr/bin/env bash\n"
            f"printf '%s\\n' \"$@\" >> {argv_out}\n"
            + (
                f'case "${{@: -1}}" in */repos/{failing_repo}/*) exit 22 ;; esac\n'
                if failing_repo
                else ""
            )
            + f"printf '%s' {json.dumps(curl_body or '')}\n"
            f"exit {curl_rc}\n"
        ),
    )

    # Without this stub a unit test reaches a live credential and a live PUT against the real repo.
    fake_bin(
        binstub,
        sudo=(
            "#!/usr/bin/env bash\nprintf 'stub-token\\n'\nexit 0\n"
            if logged_in
            else "#!/usr/bin/env bash\nexit 1\n"
        ),
    )

    textfile_dir = tmp_path / "textfile"
    textfile_dir.mkdir(exist_ok=True)
    env = {
        **os.environ,
        "PATH": path_with(binstub),
        "TEXTFILE_DIR": str(textfile_dir),
        "CHECK_LIST": installed_check_list(tmp_path),
    }
    proc = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True, timeout=60
    )
    argv = argv_out.read_text().splitlines() if argv_out.exists() else []
    verdicts = (
        re.fullmatch(r"status=(up|down) (.*)", line)
        for line in proc.stderr.splitlines()
    )
    last = [m for m in verdicts if m][-1:]
    assert last, f"the script logged no status=<up|down> verdict; stderr: {proc.stderr}"
    return proc.returncode, last[0].group(1), last[0].group(2).strip(), argv


def test_the_put_carries_the_declared_limit_and_expiry(tmp_path):
    """What was SENT, not only what came back: a PUT of the declared body to the repo's URL."""
    _, _, _, argv = _run(tmp_path, curl_body=_limit_body("collaborators_only"))
    assert "PUT" in argv
    body = argv[argv.index("-d") + 1]
    assert json.loads(body) == {"limit": "collaborators_only", "expiry": "six_months"}
    for repo in REPOS:
        assert f"https://api.github.com/repos/{repo}/interaction-limits" in argv
    # The token reaches curl through -K, never as a header argument.
    assert not any("Bearer" in a for a in argv)


def test_every_declared_repo_is_re_armed(tmp_path):
    assert REPOS == ["DanielH2018/server", "DanielH2018/dotfiles"]
    rc, status, msg, argv = _run(tmp_path, curl_body=_limit_body("collaborators_only"))
    assert (rc, status) == (0, "up")
    assert argv.count("PUT") == len(REPOS)
    for repo in REPOS:
        assert f"{repo}: interaction limit collaborators_only re-armed" in msg
    series = textfile_series(tmp_path, "github-interaction-limit")
    assert series["homelab_check_success"] == "1"


def test_one_failed_repo_is_down_and_the_others_still_re_arm(tmp_path):
    """A 403 on the first repo must neither read as armed nor skip the second repo's PUT."""
    rc, status, msg, argv = _run(
        tmp_path,
        curl_body=_limit_body("collaborators_only"),
        failing_repo=REPOS[0],
    )
    assert (rc, status) == (1, "down")
    assert f"{REPOS[0]}: failed to set interaction limit" in msg
    assert f"{REPOS[1]}: interaction limit collaborators_only re-armed" in msg
    assert argv.count("PUT") == len(REPOS)


def test_no_gh_login_is_unverified_not_armed(tmp_path):
    """No token means no PUT can happen: DOWN, and the message says nothing was re-armed."""
    rc, status, msg, argv = _run(tmp_path, logged_in=False)
    assert rc == 1
    assert status == "down"
    assert "NOT re-armed" in msg
    assert "UNVERIFIED" in msg
    assert argv == [], "curl must not be reached without a token"
    series = textfile_series(tmp_path, "github-interaction-limit")
    assert series["homelab_check_success"] == "0"


def test_a_200_without_a_limit_is_a_bad_response(tmp_path):
    """An error object or a truncated body must not read as armed."""
    rc, status, msg, _ = _run(tmp_path, curl_body='{"message":"Not Found"}')
    assert rc == 1
    assert status == "down"
    assert "bad response" in msg


def test_a_stored_limit_that_differs_from_the_declared_one_is_flagged(tmp_path):
    """The one branch that would otherwise read 'armed' while the setting is wrong."""
    rc, status, msg, _ = _run(tmp_path, curl_body=_limit_body("existing_users"))
    assert rc == 1
    assert status == "down"
    assert "existing_users" in msg
    assert "NOT applied" in msg
