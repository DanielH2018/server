"""Size `-n auto` to the run: one xdist worker per heaviest module's worth of recorded seconds.

Registered as a plugin from `addopts` in pyproject.toml, beside `-n auto`. xdist's own `auto` starts
one worker per core whatever the run selects, and each is an interpreter that collects the whole
selection.

Under `--dist loadscope` a module's tests stay on one worker, so no width finishes the run
before its heaviest module does. Workers beyond `recorded seconds / heaviest module` only idle,
and fewer leave the heaviest module waiting behind others. So:

`workers = min(ceiling, ceil(total / max(heaviest, MIN_SECONDS_PER_WORKER)))`, at least 1.

The seconds come from the runner weights table, which `scripts/lib/suite_tables.py` keeps
outside git. A module the table does not hold is charged the table's mean, and a checkout with no
readable table counts every module alike. `PYTEST_XDIST_AUTO_NUM_WORKERS`, when set, replaces the
core count as the ceiling rather than being the answer.

Three cases leave xdist's own choice alone, by returning None: a run that names no path, an
argument that names no file or directory this can see, such as a `--pyargs` module name, and an
argument that is the repository root, whose walk would reach `.venv`.

xdist asks the width hook only for `auto`, so an explicit `-n <N>` never reaches it.
`pytest_cmdline_main` bounds that case instead: it lowers xdist's `--maxprocesses` to the
ceiling before xdist reads it. `-n0` stays 0.
"""

import json
import math
import os
import statistics
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

import pytest


class _InvocationParams(Protocol):
    @property
    def dir(self) -> Path: ...


class _WidthConfig(Protocol):
    """The parts of `pytest.Config` the width rule reads, so a test passes a small fake."""

    @property
    def args(self) -> Sequence[str]: ...

    @property
    def args_source(self) -> pytest.Config.ArgsSource: ...

    @property
    def invocation_params(self) -> _InvocationParams: ...

    @property
    def rootpath(self) -> Path: ...


# Below this many runner seconds a worker costs more to start than it saves; the recorded tables put
# the floor at 2.0.
MIN_SECONDS_PER_WORKER = 3.6

WEIGHTS_TABLE = Path("scripts/dev/suite_tables/pytest_shard_runner_weights.json")


def ceiling() -> int:
    """`PYTEST_XDIST_AUTO_NUM_WORKERS` when it holds a positive number, else the core count."""
    pinned = os.environ.get("PYTEST_XDIST_AUTO_NUM_WORKERS", "")
    if pinned.isdigit() and int(pinned) > 0:
        return int(pinned)
    return os.process_cpu_count() or os.cpu_count() or 1


def selected_modules(args: list[str], base: Path, root: Path) -> list[Path] | None:
    """The test modules `args` select, resolved and deduplicated, or None when one cannot be.

    Args:
        args: the run's positional arguments, as `config.args` holds them.
        base: the directory relative arguments resolve against.
        root: the repository root, which this refuses to walk.
    """
    found: set[Path] = set()
    for arg in args:
        path = Path(arg.split("::", 1)[0])
        if not path.is_absolute():
            path = base / path
        if path.is_file():
            found.add(path.resolve())
        elif path.is_dir():
            if path.resolve() == root.resolve():
                return None
            found.update(p.resolve() for p in path.rglob("test_*.py"))
        else:
            return None
    return sorted(found)


def load_weights(root: Path) -> dict[str, float] | None:
    """The recorded seconds per module under `root`, or None when the table cannot be read."""
    try:
        table = json.loads((root / WEIGHTS_TABLE).read_text())
        return {str(k): float(v) for k, v in table.items()}
    except OSError, ValueError, AttributeError:
        return None


def module_seconds(
    modules: list[Path], root: Path, weights: dict[str, float]
) -> list[float]:
    """Each module's recorded seconds, keyed by its path under `root`; unrecorded get the mean.

    With no weights every module is worth a worker.
    """
    unrecorded = (
        statistics.fmean(weights.values()) if weights else MIN_SECONDS_PER_WORKER
    )
    seconds = []
    for module in modules:
        try:
            key = module.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            key = None
        seconds.append(weights.get(key, unrecorded) if key else unrecorded)
    return seconds


def workers_for(seconds: list[float], cap: int) -> int:
    """The worker count for a run whose modules record `seconds`, at most `cap`."""
    if not seconds:
        return 1
    per_worker = max(max(seconds), MIN_SECONDS_PER_WORKER)
    return max(1, min(cap, math.ceil(sum(seconds) / per_worker)))


@pytest.hookimpl(tryfirst=True)
def pytest_xdist_auto_num_workers(config: _WidthConfig) -> int | None:
    """The `-n auto` width for this run, or None to leave xdist's own choice."""
    if config.args_source != pytest.Config.ArgsSource.ARGS:
        return None
    root = config.rootpath
    modules = selected_modules(list(config.args), config.invocation_params.dir, root)
    if modules is None:
        return None
    weights = load_weights(root) or {}
    return workers_for(module_seconds(modules, root, weights), ceiling())


@pytest.hookimpl(wrapper=True)
def pytest_cmdline_main(config: pytest.Config):
    """Bound an explicit `-n` to the ceiling through xdist's `--maxprocesses`.

    A wrapper, because xdist's own `tryfirst` impl turns `-n` into workers and a plain impl of
    this plugin's would run after it.
    """
    given = getattr(config.option, "maxprocesses", None)
    config.option.maxprocesses = min(given or ceiling(), ceiling())
    return (yield)
