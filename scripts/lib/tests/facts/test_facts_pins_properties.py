"""Properties of `split_image_ref` over generated image references.

`name:tag` splits back into its name and tag: a registry port stays in the name, and an
`@digest` suffix changes neither half. A reference with no tag splits to None. The property
tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/lib/tests/facts/test_facts_pins_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from lib.facts.pins import split_image_ref

_HOST = st.from_regex(r"[a-z0-9][a-z0-9.-]{0,12}", fullmatch=True)
_PORT = st.integers(min_value=1, max_value=65535).map(lambda p: f":{p}")
_REGISTRY = st.one_of(
    st.just(""),
    st.tuples(_HOST, st.one_of(st.just(""), _PORT)).map(lambda t: f"{t[0]}{t[1]}/"),
)
_PATH = st.lists(
    st.from_regex(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", fullmatch=True),
    min_size=1,
    max_size=3,
).map("/".join)
_NAME = st.tuples(_REGISTRY, _PATH).map("".join)
_TAG = st.from_regex(r"\w[\w.-]{0,30}", fullmatch=True)
_DIGEST = st.one_of(
    st.just(""),
    st.from_regex(r"[0-9a-f]{64}", fullmatch=True).map(lambda h: f"@sha256:{h}"),
)


@given(name=_NAME, tag=_TAG, digest=_DIGEST)
def test_name_and_tag_split_back_whatever_the_registry_port_and_digest(
    name, tag, digest
):
    assert split_image_ref(f"{name}:{tag}{digest}") == (name, tag)


@given(name=_NAME, digest=_DIGEST)
def test_a_reference_with_no_tag_splits_to_none(name, digest):
    assert split_image_ref(f"{name}{digest}") is None
