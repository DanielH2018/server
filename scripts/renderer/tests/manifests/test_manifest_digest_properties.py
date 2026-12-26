"""Properties of the digest a verify Job's name embeds: `from_yaml_all`, canonical JSON, sha256.

Each test but the last renders the expression the verify templates use, in the renderer's
own environment, over multi-document streams that `yaml.safe_dump_all` writes from generated
objects. The last calls `digest8`, the same digest a builder takes of its objects. The
property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/renderer/tests/manifests/test_manifest_digest_properties.py
"""

import string

import pytest
import yaml
from hypothesis import assume, given
from hypothesis import strategies as st

from lib.repo_paths import SHARED_TPL
from renderer.builders.secret_ref import SecretRef
from renderer.renderer_lib.digest8 import digest8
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


@given(_DOCUMENTS, _DOCUMENTS)
def test_different_objects_digest_differently(first, second):
    assume(first != second)
    assert _digest(_write(first, indent=2)) != _digest(_write(second, indent=2))


def _around(inner: st.SearchStrategy) -> st.SearchStrategy:
    """A list or a mapping that holds a value of `inner` among generated values."""
    in_a_list = st.tuples(
        st.lists(_VALUE, max_size=2), inner, st.lists(_VALUE, max_size=2)
    ).map(lambda t: [*t[0], t[1], *t[2]])
    in_a_mapping = st.tuples(
        st.dictionaries(_WORD, _VALUE, max_size=2), _WORD, inner
    ).map(lambda t: {**t[0], t[1]: t[2]})
    return st.one_of(in_a_list, in_a_mapping)


_HOLDING_A_REF = st.recursive(_WORD.map(SecretRef), _around, max_leaves=6)


@given(_HOLDING_A_REF)
def test_a_secret_anywhere_in_the_objects_is_never_digested(value):
    with pytest.raises(TypeError):
        digest8(value)
