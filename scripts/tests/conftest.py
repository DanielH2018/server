"""Fixtures shared by the guards under scripts/tests/."""

import sys

import pytest
import render_share


# DECIDED: the census pass leaves `--durations`, as the k8s render does in
# `tests/conftest.py`. Both `test_census_rows_test_*.py` files share one pass per run over
# about 2800 modules, and the first to run paid 8-11s of it while its sibling paid 0.05s.
# The serial `pytest_shard.py --record` charged it to one file and CI measured it on the other,
# which failed the shard-weight gate. `pytest_shard.py` packs it per shard.
def pytest_collection_finish(session: pytest.Session) -> None:
    """Run the shared census rows' pass before any test's timed phases, split over the workers.

    The module is looked up, not imported, and it builds nothing unless a census file shared
    its rows at import: a run that collected neither file pays nothing.
    """
    if session.config.option.collectonly:
        return
    if (row_table := sys.modules.get("_row_table")) is not None:
        row_table.prebuild_shared_rows(render_share.spread)
