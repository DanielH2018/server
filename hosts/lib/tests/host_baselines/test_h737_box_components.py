"""daniel-box's package carries Renovate, the mkv repair and the GitHub checks.

The scripts' behaviour has its own tests, under each component's `tests/` and in
`hosts/tests/`. These hold the timers the package enables, the mkv repair's config path,
and the agent's setup script run against stubs.

Run: uv run pytest hosts/lib/tests/host_baselines/test_h737_box_components.py
"""

import fcntl
import re

import pytest
import yaml
from _setup_render import render_component_text

from lib.proc_testing import fake_bin, path_with, run, write_exec
from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode

UNITS = "/usr/lib/systemd/system"
COMPONENTS = REPO / "hosts" / "components"


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return host_mode.render_host("daniel-box")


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


def test_the_paused_mkv_repair_arms_no_timer_and_clears_its_verdict(package):
    for timer in (
        "homelab-mkv-attachment-repair",
        "homelab-mkv-attachment-repair-health",
    ):
        assert f"{UNITS}/{timer}.timer" in package.files
        assert f"{timer}.timer" not in package.enable_links()
    assert "mkv-attachment-repair" not in package.checks
    assert {
        "path": "/var/lib/node-exporter-textfile/mkv-attachment-repair.prom"
    } in package.legacy


def test_the_mkv_repair_reads_the_config_path_the_package_installs():
    """The script skips a config that does not exist, so a wrong path sweeps the wrong root."""
    component = COMPONENTS / "mkv-attachment-repair"
    spec = yaml.safe_load((component / "component.yml").read_text())
    [config] = [f["dst"] for f in spec["files"] if f["dst"].endswith("config.env")]
    source = (component / "files/mkv_attachment_repair.py").read_text()
    assert f'"{config}"' in source


def _setup_script(tmp_path, stubs):
    """The rendered setup script, pointed at `tmp_path` and at `stubs` for the users' PATH."""
    home, operator = tmp_path / "home", tmp_path / "operator"
    trees = {name: tmp_path / name for name in ("ctl", "tools", "clone", "exchange")}
    body = render_component_text(
        "renovate-agent",
        "renovate-agent-setup.sh.j2",
        {"renovate_agent_home": str(home)},
    )
    body = body.replace("operator=/home/ubuntu", f"operator={operator}")
    for name, pinned in (
        ("ctl", "/var/lib/renovate-agent-ctl"),
        ("tools", "/var/lib/renovate-agent-tools"),
        ("clone", "/var/lib/renovate-agent-clone"),
        ("exchange", "/var/lib/renovate-agent-exchange"),
    ):
        body = body.replace(pinned, str(trees[name]))
    body = body.replace("PATH=/usr/bin:/bin", f"PATH={stubs}:/usr/bin:/bin")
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
        ("renovate-agent-ctl", r"env HOME=\S+ CLAUDE_INSTALL_ALLOW_SUDO=1 bash \S+"),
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
