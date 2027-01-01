"""docs-refresh.sh run whole, in scratch repositories, and the verdict it ends on.

A run can publish nothing, publish an incomplete set, or publish a save that never lands, while
the site still rebuilds, so the verdict is what tells the operator. `uv` is a stub that stands in for build_docs.py and
publish_pr.py and records each call; git, the commit hooks and the check library are real.
"""

import re
import time
from pathlib import Path

import pytest

from _host_packages import installed_check_list
from _helpers import REPO
from _shell_render import render_shell_script
from lib.git_testing import commit, git, git_out, init_repo, scrubbed_env
from lib.proc_testing import run, write_exec

CHECK_LIB = REPO / "hosts/components/check-lib/files/homelab-check-lib.sh"
SAVE = "docs: refresh generated reference pages (#13500)"
HOUR_S = 3600

# BUILD and PUBLISH hold the shell each step runs, in the tree.
UV_STUB = """#!/bin/bash
step() { echo "$1" >>"$CALLS"; eval "$2"; }
case "$*" in
  *"publish_pr.py publish --prefix docs-refresh/ "*) step publish "$PUBLISH" ;;
  *"build_docs.py --site-dir"*) step build "$BUILD" ;;
  *) step "$*" "exit 64" ;;
esac
"""
REGENERATE = "echo regenerated > docs/reference/crons.md; "
STRAY = "echo stray | tee README.md > k8s-glance.md; "


class Cron:
    """The rendered script, repointed at a primary checkout and state under `tmp_path`."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.repo = init_repo(tmp_path / "home/server")
        self.tree = tmp_path / "state/tree"
        write_exec(tmp_path / "home/.local/bin/uv", UV_STUB)
        (tmp_path / "textfiles").mkdir()
        # The real probe reaches the internet, so it always answers "the WAN is up" here.
        (tmp_path / "check-lib.sh").write_text(
            f"source {CHECK_LIB}\n"
            "reachout_verdict() { REACHOUT_STATUS=down; REACHOUT_NOTE=''; }\n"
        )
        overrides = {"sys_user": "scratch", "docs_host_site_dir": f"{tmp_path}/site"}
        script = render_shell_script(
            "components", "docs-refresh", "docs-refresh.sh.j2", overrides
        )
        for real, scratch in (
            ("/home/scratch", "home"),
            ("/var/lib/homelab/docs-refresh.d", "state"),
            ("/usr/lib/homelab/homelab-check-lib.sh", "check-lib.sh"),
        ):
            assert real in script, real
            script = script.replace(real, f"{tmp_path}/{scratch}")
        # The script runs `rm -rf` on its tree, so no path of this machine may be left in it.
        code = re.sub(rf"^\s*#.*$|{tmp_path}[\w./-]*", "", script, flags=re.M)
        assert not re.search(r"/(?:home|var|usr|srv|opt|etc)/", code)
        self.script = write_exec(tmp_path / "docs-refresh.sh", script)
        pages = {"docs/reference/crons.md": "a\n", "docs/assets/generated/t.svg": "b\n"}
        commit(self.repo, "init", **pages, **{"README.md": "prose\n"})

    def run(
        self, build: str = REGENERATE, publish: str = "echo opened", recheck: str = "1"
    ) -> tuple[str, str, list[str]]:
        """Run the script: the verdict, its message and the steps `uv` was asked for.

        `recheck` is empty for a first reading, which reads a down verdict again at once.
        """
        calls = self.tmp / "calls"
        calls.write_text("")
        env = scrubbed_env(
            CALLS=str(calls),
            BUILD=build,
            PUBLISH=publish,
            HOME=str(self.tmp / "home"),
            TMPDIR=str(self.tmp),
            TEXTFILE_DIR=str(self.tmp / "textfiles"),
            CHECK_LIST=installed_check_list(self.tmp),
            HOMELAB_RECHECK=recheck,
            HOMELAB_RECHECK_S="0",
        )
        done = run([str(self.script)], cwd=self.tmp, env=env)
        assert done.returncode == 0, done.stderr
        verdict, _, message = done.stderr.splitlines()[-1].partition(" ")
        series = (self.tmp / "textfiles/docs-refresh.prom").read_text()
        up = verdict == "status=up"
        assert f'homelab_check_success{{check="docs-refresh"}} {int(up)}\n' in series
        steps = calls.read_text().split()
        return verdict.removeprefix("status="), message, steps

    def save(self, subject: str, age_h: int) -> None:
        """Add a commit `age_h` hours old to the primary checkout's history."""
        date = f"@{int(time.time()) - age_h * HOUR_S} +0000"
        env = scrubbed_env(GIT_COMMITTER_DATE=date)
        git(self.repo, "commit", "-q", "--allow-empty", "-m", subject, env=env)


@pytest.fixture
def cron(tmp_path: Path) -> Cron:
    """A checkout whose last save landed a week ago, so one is due and none is late."""
    cron = Cron(tmp_path)
    cron.save(SAVE, 7 * 24)
    return cron


BUILT = ["build"]
PUBLISHED = [*BUILT, "publish"]


@pytest.mark.parametrize(
    ("stubs", "verdict", "reason", "steps"),
    [
        ({}, "up", "regenerated, committed, opened", PUBLISHED),
        ({"build": "true"}, "up", "no change", BUILT),
        (
            {"build": REGENERATE + "exit 2"},
            "down",
            "opened, but one or more generators failed",
            PUBLISHED,
        ),
        ({"build": "exit 2"}, "down", "one or more generators failed", BUILT),
        ({"build": REGENERATE + STRAY}, "down", "outside the staged paths", PUBLISHED),
        # uv prints its build output ahead of the reason, and the journal splits a record
        # at a newline.
        (
            {"publish": "printf 'Building\\nBuilt\\nrefused\\n' >&2; exit 1"},
            "down",
            "Building Built refused",
            PUBLISHED,
        ),
    ],
    ids=[
        "clean-publish",
        "no-change",
        "generator-failed-and-published",
        "generator-failed-without-a-change",
        "stray-write",
        "publish-refused",
    ],
)
def test_a_generator_failure_is_not_laundered_by_a_successful_publish(
    cron: Cron, stubs: dict[str, str], verdict: str, reason: str, steps: list[str]
) -> None:
    """Up means the pages are complete and saved, or that nothing is owed; the reason says which."""
    got, message, called = cron.run(**stubs)
    assert (got, called) == (verdict, steps), message
    assert reason in message


def test_a_failed_generator_is_still_reported_after_its_pages_are_published(
    cron: Cron,
) -> None:
    """A second reading finds the run's own PR waiting for CI and would report up."""
    got, message, called = cron.run(build=REGENERATE + "exit 2", recheck="")
    assert (got, called) == ("down", PUBLISHED), message


@pytest.mark.parametrize("damage", ["index.lock", "index"])
def test_a_tree_a_power_cut_damaged_is_built_again(cron: Cron, damage: str) -> None:
    cron.run(build="true")
    git_dir = Path(git_out(cron.tree, "rev-parse", "--absolute-git-dir"))
    (git_dir / damage).write_bytes(b"")
    got, message, _ = cron.run(build="true")
    assert (got, message) == ("up", "no change")
    assert git_out(cron.repo, "worktree", "list").count("\n") == 1


def test_a_stray_write_names_an_unstaged_and_an_untracked_file_is_flagged(
    cron: Cron,
) -> None:
    _, message, _ = cron.run(build=REGENERATE + STRAY)
    assert "README.md" in message
    assert "k8s-glance.md" in message
    assert "crons.md" not in message


def test_a_commit_a_hook_refuses_reports_down_and_publishes_nothing(cron: Cron) -> None:
    """No line of this path sets a verdict, so it also proves the default is down."""
    write_exec(cron.repo / ".git/hooks/pre-commit", "echo '- hook id: vale'; exit 1\n")
    verdict, message, steps = cron.run()
    assert (verdict, steps) == ("down", BUILT)
    assert "commit failed (git exit 1)" in message


@pytest.mark.parametrize(
    ("subject", "age_h", "due"),
    [
        (SAVE, 12, False),
        (SAVE, 6 * 24 + 12, False),
        (SAVE, 7 * 24 - 1, True),
        ("Correct a sentence", 1, True),
    ],
    ids=["half-a-day", "six-and-a-half-days", "an-hour-short", "another-commit"],
)
def test_a_save_is_due_one_week_after_the_last_one(
    cron: Cron, subject: str, age_h: int, due: bool
) -> None:
    """The last save lands up to an hour after its run, so 7 days less an hour is due."""
    cron.save(subject, age_h)
    verdict, message, steps = cron.run()
    assert (verdict, steps) == ("up", PUBLISHED if due else BUILT), message
    if not due:
        assert "not due" in message
        assert cron.run(build=REGENERATE + "exit 2")[0] == "down"


@pytest.mark.parametrize(
    ("age_h", "verdict"),
    [(9 * 24 - 1, "up"), (9 * 24 + 1, "down"), (None, "down")],
    ids=["an-hour-short-of-nine-days", "past-nine-days", "no-save"],
)
def test_a_save_that_has_not_landed_in_nine_days_reports_down(
    tmp_path: Path, age_h: int | None, verdict: str
) -> None:
    """Every publish succeeds here, so only the age shows that no save PR is landing."""
    cron = Cron(tmp_path)
    if age_h is not None:
        cron.save(SAVE, age_h)
    got, message, steps = cron.run()
    assert (got, steps) == (verdict, PUBLISHED), message
    assert ("more than nine days old" in message) == (verdict == "down")


def test_the_tree_drops_a_deleted_roles_ignored_leftovers_is_clean(cron: Cron) -> None:
    """A deleted role's `__pycache__` would keep its directory, and the generators walk it."""
    roles = {f"k8s/roles/{r}/defaults/main.yml": "a: 1\n" for r in ("kept", "retired")}
    commit(cron.repo, "roles", **roles, **{".gitignore": "__pycache__/\n.venv/\n"})
    cron.run()
    for left in ("k8s/roles/retired/tests/__pycache__/t.pyc", ".venv/pyvenv.cfg"):
        (cron.tree / left).parent.mkdir(parents=True)
        (cron.tree / left).write_text("")
    after = commit(cron.repo, "drop", **{"k8s/roles/retired/defaults/main.yml": None})
    cron.run(build="true")
    assert not (cron.tree / "k8s/roles/retired").exists()
    assert (cron.tree / "k8s/roles/kept/defaults/main.yml").exists()
    assert (cron.tree / ".venv/pyvenv.cfg").exists()
    assert git_out(cron.tree, "rev-parse", "HEAD") == after
