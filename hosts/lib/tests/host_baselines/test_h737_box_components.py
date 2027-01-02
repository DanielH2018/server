"""daniel-box's package carries Renovate and the GitHub checks.

The scripts' behaviour has its own tests, under each component's `tests/` and in
`hosts/tests/`. These hold the timers the package enables, and the agent's setup script run
against stubs.

Run: uv run pytest hosts/lib/tests/host_baselines/test_h737_box_components.py
"""

import fcntl
import os
import re
import signal

import _host_packages
import pytest
from _helpers import REPO
from _setup_render import render_component_text

from lib.git_testing import git, init_repo, scrubbed_env
from lib.proc_testing import fake_bin, path_with, run, write_exec
from renderer.renderer_lib import host as host_mode

UNITS = "/usr/lib/systemd/system"


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return _host_packages.package("daniel-box")


@pytest.mark.parametrize(
    "timer",
    [
        "homelab-github-ruleset-drift",
        "homelab-github-interaction-limit",
        "homelab-renovate-dashboard",
    ],
)
def test_each_timer_ships_and_is_enabled(package, timer):
    assert f"{UNITS}/{timer}.timer" in package.files
    assert f"{timer}.timer" in package.enable_links()


def _setup_script(tmp_path, stubs):
    """The rendered setup script and the toolchain script it starts, pointed at `tmp_path`."""
    home, operator = tmp_path / "home", tmp_path / "operator"
    trees = {name: tmp_path / name for name in ("ctl", "tools", "clone", "exchange")}
    body = render_component_text(
        "renovate-agent",
        "renovate-agent-setup.sh.j2",
        {"renovate_agent_home": str(home)},
    )
    # The installed script, with `stubs` first on the PATH it gives the controller.
    installed = "/usr/lib/homelab/session-toolchain"
    toolchain = (REPO / "hosts/lib/session-toolchain").read_text()
    copy = write_exec(
        tmp_path / "session-toolchain",
        toolchain.replace("PATH=/usr/bin:/bin", f"PATH={stubs}:/usr/bin:/bin"),
    )
    for real, scratch in (
        ("OPERATOR_HOME=/home/ubuntu", f"OPERATOR_HOME={operator}"),
        (installed, str(copy)),
    ):
        assert real in body, real
        body = body.replace(real, scratch)
    for name, pinned in (
        ("ctl", "/var/lib/renovate-agent-ctl"),
        ("tools", "/var/lib/renovate-agent-tools"),
        ("clone", "/var/lib/renovate-agent-clone"),
        ("exchange", "/var/lib/renovate-agent-exchange"),
    ):
        body = body.replace(pinned, str(trees[name]))
    for tree in (home, *trees.values()):
        tree.mkdir()
    return write_exec(tmp_path / "setup.sh", body), home, trees, operator


@pytest.fixture
def setup(tmp_path):
    calls = tmp_path / "calls"
    stubs = fake_bin(
        tmp_path / "bin",
        runuser=f'user=$2\nshift 3\necho "$user $*" >> {calls}.runuser\nexec "$@"\n',
        install="true\n",
        chown="true\n",
        chgrp=f'echo "chgrp $*" >> {calls}\n',
        git=f'echo "git $*" >> {calls}\n',
        curl=f'echo "curl $*" >> {calls}\nwhile [ "$1" != -o ]; do shift; done\n'
        f'printf \'mkdir -p "$HOME/.local/bin"; touch "$HOME/.local/bin/claude"; chmod +x "$HOME/.local/bin/claude"\' > "$2"\n',
    )
    script, home, trees, operator = _setup_script(tmp_path, stubs)
    write_exec(operator / ".local/bin/uv", f'echo "uv $*" >> {calls}\n')
    write_exec(operator / ".local/bin/uvx", "true\n")
    (operator / ".local/share/uv/tools/prek/bin").mkdir(parents=True)
    write_exec(operator / ".local/share/uv/tools/prek/bin/prek", "true\n")
    guard = operator / ".local/share/claude-guard/claude_guard"
    write_exec(guard / "core/shfmt", "true\n")
    (guard / "rules.py").write_text("x = 1\n")
    worktree = operator / ".local/share/claude-worktree"
    worktree.mkdir(parents=True)
    (worktree / "claude_worktree.py").write_text("y = 1\n")
    write_exec(operator / ".claude/hooks/guard-pre-tool-use.sh", "true\n")
    (home / ".claude").mkdir()
    (home / ".claude/settings.json").write_text("{}\n")
    env = {"PATH": path_with(stubs)}
    return script, home, trees, calls, env


def test_the_setup_gives_the_controller_the_tools_python_claude_and_clone(setup):
    script, home, trees, calls, env = setup
    run(["bash", str(script)], env=env, check=True)
    tools = trees["tools"]
    for rel in (
        ".local/bin/uv",
        ".local/bin/uvx",
        ".local/bin/prek",
        ".local/bin/claude",
        ".local/share/claude-guard/claude_guard/rules.py",
        ".local/share/claude-worktree/claude_worktree.py",
        ".claude/hooks/guard-pre-tool-use.sh",
    ):
        assert (tools / rel).exists(), rel
    # A settings copy left in the session's home is one the session could edit.
    assert not (home / ".claude/settings.json").exists()
    log = calls.read_text()
    assert re.search(r"^uv python install \d+\.\d+\.\d+$", log, re.M)
    assert "curl -fsSL --retry 3 -o" in log
    clone = trees["clone"]
    assert f"git clone --quiet https://github.com/DanielH2018/server.git {clone}" in log
    assert re.search(r"^uv sync --frozen --quiet$", log, re.M)
    assert f"chgrp -R -h renovate-agent {tools} {clone}" in log


def test_the_controller_runs_every_write_into_its_trees(
    setup,
):
    """A path the controller owns could be a link, so root writes into neither tree."""
    script, _home, trees, calls, env = setup
    run(["bash", str(script)], env=env, check=True)
    log = calls.with_name("calls.runuser").read_text()
    tools, clone = trees["tools"], trees["clone"]
    writes = [
        *(
            ("renovate-agent-ctl", rf"{command} {tools}/{rel}")
            for command in ("rm -rf", r"cp -RT \S+")
            for rel in (
                ".local/bin/uv",
                ".local/bin/uvx",
                ".local/bin/prek",
                ".local/share/claude-guard/claude_guard",
                ".local/share/claude-worktree/claude_worktree.py",
                ".claude/hooks",
            )
        ),
        ("renovate-agent-ctl", rf"mkdir -p {tools}/\.local/bin .*"),
        ("renovate-agent-ctl", rf"{tools}/\.local/bin/uv python install \S+"),
        ("renovate-agent-ctl", r"env HOME=\S+ bash \S+"),
        ("renovate-agent-ctl", rf"git clone --quiet \S+ {clone}"),
        ("renovate-agent-ctl", rf"chmod -R g\+rX,g-w {tools} {clone}"),
    ]
    for user, write in writes:
        assert re.search(rf"^{user} env .*{write}$", log, re.M), write


def test_a_run_holding_the_lock_leaves_the_tools_and_clone_alone(setup):
    """A refresh under a live session would reset the tree it reads."""
    script, _home, trees, calls, env = setup
    with open(trees["ctl"] / "run.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        run(["bash", str(script)], env=env, check=True)
    assert not (trees["tools"] / ".local/bin/uv").exists()
    assert not calls.exists()


def test_a_child_that_outlives_the_setup_does_not_hold_the_lock(setup, tmp_path):
    """The unit takes the lock right after the setup, and a held lock fails the day's run."""
    script, _home, trees, _calls, env = setup
    pid = tmp_path / "pid"
    write_exec(tmp_path / "bin/git", f"sleep 60 >/dev/null 2>&1 &\necho $! > {pid}\n")
    run(["bash", str(script)], env=env, check=True)
    try:
        with open(trees["ctl"] / "run.lock") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        # Raises when the child is gone, which would make the free lock prove nothing.
        os.kill(int(pid.read_text()), signal.SIGKILL)


def test_the_fetch_runs_gits_maintenance_in_the_foreground(setup, tmp_path):
    """A detached repack would write into the clone while the script regroups it."""
    script, _home, trees, _calls, env = setup
    origin = init_repo(tmp_path / "origin", initial_commit="first")
    git(tmp_path, "clone", "-q", str(origin), str(trees["clone"]))
    (tmp_path / "bin/git").unlink()
    trace = tmp_path / "trace"
    run(["bash", str(script)], env=scrubbed_env(**env, GIT_TRACE=str(trace)))
    started = re.findall(r"run_command: git maintenance run .*", trace.read_text())
    assert started
    assert all(line.endswith(" --no-detach") for line in started), started


def test_the_setup_clears_the_home_mountpoint_without_following_a_link(
    setup, tmp_path
) -> None:
    """The tmpfs would hide what earlier sessions left there; a link must not reach past it."""
    script, home, _trees, _calls, env = setup
    outside = tmp_path / "outside.txt"
    outside.write_text("keep")
    (home / ".local/share/uv").mkdir(parents=True)
    (home / "link").symlink_to(outside)

    run(["bash", str(script)], env=env, check=True)

    assert list(home.iterdir()) == []
    assert outside.read_text() == "keep"
