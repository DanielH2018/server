"""The rule that proves a push, over generated histories.

A history is a push on top of ancestors, each with a gate and with or without a recorded tree.
The property test runs under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/ci/test_tested_tree_properties.py
"""

from hypothesis import example, given
from hypothesis import strategies as st

from dev.tested_tree import MAX_BASE_WALK, push_is_proven
from test_tested_tree import (
    GREEN,
    RED,
    REPO_NAME,
    SQUASH,
    UNFINISHED,
    push_api,
    tree_of,
)


@given(
    recorded=st.booleans(),
    ancestors=st.lists(
        st.tuples(st.sampled_from((GREEN, RED, UNFINISHED)), st.booleans()),
        max_size=MAX_BASE_WALK + 2,
    ),
)
@example(recorded=True, ancestors=[(RED, True), (GREEN, True)])
@example(
    recorded=True, ancestors=[(UNFINISHED, True)] * MAX_BASE_WALK + [(GREEN, True)]
)
def test_a_push_is_proven_only_through_recorded_commits_down_to_a_green_one(
    recorded, ancestors
):
    """The newest ancestor that is not unfinished is green, and every commit above it has a record."""
    shas = [f"{n:040x}" for n in range(1, len(ancestors) + 1)]
    has_record = dict(
        zip([SQUASH, *shas], [recorded, *(r for _, r in ancestors)], strict=True)
    )
    api = push_api(
        dict(zip(shas, (gate for gate, _ in ancestors), strict=True)),
        [sha for sha, held in has_record.items() if held],
    )
    settled = next(
        (i for i, (gate, _) in enumerate(ancestors) if gate != UNFINISHED), None
    )
    expected = (
        settled is not None
        and settled < MAX_BASE_WALK
        and ancestors[settled][0] == GREEN
        and all(has_record[sha] for sha in [SQUASH, *shas[:settled]])
    )

    assert push_is_proven(api, REPO_NAME, SQUASH, tree_of(SQUASH))[0] is expected
