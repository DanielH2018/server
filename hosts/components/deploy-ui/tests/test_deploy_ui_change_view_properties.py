"""How a PR left the open list, over drawn histories of closing, reopening and landing again.

Run: uv run pytest hosts/components/deploy-ui/tests/test_deploy_ui_change_view_properties.py
"""

from pathlib import Path
from typing import NoReturn

from hypothesis import given
from hypothesis import strategies as st

import deploy_ui
from deploy_ui_lib.deploy_ui_change_view import ChangeView
from deploy_ui_lib.deploy_ui_changes import CLOSED, MERGED

UNUSED = Path("unused")


def _unused(*_args: object) -> NoReturn:
    raise AssertionError("the lookup reads GitHub alone")


@given(
    closed=st.lists(st.integers(min_value=1, max_value=3), max_size=4),
    merged_reads=st.integers(min_value=1, max_value=3),
)
def test_a_merge_after_any_closed_landings_reads_merged_with_one_lookup_a_landing(
    closed, merged_reads
):
    """`closed` holds how often the page read each landing that ended while the PR was closed."""
    answers = []

    def github(_argv: list[str], _timeout_s: int) -> str:
        answers.append(state)
        return state

    cfg = deploy_ui.Config(
        repo=UNUSED,
        state_dir=UNUSED,
        bind="127.0.0.1",
        port=0,
        tree_lock=UNUSED,
        proc_locks=UNUSED,
        cli_log_dir=UNUSED,
    )
    view = ChangeView(cfg, github, _unused, _unused, {}, _unused, _unused, _unused)
    history = [*((CLOSED, reads) for reads in closed), (MERGED, merged_reads)]
    for landing, (state, reads) in enumerate(history):
        newest = {"70": f"70.daniel-box.{landing}"}
        for _ in range(reads):
            view._see_left(newest)
            assert view._left_as(newest) == {"70": state}
    assert answers == [state for state, _reads in history]
