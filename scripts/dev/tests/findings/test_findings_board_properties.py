"""`board_warning` names every failed issue but an open one refused for a missing project scope.

A reason is built from a labelled fragment, so the oracle reads the label, never the text. A
project-scope refusal is GitHub's "not been granted the required scopes" sentence in random case
naming a project scope; any other scope, an HTTP error, a board problem or a closed issue
must still be named, because the hourly sweep reads open issues only.
The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/findings/test_findings_board_properties.py
"""

import re

from hypothesis import given
from hypothesis import strategies as st

from dev.findings_lib.board import FAILED, UNCHANGED, UPDATED, board_warning

_GRANT = (
    "gh: Your token has not been granted the required scopes to execute this query."
)


def _random_case(draw, text: str) -> str:
    flips = draw(st.lists(st.booleans(), min_size=len(text), max_size=len(text)))
    return "".join(
        c.upper() if f else c.lower() for c, f in zip(text, flips, strict=True)
    )


@st.composite
def _reason(draw) -> tuple[bool, str]:
    """A failure reason, and whether it is a project-scope refusal."""
    kind = draw(st.sampled_from(["project", "other-scope", "other"]))
    if kind == "other":
        text = draw(
            st.sampled_from(
                [
                    "gh: HTTP 502: Bad Gateway",
                    "not an issue",
                    'no Project titled "Server Issue Tracking"',
                    "the board has no Status field",
                ]
            )
        )
        return False, text
    scope = draw(
        st.sampled_from(["read:project", "project"])
        if kind == "project"
        else st.sampled_from(["read:org", "repo", "workflow", "admin:org"])
    )
    text = f"{_GRANT} The 'id' field requires one of the following scopes: ['{scope}']"
    return kind == "project", _random_case(draw, text)


@st.composite
def _outcomes(draw) -> tuple[dict[int, tuple[str, str]], set[int], set[int]]:
    numbers = draw(st.sets(st.integers(1, 20000), max_size=8))
    outcomes: dict[int, tuple[str, str]] = {}
    closed: set[int] = set()
    named: set[int] = set()
    for n in numbers:
        outcome = draw(st.sampled_from([UPDATED, UNCHANGED, FAILED]))
        lacks_scope, reason = draw(_reason())
        is_closed = draw(st.booleans())
        outcomes[n] = (outcome, reason)
        if is_closed:
            closed.add(n)
        if outcome == FAILED and (is_closed or not lacks_scope):
            named.add(n)
    return outcomes, closed, named


@given(_outcomes())
def test_the_warning_names_every_failure_but_an_open_issues_missing_project_scope(case):
    outcomes, closed, named = case

    warning = board_warning(outcomes, closed)

    if not named:
        assert warning is None
    else:
        assert warning is not None
        refs = warning.partition("board not updated for ")[2].partition(":")[0]
        assert {int(m) for m in re.findall(r"#(\d+)", refs)} == named
        assert warning.endswith(
            f"`findings.py sync-board {' '.join(map(str, sorted(named)))}`"
        )
