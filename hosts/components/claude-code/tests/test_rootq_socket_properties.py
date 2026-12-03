"""Property tests for `homelab_rootq_socket.parse`, the root helper's request-line parser.

Lines are built from the request grammar, so an accepted line exercises every check `parse`
makes. A line drawn at random would be refused by its verb or its PATH anyway, and could not
show that a non-printable or non-ASCII byte is refused for its own sake (#10098).

Run: uv run pytest hosts/components/claude-code/tests/test_rootq_socket_properties.py
"""

import string

import homelab_rootq_socket as helper
import pytest
from hypothesis import given
from hypothesis import strategies as st

PATH_CHARS = string.ascii_letters + string.digits + "._@+:,=-"
COMPONENTS = st.text(PATH_CHARS, min_size=1, max_size=12).filter(
    lambda part: part not in (".", "..")
)
PATHS = st.lists(COMPONENTS, min_size=1, max_size=6).map(
    lambda parts: "/" + "/".join(parts)
)
HEX = st.text("0123456789abcdef", min_size=64, max_size=64)
BAD_BYTES = st.one_of(
    st.integers(0x00, 0x1F), st.just(0x7F), st.integers(0x80, 0xFF)
).map(lambda n: bytes([n]))


@st.composite
def requests(draw) -> bytes:
    """One request line `parse` accepts, without its newline."""
    verb = draw(st.sampled_from([*helper.ARITY, "--help"]))
    words = [verb]
    if helper.ARITY.get(verb, 0) >= 1:
        words.append(draw(PATHS))
    if verb == "matches":
        words.append(draw(HEX))
    return " ".join(words).encode("ascii")


@given(requests())
def test_an_accepted_line_is_its_argv_joined_by_spaces(line):
    assert " ".join(helper.parse(line)) == line.decode("ascii")


@given(requests(), st.data())
def test_a_non_printable_or_non_ascii_byte_anywhere_is_refused(line, data):
    at = data.draw(st.integers(0, len(line)))
    bad = line[:at] + data.draw(BAD_BYTES) + line[at:]

    with pytest.raises(helper.Refused, match="printable ASCII"):
        helper.parse(bad)
