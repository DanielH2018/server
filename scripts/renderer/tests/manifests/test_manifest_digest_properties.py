"""Properties of the digest a verify Job's name embeds: `from_yaml_all`, canonical JSON, sha256.

Each test renders the expression the verify templates use, in the renderer's own environment,
over multi-document streams that `yaml.safe_dump_all` writes from generated objects. The
property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/renderer/tests/manifests/test_manifest_digest_properties.py
"""

import string

import yaml
from hypothesis import assume, given
from hypothesis import strategies as st

from lib.repo_paths import SHARED_TPL
from renderer.renderer_lib.environment import renderer_env

DIGEST = renderer_env(SHARED_TPL).from_string(
    "{{ (text | from_yaml_all | to_json(sort_keys=True, separators=(',', ':'))"
    " | hash('sha256'))[:8] }}"
)

_WORD = st.text(string.ascii_lowercase + string.digits, min_size=1, max_size=8)
_SCALAR = st.one_of(
    _WORD,
    st.integers(-5, 5),
    st.booleans(),
    st.none(),
    st.text(string.ascii_letters + " :#-'\"", max_size=12),
)
_VALUE = st.recursive(
    _SCALAR,
    lambda inner: st.one_of(
        st.lists(inner, min_size=1, max_size=3),
        st.dictionaries(_WORD, inner, min_size=1, max_size=3),
    ),
    max_leaves=12,
)
_DOCUMENTS = st.lists(
    st.dictionaries(_WORD, _VALUE, min_size=1, max_size=4), min_size=1, max_size=3
)


def _digest(text: str) -> str:
    return DIGEST.render(text=text)


def _write(documents: list[object], indent: int) -> str:
    return yaml.safe_dump_all(
        documents, explicit_start=True, sort_keys=False, indent=indent, width=10**6
    )


def _reordered(value: object) -> object:
    """`value` with every mapping's keys in reverse order."""
    if isinstance(value, dict):
        return {k: _reordered(v) for k, v in reversed(list(value.items()))}
    if isinstance(value, list):
        return [_reordered(v) for v in value]
    return value


@st.composite
def _rewrites(draw) -> tuple[str, str]:
    """One stream written twice: as dumped, and reindented and reordered with comments added."""
    documents = draw(_DOCUMENTS)
    plain = _write(documents, indent=2)
    lines = _write([_reordered(d) for d in documents], indent=4).splitlines()
    for at in sorted(
        draw(st.lists(st.integers(0, len(lines)), max_size=4)), reverse=True
    ):
        lines.insert(at, draw(st.sampled_from(["# a note", "  # indented", ""])))
    return plain, "\n".join(lines) + "\n"


@given(_rewrites())
def test_comments_indentation_and_key_order_leave_the_digest_alone(rewrite):
    plain, rewritten = rewrite
    assert _digest(rewritten) == _digest(plain)


@given(_DOCUMENTS, _DOCUMENTS)
def test_different_objects_digest_differently(first, second):
    assume(first != second)
    assert _digest(_write(first, indent=2)) != _digest(_write(second, indent=2))
