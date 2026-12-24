"""Hand xdist the heaviest test modules first, so no worker starts one as the others run out.

Registered as a plugin from `addopts` in pyproject.toml, beside `phase_timing`.

`--dist loadscope` gives a worker its next module when it runs out of tests. xdist queues the
modules by their number of tests, which says little about their seconds: a module of one slow
test queues last, and one worker then runs it alone. This queues them by the seconds the runner
table records, as `scripts/dev/module_weights.py:packing_seconds` reads it, so the short modules
fill the gaps at the end.

`--no-loadscope-reorder` in `addopts` keeps xdist from sorting the queue again. Without a table
this makes xdist's own order. A serial run keeps the collected order, and so does a run under
pytest-randomly, whose shuffle is the point of the nightly sweep.

Run: uv run pytest tests/repo/suite/test_heavy_first.py
"""

from collections.abc import Mapping

import pytest
from dev import module_weights


def heaviest_first(tests: Mapping[str, int], weights: dict[str, float]) -> list[str]:
    """The modules of `tests`, which maps each to its test count, in the order to start them.

    By their seconds in `weights`, or by test count when it is empty. Ties break by path, so
    every worker makes the same order.
    """
    cost = module_weights.packing_seconds(tests, weights) if weights else tests
    return sorted(tests, key=lambda module: (-cost[module], module))


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    if not hasattr(config, "workerinput") or config.pluginmanager.hasplugin("randomly"):
        return
    modules: dict[str, list[pytest.Item]] = {}
    for item in items:
        modules.setdefault(item.nodeid.split("::")[0], []).append(item)
    order = heaviest_first(
        {module: len(held) for module, held in modules.items()}, module_weights.load()
    )
    items[:] = [item for module in order for item in modules[module]]
