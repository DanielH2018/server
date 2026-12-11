"""`affected_lib/trace.py:parse` reads a call another process interrupted as it reads the whole call.

When a second process writes a line while a call is in flight, strace prints the call as an
`<unfinished ...>` line, then a `<... name resumed>` line that pads the result to a column. A
split call parsed differently from the same call on one line would drop what it touched from
the row. The property test runs under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/ci/test_affected_trace_properties.py
"""

from dev.affected_lib import trace
from hypothesis import given
from hypothesis import strategies as st

REPO = "/repo"
INDEX = "/repo/.git/index"
_PATHS = ("docs/a.md", "lib/x.py", "*.py")
# Each template is the syscall name, its text up to the closing parenthesis, and its result.
_CALLS = (
    ("openat", 'openat(AT_FDCWD</repo>, "{p}", O_RDONLY', "3</repo/{p}>"),
    (
        "openat",
        'openat(AT_FDCWD</repo>, "{p}", O_RDONLY',
        "-1 ENOENT (No such file or directory)",
    ),
    ("newfstatat", 'newfstatat(AT_FDCWD</repo>, "{p}", 0x7ffc, 0', "0"),
    (
        "execve",
        'execve("/usr/bin/git", ["git", "ls-files", "--", "{p}"], 0x7ffc /* 61 vars */',
        "0",
    ),
    ("openat", 'openat(AT_FDCWD</repo>, ".git/index", O_RDONLY', "3</repo/.git/index>"),
)
_events = st.lists(
    st.tuples(
        st.sampled_from((100, 101)),
        st.sampled_from(_CALLS),
        st.sampled_from(_PATHS),
        st.booleans(),
        st.integers(1, 20),
    ),
    max_size=12,
)


def _whole(events) -> list[str]:
    return [
        f"{pid} {call.format(p=path)}) = {result.format(p=path)}"
        for pid, (_, call, result), path, _, _ in events
    ]


def _split(events) -> list[str]:
    """The same calls, each marked to split and followed by another process's call printed in two."""
    lines, index = [], 0
    while index < len(events):
        pid, (name, call, result), path, split, pad = events[index]
        after = events[index + 1] if index + 1 < len(events) else None
        if split and after and after[0] != pid:
            lines.append(f"{pid} {call.format(p=path)} <unfinished ...>")
            lines += _whole([after])
            lines.append(
                f"{pid} <... {name} resumed>){' ' * pad}= {result.format(p=path)}"
            )
            index += 2
        else:
            lines += _whole([events[index]])
            index += 1
    return lines


@given(_events)
def test_a_split_call_touches_what_the_whole_call_touches(events):
    whole = trace.parse(_whole(events), REPO, INDEX)
    split = trace.parse(_split(events), REPO, INDEX)

    assert (split.reads, split.missing, split.index_reads) == (
        whole.reads,
        whole.missing,
        whole.index_reads,
    )
