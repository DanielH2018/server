"""`xdist_width` sizes `-n auto` to the run's selection, under the session's ceiling.

Run: uv run pytest tests/repo/suite/test_xdist_width.py
"""

import json
import os
import sys
from pathlib import Path
from dataclasses import dataclass

import pytest

import xdist_width
from lib.proc_testing import run

# A literal, not `xdist_width.WEIGHTS_TABLE`, so these tests fail on behaviour rather than a missing
# name.
WEIGHTS_TABLE = "scripts/dev/suite_tables/pytest_shard_runner_weights.json"


def _tree(root: Path, modules: int, weights: dict[str, float] | None = None) -> Path:
    tests = root / "suite" / "tests"
    tests.mkdir(parents=True)
    for n in range(modules):
        (tests / f"test_m{n}.py").write_text("")
    (tests / "_helper.py").write_text("")
    table = root / WEIGHTS_TABLE
    table.parent.mkdir(parents=True)
    table.write_text(json.dumps(weights or {"suite/tests/test_m0.py": 0.1}))
    return tests


@dataclass
class _Params:
    dir: Path


@dataclass
class _Config:
    args: list[str]
    args_source: pytest.Config.ArgsSource
    invocation_params: _Params
    rootpath: Path


def _config(args: list[str], source: pytest.Config.ArgsSource, base: Path, root: Path):
    return _Config(args, source, _Params(base), root)


@pytest.mark.parametrize(
    ("seconds", "cap", "workers"),
    [
        # The `-python` hook's modules in runner seconds, which ran fastest on 3.
        ([6.28, 1.17, 7.02, 5.48], 16, 3),
        # Every module under the floor: a worker per floor's worth, not per module.
        ([2.5, 2.5, 2.5, 2.5], 16, 3),
        ([8.07, 8.0, 8.0, 8.0], 16, 4),  # a worker per heaviest module's worth
        ([0.27, 0.01, 0.01, 0.01], 16, 1),  # four light files
        ([21.55] + [1.0] * 100, 16, 6),  # 121s, heaviest 21.55s
        ([21.0] + [1.0] * 219, 4, 4),  # a CI shard on a 4-core runner keeps every core
        ([1.0] * 30, 4, 4),  # the session ceiling of 4 still binds
        ([], 16, 1),
    ],
)
def test_workers_follow_the_recorded_seconds_up_to_the_ceiling(seconds, cap, workers):
    assert xdist_width.workers_for(seconds, cap) == workers


def test_a_one_file_run_gets_one_worker_through_the_hook(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_XDIST_AUTO_NUM_WORKERS", "4")
    _tree(tmp_path, 2)
    config = _config(
        ["suite/tests/test_m0.py"], pytest.Config.ArgsSource.ARGS, tmp_path, tmp_path
    )
    assert xdist_width.pytest_xdist_auto_num_workers(config) == 1


@pytest.mark.parametrize(
    ("given", "started"),
    [("3", "created: 2/2 workers"), ("1", "created: 1/1 worker\n")],
)
def test_an_explicit_n_above_the_session_ceiling_starts_only_the_ceiling(
    tmp_path, given, started
):
    """`pytest -n 8` under a ceiling of 4 ran 8 workers beside k3s on daniel-box."""
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "test_one.py").write_text("def test_one():\n    pass\n")
    done = run(
        [sys.executable, "-m", "pytest", "-n", given, "-p", "xdist_width"]
        + ["-p", "no:cacheprovider", "-c", str(tmp_path / "pytest.ini"), str(tmp_path)],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTEST_XDIST_AUTO_NUM_WORKERS": "2",
            "PYTHONPATH": str(Path(xdist_width.__file__).parent),
        },
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert started in done.stdout, done.stdout
