"""`batch_members` and the rule that proves a push, over generated bodies and histories.

`batch_members` reads exactly one `Members:` line out of an untrusted pull-request body. A
body is random prose, with every line that opens `Members:` removed, around one or more
`Members:` lines built from distinct numbers, separators of spaces and tabs, optional zero
padding, optional trailing blanks, and LF or CRLF line endings. A history is a push on top of
ancestors, each with a gate and with or without a recorded tree. The property tests run
under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/ci/test_tested_tree_properties.py
"""

import re

from hypothesis import example, given
from hypothesis import strategies as st

from dev.tested_tree import MAX_BASE_WALK, MAX_MEMBERS, batch_members, push_is_proven
from test_tested_tree import (
    GREEN,
    RED,
    REPO_NAME,
    SQUASH,
    UNFINISHED,
    push_api,
    tree_of,
)

_SEPARATORS = st.sampled_from([" ", "\t", "  "])
_ENDINGS = st.sampled_from(["\n", "\r\n"])
_TAILS = st.sampled_from(["", " ", "\t", "  "])
_PROSE = st.lists(
    st.text().map(
        lambda text: [
            line for line in text.split("\n") if not line.startswith("Members:")
        ]
    ),
    max_size=3,
)


@st.composite
def _members_line(draw, numbers: list[int]) -> str:
    parts = [
        draw(_SEPARATORS) + "#" + "0" * draw(st.integers(0, 2)) + str(n)
        for n in numbers
    ]
    return "Members:" + "".join(parts) + draw(_TAILS)


@st.composite
def _body(draw, members_lines: list[str]) -> str:
    """Prose lines with each of `members_lines` at a random position, joined by one ending.

    On an LF body a `Members:` line may still end in `\r`, as the last line of a CRLF paste does.
    """
    ending = draw(_ENDINGS)
    lines = [line for chunk in draw(_PROSE) for line in chunk]
    for members in members_lines:
        if ending == "\n":
            members += draw(st.sampled_from(["", "\r"]))
        lines.insert(draw(st.integers(0, len(lines))), members)
    return ending.join(lines)


_DISTINCT = st.lists(
    st.integers(0, 10**6), min_size=1, max_size=MAX_MEMBERS, unique=True
)


@given(
    body=st.text()
    | _DISTINCT.flatmap(lambda ns: _members_line(ns).flatmap(lambda m: _body([m])))
)
@example(body="Members: #١")
@example(body="Members: #\U0001d7cf #2")
def test_a_result_is_empty_or_the_numbers_of_one_members_line(body):
    """Whatever the body, the result is `[]` or the distinct ASCII numbers of a `Members:` line."""
    numbers = batch_members(body)
    if not numbers:
        return
    assert len(set(numbers)) == len(numbers) <= MAX_MEMBERS
    lines = [line for line in body.split("\n") if line.startswith("Members:")]
    assert any(
        [int(n) for n in re.findall(r"#([0-9]+)", line, re.ASCII)] == numbers
        for line in lines
    )


@given(data=st.data(), numbers=_DISTINCT)
def test_one_members_line_in_prose_reads_as_exactly_its_numbers(data, numbers):
    body = data.draw(_body([data.draw(_members_line(numbers))]))
    assert batch_members(body) == numbers


@given(data=st.data(), first=_DISTINCT, second=_DISTINCT)
def test_two_members_lines_name_no_batch(data, first, second):
    lines = [data.draw(_members_line(first)), data.draw(_members_line(second))]
    assert batch_members(data.draw(_body(lines))) == []


@given(data=st.data(), numbers=_DISTINCT, repeat=st.integers(0, MAX_MEMBERS - 1))
def test_a_repeated_number_names_no_batch(data, numbers, repeat):
    numbers = [*numbers, numbers[repeat % len(numbers)]]
    assert batch_members(data.draw(_body([data.draw(_members_line(numbers))]))) == []


@given(
    data=st.data(),
    numbers=st.lists(
        st.integers(0, 10**6),
        min_size=MAX_MEMBERS + 1,
        max_size=2 * MAX_MEMBERS,
        unique=True,
    ),
)
def test_more_than_max_members_numbers_name_no_batch(data, numbers):
    assert batch_members(data.draw(_body([data.draw(_members_line(numbers))]))) == []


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
