"""`render_digest` posts the whole summary, or says that it cut it.

A line is one drawn unit repeated, so that lines run from empty to longer than a message.
"""

import json
import re

import agent_logic as al
import host_lib
from hypothesis import example, given
from hypothesis import strategies as st

LIMIT = 1850
_units = st.sampled_from(("x", "@", "a word ", "\t- ", "é-", "<@1> "))
_lines = st.tuples(_units, st.integers(0, 2500)).map(
    lambda drawn: (drawn[0] * drawn[1])[: drawn[1]]
)
_summaries = st.lists(_lines, max_size=12).map("\n".join)


# The cut falls just after the last line's quote mark.
@example(summary="\n".join(["@" * 1849, "", "x" * 1824, "x" * 14]))
@given(summary=_summaries)
def test_the_summary_is_posted_whole_or_marked_as_cut(summary):
    result = json.dumps({"type": "result", "result": summary})
    outcome = al.parse_run(result, 0, False)
    _, *quoted = al.render_digest(
        outcome,
        {"server": al.Delta(resolved=(1,), remaining=(), opened=())},
        "host",
        "/log",
    )

    assert len(quoted) <= 3
    assert all(0 < len(message) <= LIMIT for message in quoted)
    assert not re.search("@(?!\u200b)\\S", "\n".join(quoted))
    posted = "\n".join(quoted)
    cut = posted.endswith(host_lib.DISCORD_TRUNCATED)
    lines = posted.removesuffix(host_lib.DISCORD_TRUNCATED).split("\n")
    arrived = "".join(line.removeprefix("> ") for line in lines)
    expected = summary.strip().replace("@", "@\u200b").replace("\n", "")
    if cut:
        assert len(quoted) == 3
        assert expected.startswith(arrived) and arrived != expected
    else:
        assert arrived == expected
