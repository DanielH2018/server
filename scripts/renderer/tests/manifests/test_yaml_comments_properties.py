"""Properties of `strip_yaml_comments`, the filter a verify Job's Secret-template digest reads.

Sources are generated as a sequence of entries, each a `key: value` line or a `key: |` block
scalar with indented content lines, at indent 0 or 2. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/renderer/tests/manifests/test_yaml_comments_properties.py
"""

import string

from hypothesis import assume, given
from hypothesis import strategies as st

from renderer.template_filters.yaml_comments import strip_yaml_comments

_WORD = st.text(string.ascii_lowercase, min_size=1, max_size=6)
_VALUE = st.text(
    string.ascii_letters + string.digits + " {}'\"", min_size=1, max_size=12
)
_COMMENT = st.text(string.ascii_letters + " #:|", max_size=12).map(
    lambda text: "#" + text
)


@st.composite
def _entry(draw) -> tuple[int, list[str], bool]:
    """An entry's indent, its lines, and whether it is a block scalar."""
    indent = draw(st.sampled_from([0, 2]))
    pad = " " * indent
    key = draw(_WORD)
    if draw(st.booleans()):
        return indent, [f"{pad}{key}: {draw(_VALUE).strip() or 'v'}"], False
    content = draw(st.lists(st.one_of(_VALUE, _COMMENT), min_size=1, max_size=3))
    return indent, [f"{pad}{key}: |", *(f"{pad}  {line}" for line in content)], True


@st.composite
def _source(draw) -> tuple[list[str], list[str]]:
    """A source's lines, and the same source with comment and blank lines inserted."""
    entries = draw(st.lists(_entry(), min_size=1, max_size=6))
    plain, commented = [], []
    open_block_indent = None
    for indent, lines, block in entries:
        # A comment indented past an open block scalar's key is that scalar's data.
        ceiling = (
            indent if open_block_indent is None else min(indent, open_block_indent)
        )
        for _ in range(draw(st.integers(0, 2))):
            pad = " " * draw(st.integers(0, ceiling))
            commented.append(pad + draw(st.one_of(st.just(""), _COMMENT)))
        plain.extend(lines)
        commented.extend(lines)
        # An entry indented past an open block's key is that block's content, so it stays open.
        if open_block_indent is None or indent <= open_block_indent:
            open_block_indent = indent if block else None
    return plain, commented


@given(_source())
def test_comment_and_blank_lines_outside_a_block_scalar_move_nothing(source):
    plain, commented = source
    assert strip_yaml_comments("\n".join(commented)) == strip_yaml_comments(
        "\n".join(plain)
    )


@given(_source(), st.data())
def test_a_changed_declaring_line_moves_the_output(source, data):
    plain, _ = source
    row = data.draw(st.integers(0, len(plain) - 1))
    changed = plain[row] + data.draw(_VALUE)
    assume(changed.strip() and not changed.lstrip().startswith("#"))
    edited = [*plain[:row], changed, *plain[row + 1 :]]
    assert strip_yaml_comments("\n".join(edited)) != strip_yaml_comments(
        "\n".join(plain)
    )


@given(_WORD, _COMMENT)
def test_a_hash_line_inside_a_block_scalar_is_data(key, comment):
    before = f"{key}: |\n  line"
    after = f"{key}: |\n  {comment}\n  line"
    assert strip_yaml_comments(after) != strip_yaml_comments(before)
