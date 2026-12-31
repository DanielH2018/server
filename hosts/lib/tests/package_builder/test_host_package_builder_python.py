"""The render's interpreter: the built tree's `host_python_version`, never the builder's own.

These tests drive the real `Builder.render` with a `run` stub that records each call.

Run: uv run pytest hosts/lib/tests/package_builder/test_host_package_builder_python.py
"""

import subprocess
from pathlib import Path

import host_package_builder as hb
import pytest


class Recorder:
    """A `subprocess.run` stand-in that records argv and env, and exits with `exits[argv[1]]`."""

    def __init__(self, **exits: int):
        self.calls: list[tuple[list[str], dict | None]] = []
        self.exits = exits

    def __call__(self, argv, env=None, **_):
        self.calls.append((argv, env))
        return subprocess.CompletedProcess(argv, self.exits.get(argv[1], 0))


PINNED = '---\nother: 1\nhost_python_version: "3.15.2"\n'


def render(tmp_path: Path, run: Recorder, estate_vars: str = PINNED) -> None:
    """Render a tree whose estate/vars.yml reads `estate_vars`."""
    pin = tmp_path / "tree/estate/vars.yml"
    pin.parent.mkdir(parents=True)
    pin.write_text(estate_vars)
    builder = hb.Builder(state_dir=tmp_path / "state", uv="uv", run=run)
    builder.render(tmp_path / "tree", tmp_path / "out")


def test_a_render_installs_and_runs_on_the_trees_pin(tmp_path):
    run = Recorder()
    render(tmp_path, run)
    (install, _), (render_argv, _) = run.calls
    assert install == ["uv", "python", "install", "--no-bin", "3.15.2"]
    i = render_argv.index("--python")
    assert render_argv[i + 1] == "3.15.2"
    assert "--no-python-downloads" in render_argv
    assert "--no-default-groups" in render_argv


def test_a_render_that_exits_non_zero_is_a_build_failure(tmp_path):
    with pytest.raises(hb.Failure) as caught:
        render(tmp_path, Recorder(run=1))
    assert caught.value.reason == "build"


def test_a_tree_that_pins_no_python_is_a_build_failure_and_runs_nothing(tmp_path):
    run = Recorder()
    with pytest.raises(hb.Failure) as caught:
        render(tmp_path, run, "---\nother: 1\n")
    assert caught.value.reason == "build"
    assert run.calls == []
