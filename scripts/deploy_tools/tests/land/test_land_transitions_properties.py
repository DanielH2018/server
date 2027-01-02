"""Properties of `Transitions`' state record against a landing host that fails some writes.

Whatever writes fail, the record of the verdict is tried, and after the first failure nothing
but the verdict is. The property tests run under the profile `tests/hypothesis_profiles.py`
loads.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_transitions_properties.py
"""

import json
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib.line import Line
from deploy_tools.land_lib.transitions import CHECKS, Transitions

_states = st.sampled_from([s for s in State if s is not State.VERDICT])
_progress = st.tuples(st.just("progress"), st.integers(0, 5), st.integers(0, 5))
_ops = st.lists(st.one_of(st.tuples(st.just("enter"), _states), _progress))


class _Tools:
    """The `Boundaries` of a landing whose line fails the record writes numbered in `failing`."""

    def __init__(self, failing: frozenset[int]) -> None:
        self.failing = failing
        self.tried: list[tuple[str, bool]] = []
        self.t = 0.0
        self.line: Line | None = _Records(self)

    def now(self) -> float:
        self.t += 1
        return self.t

    def logger(self, _text: str, /) -> None:
        pass

    def hostname(self) -> str:
        return "daniel-server"


class _Records(Line):
    def __init__(self, tools: _Tools) -> None:
        super().__init__(Path("/nonexistent"))
        self._tools = tools

    def record(self, pr: str, text: str) -> None:
        tools = self._tools
        failed = len(tools.tried) in tools.failing
        tools.tried.append((json.loads(text)["state"], failed))
        if failed:
            raise OSError("no landing host")


@given(_ops, _ops, st.frozensets(st.integers(0, 30)))
def test_the_verdict_is_tried_and_alone_is_tried_after_a_failure(
    before, after, failing
):
    tools = _Tools(failing)
    writer = Transitions("999", tools)
    for op in before:
        if op[0] == "enter":
            writer.enter(op[1])
        else:
            writer.progress(op[1], op[2], CHECKS)
    writer.end("settled")
    for op in after:
        if op[0] == "progress":
            writer.progress(op[1], op[2], CHECKS)

    states = [state for state, _ in tools.tried]
    assert State.VERDICT in states
    first = next((i for i, (_, failed) in enumerate(tools.tried) if failed), None)
    if first is not None:
        assert set(states[first + 1 :]) <= {State.VERDICT}
    verdict_failed = [
        i for i, (s, failed) in enumerate(tools.tried) if s == State.VERDICT and failed
    ]
    if verdict_failed:
        assert verdict_failed[0] == len(tools.tried) - 1
