"""Both loaders put each node of a stream at the same line and column.

The renderer inserts lines at the marks `yaml_fast.Loader` reports, so a mark that moved
would write an annotation into the wrong mapping.

Run: uv run pytest scripts/lib/tests/utils/test_yaml_fast_properties.py
"""

import yaml
from hypothesis import given
from hypothesis import strategies as st

from lib import yaml_fast

_values = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(), st.text(max_size=12)),
    lambda inner: st.one_of(
        st.lists(inner, max_size=3), st.dictionaries(st.text(max_size=6), inner)
    ),
    max_leaves=8,
)


def _starts(text: str, loader: type) -> list[tuple[str, int, int]]:
    """The tag and start mark of every node in `text`, in document order."""
    found = []

    def visit(node: yaml.Node) -> None:
        found.append((node.tag, node.start_mark.line, node.start_mark.column))
        if isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                visit(key)
                visit(value)
        elif isinstance(node, yaml.SequenceNode):
            for item in node.value:
                visit(item)

    for document in yaml.compose_all(text, Loader=loader):
        visit(document)
    return found


@given(st.lists(_values, min_size=1, max_size=3), st.booleans())
def test_both_loaders_start_every_node_at_the_same_mark(documents, allow_unicode):
    text = yaml.safe_dump_all(documents, allow_unicode=allow_unicode)
    assert _starts(text, yaml_fast.Loader) == _starts(text, yaml.SafeLoader)
