#!/usr/bin/env python3
"""Which volumes the restore drill's B2 budget leaves a run, over generated days (#13712).

The rule is one jq program in the drill's script, so the property runs that program alone, over
candidate rows and stamps in the shape the script hands it.

Run: uv run pytest tests/longhorn/test_longhorn_restore_drill_b2_budget_properties.py
"""

import functools
import json
import re
from typing import NamedTuple

from hypothesis import given
from hypothesis import strategies as st

from _restore_drill import render
from lib.longhorn_lib.longhorn_backups import B2_TARGET, R2_TARGET
from lib.proc_testing import run as launch

MIDNIGHT = 1_798_416_000
BUDGET = 100


class Candidate(NamedTuple):
    on_b2: bool
    size: int
    attempted: int | None
    succeeded: int | None

    @property
    def spent_today(self) -> bool:
        return self.on_b2 and (self.attempted or 0) >= MIDNIGHT

    @property
    def unproven(self) -> bool:
        return (self.succeeded or 0) < (self.attempted or 0)


_epochs = st.none() | st.integers(MIDNIGHT - 3, MIDNIGHT + 3)
_candidates = st.lists(
    st.builds(Candidate, st.booleans(), st.integers(0, 2 * BUDGET), _epochs, _epochs),
    min_size=1,
    max_size=6,
)


@functools.cache
def _program() -> str:
    match = re.search(r"ELIGIBLE=\$\(jq -nRr [^']*'\n(.*?)' <<<", render(), re.S)
    assert match, "the drill's budget program moved — update this reader"
    return match.group(1)


def _left(candidates: list[Candidate]) -> set[int]:
    """The indexes of the candidates the drill may still restore today."""
    rows, stamps = [], {}
    for i, c in enumerate(candidates):
        target = B2_TARGET if c.on_b2 else R2_TARGET
        rows.append(f"{i}\thomelab\tpvc-{i}\t1\t1\t{target}\t1\tbackup-{i}\t{c.size}")
        for key, epoch in (("attempts", c.attempted), ("success", c.succeeded)):
            if epoch is not None:
                stamps[f"{key}.{i}"] = str(epoch)
    args = ["--argjson", "cm", json.dumps({"data": stamps})]
    args += ["--argjson", "midnight", str(MIDNIGHT), "--arg", "b2", B2_TARGET]
    args += ["--argjson", "budget", str(BUDGET), _program()]
    proc = launch(["jq", "-nRr", *args], input="\n".join(rows) + "\n")
    assert proc.returncode == 0, proc.stderr
    kept = proc.stdout.splitlines()
    assert set(kept) <= set(rows), "a row reached the choice changed"
    return {int(row.split("\t")[0]) for row in kept}


@given(_candidates)
def test_no_second_b2_restore_of_a_day_passes_the_budget_and_nothing_is_kept_out_for_good(
    candidates: list[Candidate],
) -> None:
    left = _left(candidates)
    b2 = {i for i, c in enumerate(candidates) if c.on_b2}
    today = [c for c in candidates if c.spent_today]
    assert set(range(len(candidates))) - b2 <= left, "an R2 volume spends no cap"
    if not today:
        assert b2 <= left, "a day's first B2 restore may be any volume"
    elif any(c.unproven for c in today):
        assert not b2 & left, "a B2 restore that did not pass may have met the cap"
    else:
        spent = sum(c.size for c in today)
        assert b2 & left == {i for i in b2 if spent + candidates[i].size <= BUDGET}
